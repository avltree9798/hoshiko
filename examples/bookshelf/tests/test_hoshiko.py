"""End-to-end tests against a real `hoshiko dev` server (the hoshiko_dev fixture comes with Hoshiko)."""

import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent


def wait_for(check, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.1)
    raise AssertionError("condition not met in time")


def test_books_shelves_queue_and_cron(hoshiko_dev):
    # conftest.py sets APP_ENV=testing (an in-memory SQLite database) for in-process tests; the
    # real server uses the Hoshiko database instead.
    server = hoshiko_dev(PROJECT, startup_timeout=120, env={"APP_ENV": "local"})

    dune = server.post("/api/books", json={"title": "Dune", "author": "Frank Herbert", "pages": 412})
    assert dune.status == 201
    book_id = dune.json()["book"]["id"]
    assert server.post("/api/books", json={"author": "missing a title"}).status == 422

    # Reads are counted by the queue consumer, in the background.
    for _ in range(3):
        server.post(f"/api/books/{book_id}/read")
    wait_for(lambda: server.get(f"/api/books/{book_id}").json()["book"]["reads"] == 3)

    # Each shelf is a Durable Object with its own database.
    assert server.post("/api/shelves/ann", json={"book_id": book_id}).json() == {
        "items": [{"book_id": book_id, "title": "Dune"}]}
    assert server.get("/api/shelves/bob").json() == {"items": []}

    # Run the nightly job now instead of at 03:00.
    server.trigger_scheduled()
    assert server.get("/api/top").json() == {"top": ["Dune"]}
