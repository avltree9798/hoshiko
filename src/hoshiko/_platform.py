"""Application-scoped management API for the platform console."""
from __future__ import annotations

import asyncio
import base64
import json
import time
import uuid
from urllib.parse import urlsplit

from ._resources import _cursor, _uncursor

MAX_BINARY = 1024 * 1024


def decode_body(value="", limit=MAX_BINARY):
    if not isinstance(value,str) or len(value) > (limit + 2) // 3 * 4:
        raise ValueError("body exceeds the size limit")
    try:
        data = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        raise ValueError("body_base64 must contain valid base64") from None
    if len(data) > limit:
        raise ValueError("body exceeds the size limit")
    return data


def encode_body(value):
    return base64.b64encode(value).decode("ascii")


def page_args(request):
    limit = request.get("limit",100)
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer from 1 to 100")
    cursor = request.get("cursor")
    if cursor is not None and not isinstance(cursor,str):
        raise ValueError("invalid cursor")
    return limit, cursor


class PlatformAPI:
    def __init__(self, supervisor):
        self.sup = supervisor

    async def call(self, operation, request):
        dep = self.sup._require_active(request.get("app"))
        if dep.manifest.name == "hoshiko-console":
            raise ValueError("the platform console cannot be managed as a user application")
        handler = getattr(self, operation, None)
        if handler is None or operation.startswith("_"):
            raise ValueError("unknown platform operation")
        return await handler(dep, request)

    async def resource_manage(self, dep, request):
        kind = request.get("kind")
        mapping = {"store":dep.manifest.kv_namespaces,"bucket":dep.manifest.r2_buckets}
        target = mapping.get(kind,{}).get(request.get("binding"))
        if target is None:
            raise ValueError("unknown resource binding")
        action = request.get("action","list")
        if hasattr(self.sup,'catalog'):
            target=self.sup.resource_location(dep,kind,target,'read' if action in ('list','get') else 'write')['storage_key']
        if action not in ("list","get","put","delete"):
            raise ValueError("unknown resource action")
        args = request.get("args") or {}
        if not isinstance(args,dict):
            raise ValueError("args must be an object")
        args = dict(args)
        if action == "list":
            limit,cursor = page_args(args)
            args.update(limit=limit,cursor=cursor)
            if not isinstance(args.get("prefix",""),str):
                raise ValueError("prefix must be text")
            if kind=='bucket' and (not isinstance(args.get('delimiter',''),str) or len(args.get('delimiter',''))>1):
                raise ValueError('delimiter must be empty or one character')
        if action == "delete" and kind == "bucket":
            args = {"keys":[args.get("key")]}
        data = decode_body(request.get("body_base64","")) if action == "put" else b""
        meta,data = await self.sup.resources.run("kv" if kind == "store" else "r2",action,target,args,data)
        if action == "list":
            result = meta["result"]
            more = not result["list_complete"] if kind == "store" else result["truncated"]
            return {"items":result.get("keys",result.get("objects",[])),"has_more":more,"cursor":result.get("cursor"),**({"folders":result.get("delimited_prefixes",[])} if kind=="bucket" else {})}
        return {**meta,"body_base64":encode_body(data)}

    async def queue_manage(self, dep, request):
        queue = request.get("queue")
        allowed = set(dep.manifest.queue_producers.values()) | set(dep.manifest.queue_consumers)
        dead_letters = {spec.dead_letter_queue:name for name,spec in dep.manifest.queue_consumers.items() if spec.dead_letter_queue}
        if queue not in allowed | set(dead_letters):
            raise ValueError("unknown queue")
        action = request.get("action","list")
        replay_sources={name for name,spec in dep.manifest.queue_consumers.items() if spec.dead_letter_queue==queue}
        if hasattr(self.sup,'catalog'):
            replay_sources={self.sup.resource_location(dep,'queue',name,'read')['storage_key'] for name in replay_sources}
            op='read' if action=='list' else 'write'
            queue=self.sup.resource_location(dep,'queue',queue,op)['storage_key']
            allowed={self.sup.resource_location(dep,'queue',q,'read')['storage_key'] for q in allowed}
            dead_letters={self.sup.resource_location(dep,'queue',q,'read')['storage_key']:self.sup.resource_location(dep,'queue',source,'read')['storage_key'] for q,source in dead_letters.items()}
        if action == "publish":
            data = decode_body(request.get("body_base64",""),128*1024)
            content_type = request.get("content_type","json")
            if content_type not in ("json","text","bytes"):
                raise ValueError("content_type must be json, text or bytes")
            if content_type == "json":
                json.loads(data)
            elif content_type == "text":
                data.decode("utf-8")
            meta,_ = await self.sup.resources.run("queue","send",queue,{"messages":[{"size":len(data),"content_type":content_type,"delay_seconds":request.get("delay_seconds",0)}]},data)
            self.sup.queue_wakeup.set()
            return {"id":meta["ids"][0]}
        if action == "list":
            limit,cursor = page_args(request)
            after = _uncursor(cursor)
            def read():
                with self.sup.resources.lock:
                    return self.sup.resources.conn.execute("SELECT id,body,content_type,attempts,visible_at,created_at,origin_queue FROM queue WHERE queue=? AND id>? ORDER BY id LIMIT ?",(queue,after,limit+1)).fetchall()
            rows = await asyncio.to_thread(read)
            items=[];encoded_size=0
            for r in rows[:limit]:
                encoded=encode_body(r[1])
                if items and encoded_size+len(encoded)>512*1024: break
                items.append({"id":r[0],"body_base64":encoded,"content_type":r[2],"attempts":r[3],"visible_at":r[4],"created_at":r[5],"origin_queue":r[6],"in_flight":bool(r[3] and r[4]>time.time())})
                encoded_size+=len(encoded)
            more=len(rows)>len(items)
            return {"items":items,"has_more":more,"cursor":_cursor(items[-1]["id"]) if more else None}
        if action not in ("delete","replay") or not isinstance(request.get("id"),str):
            raise ValueError("specify a message ID and delete or replay action")
        if hasattr(self.sup,'catalog'):
            replay_sources={r['storage_key'] for r in self.sup.catalog.list('queue') if self.sup.catalog.allowed(r['id'],'app:'+dep.manifest.name,'write')} & replay_sources
        def mutate():
            store = self.sup.resources
            with store.lock,store._tx():
                row = store.conn.execute("SELECT attempts,visible_at,origin_queue FROM queue WHERE queue=? AND id=?",(queue,request["id"])).fetchone()
                if row is None:
                    raise ValueError("message is no longer in this queue")
                if row[0] and row[1]>time.time():
                    raise ValueError("message is in flight; wait for its lease to expire")
                if action == "replay":
                    destination = row[2]
                    if not destination or destination not in replay_sources:
                        raise ValueError("message origin is unknown or not authorized for replay through this application")
                    store.conn.execute("UPDATE queue SET queue=?,origin_queue=NULL,attempts=0,visible_at=? WHERE queue=? AND id=?",(destination,time.time(),queue,request["id"]))
                else:
                    store.conn.execute("DELETE FROM queue WHERE queue=? AND id=?",(queue,request["id"]))
        await asyncio.to_thread(mutate)
        self.sup.queue_wakeup.set()
        return {"id":request["id"],"action":action}

    async def playground_request(self, dep, request):
        method = request.get("method","GET")
        path = request.get("path","/")
        if method not in ("GET","POST","PUT","PATCH","DELETE","HEAD","OPTIONS"):
            raise ValueError("unsupported HTTP method")
        if not isinstance(path,str) or not path.startswith("/") or path.startswith("//") or any(ord(c)<32 for c in path) or urlsplit(path).netloc or urlsplit(path).fragment:
            raise ValueError("path must be a relative application path")
        headers = request.get("headers",[])
        if not isinstance(headers,list) or len(headers)>100:
            raise ValueError("headers must be a list of name/value pairs")
        forbidden = {"host","connection","upgrade","content-length","transfer-encoding","cookie","authorization"}
        clean = []
        for pair in headers:
            if not isinstance(pair,list) or len(pair)!=2 or not all(isinstance(v,str) for v in pair) or any("\r" in v or "\n" in v for v in pair):
                raise ValueError("invalid header")
            if pair[0].lower() in forbidden:
                # Explicit credentials may be entered by the user, but console cookies are never forwarded.
                if pair[0].lower() not in ("authorization","cookie"):
                    raise ValueError("transport headers are managed by the playground")
            clean.append(pair)
        if sum(len(k)+len(v) for k,v in clean)>64*1024:
            raise ValueError("headers are too large")
        data = decode_body(request.get("body_base64",""),self.sup.limits.max_request_body)
        rid = uuid.uuid4().hex
        started = time.monotonic()
        meta,data = await self.sup.forward(dep,rid,{"method":method,"url":"http://"+dep.manifest.name+path,"headers":clean},data,collect=True)
        response = meta.get("response")
        if response is None:
            raise ValueError("the application could not complete the request")
        return {"status":response["status"],"headers":response["headers"],"body_base64":encode_body(data),"duration_ms":round((time.monotonic()-started)*1000,3),"request_id":rid}

    async def rpc_manage(self,dep,request):
        from ._rpc import rpc_request
        from ._storage import validate_object_name
        from ._protocol import request_to_wire
        binding=dep.manifest.durable_objects.get(request.get('binding'))
        if binding is None: raise ValueError('unknown kura binding')
        name=validate_object_name(request.get('name'),self.sup.limits.max_object_name_bytes)
        args=request.get('args',[]);kwargs=request.get('kwargs',{})
        if not isinstance(args,list) or not isinstance(kwargs,dict): raise ValueError('args and kwargs must be JSON array and object')
        req=rpc_request(request.get('method','__describe__'),args,kwargs)
        meta,body=await dep.invoke_object(binding,name,request_to_wire(req),req.body,uuid.uuid4().hex)
        if meta.get('outcome')!='committed': raise ValueError(meta.get('error','RPC invocation failed'))
        return {'result':json.loads(body)}

    async def cache_manage(self,dep,request):
        action=request.get('action','list')
        name=request.get('name','default')
        import re
        if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,128}',name): raise ValueError('invalid cache name')
        ns=dep.app_id+':'+name
        if action=='list':
            limit,cursor=page_args(request);after=_uncursor(cursor)
            def read():
                with self.sup.resources.lock:
                    return self.sup.resources.conn.execute('SELECT url,expires,length(body) FROM response_cache WHERE namespace=? AND expires>? AND url>? ORDER BY url LIMIT ?',(ns,time.time(),after,limit+1)).fetchall()
            rows=await asyncio.to_thread(read)
            return {'items':[{'url':r[0],'expires':r[1],'size':r[2]} for r in rows[:limit]],'has_more':len(rows)>limit,'cursor':_cursor(rows[limit-1][0]) if len(rows)>limit else None}
        if action not in ('delete','purge'): raise ValueError('unknown cache action')
        def remove():
            with self.sup.resources.lock:
                if action=='purge': result=self.sup.resources.conn.execute('DELETE FROM response_cache WHERE namespace=?',(ns,))
                else: result=self.sup.resources.conn.execute('DELETE FROM response_cache WHERE namespace=? AND url=?',(ns,request.get('url')))
                return result.rowcount
        return {'deleted':await asyncio.to_thread(remove)}

    async def preview_manage(self,dep,request):
        from ._previews import manage_preview
        return await manage_preview(self.sup,dep,request)

    async def workflow_manage(self,dep,request):
        binding=request.get('binding')
        if binding not in dep.manifest.workflows: raise ValueError('unknown workflow binding')
        action=request.get('action','list')
        if action not in ('list','get','create','retry','cancel'): raise ValueError('unknown workflow action')
        args={key:value for key,value in request.items() if key in ('id','params','cursor','limit')}
        args['version']=dep.version
        meta,_=await self.sup.workflow_store.run(self.sup.workflow_store.namespace(dep.app_id,binding,dep.manifest.workflows[binding]),action,args,b'')
        return meta
