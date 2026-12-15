"""Tests for the notes example, using Hoshiko's pytest fixture.

Run from the examples/notes directory:  python -m pytest tests
"""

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


def test_notes_flow(hoshiko_dev):
    server = hoshiko_dev(PROJECT)

    created = server.post("/notes", json={"title": "Hello", "body": "three little words"})
    assert created.status == 201
    note_id = created.json()["id"]

    # The queue consumer fills in the word count shortly afterwards.
    wait_for(lambda: server.get(f"/notes/{note_id}").json()["words"] == 3)
    assert server.get(f"/notes/{note_id}").headers["x-cache"] == "hit"

    assert server.put(f"/notes/{note_id}/attachment", body=b"file", headers={"content-type": "text/plain"}).status == 200
    assert server.get(f"/notes/{note_id}/attachment").text() == "file"

    # Run the cron handler without waiting for the hour.
    server.trigger_scheduled()
    assert server.execute_sql("DB", "SELECT notes FROM stats")[0]["rows"] == [{"notes": 1}]

    events = server.get("/events")
    assert events.headers["transfer-encoding"] == "chunked" and events.text().count("data:") == 3


def test_admin_needs_the_secret(hoshiko_dev):
    server = hoshiko_dev(PROJECT)
    assert server.get("/admin/stats").status == 401
