import asyncio
import json
import time

import hoshiko
from hoshiko import Kura, Request, Response

VERSION = "v1"


async def record(env, kind, detail):
    await env.store.prepare("INSERT INTO events (kind, detail) VALUES (?, ?)").bind(kind, detail).run()


async def fetch(request: Request, env) -> Response:
    path = request.path
    if request.headers.get("upgrade", "").lower() == "websocket":
        return hoshiko.websocket(echo, protocol="echo" if "echo" in request.headers.get(
            "sec-websocket-protocol", "") else None)
    if path == "/limited":
        result = await env.LIMITER.limit(key="integration-user")
        return Response.json(result, status=200 if result.success else 429)
    if path == "/":
        return Response.text(f"{env.GREETING} {VERSION}")
    if path == "/secret":
        return Response.json({"API_KEY": getattr(env, "API_KEY", None), "DEV_ONLY": getattr(env, "DEV_ONLY", None)})
    if path.startswith("/kv/"):
        key = path[4:]
        if request.method == "PUT":
            await env.CACHE.put(key, request.body, metadata={"len": len(request.body)})
            return Response.text("ok")
        if request.method == "DELETE":
            await env.CACHE.delete(key)
            return Response.text("ok")
        got = await env.CACHE.get_with_metadata(key)
        return Response.json(got)
    if path == "/kv":
        return Response.json(await env.CACHE.list(prefix=dict(request.query_params).get("prefix", "")))
    if path.startswith("/files/"):
        key = path[7:]
        if request.method == "PUT":
            obj = await env.FILES.put(key, request.body, http_metadata={"content_type": "text/plain"},
                                      custom_metadata={"by": "test"})
            return Response.json({"size": obj.size, "etag": obj.etag})
        obj = await env.FILES.get(key)
        if obj is None:
            return Response.text("missing", status=404)
        headers = hoshiko.Headers()
        obj.write_http_metadata(headers)
        return Response(obj.bytes(), headers=headers)
    if path == "/enqueue":
        data = request.json()
        await env.JOBS.send_batch([{"body": m} for m in data])
        return Response.text("queued")
    if path == "/events":
        rows = [dict(r) for r in (await env.store.prepare("SELECT kind, detail FROM events ORDER BY id").all()).results]
        return Response.json(rows)
    if path == "/service":
        upstream = await env.BACKEND.fetch(Request("http://backend/hello", headers={"x-from": "features"}))
        return Response.text(f"backend said: {upstream.text_body()}")
    if path == "/stream":
        async def gen():
            for i in range(3):
                yield f"chunk{i}\n"
                await asyncio.sleep(0.05)
        return Response.stream(gen(), headers={"content-type": "text/plain"})
    if path.startswith("/timer/"):
        return await env.TIMERS.get_by_name(path[7:]).fetch(request)
    return Response.text("not found", status=404)


async def echo(ws):
    await ws.send("ready")
    async for message in ws:
        if message == "close":
            await ws.close(4000, "bye")
            return
        await ws.send(message.upper() if isinstance(message, str) else message[::-1])


async def scheduled(event, env, ctx):
    await record(env, "scheduled", event.cron)


async def queue(batch, env):
    for message in batch:
        body = message.body
        if body.get("fail"):
            message.retry()
            continue
        await record(env, "queue", json.dumps(body, sort_keys=True))
        message.ack()


class Timer(Kura):
    def fetch(self, request: Request) -> Response:
        sql = self.ctx.sql
        sql.execute("CREATE TABLE IF NOT EXISTS fired (n INTEGER)")
        if request.method == "POST":
            body = request.json()
            delay = body.get("delay_ms", 100)
            self.ctx.storage.set_alarm(int(time.time() * 1000) + delay)
            if body.get("fail"):
                sql.execute("CREATE TABLE IF NOT EXISTS fail (x)")
                sql.execute("INSERT INTO fail VALUES (1)")
            return Response.json({"alarm": self.ctx.storage.get_alarm()})
        count = sql.execute("SELECT count(*) FROM fired").fetchone()[0]
        return Response.json({"fired": count, "alarm": self.ctx.storage.get_alarm()})

    def alarm(self, info):
        sql = self.ctx.sql
        sql.execute("CREATE TABLE IF NOT EXISTS fail (x)")
        if sql.execute("SELECT count(*) FROM fail").fetchone()[0] and info.retry_count == 0:
            raise RuntimeError("first attempt fails")
        sql.execute("INSERT INTO fired VALUES (1)")
