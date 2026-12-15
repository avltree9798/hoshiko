"""Shared SQLite database acceptance tests."""

from __future__ import annotations

import asyncio
import json

from conftest import copy_app, raw_request, run_cli


def dev(servers, project, *extra, faults=None):
    return servers(["dev", str(project), *extra], faults=faults)


def test_visibility_across_workers_restart_and_rename(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project, "--http-workers", "2").start()
    status, _, put = s.json("POST", "/db/store/put?k=sku-1&v=Widget")
    assert status == 200 and put["changes"] == 1
    pids = {put["pid"]}
    for _ in range(4):
        _, _, got = s.json("GET", "/db/store/get?k=sku-1")
        assert got["row"] == {"k": "sku-1", "v": "Widget"}
        pids.add(got["pid"])
    assert len(pids) == 2  # written by one HTTP worker, read by another
    s.stop()

    # Rename the binding but keep the database ID: same data.
    manifest = (project / "worker.toml").read_text().replace("[databases.store]", "[databases.catalogue]")
    (project / "worker.toml").write_text(manifest)
    s = dev(servers, project).start()
    assert s.json("GET", "/db/catalogue/get?k=sku-1")[2]["row"] == {"k": "sku-1", "v": "Widget"}
    s.stop()

    # A different database ID is independent.
    (project / "worker.toml").write_text(manifest.replace('"store-v1"', '"store-v2"'))
    s = dev(servers, project).start()
    assert s.json("GET", "/db/catalogue/get?k=sku-1")[2]["row"] is None


def test_batch_atomicity(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project).start()
    status, headers, body = s.request("POST", "/db/store/batchfail?k=dup")
    assert status == 500 and headers["hoshiko-outcome"] == "rolled_back", body
    assert b"UNIQUE" in body or b"constraint" in body
    assert s.json("GET", "/db/store/get?k=dup")[2]["row"] is None
    assert s.json("GET", "/db/store/count")[2]["n"] == 0


def test_concurrent_writers(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project, "--http-workers", "2").start()

    async def burst():
        return await asyncio.gather(*(raw_request(s.port, "POST", f"/db/store/put?k=k{i}&v=v") for i in range(300)))

    results = asyncio.run(burst())
    assert all(status == 200 for status, _ in results)
    assert s.json("GET", "/db/store/count")[2]["n"] == 300


def test_lost_acknowledgement(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project, faults={"db_kill_after_commit": True}).start()
    status, headers, body = s.request("POST", "/db/store/lost?k=once")
    assert status == 500 and headers["hoshiko-outcome"] == "unknown", body
    # The service restarts; the write survived and was not replayed.
    for _ in range(50):
        status, _, got = s.json("GET", "/db/store/get?k=once")
        if status == 200:
            break
        import time

        time.sleep(0.1)
    assert got["row"] == {"k": "once", "v": "lost"}
    assert s.json("GET", "/db/store/count")[2]["n"] == 1


def test_queue_limit(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project, "--max-database-queue", "1").start()

    async def burst():
        return await asyncio.gather(*(raw_request(s.port, "POST", "/db/store/slow?n=2000000") for _ in range(6)))

    statuses = [status for status, _ in asyncio.run(burst())]
    assert 503 in statuses and 200 in statuses, statuses


def test_sql_restrictions(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project).start()
    for sql in ("ATTACH DATABASE '/tmp/other.db' AS other", "COMMIT", "PRAGMA journal_mode=DELETE",
                "SELECT * FROM _hoshiko_migrations"):
        s.json("POST", f"/db/store/put?k={len(sql)}&v=warm")
        status, headers, _ = s.request("GET", "/db/store/query?sql=" + sql.replace(" ", "%20"))
        assert status == 500 and headers["hoshiko-outcome"] == "rolled_back", sql


def test_backup_and_restore_database(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    data = project / ".hoshiko"
    s = dev(servers, project).start()
    s.json("POST", "/db/store/put?k=a&v=1")
    backup = tmp_path / "store.sqlite3"
    r = run_cli("backup", "--data-dir", str(data), "--database", "store", "-o", str(backup))
    assert r.returncode == 0, r.stderr
    s.json("POST", "/db/store/put?k=b&v=2")
    assert s.json("GET", "/db/store/count")[2]["n"] == 2
    r = run_cli("restore", "--data-dir", str(data), "--database", "store-v1", "-i", str(backup))
    assert r.returncode == 1  # existing state needs confirmation
    r = run_cli("restore", "--data-dir", str(data), "--database", "store-v1", "-i", str(backup), "--yes")
    assert r.returncode == 0, r.stderr
    assert s.json("GET", "/db/store/count")[2]["n"] == 1
    assert s.json("GET", "/db/store/get?k=a")[2]["row"] == {"k": "a", "v": "1"}


def test_migrations_in_dev(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project).start()
    s.stop()
    # A new migration is applied on the next start.
    (project / "migrations/store/0002_tags.sql").write_text(
        "CREATE TABLE tags (name TEXT PRIMARY KEY);\nINSERT INTO tags VALUES ('new');\n"
    )
    s = dev(servers, project).start()
    _, _, body = s.json("GET", "/db/store/query?sql=SELECT%20name%20FROM%20tags")
    assert body["rows"] == [{"name": "new"}]
    s.stop()
    # Editing an applied migration is rejected.
    (project / "migrations/store/0001_items.sql").write_text("CREATE TABLE items (k TEXT PRIMARY KEY);\n")
    r = run_cli("dev", str(project), "--port", "0", timeout=60)
    assert r.returncode == 1 and "edited" in r.stderr, r.stderr


def test_d1_compatible_api(servers, tmp_path):
    import sqlite3

    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project).start()
    status, _, body = s.json("POST", "/db/store/put?k=a&v=1")
    assert body["changes"] == 1 and body["last_row_id"] == 1
    status, _, body = s.json("POST", "/db/store/exec", body=b"INSERT INTO items VALUES ('b', '2'); INSERT INTO items VALUES ('c', '3');")
    assert status == 200 and body["count"] == 2
    assert s.json("GET", "/db/store/raw")[2]["rows"] == [["k", "v"], ["a", "1"], ["b", "2"], ["c", "3"]]
    status, _, data = s.request("GET", "/db/store/dump")
    copy = tmp_path / "dump.sqlite3"
    copy.write_bytes(data)
    assert sqlite3.connect(copy).execute("SELECT count(*) FROM items").fetchone()[0] == 3
