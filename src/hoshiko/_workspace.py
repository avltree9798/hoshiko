"""Editable source folders for the dashboard's code editor.

Deployments are immutable copies, so the editor works on a separate
workspace per application (``DATA_DIR/workspaces/<app_id>/src``). A workspace
starts as a copy of the active version's source. Deploying it builds a new
version exactly like ``hoshiko deploy`` would, and the workspace then records
that version as its base. When something else deploys the application (the
CLI, an upload), the dashboard shows that the workspace is behind and offers
to reset it.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path, PurePosixPath

from ._build import _SKIP_DIRS

MAX_FILE_BYTES = 1024 * 1024
MAX_FILES = 2000


class WorkspaceError(ValueError):
    pass


class Workspace:
    def __init__(self, root: Path):
        self.root = root
        self.src = root / "src"
        self.meta_path = root / "workspace.json"

    # ------------------------------------------------------------ lifecycle

    @property
    def exists(self) -> bool:
        return self.meta_path.exists()

    @property
    def base_version(self) -> int | None:
        try:
            return json.loads(self.meta_path.read_text())["base_version"]
        except (FileNotFoundError, ValueError, KeyError):
            return None

    def set_base(self, version: int) -> None:
        tmp = self.meta_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"base_version": version}))
        os.replace(tmp, self.meta_path)

    def reset(self, source: Path, version: int) -> None:
        """Replace the workspace with a copy of a deployment's source."""
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        fresh = self.root / "src.new"
        _rmtree(fresh)
        shutil.copytree(source, fresh, ignore=lambda d, names: [n for n in names if n in _SKIP_DIRS])
        for dirpath, dirs, files in os.walk(fresh):
            os.chmod(dirpath, 0o700)
            for name in files:
                os.chmod(os.path.join(dirpath, name), 0o600)
        old = self.root / "src.old"
        _rmtree(old)
        if self.src.exists():
            os.replace(self.src, old)
        os.replace(fresh, self.src)
        _rmtree(old)
        self.set_base(version)

    # ------------------------------------------------------------ files

    def path(self, rel: str) -> Path:
        if not isinstance(rel, str) or not rel or "\x00" in rel:
            raise WorkspaceError("give a file path")
        p = PurePosixPath(rel.replace("\\", "/"))
        if p.is_absolute() or any(part in ("", ".", "..") for part in p.parts):
            raise WorkspaceError(f"invalid path {rel!r}")
        if any(part in _SKIP_DIRS for part in p.parts):
            raise WorkspaceError(f"{rel!r} is in a folder that deployments leave out")
        full = self.src.joinpath(*p.parts)
        # Refuse anything reached through a link, whatever it points at.
        cur = self.src
        for part in p.parts:
            cur = cur / part
            if cur.is_symlink():
                raise WorkspaceError(f"{rel!r} goes through a link")
        return full

    def files(self) -> list[dict]:
        out: list[dict] = []
        for dirpath, dirs, files in os.walk(self.src):
            dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS and not os.path.islink(os.path.join(dirpath, d)))
            for name in sorted(files):
                full = Path(dirpath, name)
                if full.is_symlink() or name.endswith((".pyc", ".pyo")):
                    continue
                out.append({"path": full.relative_to(self.src).as_posix(), "size": full.stat().st_size})
        return out

    def read(self, rel: str) -> str:
        full = self.path(rel)
        if not full.is_file():
            raise WorkspaceError(f"{rel} does not exist")
        if full.stat().st_size > MAX_FILE_BYTES:
            raise WorkspaceError(f"{rel} is larger than 1 MiB; edit it locally and deploy with the CLI")
        try:
            return full.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            raise WorkspaceError(f"{rel} is not a text file") from None

    def write(self, rel: str, content: str) -> None:
        if not isinstance(content, str) or len(content.encode()) > MAX_FILE_BYTES:
            raise WorkspaceError("files are text of at most 1 MiB")
        full = self.path(rel)
        if full.is_dir():
            raise WorkspaceError(f"{rel} is a folder")
        if not full.exists() and len(self.files()) >= MAX_FILES:
            raise WorkspaceError(f"a workspace holds at most {MAX_FILES} files")
        full.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = full.with_name(f".{full.name}.tmp")
        tmp.write_text(content, encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, full)

    def delete(self, rel: str) -> None:
        full = self.path(rel)
        if not full.is_file():
            raise WorkspaceError(f"{rel} does not exist")
        full.unlink()
        parent = full.parent
        while parent != self.src and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent


def _rmtree(path: Path) -> None:
    if path.exists():
        def onexc(func, p, exc):
            os.chmod(p, 0o700)
            func(p)

        shutil.rmtree(path, onexc=onexc)
