"""Independent resources, durable storage locators and explicit attachment grants.

Legacy adoption registers identities without moving or merging existing data.
Catalog deletion retires an identity; physical data is retained for recovery.
"""
from __future__ import annotations

import json
import re
import time
import uuid

from ._access import AccessDenied, AccessStore

KINDS = ('database', 'bucket', 'store', 'queue')
MODES = {'read': {'read'}, 'write': {'read', 'write'}, 'attach': {'read', 'attach'},
         'admin': {'read', 'write', 'attach', 'admin'}}


def manifest_resources(manifest):
    for alias, spec in manifest.databases.items():
        yield 'database', alias, spec.database_id
    for kind, values in (('bucket',manifest.r2_buckets),('store',manifest.kv_namespaces),('queue',manifest.queue_producers)):
        for alias, target in values.items(): yield kind, alias, target
    for target, spec in manifest.queue_consumers.items():
        yield 'queue', '@consumer:'+target, target
        if spec.dead_letter_queue: yield 'queue', '@dead:'+target, spec.dead_letter_queue


class ResourceCatalog:
    def __init__(self, conn):
        self.conn = conn
        conn.executescript('''
            CREATE TABLE IF NOT EXISTS platform_resources (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL,
                storage_app TEXT NOT NULL, storage_key TEXT NOT NULL,
                created_at REAL NOT NULL, retired INTEGER NOT NULL DEFAULT 0,
                UNIQUE(kind,storage_app,storage_key));
            CREATE TABLE IF NOT EXISTS resource_bindings (
                app TEXT NOT NULL, kind TEXT NOT NULL, alias TEXT NOT NULL,
                resource_id TEXT NOT NULL, PRIMARY KEY(app,kind,alias));
            CREATE TABLE IF NOT EXISTS preview_resource_map(environment TEXT, original_id TEXT, resource_id TEXT, PRIMARY KEY(environment,original_id));
            CREATE TABLE IF NOT EXISTS resource_migration_owners(resource_id TEXT PRIMARY KEY, app TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS resource_grants (
                resource_id TEXT NOT NULL, principal TEXT NOT NULL, mode TEXT NOT NULL,
                PRIMARY KEY(resource_id,principal));
        ''')

    def admin(self, principal):
        return AccessStore(self.conn).allowed(principal,'*','admin')

    def _row(self, row):
        if row is None: raise ValueError('unknown or retired resource')
        keys=('id','kind','name','storage_app','storage_key','created_at')
        return dict(zip(keys,row))

    def get(self, rid):
        result=self._row(self.conn.execute('SELECT id,kind,name,storage_app,storage_key,created_at FROM platform_resources WHERE id=? AND retired=0',(rid,)).fetchone())
        owner=self.conn.execute('SELECT app FROM resource_migration_owners WHERE resource_id=?',(rid,)).fetchone()
        result['migration_owner']=owner[0] if owner else None
        result['bindings']=[dict(app=r[0],alias=r[1]) for r in self.conn.execute('SELECT app,alias FROM resource_bindings WHERE resource_id=? ORDER BY app,alias',(rid,))]
        result['grants']=[dict(principal=r[0],mode=r[1]) for r in self.conn.execute('SELECT principal,mode FROM resource_grants WHERE resource_id=? ORDER BY principal',(rid,))]
        modes={g['principal']:g['mode'] for g in result['grants']}
        for binding in result['bindings']:binding['mode']=modes.get('app:'+binding['app'],'read')
        return result

    def list(self, kind=None):
        if kind is not None and kind not in KINDS: raise ValueError('unknown resource type')
        ids=self.conn.execute('SELECT id FROM platform_resources WHERE retired=0 AND (? IS NULL OR kind=?) ORDER BY created_at,id',(kind,kind)).fetchall()
        return [self.get(r[0]) for r in ids]

    def create(self, kind, name, *, storage_app=None, storage_key=None):
        if kind not in KINDS: raise ValueError('unknown resource type')
        if not isinstance(name,str) or not 1<=len(name.strip())<=128 or any(ord(c)<32 for c in name): raise ValueError('name must contain 1–128 printable characters')
        rid='res-'+uuid.uuid4().hex
        self.conn.execute('INSERT INTO platform_resources(id,kind,name,storage_app,storage_key,created_at) VALUES(?,?,?,?,?,?)',
                          (rid,kind,name.strip(),'platform' if storage_app is None else storage_app,storage_key or rid,time.time()))
        return self.get(rid)

    def grant(self, rid, principal, mode):
        self.get(rid)
        if not isinstance(principal,str) or not re.fullmatch(r'(?:app|user|token):[A-Za-z0-9._-]{1,128}',principal): raise ValueError('invalid resource principal')
        if mode is None:
            # Revocation is explicit; a bound app must first be detached.
            if principal.startswith('app:') and self.conn.execute('SELECT 1 FROM resource_bindings WHERE app=? AND resource_id=?',(principal[4:],rid)).fetchone():
                raise ValueError('resource is bound; detach the application before revoking access')
            self.conn.execute('DELETE FROM resource_grants WHERE resource_id=? AND principal=?',(rid,principal))
        else:
            if mode not in MODES: raise ValueError('mode must be read, write, attach or admin')
            if principal.startswith('app:') and 'write' not in MODES[mode] and self.conn.execute(
                "SELECT 1 FROM resource_bindings WHERE app=? AND resource_id=? AND (alias LIKE '@consumer:%' OR alias LIKE '@dead:%')",(principal[4:],rid)).fetchone():
                raise ValueError('bound queue consumers and their dead-letter queues require write access')
            self.conn.execute('INSERT OR REPLACE INTO resource_grants VALUES(?,?,?)',(rid,principal,mode))

    def remove_principal(self, principal):
        self.conn.execute('DELETE FROM resource_grants WHERE principal=?',(principal,))

    def allowed(self, rid, principal, operation):
        row=self.conn.execute('SELECT mode FROM resource_grants WHERE resource_id=? AND principal=?',(rid,principal)).fetchone()
        return bool(row and operation in MODES[row[0]])

    def require(self, rid, principal, operation):
        if not self.allowed(rid,principal,operation): raise AccessDenied(f'permission denied: resource {operation} grant is required')

    def resolve(self, app, kind, target, app_id):
        if isinstance(target,str) and target.startswith('res-'):
            result=self.get(target)
            if result['kind']!=kind: raise ValueError('binding resource type does not match')
            return result
        storage_app=app_id if kind=='database' else ''
        row=self.conn.execute('SELECT id FROM platform_resources WHERE kind=? AND storage_app=? AND storage_key=? AND retired=0',(kind,storage_app,target)).fetchone()
        if row is None: raise ValueError('resource has not been registered; ask an administrator to create it')
        return self.get(row[0])

    def validate(self, manifest, app_id, principal, previous=None):
        admin=self.admin(principal)
        for kind,alias,target in manifest_resources(manifest):
            try: resource=self.resolve(manifest.name,kind,target,app_id)
            except ValueError:
                if admin and not target.startswith('res-'): continue
                if admin: raise
                raise AccessDenied('permission denied: create and grant the resource before attaching it') from None
            if kind=='database' and manifest.databases[alias].migrations:
                if resource['migration_owner'] and resource['migration_owner']!=manifest.name:
                    raise ValueError('database migrations belong to '+resource['migration_owner']+'; transfer migration authority explicitly')
                old=previous.databases.get(alias) if previous else None
                unchanged=bool(old and old.database_id==target and old.migrations==manifest.databases[alias].migrations)
                if not admin and not unchanged and not self.allowed(resource['id'],principal,'admin'):
                    raise AccessDenied('permission denied: database migrations require a resource administrator')
            if alias.startswith(('@consumer:','@dead:')) and not self.allowed(resource['id'],'app:'+manifest.name,'write') and not admin:
                raise AccessDenied('permission denied: a consumer needs write access to its queue and dead-letter queue')
            if admin: continue
            self.require(resource['id'],'app:'+manifest.name,'read')
            current=self.conn.execute('SELECT resource_id FROM resource_bindings WHERE app=? AND kind=? AND alias=?',(manifest.name,kind,alias)).fetchone()
            if not current or current[0]!=resource['id']: self.require(resource['id'],principal,'attach')

    def discover_databases(self, rows):
        for app_id,wire in rows:
            data=json.loads(wire)
            if data.get('name')=='hoshiko-console': continue
            for spec in data.get('databases',{}).values():
                key=spec['database_id']
                # Catalog references already have their own immutable locator.
                if self.conn.execute('SELECT 1 FROM platform_resources WHERE id=?',(key,)).fetchone(): continue
                row=self.conn.execute("SELECT id,retired FROM platform_resources WHERE kind='database' AND storage_app=? AND storage_key=?",(app_id,key)).fetchone()
                if row:
                    if row[1]: continue
                    rid=row[0]
                else: rid=self.create('database',key,storage_app=app_id,storage_key=key)['id']
                if spec.get('migrations'):
                    self.conn.execute('INSERT OR IGNORE INTO resource_migration_owners VALUES(?,?)',(rid,data['name']))

    def discover(self, resources):
        """Register retained, pre-catalog data with no implicit management grants."""
        with resources.lock:
            rows=[]
            for kind,table,column in (('store','kv','namespace'),('bucket','r2','bucket'),('queue','queue','queue')):
                rows.extend((kind,r[0]) for r in resources.conn.execute(f'SELECT DISTINCT {column} FROM {table}'))
        for kind,key in rows:
            exists=self.conn.execute('SELECT id FROM platform_resources WHERE kind=? AND storage_key=?',(kind,key)).fetchone()
            if not exists: self.create(kind,key,storage_app='',storage_key=key)

    def prepare(self, manifest, app_id):
        """Register storage locators before workers start; bindings commit on activation."""
        for kind,alias,target in manifest_resources(manifest):
            try: resource=self.resolve(manifest.name,kind,target,app_id)
            except ValueError:
                if target.startswith('res-'): raise
                resource=self.create(kind,target,storage_app=app_id if kind=='database' else '',storage_key=target)
            if kind=='database' and manifest.databases[alias].migrations:
                self.conn.execute('INSERT OR IGNORE INTO resource_migration_owners VALUES(?,?)',(resource['id'],manifest.name))
            if not self.allowed(resource['id'],'app:'+manifest.name,'read'):
                self.grant(resource['id'],'app:'+manifest.name,'write')

    def adopt(self, manifest, app_id):
        """Commit a validated deployment (or register a pre-catalog deployment)."""
        self.prepare(manifest,app_id)
        bindings=[]
        for kind,alias,target in manifest_resources(manifest):
            try: resource=self.resolve(manifest.name,kind,target,app_id)
            except ValueError:
                if target.startswith('res-'): raise
                resource=self.create(kind,target,storage_app=app_id if kind=='database' else '',storage_key=target)
                # Empty storage_app is the legacy global namespace, not 'platform'.
                if kind!='database': self.conn.execute('UPDATE platform_resources SET storage_app=? WHERE id=?',('',resource['id']))
            if not self.allowed(resource['id'],'app:'+manifest.name,'read'): self.grant(resource['id'],'app:'+manifest.name,'write')
            bindings.append((manifest.name,kind,alias,resource['id']))
        self.conn.execute('DELETE FROM resource_bindings WHERE app=?',(manifest.name,))
        self.conn.executemany('INSERT INTO resource_bindings VALUES(?,?,?,?)',bindings)

    def delete(self, rid):
        resource=self.get(rid)
        if resource['bindings']: raise ValueError('resource is bound; detach every application before retiring it')
        self.conn.execute('UPDATE platform_resources SET retired=1 WHERE id=?',(rid,))
        self.conn.execute('DELETE FROM resource_grants WHERE resource_id=?',(rid,))
        return {'id':rid,'retired':True,'data_retained':True}

    def preview(self, manifest, app_id, slug):
        from ._previews import preview_manifest
        from ._manifest import _validate
        import hashlib
        preview=preview_manifest(manifest,slug)
        data=preview.to_dict();mapped={}
        for kind,alias,target in manifest_resources(manifest):
            key=(kind,target)
            if key in mapped: continue
            source=self.resolve(manifest.name,kind,target,app_id)
            row=self.conn.execute('SELECT resource_id FROM preview_resource_map WHERE environment=? AND original_id=?',(slug,source['id'])).fetchone()
            # Adopt an already deployed pre-catalog preview without moving its data.
            legacy_key='preview-'+hashlib.sha256((target+hashlib.sha256(preview.name.encode()).hexdigest()[:16]).encode()).hexdigest()[:24]
            existing=None
            for b in self.conn.execute('SELECT resource_id FROM resource_bindings WHERE app=? AND kind=?',(preview.name,kind)):
                candidate=self.get(b[0])
                if candidate['storage_key']==legacy_key: existing=candidate;break
            if row:
                cloned=self.get(row[0])
                if existing and existing['id']!=cloned['id']:
                    raise ValueError('existing previews have separate datasets; use a new environment name to share resources without merging data')
            else:
                cloned=existing or self.create(kind,source['name']+' / '+slug)
                self.conn.execute('INSERT INTO preview_resource_map VALUES(?,?,?)',(slug,source['id'],cloned['id']))
            mode='write' if self.allowed(source['id'],'app:'+manifest.name,'write') else 'read'
            self.grant(cloned['id'],'app:'+preview.name,mode)
            mapped[key]=cloned['id']
        for alias,spec in manifest.databases.items(): data['databases'][alias]['database_id']=mapped['database',spec.database_id]
        for key,kind,targetkey in (('kv_namespaces','store','id'),('r2_buckets','bucket','bucket_name')):
            original={alias:target for k,alias,target in manifest_resources(manifest) if k==kind}
            for spec in data[key]: spec[targetkey]=mapped[kind,original[spec['binding']]]
        for spec,original in zip(data['queues']['producers'],manifest.to_dict()['queues']['producers']): spec['queue']=mapped['queue',original['queue']]
        for spec,original in zip(data['queues']['consumers'],manifest.to_dict()['queues']['consumers']):
            spec['queue']=mapped['queue',original['queue']]
            if original.get('dead_letter_queue'): spec['dead_letter_queue']=mapped['queue',original['dead_letter_queue']]
        return _validate(data,source='preview resource graph')

    def location(self, app, app_id, kind, target, operation='read'):
        resource=self.resolve(app,kind,target,app_id)
        self.require(resource['id'],'app:'+app,operation)
        return resource
