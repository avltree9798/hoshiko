"""Bounded resource snapshots, isolated restore copies and revision-guarded replacement."""
from __future__ import annotations
import asyncio
import hashlib
import json
import re
import shutil
import sqlite3
import time
import uuid
from pathlib import Path

from ._resource_api import ResourceAPI
from ._storage import database_digest

MAX_BYTES=256*1024*1024
MAX_OBJECTS=10000


def file_digest(path):
    digest=hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(65536),b''):digest.update(chunk)
    return digest.hexdigest()


def bucket_revision(rows):
    return hashlib.sha256(json.dumps([list(row[:7]) for row in rows],ensure_ascii=False).encode()).hexdigest()


class Snapshots:
    def __init__(self,sup):
        self.sup=sup;self.conn=sup.control.conn;self.root=sup.data.root/'snapshots';self.root.mkdir(mode=0o700,exist_ok=True)
        self.conn.executescript('''CREATE TABLE IF NOT EXISTS snapshots(id TEXT PRIMARY KEY,resource TEXT,created REAL,data TEXT);
        CREATE INDEX IF NOT EXISTS snapshots_resource ON snapshots(resource,created);
        CREATE TABLE IF NOT EXISTS restore_plans(id TEXT PRIMARY KEY,data TEXT);
        CREATE TABLE IF NOT EXISTS snapshot_schedules(resource TEXT PRIMARY KEY,app TEXT,principal TEXT,hours INTEGER,retain INTEGER,next REAL,error TEXT);''')

    def require(self,resource,principal,mode):
        api=ResourceAPI(self.sup)
        if mode=='admin':
            if not (self.sup.catalog.admin(principal) or self.sup.catalog.allowed(resource['id'],principal,'admin')):raise ValueError('permission denied: resource administration required')
        else:api.require(resource,principal,mode)

    def resource(self,rid):
        value=self.sup.catalog.get(rid)
        if value['kind'] not in ('database','bucket'):raise ValueError('snapshots support databases and buckets')
        return value

    def get(self,sid):
        if not isinstance(sid,str) or not re.fullmatch(r'[a-f0-9]{32}',sid):raise ValueError('invalid snapshot ID')
        row=self.conn.execute('SELECT data FROM snapshots WHERE id=?',(sid,)).fetchone()
        if row is None:raise ValueError('unknown snapshot')
        return json.loads(row[0])

    def save(self,value):
        self.conn.execute('INSERT OR REPLACE INTO snapshots VALUES(?,?,?,?)',(value['id'],value['resource'],value['created_at'],json.dumps(value)))

    async def call(self,request):
        action=request.get('action','list');principal=request.get('_principal');snapshot=None;plan=None
        if action in ('get','restore_copy','prepare_restore','delete'):
            snapshot=self.get(request.get('snapshot_id'));resource=self.resource(snapshot['resource'])
        elif action=='restore':
            row=self.conn.execute('SELECT data FROM restore_plans WHERE id=?',(request.get('plan_id'),)).fetchone()
            if row is None:raise ValueError('unknown restore plan')
            plan=json.loads(row[0]);resource=self.resource(plan['resource']);snapshot=self.get(plan['snapshot_id'])
        else:resource=self.resource(request.get('id'))
        self.require(resource,principal,'read')
        if action=='list':
            rows=self.conn.execute('SELECT data FROM snapshots WHERE resource=? ORDER BY created DESC LIMIT 100',(resource['id'],)).fetchall()
            schedule=self.conn.execute('SELECT hours,retain,next,error FROM snapshot_schedules WHERE resource=?',(resource['id'],)).fetchone()
            return {'items':[json.loads(row[0]) for row in rows],'schedule':dict(interval_hours=schedule[0],retain=schedule[1],next_at=schedule[2],error=schedule[3]) if schedule else None}
        if action=='get':return snapshot
        if action=='delete':
            self.require(resource,principal,'admin')
            if snapshot['status']=='building':raise ValueError('snapshot is still building')
            for raw, in self.conn.execute('SELECT data FROM restore_plans'):
                plan=json.loads(raw)
                if not plan.get('consumed') and plan['expires_at']>time.time() and snapshot['id'] in (plan['snapshot_id'],plan['protective_snapshot']):raise ValueError('snapshot is referenced by an active restore plan')
            await asyncio.to_thread(shutil.rmtree,self.root/snapshot['id'],True)
            self.conn.execute('DELETE FROM snapshots WHERE id=?',(snapshot['id'],));return {'deleted':True}
        if action=='schedule':
            self.require(resource,principal,'admin');hours=request.get('interval_hours');retain=request.get('retain',7)
            if hours is None:self.conn.execute('DELETE FROM snapshot_schedules WHERE resource=?',(resource['id'],));return {'disabled':True}
            if type(hours) is not int or not 1<=hours<=168 or type(retain) is not int or not 1<=retain<=30:raise ValueError('interval_hours must be 1–168 and retain 1–30')
            self.conn.execute('INSERT OR REPLACE INTO snapshot_schedules VALUES(?,?,?,?,?,?,NULL)',(resource['id'],request.get('app'),principal,hours,retain,time.time()+hours*3600))
            return {'interval_hours':hours,'retain':retain}
        if action not in ('create','restore_copy','prepare_restore','restore'):raise ValueError('unknown snapshot action')
        self.require(resource,principal,'write' if action=='create' else 'admin')
        if action=='restore_copy' and not self.sup.catalog.admin(principal):raise ValueError('permission denied: creating an independent restore resource requires administration')
        if snapshot and snapshot['status']!='ready':raise ValueError('snapshot is not ready')
        if action=='restore':
            if request.get('confirmation')!=resource['id']:raise ValueError('confirm the exact resource ID')
            if plan['actor']!=(principal or 'operator') or plan['expires_at']<time.time() or plan.get('consumed'):raise ValueError('restore plan expired, used, or belongs to another operator')
            plan['consumed']=True;self.conn.execute('UPDATE restore_plans SET data=? WHERE id=?',(json.dumps(plan),plan['id']))
        async def run(progress):
            self.require(resource,principal,'write' if action=='create' else 'admin')
            if action=='create':return await self.create(resource,principal,progress)
            if action=='restore_copy':
                if not self.sup.catalog.admin(principal):raise ValueError('permission denied: administration required')
                target=self.sup.catalog.create(resource['kind'],request.get('name'))
                try:await self.restore(snapshot,target,None,progress)
                except BaseException:
                    self.conn.execute('UPDATE platform_resources SET retired=1 WHERE id=?',(target['id'],));raise
                return {'resource':ResourceAPI(self.sup).public(self.sup.catalog.get(target['id']),principal),'snapshot_id':snapshot['id']}
            if action=='prepare_restore':
                progress('Creating a protective snapshot of the current resource')
                protective=await self.create(resource,principal,progress,protective=True)
                value={'id':uuid.uuid4().hex,'resource':resource['id'],'snapshot_id':snapshot['id'],'protective_snapshot':protective['id'],'revision':protective['revision'],'actor':principal or 'operator','expires_at':time.time()+300}
                self.conn.execute('INSERT INTO restore_plans VALUES(?,?)',(value['id'],json.dumps(value)));return value
            async with self.sup.deploy_lock:
                await self.restore(snapshot,resource,plan['revision'],progress)
            return {'restored':True,'resource':resource['id'],'protective_snapshot':plan['protective_snapshot']}
        job=self.sup.jobs.start('snapshot-'+action,run);job.app=request.get('app');job.resource=resource['id'];return {'job':job.id}

    async def create(self,resource,principal,progress,protective=False,scheduled=False):
        if self.conn.execute('SELECT count(*) FROM snapshots WHERE resource=?',(resource['id'],)).fetchone()[0]>=100:raise ValueError('snapshot limit reached for this resource (100)')
        sid=uuid.uuid4().hex;folder=self.root/sid;folder.mkdir(mode=0o700)
        value={'id':sid,'resource':resource['id'],'kind':resource['kind'],'name':resource['name'],'status':'building','created_at':time.time(),'created_by':principal or 'operator','protective':protective,'scheduled':scheduled}
        self.save(value)
        try:
            progress('Capturing '+resource['kind']+' snapshot')
            if resource['kind']=='database':
                path=folder/'database.sqlite3'
                result=await self.sup.dbservice.control(dict(t='backup',app_id=resource['storage_app'],database_id=resource['storage_key'],dest=str(path),bounded=True))
                if path.stat().st_size>MAX_BYTES:raise ValueError('snapshot exceeds 256 MiB')
                index={'kind':'database','files':[{'file':path.name,'digest':await asyncio.to_thread(file_digest,path)}]}
                value.update(size=path.stat().st_size,revision=result['fingerprint'])
            else:
                index,revision,size=await asyncio.to_thread(self.capture_bucket,resource,folder);value.update(size=size,revision=revision,objects=len(index['objects']))
            payload=json.dumps(index,ensure_ascii=False).encode()
            if len(payload)>16*1024*1024:raise ValueError('snapshot metadata exceeds 16 MiB')
            (folder/'index.json').write_bytes(payload);value.update(status='ready',index_digest=hashlib.sha256(payload).hexdigest());self.save(value)
            progress('Snapshot ready');return value
        except BaseException as exc:
            value.update(status='failed',error=str(exc)[:1000]);self.save(value);shutil.rmtree(folder,ignore_errors=True);raise

    def capture_bucket(self,resource,folder):
        store=self.sup.resources
        with store.lock:
            rows=store.conn.execute('SELECT key,size,etag,version,uploaded,http_metadata,custom_metadata,blob FROM r2 WHERE bucket=? ORDER BY key',(resource['storage_key'],)).fetchall()
            if len(rows)>MAX_OBJECTS or sum(row[1] for row in rows)>MAX_BYTES:raise ValueError('bucket snapshot exceeds 10,000 objects or 256 MiB')
            objects=[]
            for row in rows:
                name=uuid.uuid4().hex;dest=folder/name;shutil.copyfile(store.blobs/row[7][:2]/row[7],dest)
                objects.append({'key':row[0],'size':row[1],'http_metadata':json.loads(row[5]),'custom_metadata':json.loads(row[6]),'file':name,'digest':file_digest(dest)})
            return {'kind':'bucket','objects':objects},bucket_revision(rows),sum(row[1] for row in rows)

    def verify(self,snapshot):
        folder=self.root/snapshot['id'];path=folder/'index.json'
        if not path.is_file() or path.is_symlink() or file_digest(path)!=snapshot['index_digest']:raise ValueError('snapshot metadata changed or is unavailable')
        index=json.loads(path.read_text());entries=index.get('files',[]) if snapshot['kind']=='database' else index.get('objects',[])
        for item in entries:
            if not re.fullmatch(r'(?:[a-f0-9]{32}|database\.sqlite3)',item.get('file','')):raise ValueError('invalid snapshot file')
            target=folder/item['file']
            if target.is_symlink() or not target.is_file() or file_digest(target)!=item['digest']:raise ValueError('snapshot data changed or is unavailable')
        return index

    async def restore(self,snapshot,target,revision,progress):
        index=await asyncio.to_thread(self.verify,snapshot);progress('Validating snapshot and restoring resource')
        if target['kind']!=snapshot['kind']:raise ValueError('resource kinds differ')
        if target['kind']=='bucket':await asyncio.to_thread(self.restore_bucket,snapshot,index,target,revision);return
        source=self.root/snapshot['id']/'database.sqlite3';temporary=self.root/('restore-'+uuid.uuid4().hex+'.sqlite3')
        def prepare():
            shutil.copyfile(source,temporary)
            conn=sqlite3.connect(temporary)
            try:
                conn.execute('UPDATE _hoshiko_database SET app_id=?,database_id=?',(target['storage_app'],target['storage_key']));conn.commit()
            finally:conn.close()
        await asyncio.to_thread(prepare)
        migrations=[]
        if revision is not None:
            for edge in target['bindings']:
                dep=self.sup.apps.get(edge['app'])
                if dep:
                    for binding,files in dep.migrations.items():
                        spec=dep.manifest.databases[binding]
                        if self.sup.resource_location(dep,'database',spec.database_id)['id']==target['id']:migrations=[item.to_wire() for item in files];break
                    if migrations:break
        try:
            await self.sup.dbservice.control(dict(t='restore',app_id=target['storage_app'],database_id=target['storage_key'],src=str(temporary),migrations=migrations,expected_fingerprint=revision))
        finally:temporary.unlink(missing_ok=True)

    def restore_bucket(self,snapshot,index,target,revision):
        store=self.sup.resources;new_blobs=[]
        with store.lock:
            rows=store.conn.execute('SELECT key,size,etag,version,uploaded,http_metadata,custom_metadata,blob FROM r2 WHERE bucket=? ORDER BY key',(target['storage_key'],)).fetchall()
            if revision is not None and revision!=bucket_revision(rows):raise ValueError('resource changed after the restore plan; prepare a new plan')
            store.conn.execute('BEGIN IMMEDIATE')
            try:
                store.conn.execute('DELETE FROM r2 WHERE bucket=?',(target['storage_key'],))
                for item in index['objects']:
                    version=uuid.uuid4().hex;blob=hashlib.sha256((target['storage_key']+'/'+item['key']).encode()).hexdigest()+'-'+version
                    dest=store.blobs/blob[:2]/blob;dest.parent.mkdir(mode=0o700,exist_ok=True);shutil.copyfile(self.root/snapshot['id']/item['file'],dest);new_blobs.append(dest)
                    store.conn.execute('INSERT INTO r2 VALUES(?,?,?,?,?,?,?,?,?)',(target['storage_key'],item['key'],item['size'],item['digest'],version,time.time(),json.dumps(item['http_metadata']),json.dumps(item['custom_metadata']),blob))
                store.conn.execute('COMMIT')
            except BaseException:
                store.conn.execute('ROLLBACK')
                for path in new_blobs:path.unlink(missing_ok=True)
                raise
            for row in rows:store._unlink_blob(row[7])

    async def tick(self):
        now=time.time()
        for rid,app,principal,hours,retain in self.conn.execute('SELECT resource,app,principal,hours,retain FROM snapshot_schedules WHERE next<=?',(now,)).fetchall():
            self.conn.execute('UPDATE snapshot_schedules SET next=? WHERE resource=?',(now+hours*3600,rid))
            async def capture(rid=rid,app=app,principal=principal,retain=retain):
                try:
                    resource=self.resource(rid);self.require(resource,principal,'admin')
                    await self.create(resource,principal,lambda text:None,scheduled=True)
                    rows=self.conn.execute('SELECT id,data FROM snapshots WHERE resource=? ORDER BY created DESC',(rid,)).fetchall()
                    scheduled=[(sid,json.loads(data)) for sid,data in rows if json.loads(data).get('scheduled')]
                    for sid,_ in scheduled[retain:]:
                        self.conn.execute('DELETE FROM snapshots WHERE id=?',(sid,));await asyncio.to_thread(shutil.rmtree,self.root/sid,True)
                    self.conn.execute('UPDATE snapshot_schedules SET error=NULL WHERE resource=?',(rid,))
                except (ValueError,OSError) as exc:self.conn.execute('UPDATE snapshot_schedules SET error=? WHERE resource=?',(str(exc)[:1000],rid))
            self.sup._spawn_bg(capture())
