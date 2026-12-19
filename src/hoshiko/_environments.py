"""Review and stage verified code into target-specific configuration and resources."""
from __future__ import annotations
import asyncio
import hashlib
import json
from pathlib import Path
import re
import shutil
import time
import uuid
from ._build import copy_source,_SKIP_DIRS
from ._configuration import manifest_toml
from ._manifest import _validate,manifest_path
from ._release_api import ReleaseAPI
from ._releases import artifact_digest
from ._catalog import manifest_resources


def code_digest(root):
    digest=hashlib.sha256()
    for path in sorted(Path(root).rglob('*')):
        relative=path.relative_to(root)
        if not path.is_file() or any(part in _SKIP_DIRS for part in relative.parts) or path.suffix in ('.pyc','.pyo'):continue
        if str(relative) in ('hoshi.toml','worker.toml') or path.name in ('.env','.dev.vars') or path.name.startswith('.env.'):continue
        name=relative.as_posix().encode();digest.update(len(name).to_bytes(4,'big'));digest.update(name);digest.update(path.stat().st_size.to_bytes(8,'big'))
        with path.open('rb') as stream:
            for chunk in iter(lambda:stream.read(65536),b''):digest.update(chunk)
    return digest.hexdigest()


class Environments:
    def __init__(self,sup):
        self.sup=sup;self.conn=sup.control.conn
        self.conn.executescript('''CREATE TABLE IF NOT EXISTS environment_targets(app TEXT,name TEXT,target TEXT,actor TEXT,PRIMARY KEY(app,name));
        CREATE TABLE IF NOT EXISTS promotion_plans(id TEXT PRIMARY KEY,app TEXT,created REAL,data TEXT);
        CREATE INDEX IF NOT EXISTS promotion_plans_app ON promotion_plans(app,created);''')
        for rid,raw in self.conn.execute('SELECT id,data FROM promotion_plans').fetchall():
            value=json.loads(raw)
            if value['status']=='building':value.update(status='failed',error='Interrupted by supervisor restart; review the target and create a new plan.');self.save(value)

    def save(self,value):self.conn.execute('UPDATE promotion_plans SET data=? WHERE id=?',(json.dumps(value),value['id']))

    def get(self,app,rid,principal):
        row=self.conn.execute('SELECT data FROM promotion_plans WHERE app=? AND id=?',(app,rid)).fetchone()
        if not row:raise ValueError('unknown promotion plan')
        value=json.loads(row[0]);self.sup.access.require(principal,value['target_app'],'read')
        if value.get('release'):
            release=self.sup.releases.get(value['target_app'],value['release']);value['release_status']=release['status']
        return value

    def require_target(self,principal,target,capability='deploy'):
        self.sup.access.require(principal,target,'read');self.sup.access.require(principal,target,capability)
        return self.sup._require_active(target)

    async def call(self,request,source):
        app=source.manifest.name;principal=request.get('_principal');action=request.get('action','list')
        if action=='get' and not request.get('id'):action='list'
        if action=='list':
            targets=[]
            for name,target in self.conn.execute('SELECT name,target FROM environment_targets WHERE app=? ORDER BY name',(app,)):
                if not self.sup.access.allowed(principal,target,'read'):continue
                active=self.sup.apps.get(target);targets.append({'name':name,'app':target,'version':active.version if active else None})
            plans=[]
            for rid, in self.conn.execute('SELECT id FROM promotion_plans WHERE app=? ORDER BY created DESC LIMIT 50',(app,)):
                try:plans.append(self.get(app,rid,principal))
                except ValueError:continue
            return {'targets':targets,'items':plans}
        if action=='get':return self.get(app,request.get('id'),principal)
        if self.sup.dev:raise ValueError('environment promotion requires hoshiko serve')
        if action in ('set','remove'):
            self.sup.access.require(principal,app,'settings');name=request.get('name')
            if not isinstance(name,str) or not re.fullmatch('[a-z][a-z0-9-]{0,31}',name):raise ValueError('invalid environment name')
            if action=='remove':
                self.conn.execute('DELETE FROM environment_targets WHERE app=? AND name=?',(app,name));return {'removed':True,'applications_retained':True}
            target=request.get('target_app')
            if target==app or target=='hoshiko-console':raise ValueError('choose a separate user application as the target')
            self.require_target(principal,target,'settings')
            self.conn.execute('INSERT OR REPLACE INTO environment_targets VALUES(?,?,?,?)',(app,name,target,principal or 'operator'));return {'name':name,'target_app':target}
        if action=='plan':
            self.sup.access.require(principal,app,'deploy')
            row=self.conn.execute('SELECT target FROM environment_targets WHERE app=? AND name=?',(app,request.get('name'))).fetchone()
            if not row:raise ValueError('unknown target environment')
            target=self.require_target(principal,row[0])
            if type(request.get('expected_version')) is not int or request['expected_version']!=target.version:raise ValueError('target version changed; refresh and review again')
            release=self.sup.releases.get(app,request.get('source_release'))
            if release['status'] not in ('verified','healthy'):raise ValueError('source release must be verified or healthy')
            candidate=ReleaseAPI(self.sup).candidate(release,source)
            if await asyncio.to_thread(artifact_digest,candidate.source_dir)!=release.get('artifact_digest'):raise ValueError('source artifact changed')
            config=target.manifest.to_dict();origin=candidate.manifest.to_dict()
            for key in ('entrypoint','interface','python','assets'):
                if key in origin:config[key]=origin[key]
                else:config.pop(key,None)
            manifest=_validate(config,source='environment promotion')
            self.sup.validate_resources(manifest,target.app_id,principal)
            current=target.manifest.to_dict()
            source_resources={self.sup.catalog.resolve(app,kind,identifier,source.app_id)['id'] for kind,alias,identifier in manifest_resources(candidate.manifest)}
            target_resources={self.sup.catalog.resolve(target.manifest.name,kind,identifier,target.app_id)['id'] for kind,alias,identifier in manifest_resources(target.manifest)}
            value={'id':uuid.uuid4().hex,'app':app,'name':request['name'],'source_release':release['id'],'source_version':candidate.version,'source_artifact_digest':release['artifact_digest'],'code_digest':await asyncio.to_thread(code_digest,candidate.source_dir),'target_app':target.manifest.name,'target_version':target.version,'target_configuration':config,'target_toml':manifest_toml(manifest),'changed_sections':[key for key in sorted(set(current)|set(config)) if current.get(key)!=config.get(key)],'source_target_differences':[key for key in sorted(set(origin)|set(config)) if origin.get(key)!=config.get(key)],'shared_resources':sorted(source_resources&target_resources),'created_at':time.time(),'created_by':principal or 'operator','expires_at':time.time()+1800,'status':'prepared'}
            self.conn.execute('INSERT INTO promotion_plans VALUES(?,?,?,?)',(value['id'],app,value['created_at'],json.dumps(value)));return value
        if action not in ('build','verify','promote'):raise ValueError('unknown environment action')
        value=self.get(app,request.get('id'),principal);target=self.require_target(principal,value['target_app'])
        self.sup.access.require(principal,app,'deploy')
        if action in ('verify','promote'):
            if not value.get('release'):raise ValueError('build this promotion candidate first')
            if target.version!=value['target_version']:raise ValueError('target changed; create a new environment plan')
            fields={'app':target.manifest.name,'action':action,'id':value['release'],'_principal':principal}
            if action=='promote':
                if request.get('expected_version')!=target.version:raise ValueError('target version changed; review before promotion')
                fields['expected_version']=target.version
            return await ReleaseAPI(self.sup).call(fields)
        if value['status']=='building':raise ValueError('this environment build is already running')
        if value.get('release'):return {'completed':True,'result':{'release':value['release'],'version':value['version'],'target_app':value['target_app']}}
        if value['expires_at']<time.time():raise ValueError('promotion plan expired; review a new plan')
        value['status']='building';self.save(value)
        async def build(progress):
            try:
                result=await self.build(source,target,value,principal,progress);value.update(status='built',**result);self.save(value);return result
            except BaseException as exc:value.update(status='failed',error=str(exc)[:2000]);self.save(value);raise
        job=self.sup.jobs.start('environment-build',build);job.app=target.manifest.name;value['job']=job.id;self.save(value);return {'job':job.id,'plan':value['id']}

    async def build(self,source,target,value,principal,progress):
        self.sup.access.require(principal,source.manifest.name,'deploy');self.require_target(principal,target.manifest.name)
        if self.sup._require_active(target.manifest.name).version!=value['target_version']:raise ValueError('target changed after plan review')
        release=self.sup.releases.get(source.manifest.name,value['source_release'])
        if release['status'] not in ('verified','healthy'):raise ValueError('source release is no longer verified or healthy')
        candidate=ReleaseAPI(self.sup).candidate(release,source)
        if await asyncio.to_thread(artifact_digest,candidate.source_dir)!=value['source_artifact_digest']:raise ValueError('source artifact changed after review')
        work=self.sup.data.root/'uploads'/('promotion-'+uuid.uuid4().hex)
        try:
            await asyncio.to_thread(copy_source,candidate.source_dir,work)
            for path in work.rglob('*'):
                if path.is_file() and (path.name in ('.env','.dev.vars') or path.name.startswith('.env.')):path.unlink()
            path=manifest_path(work);path.chmod(0o600);path.write_text(value['target_toml'])
            if await asyncio.to_thread(code_digest,work)!=value['code_digest']:raise ValueError('promotion code differs from the verified artifact')
            progress('Staging verified source with target configuration and the original dependency environment')
            result=await self.sup.deploy(work,{'_build_only':True,'_expected_version':value['target_version'],'_principal':principal,'_reuse_python':candidate.python,'_artifact_parent':{'app_id':candidate.app_id,'version':candidate.version}},progress)
            target_release=self.sup.releases.create(target.manifest.name,value['target_version'],{'name':'promote-'+value['name']+'-'+value['id'][:12],'notes':'From '+source.manifest.name+' release '+release['name']+'. Target bindings and secrets retained.','commit':release.get('commit',''),'checks':release['checks'],'request_key':'environment-'+value['id']},principal or 'operator')
            staged=self.sup._load_deployment(dict(app_id=target.app_id,version=result['version'],kind='build'))
            if await asyncio.to_thread(code_digest,staged.source_dir)!=value['code_digest']:raise ValueError('staged source identity changed')
            self.sup.releases.transition(target_release['id'],'ready',principal or 'operator',version=result['version'],artifact_digest=await asyncio.to_thread(artifact_digest,staged.source_dir))
            return {'release':target_release['id'],'version':result['version'],'target_app':target.manifest.name,'code_digest':value['code_digest']}
        finally:await asyncio.to_thread(shutil.rmtree,work,True)
