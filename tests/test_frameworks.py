"""`hoshiko new`, and Kitsune with Pyloquent as the default application stack.

The Kitsune test runs when Kitsune and Pyloquent (with Hoshiko support) are installed; CI installs them in the
``frameworks`` job.
"""

from __future__ import annotations

import json
import textwrap

import pytest

from conftest import run_cli


def test_new_minimal_project(servers, tmp_path):
    out = run_cli("new", "hello", "--template", "minimal", "--directory", str(tmp_path))
    assert out.returncode == 0, out.stderr
    project = tmp_path / "hello"
    assert {p.name for p in project.iterdir()} >= {"hoshi.toml", "app.py", "requirements.lock"}
    s = servers(["dev", str(project)]).start()
    assert s.request("GET", "/")[2] == b"Hello from Hoshiko"
    assert s.json("POST", "/counters/a")[2] == {"value": 1}
    assert s.json("POST", "/counters/a")[2] == {"value": 2}
    assert s.json("GET", "/counters/b")[2] == {"value": 0}

    again = run_cli("new", "hello", "--template", "minimal", "--directory", str(tmp_path))
    assert again.returncode == 1 and "not empty" in again.stderr
    bad = run_cli("new", "Bad_Name", "--template", "minimal", "--directory", str(tmp_path))
    assert bad.returncode == 1 and "name must be" in bad.stderr


ROUTES = '''

import hoshiko
from hoshiko import Request

from app.models.user import User


async def make_user(name: str):
    user = await User.create({"name": name, "email": f"{name}@example.test"})
    return {"id": user.id, "count": await User.query.count()}


async def note(board: str, text: str):
    stub = hoshiko.get_env().BOARDS.get_by_name(board)
    response = await stub.fetch(Request(f"http://board/{text}", method="POST"))
    return json.loads(response.body)


Route.get("/users/{name}", make_user)
Route.get("/boards/{board}/{text}", note)
'''

BOARD = '''
from typing import Optional

from hoshiko import Kura, Request, Response
from pyloquent import Model, use_manager
from pyloquent.hoshiko import object_manager


class Note(Model):
    __table__ = "notes"
    __fillable__ = ["text"]
    id: Optional[int] = None
    text: str


class Board(Kura):
    """One board per name, each with its own SQLite database, used through Pyloquent models."""

    async def fetch(self, request: Request) -> Response:
        self.ctx.sql.execute(
            "CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, text TEXT NOT NULL, created_at TEXT, updated_at TEXT)"
        )
        with use_manager(object_manager(self.ctx)):
            note = await Note.create({"text": request.path.strip("/")})
            texts = [n.text for n in await Note.order_by("id").get()]
        return Response.json({"id": note.id, "notes": texts})
'''


def test_kitsune_application_with_pyloquent(servers, tmp_path):
    pytest.importorskip("kitsune.console.installer")
    pytest.importorskip("pyloquent.hoshiko")

    out = run_cli("new", "shop", "--directory", str(tmp_path), timeout=300)
    assert out.returncode == 0, out.stdout + out.stderr
    project = tmp_path / "shop"
    assert (project / "database" / "hoshiko").is_dir()

    with open(project / "routes" / "web.py", "a") as fh:
        fh.write("\nimport json\n" + ROUTES)
    (project / "app" / "objects").mkdir()
    (project / "app" / "objects" / "__init__.py").write_text("")
    (project / "app" / "objects" / "board.py").write_text(BOARD)
    from hoshiko._manifest import manifest_path

    with open(manifest_path(project), "a") as fh:
        fh.write(textwrap.dedent('''
            [kura.BOARDS]
            class = "app.objects.board:Board"
            namespace_id = "boards-v1"
        '''))

    s = servers(["dev", str(project)]).start(timeout=120)
    assert s.request("GET", "/up")[0] == 200
    status, _, body = s.request("GET", "/")
    assert status == 200 and b"<html" in body.lower()

    # Models on the shared database: real row IDs come back, and every HTTP worker sees the same rows.
    assert s.json("GET", "/users/alice")[2] == {"id": 1, "count": 1}
    assert s.json("GET", "/users/bob")[2] == {"id": 2, "count": 2}

    # Models inside Durable Objects: each board has its own database.
    assert s.json("GET", "/boards/red/one")[2] == {"id": 1, "notes": ["one"]}
    assert s.json("GET", "/boards/red/two")[2] == {"id": 2, "notes": ["one", "two"]}
    assert s.json("GET", "/boards/blue/three")[2] == {"id": 1, "notes": ["three"]}

    # Kitsune's storage lives in Hoshiko's persistent per-application directory, not in the project copy.
    storage = list((project / ".hoshiko" / "storage").iterdir())
    assert len(storage) == 1 and (storage[0] / "framework").is_dir()
    assert json.loads(s.request("GET", "/users/carol")[2])["count"] == 3


def test_bookshelf_example(tmp_path):
    """examples/bookshelf: Kitsune routes, Pyloquent models, a Durable Object, a queue and a cron job."""
    pytest.importorskip("kitsune.console.installer")
    pytest.importorskip("pyloquent.hoshiko")
    import shutil
    import subprocess
    import sys

    from conftest import EXAMPLES, hoshiko_env

    project = tmp_path / "bookshelf"
    shutil.copytree(EXAMPLES / "bookshelf", project)
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "hoshiko.pytest_plugin",
                        "tests/test_hoshiko.py"], capture_output=True, text=True, env=hoshiko_env(), cwd=project,
                       timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
