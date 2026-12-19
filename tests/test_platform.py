"""API-first contracts for dashboard resource and queue operations."""
import asyncio
import base64
from types import SimpleNamespace

import pytest

from hoshiko._manifest import _validate
from hoshiko._resources import ResourceStore
from hoshiko._platform import PlatformAPI


def encoded(value):
    return base64.b64encode(value).decode()


@pytest.fixture
def api(tmp_path):
    manifest = _validate({"name":"demo","entrypoint":"app:fetch","stores":[{"binding":"KV","id":"demo-kv"}],
                          "buckets":[{"binding":"FILES","bucket":"demo-files"}],
                          "queues":{"producers":[{"binding":"JOBS","queue":"jobs"}],
                                    "consumers":[{"queue":"jobs","dead_letter_queue":"jobs-dead"}]}}, source="test")
    resources = ResourceStore(tmp_path)
    dep = SimpleNamespace(manifest=manifest, app_id="app-1", version=1)
    sup = SimpleNamespace(resources=resources, queue_wakeup=asyncio.Event(), _require_active=lambda name:dep)
    yield PlatformAPI(sup)
    resources.close()


def call(api, op, **request):
    return asyncio.run(api.call(op, {"app":"demo", **request}))


def test_storage_roundtrip_binary_metadata_and_cursor(api):
    for key in ("a","b","c"):
        call(api,"resource_manage",kind="store",binding="KV",action="put",args={"key":key,"expiration_ttl":90,"metadata":{"tag":"x"}},body_base64=encoded(b"\x00\xff"))
    first = call(api,"resource_manage",kind="store",binding="KV",action="list",args={"limit":2})
    assert [item["name"] for item in first["items"]] == ["a","b"] and first["has_more"]
    second = call(api,"resource_manage",kind="store",binding="KV",action="list",args={"cursor":first["cursor"],"limit":2})
    assert [item["name"] for item in second["items"]] == ["c"] and not second["has_more"]
    got = call(api,"resource_manage",kind="store",binding="KV",action="get",args={"key":"a"})
    assert base64.b64decode(got["body_base64"]) == b"\x00\xff" and got["metadata"] == {"tag":"x"}
    assert got["expiration"] > __import__("time").time()
    call(api,"resource_manage",kind="bucket",binding="FILES",action="put",args={"key":"image.bin","http_metadata":{"content_type":"application/octet-stream"}},body_base64=encoded(b"\x01\x02"))
    got = call(api,"resource_manage",kind="bucket",binding="FILES",action="get",args={"key":"image.bin"})
    assert base64.b64decode(got["body_base64"]) == b"\x01\x02" and got["object"]["size"] == 2
    call(api,"resource_manage",kind="bucket",binding="FILES",action="delete",args={"key":"image.bin"})
    assert call(api,"resource_manage",kind="bucket",binding="FILES",action="get",args={"key":"image.bin"})["object"] is None


@pytest.mark.parametrize("payload", [{"kind":"store","binding":"other","action":"list"},
    {"kind":"store","binding":"KV","action":"list","args":{"limit":-1}},
    {"kind":"store","binding":"KV","action":"put","args":{"key":"x"},"body_base64":"not base64!"}])
def test_storage_rejects_invalid_requests_and_unbound_resources(api, payload):
    with pytest.raises(ValueError):
        call(api,"resource_manage",**payload)


def test_dead_letter_replay_moves_message_once_and_keeps_id(api):
    sent = call(api,"queue_manage",queue="jobs",action="publish",body_base64=encoded(b'{"job":1}'),content_type="json")
    message_id = sent["id"]
    api.sup.resources.queue_settle([],{}, {message_id:"jobs-dead"})
    page = call(api,"queue_manage",queue="jobs-dead",action="list",limit=1)
    assert page["items"][0]["id"] == message_id
    call(api,"queue_manage",queue="jobs-dead",action="replay",id=message_id)
    assert call(api,"queue_manage",queue="jobs-dead",action="list")["items"] == []
    assert call(api,"queue_manage",queue="jobs",action="list")["items"][0]["id"] == message_id
    with pytest.raises(ValueError):
        call(api,"queue_manage",queue="jobs-dead",action="replay",id=message_id)
    with pytest.raises(ValueError):
        call(api,"queue_manage",queue="another-app",action="list")


def test_queue_cannot_remove_or_replay_a_leased_message(api):
    sent = call(api,"queue_manage",queue="jobs",action="publish",body_base64=encoded(b"work"),content_type="text")
    api.sup.resources.queue_lease("jobs",1,60)
    with pytest.raises(ValueError,match="flight"):
        call(api,"queue_manage",queue="jobs",action="delete",id=sent["id"])

@pytest.mark.parametrize('path', ['https://example.com', '//example.com/', '/x\r\nHost: example.com', '/x#fragment'])
def test_playground_rejects_external_and_malformed_targets(api,path):
    api.sup.limits=SimpleNamespace(max_request_body=1024)
    with pytest.raises(ValueError,match='path'):
        call(api,'playground_request',path=path)


def test_playground_calls_selected_app_without_implicit_credentials(api):
    api.sup.limits=SimpleNamespace(max_request_body=1024)
    async def forward(dep,rid,request,body,collect):
        assert request['url']=='http://demo/echo?q=1'
        assert request['headers']==[['x-check','yes']]
        assert body==b'hello' and collect
        return {'response':{'status':201,'headers':[['content-type','text/plain']]}},b'world'
    api.sup.forward=forward
    result=call(api,'playground_request',method='POST',path='/echo?q=1',headers=[['x-check','yes']],body_base64=encoded(b'hello'))
    assert result['status']==201 and result['request_id'] and result['duration_ms']>=0
    assert base64.b64decode(result['body_base64'])==b'world'


def test_queue_pages_bound_large_message_bodies_without_skipping(api):
    for _ in range(8):
        call(api,'queue_manage',queue='jobs',action='publish',body_base64=encoded(b'x'*(128*1024)),content_type='bytes')
    page=call(api,'queue_manage',queue='jobs',action='list',limit=100)
    assert page['has_more'] and sum(len(item['body_base64']) for item in page['items'])<=512*1024
    ids={item['id'] for item in page['items']}
    while page['has_more']:
        page=call(api,'queue_manage',queue='jobs',action='list',limit=100,cursor=page['cursor'])
        assert not ids.intersection(item['id'] for item in page['items'])
        ids.update(item['id'] for item in page['items'])
    assert len(ids)==8
