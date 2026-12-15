"""Durable Object acceptance tests (spec section 10) against `hoshiko dev`."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import threading
import time

from conftest import copy_app, raw_request, wait_for


def dev(servers, project, *extra, faults=None, data_dir=None):
    args = ["dev", str(project)]
    if data_dir:
        args += ["--data-dir", str(data_dir)]
    return servers(args + list(extra), faults=faults)


def test_reference_application(servers, tmp_path):
    project = copy_app("counter", tmp_path / "counter")
    s = dev(servers, project).start()
    assert s.json("POST", "/counters/blue")[2] == {"value": 1}
    assert s.json("POST", "/counters/blue")[2] == {"value": 2}
    s.stop()
    s = dev(servers, project).start()
    assert s.json("POST", "/counters/blue")[2] == {"value": 3}
    assert s.json("POST", "/counters/red")[2] == {"value": 1}
    status, _, body = s.request("GET", "/counters/blue")
    assert status == 405
    status, _, _ = s.request("GET", "/nope")
    assert status == 404
    assert (project / ".hoshiko" / "control" / "control.sqlite3").exists()


def test_concurrent_first_access(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project, "--max-admitted", "2000", "--max-object-queue", "2000").start()

    async def burst():
        sem = asyncio.Semaphore(1000)

        async def one():
            async with sem:
                status, body = await raw_request(s.port, "POST", "/o/fresh/incr")
                assert status == 200, body
                return json.loads(body)["value"]

        return await asyncio.gather(*(one() for _ in range(1000)))

    values = asyncio.run(burst())
    assert sorted(values) == list(range(1, 1001))
    assert s.json("GET", "/o/fresh/get")[2]["value"] == 1000


def test_independent_progress(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project, "--executors", "2").start()
    release = tmp_path / "release"
    result = {}

    def blocked():
        result["blocked"] = s.json("POST", f"/o/a/block?file={release}")

    t = threading.Thread(target=blocked)
    t.start()
    time.sleep(0.5)
    started = time.monotonic()
    status, _, body = s.json("POST", "/o/b/incr", timeout=10)
    assert status == 200 and body["value"] == 1
    assert time.monotonic() - started < 5
    assert t.is_alive()  # object a is still blocked
    release.touch()
    t.join(30)
    assert result["blocked"][0] == 200


def test_rollback_discards_instance(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project).start()
    _, _, first = s.json("POST", "/o/r/incr")
    _, _, second = s.json("POST", "/o/r/incr")
    assert second["value"] == 2 and first["token"] == second["token"]  # warm instance reused
    status, headers, _ = s.request("POST", "/o/r/raise")
    assert status == 500 and headers["hoshiko-outcome"] == "rolled_back"
    _, _, after = s.json("GET", "/o/r/get")
    assert after["value"] == 2
    assert after["token"] != second["token"]  # fresh Python instance


def test_returned_error_response_commits(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project).start()
    status, _, _ = s.json("POST", "/o/e/error")
    assert status == 409
    assert s.json("GET", "/o/e/get")[2]["value"] == 1


def test_application_transaction_control_rejected(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project).start()
    for sql in ("COMMIT", "BEGIN", "ROLLBACK", "SAVEPOINT x", "ATTACH DATABASE '/tmp/x.db' AS x",
                "PRAGMA journal_mode=DELETE", "DELETE FROM _hoshiko_identity"):
        # A warm connection first: Hoshiko has already run its own BEGIN/COMMIT on it.
        assert s.json("POST", "/o/t/incr")[0] == 200
        status, headers, _ = s.request("POST", f"/o/t/txn?sql={sql.replace(' ', '%20')}")
        assert status == 500 and headers["hoshiko-outcome"] == "rolled_back", sql
    assert s.json("GET", "/o/t/get")[2]["value"] == 7


def test_executor_death_before_commit(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project).start()
    assert s.json("POST", "/o/d/incr")[2]["value"] == 1
    status, headers, body = s.request("POST", "/o/d/die")
    assert status == 500 and headers["hoshiko-outcome"] == "rolled_back", body
    assert s.json("GET", "/o/d/get")[2]["value"] == 1
    assert '"executor exited"' in s.log()


def test_lost_acknowledgement(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project, faults={"kill_after_commit_urls": ["/o/lost/lost"]}).start()
    status, headers, body = s.request("POST", "/o/lost/lost")
    assert status == 500 and headers["hoshiko-outcome"] == "unknown", body
    time.sleep(0.5)
    # The write survived and was not replayed.
    assert s.json("GET", "/o/lost/get")[2]["value"] == 1


def test_supervisor_recovery_never_overlaps(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    log = tmp_path / "intervals.jsonl"
    faults = {"slow_exit_seconds": 3}
    s = dev(servers, project, faults=faults).start()
    assert s.json("POST", "/o/x/incr")[2]["value"] == 1

    def slow():
        try:
            s.request("POST", f"/o/x/sleep?s=2&log={log}", timeout=10)
        except Exception:
            pass

    t = threading.Thread(target=slow)
    t.start()
    time.sleep(0.5)  # the executor now holds the object lock inside the handler
    old_children = _children(s.proc.pid)
    s.kill()
    s2 = dev(servers, project, faults=faults).start()
    status, _, body = s2.json("POST", f"/o/x/sleep?s=0.1&log={log}", timeout=30)
    assert status == 200, body
    t.join(10)
    intervals = sorted((json.loads(line) for line in log.read_text().splitlines()), key=lambda i: i["start"])
    assert len(intervals) == 2
    first, second = intervals
    assert first["pid"] != second["pid"]
    assert second["start"] >= first["end"], intervals
    # The old executor could not announce its commit to the dead supervisor, so
    # it rolled back; the new owner sees only the first committed increment.
    assert body["value"] == 2
    wait_for(lambda: not any(_alive(p) for p in old_children), timeout=15)


def _children(pid: int) -> list[int]:
    try:
        out = os.popen(f"pgrep -P {pid}").read()
    except Exception:
        return []
    return [int(x) for x in out.split()]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        waited, _ = os.waitpid(pid, os.WNOHANG)
        return waited == 0
    except ChildProcessError:
        # Not our child: check for a zombie via ps.
        state = os.popen(f"ps -o stat= -p {pid}").read().strip()
        return bool(state) and not state.startswith("Z")


def test_overload_and_cancellation(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project, "--max-object-queue", "2").start()
    release = tmp_path / "release"

    async def flood():
        blocker = asyncio.create_task(raw_request(s.port, "POST", f"/o/q/block?file={release}"))
        await asyncio.sleep(0.5)
        queued = [asyncio.create_task(raw_request(s.port, "POST", "/o/q/incr")) for _ in range(2)]
        await asyncio.sleep(0.3)
        rejected = await asyncio.gather(*(raw_request(s.port, "POST", "/o/q/incr") for _ in range(5)))
        release.touch()
        return await blocker, await asyncio.gather(*queued), rejected

    blocker, queued, rejected = asyncio.run(flood())
    assert all(status == 503 for status, _ in rejected)
    assert blocker[0] == 200 and all(status == 200 for status, _ in queued)
    assert s.json("GET", "/o/q/get")[2]["value"] == 3  # rejected requests left SQL untouched

    # Disconnect after dispatch: the invocation completes once and is not replayed.
    import socket

    c = socket.create_connection(("127.0.0.1", s.port))
    c.sendall(b"POST /o/q/sleep?s=0.5 HTTP/1.1\r\nHost: t\r\nContent-Length: 0\r\n\r\n")
    time.sleep(0.2)
    c.close()
    time.sleep(1.5)
    assert s.json("GET", "/o/q/get")[2]["value"] == 4


def test_http_admission_limit_and_body_limit(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project, "--max-admitted", "1", "--max-body", "1000").start()
    release = tmp_path / "release"

    async def run():
        blocker = asyncio.create_task(raw_request(s.port, "POST", f"/o/h/block?file={release}"))
        await asyncio.sleep(0.5)
        status, _ = await raw_request(s.port, "POST", "/o/h2/incr")
        release.touch()
        await blocker
        return status

    assert asyncio.run(run()) == 503
    status, _, _ = s.request("POST", "/o/h/incr", body=b"x" * 2000)
    assert status == 413


def test_storage_failure_never_acknowledged(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project).start()
    assert s.json("POST", "/o/f/incr")[2]["value"] == 1
    status, headers, body = s.request("POST", "/o/f/fkfail")
    assert status == 500 and headers["hoshiko-outcome"] in ("rolled_back", "unknown"), body
    assert "commit failed" in s.log()
    assert s.json("GET", "/o/f/get")[2]["value"] == 1


def test_invocation_deadline_terminates_executor(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project, "--invocation-deadline", "1").start()
    status, headers, _ = s.request("POST", "/o/slow/sleep?s=5")
    assert status == 500 and headers["hoshiko-outcome"] == "rolled_back"
    assert s.json("GET", "/o/slow/get")[2]["value"] == 0


def test_supervisor_death_stops_children(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project).start()
    s.json("POST", "/o/z/incr")
    children = _children(s.proc.pid)
    assert len(children) >= 3  # http worker, executor, database service
    s.kill()
    wait_for(lambda: not any(_alive(p) for p in children), timeout=15)


def test_second_supervisor_rejected(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    dev(servers, project).start()
    from conftest import run_cli

    r = run_cli("dev", str(project), "--port", "0", timeout=30)
    assert r.returncode == 1 and "another Hoshiko supervisor" in r.stderr


def test_backup_and_restore_object(servers, tmp_path):
    from conftest import run_cli

    project = copy_app("lab", tmp_path / "lab")
    data = project / ".hoshiko"
    s = dev(servers, project).start()
    for _ in range(2):
        s.json("POST", "/o/bk/incr")
    backup = tmp_path / "bk.sqlite3"
    r = run_cli("backup", "--data-dir", str(data), "--namespace", "lab", "--name", "bk", "-o", str(backup))
    assert r.returncode == 0, r.stderr
    for _ in range(3):
        s.json("POST", "/o/bk/incr")
    assert s.json("GET", "/o/bk/get")[2]["value"] == 5
    r = run_cli("restore", "--data-dir", str(data), "--namespace", "lab", "--name", "bk", "-i", str(backup))
    assert r.returncode == 1 and "already has state" in r.stderr  # needs confirmation
    r = run_cli("restore", "--data-dir", str(data), "--namespace", "lab-v1", "--name", "bk", "-i", str(backup), "--yes")
    assert r.returncode == 0, r.stderr
    assert s.json("GET", "/o/bk/get")[2]["value"] == 2
    assert s.json("POST", "/o/bk/incr")[2]["value"] == 3
    # A backup of one object cannot be restored onto another identity.
    r = run_cli("restore", "--data-dir", str(data), "--namespace", "lab", "--name", "other", "-i", str(backup), "--yes")
    assert r.returncode == 1 and "different object" in r.stderr


def test_health_and_status(servers, tmp_path):
    from conftest import run_cli

    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project).start()
    data = project / ".hoshiko"
    assert run_cli("health", "ready", "--data-dir", str(data)).returncode == 0
    r = run_cli("status", "--data-dir", str(data))
    assert r.returncode == 0
    status = json.loads(r.stdout)
    assert status["active"]["name"] == "lab" and status["ready"]
    s.stop()
    assert run_cli("health", "live", "--data-dir", str(data)).returncode == 1


def test_async_handlers_savepoints_vars_and_storage(servers, tmp_path):
    project = copy_app("lab", tmp_path / "lab")
    s = dev(servers, project).start()
    assert s.json("POST", "/o/as/async")[2] == {"value": 1, "async": True}
    _, _, body = s.json("POST", "/o/as/nested")
    assert body["value"] == 2 and body["greeting"] == "hello"
    _, _, env = s.json("GET", "/env")
    assert env["greeting"] == "hello" and env["same_env"] and env["storage_writable"]
    assert env["storage"].startswith(str(project / ".hoshiko" / "storage"))
