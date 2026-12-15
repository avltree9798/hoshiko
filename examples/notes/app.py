"""Notes: a tour of Hoshiko's bindings, events, streaming and WebSockets.

Routes
  GET  /                         site name and note count
  POST /notes                    {"title", "body"} -> stored in D1, indexed through a queue
  GET  /notes/<id>               a note, cached in KV for 60 s
  PUT  /notes/<id>/attachment    upload a file to R2
  GET  /notes/<id>/attachment    download it
  POST /notes/<id>/remind        {"in_seconds"} -> a Durable Object alarm fires later
  GET  /events                   server-sent events: a clock that ticks three times (streaming)
  GET  /live                     WebSocket: echoes messages back in upper case
  GET  /admin/stats              needs the ADMIN_TOKEN secret as a bearer token
"""

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone

import hoshiko
from hoshiko import DurableObject, Request, Response


async def fetch(request: Request, env) -> Response:
    parts = request.path.strip("/").split("/")
    if parts == ["live"]:
        if request.headers.get("upgrade", "").lower() != "websocket":
            return Response.text("connect with a WebSocket client", status=426)
        return hoshiko.websocket(live)

    if parts == [""]:
        row = await env.DB.prepare("SELECT count(*) AS n FROM notes").first()
        return Response.json({"site": env.SITE_NAME, "notes": row["n"]})

    if parts == ["notes"] and request.method == "POST":
        data = request.json()
        result = await env.DB.prepare(
            "INSERT INTO notes (title, body, created_at) VALUES (?, ?, ?)"
        ).bind(data["title"], data["body"], time.time()).run()
        note_id = result.meta.last_row_id
        # Indexing happens in the background, in queue() below.
        await env.INDEX_QUEUE.send({"note_id": note_id})
        return Response.json({"id": note_id}, status=201)

    if len(parts) == 2 and parts[0] == "notes":
        return await get_note(env, int(parts[1]))

    if len(parts) == 3 and parts[0] == "notes" and parts[2] == "attachment":
        key = f"notes/{parts[1]}"
        if request.method == "PUT":
            obj = await env.ATTACHMENTS.put(key, request.body, http_metadata={
                "content_type": request.headers.get("content-type", "application/octet-stream")})
            return Response.json({"size": obj.size, "etag": obj.etag})
        obj = await env.ATTACHMENTS.get(key)
        if obj is None:
            return Response.text("no attachment", status=404)
        headers = hoshiko.Headers()
        obj.write_http_metadata(headers)
        return Response(obj.bytes(), headers=headers)

    if len(parts) == 3 and parts[0] == "notes" and parts[2] == "remind":
        # Each note's reminder is its own Durable Object, addressed by name.
        return await env.REMINDERS.get_by_name(parts[1]).fetch(request)

    if parts == ["events"]:
        return Response.stream(clock(), headers={"content-type": "text/event-stream"})

    if parts == ["admin", "stats"]:
        # Secrets arrive on env like vars: `hoshiko secret put ADMIN_TOKEN`, or .dev.vars locally.
        if request.headers.get("authorization") != f"Bearer {getattr(env, 'ADMIN_TOKEN', None)}":
            return Response.text("unauthorized", status=401)
        rows = (await env.DB.prepare("SELECT day, notes FROM stats ORDER BY day").all()).results
        return Response.json([dict(r) for r in rows])

    return Response.text("not found", status=404)


async def get_note(env, note_id: int) -> Response:
    cached = await env.CACHE.get(f"note:{note_id}", type="json")
    if cached is not None:
        return Response.json(cached, headers={"x-cache": "hit"})
    row = await env.DB.prepare("SELECT id, title, body, words FROM notes WHERE id = ?").bind(note_id).first()
    if row is None:
        return Response.text("not found", status=404)
    note = dict(row)
    await env.CACHE.put(f"note:{note_id}", json.dumps(note), expiration_ttl=60)
    return Response.json(note, headers={"x-cache": "miss"})


async def clock():
    for _ in range(3):
        yield f"data: {datetime.now(timezone.utc).isoformat()}\n\n"
        await asyncio.sleep(0.5)


async def live(ws):
    await ws.send("connected")
    async for message in ws:
        await ws.send(message.upper() if isinstance(message, str) else message)


# ------------------------------------------------------------ events


async def queue(batch, env, ctx):
    """Consumes notes-index: counts each note's words. A raised error retries the batch."""
    for message in batch:
        note_id = message.body["note_id"]
        row = await env.DB.prepare("SELECT body FROM notes WHERE id = ?").bind(note_id).first()
        if row is None:
            message.ack()  # deleted meanwhile; nothing to do
            continue
        await env.DB.prepare("UPDATE notes SET words = ? WHERE id = ?").bind(len(row["body"].split()), note_id).run()
        await env.CACHE.delete(f"note:{note_id}")
        message.ack()


async def scheduled(event, env, ctx):
    """Runs on the cron in worker.toml: records how many notes exist today."""
    day = event.scheduled_at.date().isoformat()
    row = await env.DB.prepare("SELECT count(*) AS n FROM notes").first()
    await env.DB.prepare(
        "INSERT INTO stats (day, notes) VALUES (?, ?) ON CONFLICT (day) DO UPDATE SET notes = excluded.notes"
    ).bind(day, row["n"]).run()


class Reminder(DurableObject):
    """One reminder per note. The alarm survives restarts and redeploys."""

    def fetch(self, request: Request) -> Response:
        seconds = request.json().get("in_seconds", 60)
        self.ctx.storage.set_alarm(datetime.now(timezone.utc) + timedelta(seconds=seconds))
        return Response.json({"remind_at_ms": self.ctx.storage.get_alarm()})

    def alarm(self, info):
        sql = self.ctx.sql
        sql.execute("CREATE TABLE IF NOT EXISTS fired (at REAL NOT NULL)")
        sql.execute("INSERT INTO fired VALUES (?)", [time.time()])
        # A real app would send an email or a push notification here.
