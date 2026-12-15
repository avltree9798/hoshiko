from hoshiko import DurableObject, Request, Response


async def fetch(request: Request, env) -> Response:
    parts = request.path.strip("/").split("/")
    if len(parts) != 2 or parts[0] != "counters" or not parts[1]:
        return Response.text("Unknown counter route", status=404)

    counter = env.counters.get_by_name(parts[1])
    return await counter.fetch(request)


class Counter(DurableObject):
    def fetch(self, request: Request) -> Response:
        if request.method != "POST":
            return Response.text("Use POST", status=405)

        db = self.ctx.sql
        db.execute("""
            CREATE TABLE IF NOT EXISTS counter (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                value INTEGER NOT NULL
            )
        """)
        value = db.execute("""
            INSERT INTO counter (id, value) VALUES (1, 1)
            ON CONFLICT (id) DO UPDATE SET value = value + 1
            RETURNING value
        """).fetchone()[0]
        return Response.json({"value": value})
