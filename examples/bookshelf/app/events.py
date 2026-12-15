"""Hoshiko event handlers (see [triggers] and [[queues.consumers]] in hoshi.toml).

They run in the same worker processes as the Kitsune application, so Pyloquent models
work here exactly as they do in controllers.
"""

from __future__ import annotations

import json

from app.models.book import Book


async def on_book_read(batch, env, ctx):
    """Consumes the book-reads queue: one message per read, counted in batches."""
    for message in batch:
        book = await Book.find(message.body["book_id"])
        if book is not None:
            book.reads += 1
            await book.save()
        message.ack()


async def nightly(event, env, ctx):
    """Runs on the cron schedule: caches the most-read books in the CACHE store for the home page."""
    top = await Book.order_by("reads", "desc").limit(3).get()
    await env.CACHE.put("top-books", json.dumps([b.title for b in top]))
