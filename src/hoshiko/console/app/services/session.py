"""Atomic session persistence for concurrent dashboard requests."""
import time

from hoshiko import get_env
from kitsune.session.store import DatabaseHandler, SessionManager


class ConsoleDatabaseHandler(DatabaseHandler):
    async def write(self, sid: str, data: str) -> None:
        # Delete followed by insert races with other requests carrying the same cookie.
        await get_env().DB.prepare(
            'INSERT INTO sessions (id, payload, last_activity) VALUES (?, ?, ?) '
            'ON CONFLICT(id) DO UPDATE SET payload=excluded.payload, last_activity=excluded.last_activity'
        ).bind(sid, data, int(time.time())).run()


class ConsoleSessionManager(SessionManager):
    def handler(self):
        if self.config.get("driver", "database") == "database":
            return ConsoleDatabaseHandler(self.app.make("db"), "sessions", int(self.config.get("lifetime", 720)))
        return super().handler()
