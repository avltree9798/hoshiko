"""Application-local HTTP response caches, shared by all HTTP workers."""
from __future__ import annotations

import hashlib
import json
import re
import time
from urllib.parse import urlsplit

from ._bindings import _resource
from ._sdk import Request,Response


def cache_key(request):
    if isinstance(request,str): request=Request(request)
    if request.method not in ('GET','HEAD'):
        raise ValueError('only GET and HEAD requests can use the response cache')
    parsed=urlsplit(request.url)
    if parsed.scheme not in ('http','https') or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError('cache keys must be http(s) URLs without credentials')
    return request,parsed._replace(fragment='').geturl()


class Cache:
    def __init__(self,name,transport): self.name,self.transport=name,transport
    async def put(self,request,response):
        request,url=cache_key(request)
        if request.method!='GET' or response.body_stream is not None or response.status!=200:
            raise ValueError('cache.put requires a GET request and a buffered 200 response')
        control=response.headers.get('cache-control','').lower()
        directives={v.strip().split('=')[0] for v in control.split(',')}
        if directives & {'no-store','private','no-cache'} or response.headers.get('set-cookie') is not None or response.headers.get('vary') or request.headers.get('authorization') or request.headers.get('cookie'):
            raise ValueError('private, credentialed, varying or cookie responses are not cacheable')
        match=re.search(r'(?:^|,)\s*(?:s-maxage|max-age)=(\d+)',control)
        if match is None or not 1<=int(match[1])<=86400:
            raise ValueError('cache-control must specify a max-age from 1 to 86400 seconds')
        headers=list(response.headers.items())
        if response.headers.get('etag') is None: headers.append(('etag','"'+hashlib.sha256(response.body).hexdigest()+'"'))
        await _resource(self.transport,'cache',self.name,'put',{'url':url,'headers':headers,'expires':time.time()+int(match[1])},response.body)
    async def match(self,request):
        request,url=cache_key(request)
        meta,data=await _resource(self.transport,'cache',self.name,'get',{'url':url,'now':time.time()})
        if not meta.get('found'): return None
        response=Response(data,headers=meta['headers'])
        if request.headers.get('if-none-match')==response.headers.get('etag'):
            return Response(status=304,headers=meta['headers'])
        if request.method=='HEAD': response.body=b''
        return response
    async def delete(self,request):
        _,url=cache_key(request)
        meta,_=await _resource(self.transport,'cache',self.name,'delete',{'url':url})
        return meta['deleted']


class CacheStorage:
    def __init__(self,transport): self.transport=transport;self.default=Cache('default',transport)
    def open(self,name):
        if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,128}',name): raise ValueError('invalid cache name')
        return Cache(name,self.transport)
