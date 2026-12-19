"""Repeatable fixture runs in new data directories, never against the parent runtime."""
from __future__ import annotations
import base64
import json
import shutil
import tempfile
import time
import uuid
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

from ._build import _SKIP_DIRS
from ._configuration import manifest_toml
from ._manifest import load_manifest,manifest_path
from ._previews import preview_manifest
from .testing import DevServer


def validate_spec(spec):
    if not isinstance(spec,dict) or set(spec)-{'seeds','requests'}:raise ValueError('test spec accepts seeds and requests')
    if len(json.dumps(spec).encode())>1024*1024:raise ValueError('test spec exceeds 1 MiB')
    seeds=spec.get('seeds',[]);requests=spec.get('requests')
    if not isinstance(seeds,list) or len(seeds)>100 or not isinstance(requests,list) or not 1<=len(requests)<=100:raise ValueError('configure up to 100 seeds and 1–100 request assertions')
    for seed in seeds:
        if not isinstance(seed,dict) or set(seed)-{'kind','binding','sql','key','value','metadata','ttl'}:raise ValueError('unknown seed fields')
        if seed.get('kind') not in ('database','store','bucket','queue') or not isinstance(seed.get('binding'),str):raise ValueError('seed requires a declared resource binding')
        if seed['kind']=='database' and (not isinstance(seed.get('sql'),str) or len(seed['sql'])>65536):raise ValueError('database seed requires bounded SQL')
        if seed['kind'] in ('store','bucket') and not isinstance(seed.get('key'),str):raise ValueError('storage seed requires a key')
    for request in requests:
        if not isinstance(request,dict) or set(request)-{'method','path','status','json','body_contains','headers','body'}:raise ValueError('unknown assertion fields')
        path=request.get('path','/')
        if not isinstance(path,str) or not path.startswith('/') or path.startswith('//') or '\\' in path or any(ord(c)<32 for c in path) or urlsplit(path).fragment:raise ValueError('test path must be application-relative')
        if request.get('method','GET') not in ('GET','POST','PUT','PATCH','DELETE','HEAD','OPTIONS'):raise ValueError('unsupported HTTP method')
        if type(request.get('status',200)) is not int or not 100<=request.get('status',200)<=599:raise ValueError('invalid expected status')
        if 'headers' in request and (not isinstance(request['headers'],dict) or not all(isinstance(k,str) and isinstance(v,str) and not any(c in k+v for c in '\r\n') for k,v in request['headers'].items())):raise ValueError('invalid request headers')
    return spec


def seed_resources(manage,app,seeds,manifest):
    for seed in seeds:
        kind=seed['kind'];binding=seed['binding']
        if kind=='database':
            if binding not in manifest.databases:raise ValueError('unknown database seed binding')
            manage(dict(op='db_execute',app=app,database=binding,sql=seed['sql']));continue
        value=seed.get('value','');raw=value.encode() if isinstance(value,str) else json.dumps(value).encode()
        if len(raw)>1024*1024:raise ValueError('seed value exceeds 1 MiB')
        body=base64.b64encode(raw).decode()
        if kind=='queue':
            if binding not in manifest.queue_producers:raise ValueError('unknown queue seed binding')
            manage(dict(op='queue_manage',app=app,queue=manifest.queue_producers[binding],action='publish',body_base64=body,content_type='text' if isinstance(value,str) else 'json'));continue
        mapping=manifest.kv_namespaces if kind=='store' else manifest.r2_buckets
        if binding not in mapping:raise ValueError('unknown storage seed binding')
        args={'key':seed['key']}
        if kind=='store':
            if 'metadata' in seed:args['metadata']=seed['metadata']
            if 'ttl' in seed:args['expiration_ttl']=seed['ttl']
        elif 'metadata' in seed:args['custom_metadata']=seed['metadata']
        manage(dict(op='resource_manage',app=app,kind=kind,binding=binding,action='put',args=args,body_base64=body))


def run_project(project,spec=None):
    project=Path(project).resolve()
    if spec is None:
        path=project/'hoshiko.test.json'
        if path.stat().st_size>1024*1024:raise ValueError('test spec exceeds 1 MiB')
        spec=json.loads(path.read_text())
    validate_spec(spec);started=time.monotonic()
    with tempfile.TemporaryDirectory(prefix='hoshiko-test-') as directory:
        root=Path(directory);source=root/'source'
        def ignore(folder,names):return [name for name in names if name in _SKIP_DIRS or name in ('.env','.dev.vars') or name.startswith('.env.')]
        for path in project.rglob('*'):
            if path.is_symlink() and not any(part in _SKIP_DIRS for part in path.relative_to(project).parts):raise ValueError('test source contains a symbolic link')
        shutil.copytree(project,source,ignore=ignore)
        manifest=load_manifest(source)
        # Explicit catalog IDs also become private local identities in this new runtime.
        manifest=preview_manifest(replace(manifest,name='test'),uuid.uuid4().hex[:12])
        copied_manifest=manifest_path(source)
        copied_manifest.chmod(0o600)
        copied_manifest.write_text(manifest_toml(manifest))
        with DevServer(source,data_dir=root/'data',reload=False) as server:
            seed_resources(server.manage,manifest.name,spec.get('seeds',[]),manifest)
            results=[]
            for check in spec['requests']:
                if time.monotonic()-started>600:raise ValueError('test run exceeded 10 minutes')
                path=check.get('path','/');result={'method':check.get('method','GET'),'path':urlsplit(path).path,'expected_status':check.get('status',200)}
                try:
                    response=server.fetch(result['method'],path,body=check.get('body'),headers=check.get('headers'),timeout=30)
                    errors=[]
                    if response.status!=result['expected_status']:errors.append('HTTP status differed')
                    if 'json' in check and response.json()!=check['json']:errors.append('JSON response differed')
                    if 'body_contains' in check and check['body_contains'] not in response.text():errors.append('expected text was absent')
                    result.update(status=response.status,ok=not errors,error='; '.join(errors) or None)
                except (ValueError,OSError) as exc:result.update(ok=False,error=type(exc).__name__)
                results.append(result)
    passed=sum(result['ok'] for result in results)
    return {'passed':passed,'failed':len(results)-passed,'results':results,'duration_ms':round((time.monotonic()-started)*1000),'isolated':True}
