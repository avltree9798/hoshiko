"""Separate deployments and resource identifiers for isolated preview environments."""
import asyncio
import hashlib
import re
import time
import uuid

from ._configuration import manifest_toml
from ._manifest import _validate,manifest_path
from ._build import copy_source


def preview_schema(conn):
    conn.execute('CREATE TABLE IF NOT EXISTS preview_environments (parent TEXT,name TEXT,app TEXT UNIQUE,created_at REAL,PRIMARY KEY(parent,name))')
    columns={row[1] for row in conn.execute('PRAGMA table_info(preview_environments)')}
    if 'deleted' not in columns: conn.execute('ALTER TABLE preview_environments ADD COLUMN deleted INTEGER NOT NULL DEFAULT 0')
    if 'generation' not in columns: conn.execute("ALTER TABLE preview_environments ADD COLUMN generation TEXT NOT NULL DEFAULT ''")


def preview_manifest(manifest,slug):
    name=manifest.name+'--'+slug
    if len(name)>63: raise ValueError('application and preview names must fit within 63 characters together')
    data=manifest.to_dict();data['name']=name;data['routes']=[]
    for spec in data['services']: spec['service']=spec['service']+'--'+slug
    suffix=hashlib.sha256(('environment:'+slug).encode()).hexdigest()[:16]
    def identifier(value): return 'preview-'+hashlib.sha256((value+suffix).encode()).hexdigest()[:24]
    for spec in data['durable_objects'].values(): spec['namespace_id']=identifier(spec['namespace_id'])
    for spec in data['databases'].values(): spec['database_id']=identifier(spec['database_id'])
    for spec in data['kv_namespaces']: spec['id']=identifier(spec['id'])
    for spec in data['r2_buckets']: spec['bucket_name']=identifier(spec['bucket_name'])
    for spec in data['queues']['producers']: spec['queue']=identifier(spec['queue'])
    for spec in data['queues']['consumers']:
        spec['queue']=identifier(spec['queue'])
        if spec.get('dead_letter_queue'): spec['dead_letter_queue']=identifier(spec['dead_letter_queue'])
    for spec in data['ratelimits']: spec['namespace_id']=identifier(spec['namespace_id'])
    return _validate(data,source='preview')


async def manage_preview(sup,dep,request):
    preview_schema(sup.control.conn)
    action=request.get('action','list')
    if action=='list':
        rows=sup.control.conn.execute('SELECT name,app,created_at FROM preview_environments WHERE parent=? AND deleted=0 ORDER BY name',(dep.manifest.name,)).fetchall()
        items=[]
        for name,app,created in rows:
            active=sup.apps.get(app)
            items.append({'name':name,'app':app,'created_at':created,'status':'active' if active else 'inactive','version':active.version if active else None,'url':active.describe()['default_url'] if active else None})
        return {'items':items,'has_more':False,'cursor':None}
    slug=request.get('name')
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,31}',slug): raise ValueError('preview name must be 1–32 lowercase letters, digits or hyphens')
    row=sup.control.conn.execute('SELECT app FROM preview_environments WHERE parent=? AND name=?',(dep.manifest.name,slug)).fetchone()
    if action=='delete':
        if row is None: raise ValueError('preview does not exist')
        async with sup.deploy_lock:
            active=sup.apps.pop(row[0],None)
            if active:
                await sup._retire(active)
                sup.control.conn.execute('DELETE FROM active_deployment WHERE app_id=?',(active.app_id,))
                if hasattr(sup,'catalog'):sup.catalog.conn.execute('DELETE FROM resource_bindings WHERE app=?',(row[0],))
            sup.control.conn.execute('UPDATE preview_environments SET deleted=1,generation=? WHERE parent=? AND name=?',(uuid.uuid4().hex,dep.manifest.name,slug))
        return {'deleted':slug,'data_retained':True}
    if action!='create': raise ValueError('unknown preview action')
    if sup.dev: raise ValueError('preview deployments require hoshiko serve')
    if type(request.get('version')) is not int or request['version']!=dep.version: raise ValueError('the parent application changed; refresh before creating the preview')
    manifest=sup.catalog.preview(dep.manifest,dep.app_id,slug) if hasattr(sup,"catalog") else preview_manifest(dep.manifest,slug)
    if row is None and manifest.name in {n for _,n in sup.control.applications()}: raise ValueError('this preview application name is already in use')
    generation=uuid.uuid4().hex
    sup.control.conn.execute('INSERT INTO preview_environments(parent,name,app,created_at,deleted,generation) VALUES (?,?,?,?,0,?) ON CONFLICT(parent,name) DO UPDATE SET deleted=0,generation=excluded.generation',(dep.manifest.name,slug,manifest.name,time.time(),generation))
    work=sup.data.root/'uploads'/('preview-'+uuid.uuid4().hex)
    work.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    async def deploy(progress):
        await asyncio.to_thread(copy_source,dep.source_dir,work)
        path=manifest_path(work);path.chmod(0o600);path.write_text(manifest_toml(manifest))
        return await sup.deploy(work,{'_parent_version':(dep.manifest.name,dep.version),'_preview_generation':(dep.manifest.name,slug,generation)},progress)
    def done(job):
        from ._admin import _remove_tree
        _remove_tree(work)
    job=sup.jobs.start('preview',deploy,done);job.app=dep.manifest.name
    return {'job':job.id,'app':manifest.name}
