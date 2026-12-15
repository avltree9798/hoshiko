"""Acceptance-test application exercising objects and shared databases."""

import json
import os
import signal
import time
import uuid

from hoshiko import DurableObject, Request, Response

import impl


async def fetch(request: Request, env) -> Response:
    parts = request.path.strip("/").split("/")
    q = dict(request.query_params)
    if parts == ["impl"]:
        return Response.json({"impl": impl.IMPL, "pid": os.getpid()})
    if parts == ["env"]:
        import hoshiko

        return Response.json({
            "greeting": env.GREETING,
            "same_env": hoshiko.get_env() is env,
            "storage": hoshiko.storage_path(),
            "storage_writable": os.access(hoshiko.storage_path(), os.W_OK),
        })
    if len(parts) == 3 and parts[0] == "o":
        return await env.lab.get_by_name(parts[1]).fetch(request)
    if len(parts) == 3 and parts[0] == "db":
        db = getattr(env, parts[1])
        action = parts[2]
        pid = os.getpid()
        if action == "put":
            r = await db.prepare("INSERT INTO items (k, v) VALUES (?, ?)").bind(q["k"], q["v"]).run()
            return Response.json({"changes": r.meta.changes, "last_row_id": r.meta.last_row_id, "pid": pid})
        if action == "get":
            row = await db.prepare("SELECT k, v FROM items WHERE k = ?").bind(q["k"]).first()
            return Response.json({"row": row, "pid": pid})
        if action == "count":
            n = await db.prepare("SELECT count(*) AS n FROM items").first("n")
            return Response.json({"n": n})
        if action == "batchfail":
            await db.batch([
                db.prepare("INSERT INTO items (k, v) VALUES (?, ?)").bind(q["k"], "first"),
                db.prepare("INSERT INTO items (k, v) VALUES (?, ?)").bind(q["k"], "duplicate"),
            ])
            return Response.json({"unexpected": True})
        if action == "lost":
            r = await db.prepare(
                "INSERT INTO items (k, v) VALUES (?, ?) /*hoshiko-test:kill-after-commit*/"
            ).bind(q["k"], "lost").run()
            return Response.json({"changes": r.meta.changes})
        if action == "slow":
            await db.prepare(
                "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < ?) "
                "SELECT count(*) AS n FROM c"
            ).bind(int(q.get("n", "3000000"))).first()
            return Response.json({"ok": True})
        if action == "query":
            result = await db.prepare(q["sql"]).all()
            return Response.json({"rows": result.results})
        if action == "exec":
            r = await db.exec(request.text())
            return Response.json({"count": r.count})
        if action == "raw":
            rows = await db.prepare("SELECT k, v FROM items ORDER BY k").raw(column_names=True)
            return Response.json({"rows": rows})
        if action == "dump":
            data = await db.dump()
            return Response(data, headers={"content-type": "application/vnd.sqlite3"})
    return Response.text("not found", status=404)


def _log_interval(path, start, end):
    with open(path, "a") as fh:
        fh.write(json.dumps({"pid": os.getpid(), "start": start, "end": end}) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


class Lab(DurableObject):
    def __init__(self, ctx, env):
        super().__init__(ctx, env)
        self.token = uuid.uuid4().hex

    def _incr(self):
        db = self.ctx.sql
        db.execute("CREATE TABLE IF NOT EXISTS counter (id INTEGER PRIMARY KEY CHECK (id = 1), value INTEGER NOT NULL)")
        return db.execute(
            "INSERT INTO counter (id, value) VALUES (1, 1) "
            "ON CONFLICT (id) DO UPDATE SET value = value + 1 RETURNING value"
        ).fetchone()[0]

    def _value(self):
        db = self.ctx.sql
        db.execute("CREATE TABLE IF NOT EXISTS counter (id INTEGER PRIMARY KEY CHECK (id = 1), value INTEGER NOT NULL)")
        row = db.execute("SELECT value FROM counter WHERE id = 1").fetchone()
        return row[0] if row else 0

    async def fetch(self, request: Request) -> Response:
        if request.path.endswith("/async"):
            import asyncio

            await asyncio.sleep(0.01)
            return Response.json({"value": self._incr(), "async": True})
        return self._fetch(request)

    def _fetch(self, request: Request) -> Response:
        action = request.path.strip("/").split("/")[2]
        q = dict(request.query_params)
        info = {"token": self.token, "pid": os.getpid(), "impl": impl.IMPL}
        if action == "incr":
            step = 10 if impl.IMPL == "v2" else 1
            value = self._incr()
            if step != 1:
                value = self.ctx.sql.execute(
                    "UPDATE counter SET value = value + ? WHERE id = 1 RETURNING value", (step - 1,)
                ).fetchone()[0]
            return Response.json(dict(info, value=value))
        if action == "get":
            return Response.json(dict(info, value=self._value()))
        if action == "raise":
            self._incr()
            raise RuntimeError("deliberate failure after a write")
        if action == "die":
            self._incr()
            os.kill(os.getpid(), signal.SIGKILL)
            time.sleep(10)
        if action == "lost":
            return Response.json(dict(info, value=self._incr()))
        if action == "block":
            start = time.time()
            deadline = time.time() + float(q.get("timeout", "30"))
            while not os.path.exists(q["file"]) and time.time() < deadline:
                time.sleep(0.02)
            value = self._incr()
            if "log" in q:
                _log_interval(q["log"], start, time.time())
            return Response.json(dict(info, value=value))
        if action == "sleep":
            start = time.time()
            time.sleep(float(q.get("s", "1")))
            value = self._incr()
            if "log" in q:
                _log_interval(q["log"], start, time.time())
            return Response.json(dict(info, value=value))
        if action == "fkfail":
            db = self.ctx.sql
            db.execute("CREATE TABLE IF NOT EXISTS parent (id INTEGER PRIMARY KEY)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS child (id INTEGER PRIMARY KEY, parent_id INTEGER "
                "REFERENCES parent(id) DEFERRABLE INITIALLY DEFERRED)"
            )
            self._incr()
            db.execute("INSERT INTO child (parent_id) VALUES (999)")
            return Response.json(dict(info, unexpected=True))
        if action == "nested":
            # A savepoint: the inner failure is undone, the outer write commits.
            self._incr()
            try:
                with self.ctx.sql.transaction():
                    self._incr()
                    raise ValueError("undo the inner increment")
            except ValueError:
                pass
            return Response.json(dict(info, value=self._value(), greeting=self.env.GREETING))
        if action == "txn":
            self.ctx.sql.execute(q.get("sql", "COMMIT"))
            return Response.json(dict(info, unexpected=True))
        if action == "error":
            self._incr()
            return Response.json(dict(info, error=True), status=409)
        return Response.text("unknown action", status=404)
