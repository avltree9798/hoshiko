"""`hoshiko serve` + `hoshiko deploy`: builds, activation, upgrades and migrations."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import textwrap
import threading
import time
import zipfile
from pathlib import Path

import pytest

from conftest import copy_app, run_cli


def serve(servers, data, *extra, faults=None):
    return servers(["serve", "--data-dir", str(data), *extra], faults=faults)


def deploy(data, project, *extra):
    return run_cli("deploy", str(project), "--data-dir", str(data), "--no-index", *extra, timeout=300)


def set_impl(project: Path, impl: str) -> None:
    (project / "impl.py").write_text(f'IMPL = "{impl}"\n')


def test_empty_directory_accepts_initial_deployment(servers, tmp_path):
    data = tmp_path / "data"
    s = serve(servers, data).start()
    status, _, _ = s.request("GET", "/impl")
    assert status == 503
    assert run_cli("health", "ready", "--data-dir", str(data)).returncode == 1
    project = copy_app("lab", tmp_path / "lab")
    r = deploy(data, project)
    assert r.returncode == 0, r.stderr
    assert s.json("GET", "/impl")[2]["impl"] == "v1"
    assert run_cli("health", "ready", "--data-dir", str(data)).returncode == 0
    # The deployment runs from its own copy and virtual environment.
    set_impl(project, "edited-in-place")
    assert s.json("GET", "/impl")[2]["impl"] == "v1"


def test_upgrade_continuity_and_crash_around_switch(servers, tmp_path):
    data = tmp_path / "data"
    project = copy_app("lab", tmp_path / "lab")
    s = serve(servers, data).start()
    assert deploy(data, project).returncode == 0
    assert s.json("POST", "/o/up/incr")[2]["value"] == 1

    set_impl(project, "v2")  # v2 increments by 10, same namespace
    r = deploy(data, project)
    assert r.returncode == 0, r.stderr
    _, _, body = s.json("POST", "/o/up/incr")
    assert body["impl"] == "v2" and body["value"] == 11
    s.stop()

    # Crash before the pointer switch for version 3: recovery serves version 2.
    s = serve(servers, data, faults={"crash_before_switch": 3}).start()
    set_impl(project, "v3")
    r = deploy(data, project)
    assert r.returncode != 0
    s.proc.wait(30)
    s.log_fh.close()
    s = serve(servers, data).start()
    assert s.json("GET", "/impl")[2]["impl"] == "v2"
    assert s.json("GET", "/o/up/get")[2]["value"] == 11
    s.stop()

    # Crash after the pointer switch for version 4: recovery serves version 4.
    s = serve(servers, data, faults={"crash_after_switch": 4}).start()
    r = deploy(data, project)
    assert r.returncode != 0
    s.proc.wait(30)
    s.log_fh.close()
    s = serve(servers, data).start()
    assert s.json("GET", "/impl")[2]["impl"] == "v3"
    assert s.json("GET", "/o/up/get")[2]["value"] == 11


def test_failed_activation_resumes_previous(servers, tmp_path):
    data = tmp_path / "data"
    project = copy_app("lab", tmp_path / "lab")
    s = serve(servers, data, "--drain-deadline", "1").start()
    assert deploy(data, project).returncode == 0
    release = tmp_path / "release"
    result = {}

    def slow():
        result["slow"] = s.json("POST", f"/o/drain/block?file={release}", timeout=60)

    t = threading.Thread(target=slow)
    t.start()
    time.sleep(0.5)
    set_impl(project, "v2")
    r = deploy(data, project)
    assert r.returncode == 1 and "drain" in r.stderr, r.stderr
    # Admissions resumed on the previous deployment.
    assert s.json("GET", "/impl")[2]["impl"] == "v1"
    release.touch()
    t.join(30)
    assert result["slow"][0] == 200
    assert s.json("POST", "/o/drain/incr")[2]["value"] == 2


def test_import_failure_keeps_serving(servers, tmp_path):
    data = tmp_path / "data"
    project = copy_app("lab", tmp_path / "lab")
    s = serve(servers, data).start()
    assert deploy(data, project).returncode == 0
    (project / "impl.py").write_text("raise ImportError('broken build')\n")
    r = deploy(data, project)
    assert r.returncode == 1 and "broken build" in r.stderr
    assert s.json("GET", "/impl")[2]["impl"] == "v1"
    r = run_cli("status", "--data-dir", str(data))
    assert '"failed"' in r.stdout


def test_lock_requires_hashes(servers, tmp_path):
    data = tmp_path / "data"
    project = copy_app("lab", tmp_path / "lab")
    serve(servers, data).start()
    (project / "requirements.lock").write_text("requests==2.32.3\n")
    r = deploy(data, project)
    assert r.returncode == 1 and "no --hash" in r.stderr


def _fake_wheel(directory: Path, name: str, platform_tag: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}-1.0-py3-none-{platform_tag}.whl"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(f"{name}/__init__.py", "")
        z.writestr(f"{name}-1.0.dist-info/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n")
        z.writestr(f"{name}-1.0.dist-info/WHEEL", f"Wheel-Version: 1.0\nRoot-Is-Purelib: false\nTag: py3-none-{platform_tag}\n")
        z.writestr(f"{name}-1.0.dist-info/RECORD", "")
    return path


def test_incompatible_dependency_reported_before_activation(servers, tmp_path):
    data = tmp_path / "data"
    project = copy_app("lab", tmp_path / "lab")
    s = serve(servers, data).start()
    assert deploy(data, project).returncode == 0
    wheel = _fake_wheel(tmp_path / "wheels", "otherplat", "win_amd64")
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    (project / "requirements.lock").write_text(f"otherplat==1.0 --hash=sha256:{digest}\n")
    set_impl(project, "v2")
    r = deploy(data, project, "--find-links", str(wheel.parent))
    assert r.returncode == 1 and "no compatible artefact" in r.stderr, r.stderr
    assert s.json("GET", "/impl")[2]["impl"] == "v1"


def _build_native_wheel(tmp_path: Path) -> Path:
    if shutil.which("cc") is None and shutil.which("gcc") is None and shutil.which("clang") is None:
        pytest.skip("no C compiler available")
    pkg = tmp_path / "nativedemo-src"
    pkg.mkdir()
    (pkg / "nativedemo.c").write_text(textwrap.dedent("""
        #define PY_SSIZE_T_CLEAN
        #include <Python.h>
        static PyObject *add(PyObject *self, PyObject *args) {
            long a, b;
            if (!PyArg_ParseTuple(args, "ll", &a, &b)) return NULL;
            return PyLong_FromLong(a + b);
        }
        static PyMethodDef methods[] = {{"add", add, METH_VARARGS, NULL}, {NULL, NULL, 0, NULL}};
        static struct PyModuleDef mod = {PyModuleDef_HEAD_INIT, "nativedemo", NULL, -1, methods};
        PyMODINIT_FUNC PyInit_nativedemo(void) { return PyModule_Create(&mod); }
    """))
    # Compile and package the extension by hand so the test needs no build backend.
    import base64
    import sysconfig

    from pip._vendor.packaging.tags import sys_tags

    tag = next(iter(sys_tags()))
    suffix = sysconfig.get_config_var("EXT_SUFFIX")
    cc = (sysconfig.get_config_var("CC") or "cc").split()
    if shutil.which(cc[0]) is None:
        cc = [shutil.which("cc") or shutil.which("gcc") or "clang"]
    link = ["-bundle", "-undefined", "dynamic_lookup"] if sys.platform == "darwin" else ["-shared"]
    so = pkg / f"nativedemo{suffix}"
    r = subprocess.run(
        [*cc, "-O2", "-fPIC", f"-I{sysconfig.get_paths()['include']}", *link, "-o", str(so), str(pkg / "nativedemo.c")],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        pytest.skip(f"could not compile a native extension here: {r.stderr[-500:]}")
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    wheel = wheels / f"nativedemo-1.0-{tag.interpreter}-{tag.abi}-{tag.platform}.whl"
    files = {
        so.name: so.read_bytes(),
        "nativedemo-1.0.dist-info/METADATA": b"Metadata-Version: 2.1\nName: nativedemo\nVersion: 1.0\n",
        "nativedemo-1.0.dist-info/WHEEL": f"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: false\nTag: {tag}\n".encode(),
    }
    record = []
    with zipfile.ZipFile(wheel, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
            h = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            record.append(f"{name},sha256={h},{len(data)}")
        record.append("nativedemo-1.0.dist-info/RECORD,,")
        z.writestr("nativedemo-1.0.dist-info/RECORD", "\n".join(record) + "\n")
    return wheel


def test_native_dependency(servers, tmp_path):
    wheel = _build_native_wheel(tmp_path)
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    data = tmp_path / "data"
    project = copy_app("lab", tmp_path / "lab")
    (project / "requirements.lock").write_text(
        f'nativedemo==1.0 ; sys_platform == "linux" or sys_platform == "darwin" \\\n'
        f"    --hash=sha256:{digest}\n"
    )
    (project / "impl.py").write_text("import nativedemo\nIMPL = f'native-{nativedemo.add(40, 2)}'\n")
    s = serve(servers, data).start()
    r = deploy(data, project, "--find-links", str(wheel.parent))
    assert r.returncode == 0, r.stderr
    assert s.json("GET", "/impl")[2]["impl"] == "native-42"
    assert s.json("POST", "/o/n/incr")[2]["impl"] == "native-42"


def test_migration_failure_rolls_back_and_partial_progress(servers, tmp_path):
    data = tmp_path / "data"
    project = copy_app("lab", tmp_path / "lab")
    # A second database.
    (project / "migrations/audit").mkdir(parents=True)
    (project / "migrations/audit/0001_log.sql").write_text("CREATE TABLE log (msg TEXT);\n")
    with open(project / "worker.toml", "a") as fh:
        fh.write('\n[databases.audit]\ndatabase_id = "audit-v1"\nmigrations = "migrations/audit"\n')
    s = serve(servers, data).start()
    assert deploy(data, project).returncode == 0

    # store migrates fine; audit's migration fails halfway through.
    (project / "migrations/store/0002_more.sql").write_text("CREATE TABLE more_items (x);\n")
    (project / "migrations/audit/0002_bad.sql").write_text(
        "CREATE TABLE half_done (x);\nINSERT INTO no_such_table VALUES (1);\n"
    )
    set_impl(project, "v2")
    r = deploy(data, project)
    assert r.returncode == 1 and "0002_bad.sql" in r.stderr, r.stderr
    assert s.json("GET", "/impl")[2]["impl"] == "v1"  # previous deployment resumed
    # The failed migration rolled back entirely...
    status, _, _ = s.request("GET", "/db/audit/query?sql=SELECT%20*%20FROM%20half_done")
    assert status == 500
    # ...but store's committed migration survives.
    status, _, body = s.json("GET", "/db/store/query?sql=SELECT%20count(*)%20AS%20n%20FROM%20more_items")
    assert status == 200 and body["rows"] == [{"n": 0}]

    # Resume: fix audit and redeploy; only the pending migration is applied.
    (project / "migrations/audit/0002_bad.sql").write_text("CREATE TABLE half_done (x);\n")
    r = deploy(data, project)
    assert r.returncode == 0, r.stderr
    assert s.json("GET", "/db/audit/query?sql=SELECT%20count(*)%20AS%20n%20FROM%20half_done")[2]["rows"] == [{"n": 0}]

    # Editing an applied migration fails validation and keeps serving.
    (project / "migrations/store/0001_items.sql").write_text("CREATE TABLE items (k TEXT);\n")
    set_impl(project, "v3")
    r = deploy(data, project)
    assert r.returncode == 1 and "edited" in r.stderr
    assert s.json("GET", "/impl")[2]["impl"] == "v2"


def test_restore_database_and_query_through_worker(servers, tmp_path):
    data = tmp_path / "data"
    project = copy_app("lab", tmp_path / "lab")
    s = serve(servers, data).start()
    assert deploy(data, project).returncode == 0
    s.json("POST", "/db/store/put?k=keep&v=1")
    backup = tmp_path / "store-backup.sqlite3"
    assert run_cli("backup", "--data-dir", str(data), "--app", "lab", "--database", "store", "-o", str(backup)).returncode == 0
    s.json("POST", "/db/store/put?k=drop&v=2")
    r = run_cli("restore", "--data-dir", str(data), "--database", "store", "-i", str(backup), "--yes")
    assert r.returncode == 0, r.stderr
    assert s.json("GET", "/db/store/get?k=keep")[2]["row"] == {"k": "keep", "v": "1"}
    assert s.json("GET", "/db/store/get?k=drop")[2]["row"] is None
