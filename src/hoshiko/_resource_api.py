"""Catalog, bindings and bounded explorers; all authorization is server-side."""
from __future__ import annotations

import asyncio
import copy
import re
from types import SimpleNamespace

from ._access import AccessDenied
from ._platform import PlatformAPI,decode_body,encode_body,page_args
from ._resources import _cursor,_uncursor


class ResourceAPI:
    def __init__(self,sup): self.sup=sup;self.catalog=sup.catalog

    def permitted(self,resource,principal,operation):
        if any(b['app']=='hoshiko-console' for b in resource['bindings']): return False
        if self.catalog.admin(principal) or self.catalog.allowed(resource['id'],principal,operation): return True
        capability='read' if operation=='read' else 'queues' if resource['kind']=='queue' else 'storage'
        return any(self.sup.access.allowed(principal,b['app'],capability)
                   and self.catalog.allowed(resource['id'],'app:'+b['app'],operation)
                   for b in resource['bindings'])

    def require(self,resource,principal,operation):
        if not self.permitted(resource,principal,operation): raise AccessDenied(f'permission denied: resource {operation} access is required')

    def public(self,resource,principal):
        result={k:v for k,v in resource.items() if k not in ('storage_app','storage_key','grants')}
        result['bindings']=[b for b in result['bindings'] if self.sup.access.allowed(principal,b['app'],'read')]
        result['can_write']=self.permitted(resource,principal,'write')
        result['can_admin']=self.catalog.admin(principal) or self.catalog.allowed(resource['id'],principal,'admin')
        if result['can_admin']: result['grants']=resource['grants']
        return result

    async def call(self,operation,req):
        if operation=='catalog_manage': return await self.manage(req)
        if operation=='resource_explore': return await self.explore(req)
        raise ValueError('unknown resource operation')

    async def manage(self,req):
        action=req.get('action','list');principal=req.get('_principal')
        if action=='list':
            limit,cursor=page_args(req);after=_uncursor(cursor)
            items=[r for r in self.catalog.list(req.get('kind')) if self.permitted(r,principal,'read')]
            if req.get('app'): items=[r for r in items if any(b['app']==req['app'] for b in r['bindings'])]
            items.sort(key=lambda r:r['id'])
            # Pagination uses stable immutable IDs, independent of names or display sort.
            items=[r for r in items if r['id']>after]
            query=req.get('search','')
            if not isinstance(query,str): raise ValueError('search must be text')
            items=[r for r in items if query.casefold() in (r['name']+' '+r['id']).casefold()]
            return {'items':[self.public(r,principal) for r in items[:limit]],'has_more':len(items)>limit,
                    'cursor':_cursor(items[limit-1]['id']) if len(items)>limit else None,
                    'can_create':self.catalog.admin(principal)}
        if action=='create':
            if not self.catalog.admin(principal): raise AccessDenied('permission denied: resource creation requires administrator access')
            return self.public(self.catalog.create(req.get('kind'),req.get('name')),principal)
        resource=self.catalog.get(req.get('id'));self.require(resource,principal,'read')
        if action=='get': return self.public(resource,principal)
        if action in ('grant','rename','retire','migration_owner'):
            if not(self.catalog.admin(principal) or self.catalog.allowed(resource['id'],principal,'admin')):
                raise AccessDenied('permission denied: resource administrator access is required')
            if action=='migration_owner':
                app=req.get('app')
                if resource['kind']!='database' or not isinstance(app,str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,63}',app): raise ValueError('database and application required')
                self.catalog.require(resource['id'],'app:'+app,'write')
                owner=getattr(self.sup,'apps',{}).get(resource['migration_owner'])
                if owner and owner.manifest.name!=app and any(s.migrations and self.catalog.resolve(owner.manifest.name,'database',s.database_id,owner.app_id)['id']==resource['id'] for s in owner.manifest.databases.values()):
                    raise ValueError('remove the current owner application migration directory before transferring authority')
                self.catalog.conn.execute('INSERT OR REPLACE INTO resource_migration_owners VALUES(?,?)',(resource['id'],app))
            elif action=='grant': self.catalog.grant(resource['id'],req.get('principal'),req.get('mode'))
            elif action=='rename':
                name=req.get('name')
                if not isinstance(name,str) or not 1<=len(name.strip())<=128 or any(ord(c)<32 for c in name): raise ValueError('invalid resource name')
                self.catalog.conn.execute('UPDATE platform_resources SET name=? WHERE id=?',(name.strip(),resource['id']))
            else: return self.catalog.delete(resource['id'])
            return self.public(self.catalog.get(resource['id']),principal)
        if action in ('bind','detach'): return await self.bind(resource,req)
        raise ValueError('unknown catalog action')

    async def bind(self,resource,req):
        principal=req.get('_principal');app=req.get('app');alias=req.get('binding')
        self.sup.access.require(principal,app,'settings')
        if not isinstance(alias,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}',alias): raise ValueError('invalid binding name')
        admin=self.catalog.admin(principal)
        if not admin: self.catalog.require(resource['id'],principal,'attach')
        dep=self.sup._require_active(app)
        if req.get('version')!=dep.version: raise ValueError('application changed; refresh before editing bindings')
        if req.get('action')=='bind':
            if admin: self.catalog.grant(resource['id'],'app:'+app,req.get('mode','write'))
            else: self.catalog.require(resource['id'],'app:'+app,'read')
        config=copy.deepcopy(dep.manifest.to_dict());kind=resource['kind']
        if kind=='database':
            values=config['databases'];existing=values.get(alias)
            if req['action']=='detach':
                if not existing or self.catalog.resolve(app,kind,existing['database_id'],dep.app_id)['id']!=resource['id']: raise ValueError('binding no longer targets this resource')
                del values[alias]
            else:
                if alias in values: raise ValueError('binding name already exists; detach it first')
                values[alias]={'database_id':resource['id']}
        else:
            key,target={'bucket':('r2_buckets','bucket_name'),'store':('kv_namespaces','id'),'queue':('producers','queue')}[kind]
            values=config['queues'][key] if kind=='queue' else config[key]
            existing=next((v for v in values if v['binding']==alias),None)
            if req['action']=='detach':
                if not existing or self.catalog.resolve(app,kind,existing[target],dep.app_id)['id']!=resource['id']: raise ValueError('binding no longer targets this resource')
                values.remove(existing)
            else:
                if existing: raise ValueError('binding name already exists; detach it first')
                values.append({'binding':alias,target:resource['id']})
        return await self.sup._console_op('configuration_deploy',dict(app=app,configuration=config,version=dep.version,_principal=principal),b'')

    async def explore(self,req):
        resource=self.catalog.get(req.get('id'));principal=req.get('_principal');action=req.get('action','list')
        self.require(resource,principal,'read')
        if action not in ('list','get','schema','rows'):
            if action!='query' or not req.get('read_only',True): self.require(resource,principal,'write')
        kind=resource['kind']
        if kind=='database': return await self.database(resource,req)
        target=resource['storage_key']
        if kind in ('bucket','store'):
            # Reuse the same validated, binary-safe contract as app explorers.
            manifest=SimpleNamespace(name='resource-explorer',kv_namespaces={'DATA':target} if kind=='store' else {},r2_buckets={'DATA':target} if kind=='bucket' else {})
            sup=SimpleNamespace(resources=self.sup.resources,_require_active=lambda _:SimpleNamespace(manifest=manifest))
            fields={**req,'app':'resource-explorer','kind':kind,'binding':'DATA'}
            if action=='list': fields['args']={**(req.get('args') or {}),**{k:req[k] for k in ('limit','cursor','prefix','delimiter') if k in req}}
            return await PlatformAPI(sup).call('resource_manage',fields)
        if kind=='queue':
            # Replay authorization is checked on the recorded source as well as DLQ.
            consumers={}
            for candidate in self.catalog.list('queue'):
                if self.permitted(candidate,principal,'write'):
                    consumers[candidate['storage_key']]=SimpleNamespace(dead_letter_queue=target)
            manifest=SimpleNamespace(name='resource-explorer',queue_producers={'JOBS':target},queue_consumers=consumers)
            sup=SimpleNamespace(resources=self.sup.resources,queue_wakeup=self.sup.queue_wakeup,_require_active=lambda _:SimpleNamespace(manifest=manifest))
            return await PlatformAPI(sup).call('queue_manage',{**req,'id':req.get('message_id'),'app':'resource-explorer','queue':target})
        raise ValueError('unsupported resource type')

    async def database(self,resource,req):
        action=req.get('action','schema');readonly=True
        if action in ('schema','list'):
            sql="SELECT name,type,sql FROM sqlite_schema WHERE type IN ('table','view') AND name NOT LIKE '_hoshiko_%' AND name NOT LIKE 'sqlite_%' ORDER BY name";params=[]
        elif action=='rows':
            limit,cursor=page_args(req)
            try: offset=int(_uncursor(cursor) or '0')
            except ValueError: raise ValueError('invalid row cursor') from None
            if not 0<=offset<=10000000: raise ValueError('invalid row cursor')
            table=req.get('table')
            if not isinstance(table,str) or not table or len(table)>255: raise ValueError('table name is required')
            quoted='"'+table.replace('"','""')+'"'
            sql=f'SELECT * FROM {quoted} LIMIT ? OFFSET ?';params=[limit+1,offset]
        elif action=='query':
            sql=req.get('sql');params=req.get('params',[]);readonly=req.get('read_only',True)
            if type(readonly) is not bool: raise ValueError('read_only must be boolean')
            if not isinstance(sql,str) or not sql.strip() or len(sql)>1024*1024: raise ValueError('SQL is required and must fit within 1 MiB')
            if not isinstance(params,list): raise ValueError('params must be an array')
        else: raise ValueError('unknown database action')
        meta,_=await self.sup.dbservice.call({'t':'query','app_id':resource['storage_app'],'database_id':resource['storage_key'],
            'op':'batch','read_only':readonly,'statements':[{'sql':sql,'params':params}]})
        if meta.get('outcome')!='committed': raise ValueError(meta.get('error','database query failed'))
        results=meta['result']['results'];result=results[0]
        if action in ('schema','list'): return {'items':result['rows'],'has_more':False,'cursor':None}
        if action=='rows':
            rows=result['rows'];more=len(rows)>limit
            return {'items':rows[:limit],'columns':result['columns'],'has_more':more,'cursor':_cursor(str(offset+limit)) if more else None}
        return {'results':results}
