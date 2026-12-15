"""A dependency-free ASGI application exercising lifespan, env and objects."""

import json

import hoshiko
from hoshiko import DurableObject, Request, Response

STARTED = []


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                STARTED.append(True)
                scope["state"]["boot"] = "ok"
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
    assert scope["type"] == "http"
    message = await receive()
    body = message.get("body", b"")
    env = scope["extensions"]["hoshiko"]["env"]
    if scope["path"].startswith("/counters/"):
        name = scope["path"].split("/", 2)[2]
        r = await env.counters.get_by_name(name).fetch(Request("http://internal/", method="POST"))
        payload = r.body
        status = r.status
    else:
        payload = json.dumps({
            "path": scope["path"],
            "query": scope["query_string"].decode(),
            "method": scope["method"],
            "echo": body.decode(),
            "started": bool(STARTED),
            "boot": scope["state"].get("boot"),
            "greeting": hoshiko.get_env().GREETING,
            "headers": [k.decode() for k, _ in scope["headers"] if k.startswith(b"x-")],
        }).encode()
        status = 200
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"set-cookie", b"a=1"), (b"set-cookie", b"b=2")]})
    await send({"type": "http.response.body", "body": payload[:3], "more_body": True})
    await send({"type": "http.response.body", "body": payload[3:]})


class Counter(DurableObject):
    async def fetch(self, request: Request) -> Response:
        sql = self.ctx.sql
        sql.execute("CREATE TABLE IF NOT EXISTS c (id INTEGER PRIMARY KEY CHECK (id = 1), v INTEGER NOT NULL)")
        v = sql.execute("INSERT INTO c VALUES (1, 1) ON CONFLICT (id) DO UPDATE SET v = v + 1 RETURNING v").fetchone()[0]
        return Response.json({"value": v})
