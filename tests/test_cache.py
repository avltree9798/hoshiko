import asyncio
from types import SimpleNamespace

import pytest

from hoshiko import Request,Response
from hoshiko._cache import CacheStorage
from hoshiko._resources import ResourceStore


def test_response_cache_ttl_isolation_and_eligibility(tmp_path,monkeypatch):
    store=ResourceStore(tmp_path)
    class Transport:
        def __init__(self,app): self.app=app
        async def call_resource(self,kind,binding,op,args,body):
            meta,data=await store.run(kind,op,self.app+':'+binding,args,body)
            return dict(meta,outcome='ok'),data
    cache=CacheStorage(Transport('a')).default
    other=CacheStorage(Transport('b')).default
    async def run():
        request=Request('http://app/items')
        await cache.put(request,Response.json({'ok':True},headers={'cache-control':'public, max-age=10'}))
        assert (await cache.match(request)).json_body()=={'ok':True}
        assert await other.match(request) is None
        assert (await cache.match(Request(request.url,headers={'if-none-match':(await cache.match(request)).headers.get('etag')}))).status==304
        assert await cache.delete(request)
        assert await cache.match(request) is None
        for headers in ({'cache-control':'private,max-age=10'},{'cache-control':'max-age=10','set-cookie':'session=x'}):
            with pytest.raises(ValueError): await cache.put(request,Response('private',headers=headers))
        with pytest.raises(ValueError): await cache.put(Request(request.url,method='POST'),Response('x'))
        await cache.put(request,Response('expires',headers={'cache-control':'max-age=10'}))
        original=__import__('time').time()
        monkeypatch.setattr('hoshiko._cache.time.time',lambda:original+20)
        assert await cache.match(request) is None
    try: asyncio.run(run())
    finally: store.close()
