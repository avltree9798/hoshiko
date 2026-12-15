"""A Durable Object per reading shelf, with its own SQLite database used through Pyloquent."""

from __future__ import annotations

from typing import Optional

from hoshiko import DurableObject, Request, Response
from pyloquent import Model, use_manager
from pyloquent.hoshiko import object_manager


class ShelfItem(Model):
    __table__ = "items"
    __fillable__ = ["book_id", "title"]

    id: Optional[int] = None
    book_id: int
    title: str


class Shelf(DurableObject):
    """Requests for one shelf run one at a time, so the order of items is always consistent."""

    async def fetch(self, request: Request) -> Response:
        self.ctx.sql.execute(
            "CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL, "
            "title TEXT NOT NULL, created_at TEXT, updated_at TEXT)"
        )
        with use_manager(object_manager(self.ctx)):
            if request.method == "POST":
                data = request.json()
                await ShelfItem.create({"book_id": data["book_id"], "title": data["title"]})
            items = await ShelfItem.order_by("id").get()
        return Response.json({"items": [{"book_id": i.book_id, "title": i.title} for i in items]})
