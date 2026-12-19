"""Rate limit policy validation, atomicity, persistence and binding transport."""
import asyncio

import pytest

from hoshiko import BindingError, RateLimiter
from hoshiko._manifest import ManifestError, _validate as validate_manifest
from hoshiko._resources import ResourceError, ResourceStore


def _validate(data):
    return validate_manifest(data, source="test")

BASE = {"name": "app", "entrypoint": "app:fetch", "python": "3.13"}
SPEC = {"binding": "LIMITER", "namespace_id": "api-v1", "simple": {"limit": 5, "period": 60}}


def test_manifest_round_trip_and_collisions():
    manifest = _validate({**BASE, "ratelimits": [SPEC]})
    assert _validate(manifest.to_dict()) == manifest
    assert "LIMITER" in manifest.binding_names()
    for extra in ({"vars": {"LIMITER": "x"}}, {"stores": [{"binding": "LIMITER", "id": "x"}]}):
        with pytest.raises(ManifestError):
            _validate({**BASE, "ratelimits": [SPEC], **extra})


@pytest.mark.parametrize("simple", [{}, {"limit": True, "period": 60}, {"limit": 0, "period": 60},
                                    {"limit": 5, "period": 30}, {"limit": 5, "period": 60.0},
                                    {"limit": 5, "period": 60, "unknown": 1}])
def test_invalid_policy(simple):
    with pytest.raises(ManifestError):
        _validate({**BASE, "ratelimits": [{**SPEC, "simple": simple}]})


def test_concurrent_limits_expiry_and_persistence(tmp_path, monkeypatch):
    monkeypatch.setattr("hoshiko._resources.time.time", lambda: 120)
    store = ResourceStore(tmp_path)
    async def hit(ns="app:api", key="user", limit=5, period=60):
        meta, _ = await store.run("ratelimit", "limit", ns, {"key": key, "limit": limit, "period": period}, b"")
        return meta["success"]
    async def burst():
        return await asyncio.gather(*(hit() for _ in range(50)))
    try:
        assert sum(asyncio.run(burst())) == 5
        assert asyncio.run(hit(key="another"))
        assert asyncio.run(hit(ns="other-app:api"))
        assert asyncio.run(hit(period=10))
        store.close()
        store = ResourceStore(tmp_path)
        assert not asyncio.run(hit())
        monkeypatch.setattr("hoshiko._resources.time.time", lambda: 180)
        assert asyncio.run(hit())
        assert store.conn.execute("SELECT count(*) FROM rate_limits").fetchone()[0] == 1
        for key in ("", None, "é" * 513):
            with pytest.raises(ResourceError):
                asyncio.run(hit(key=key))
        assert asyncio.run(hit(limit=1)) is False
    finally:
        store.close()


def test_binding_result_and_error():
    class Transport:
        async def call_resource(self, kind, binding, op, args, body):
            assert (kind, binding, op, body) == ("ratelimit", "LIMITER", "limit", b"")
            return {"outcome": "ok", "success": args["key"] == "allowed"}, b""
    limiter = RateLimiter("LIMITER", Transport())
    assert asyncio.run(limiter.limit(key="allowed")).success
    assert not asyncio.run(limiter.limit(key="blocked"))["success"]
    class BrokenTransport:
        async def call_resource(self, *args):
            return {"outcome": "error", "error": "capacity reached"}, b""
    with pytest.raises(BindingError, match="capacity reached"):
        asyncio.run(RateLimiter("LIMITER", BrokenTransport()).limit(key="user"))


def test_supervisor_owns_policy_and_application_scope(tmp_path):
    from types import SimpleNamespace
    from hoshiko._supervisor import Deployment
    manifest = _validate({**BASE, "ratelimits": [SPEC]})
    store = ResourceStore(tmp_path)
    replies = []
    async def reply(slot, request_id, meta, body=b""):
        replies.append(meta)
    dep = SimpleNamespace(manifest=manifest, app_id="app-a", sup=SimpleNamespace(resources=store), _reply=reply)
    # A child cannot increase its threshold or substitute another namespace.
    header = {"id": "1", "kind": "ratelimit", "binding": "LIMITER", "op": "limit",
              "args": {"key": "user", "limit": 1000, "period": 10, "namespace_id": "other"}}
    async def run():
        for _ in range(6):
            await Deployment._res_call(dep, None, header, b"")
        dep.app_id = "app-b"
        await Deployment._res_call(dep, None, header, b"")
    try:
        asyncio.run(run())
        assert [r["success"] for r in replies] == [True] * 5 + [False, True]
        rows = store.conn.execute("SELECT namespace, period FROM rate_limits ORDER BY namespace").fetchall()
        assert rows == [("app-a:api-v1", 60), ("app-b:api-v1", 60)]
    finally:
        store.close()
