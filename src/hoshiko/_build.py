"""Building immutable deployments: source copy, virtual environment and validation."""

from __future__ import annotations

import asyncio
import json
import os
import platform
import shutil
import sys
from pathlib import Path
from typing import Callable

from ._child import CONFIG_ENV
from ._manifest import Manifest
from ._migrations import Migration, load_migrations

LOCK_NAME = "requirements.lock"
_SKIP_DIRS = {".hoshiko", ".git", ".venv", "venv", "__pycache__", "node_modules", ".pytest_cache", ".mypy_cache"}


class BuildError(RuntimeError):
    pass


def target_name() -> str:
    system = {"Linux": "linux", "Darwin": "darwin"}.get(platform.system(), platform.system().lower())
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(machine, machine)
    return f"{system}-{arch}"


def copy_source(project: Path, dest: Path) -> None:
    def ignore(dirpath, names):
        return [n for n in names if n in _SKIP_DIRS or n.endswith(".pyc")]

    shutil.copytree(project, dest, ignore=ignore, symlinks=False)
    for root, dirs, files in os.walk(dest):
        for name in files:
            p = os.path.join(root, name)
            os.chmod(p, os.stat(p).st_mode & ~0o222)  # immutable artefacts


def check_lock(path: Path) -> list[str]:
    """Return the requirement lines; every requirement must carry a hash."""
    if not path.exists():
        raise BuildError(
            f"{path.name} not found: deployments need a hash-locked requirements file "
            f"(it may be empty when the application has no dependencies)"
        )
    requirements = []
    logical = ""
    for raw in path.read_text().splitlines():
        line = raw.split(" #", 1)[0].strip() if not raw.lstrip().startswith("#") else ""
        if line.endswith("\\"):
            logical += line[:-1] + " "
            continue
        logical += line
        stmt, logical = logical.strip(), ""
        if not stmt:
            continue
        if stmt.startswith(("-e", "--editable")):
            raise BuildError(f"{path.name}: editable requirements cannot be locked: {stmt}")
        if stmt.startswith("-"):
            if stmt.split()[0] in ("--index-url", "-i", "--extra-index-url", "--find-links", "-f", "--no-index"):
                continue
            raise BuildError(f"{path.name}: unsupported option line: {stmt}")
        if "--hash=" not in stmt:
            raise BuildError(f"{path.name}: requirement has no --hash: {stmt.split()[0]}")
        requirements.append(stmt)
    return requirements


async def _run(args: list[str], *, env: dict | None = None, cwd: str | None = None) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=env, cwd=cwd,
        stdin=asyncio.subprocess.DEVNULL,
    )
    out, _ = await proc.communicate()
    return proc.returncode, out.decode(errors="replace")


async def build_environment(
    python: str,
    deploy_dir: Path,
    lock: Path,
    *,
    find_links: list[str],
    no_index: bool,
    index_url: str | None,
    progress: Callable[[str], None],
    host_paths: list[str] | None = None,
) -> str:
    requirements = check_lock(lock)
    venv = deploy_dir / "venv"
    progress(f"creating virtual environment with {python}")
    code, out = await _run([python, "-m", "venv", str(venv)])
    if code:
        raise BuildError(f"could not create the virtual environment:\n{out[-4000:]}")
    if host_paths:
        # Hoshiko's own dashboard uses the Kitsune installed next to Hoshiko (`pip install 'hoshiko[console]'`),
        # wherever that is: a virtual environment, the system, or PYTHONPATH during development.
        site_dir = venv / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
        site_dir.mkdir(parents=True, exist_ok=True)
        # addsitedir, not plain path lines, so the .pth files in those directories (editable installs) apply too.
        (site_dir / "hoshiko-host.pth").write_text(
            f"import site; [site.addsitedir(p) for p in {list(host_paths)!r}]\n")
    vpython = str(venv / "bin" / "python")
    code, out = await _run([vpython, "-c", "import sys, json; print(json.dumps(list(sys.version_info[:2])))"])
    if code or json.loads(out.strip().splitlines()[-1]) != [3, 13]:
        raise BuildError(f"{python} is not CPython 3.13")
    if requirements:
        progress(f"installing {len(requirements)} locked dependencies for {target_name()}")
        args = [
            vpython, "-m", "pip", "install", "--no-input", "--disable-pip-version-check",
            "--require-hashes", "--no-deps", "--only-binary=:all:", "-r", str(lock),
        ]
        if no_index:
            args.append("--no-index")
        if index_url:
            args += ["--index-url", index_url]
        for link in find_links:
            args += ["--find-links", link]
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        code, out = await _run(args, env=env)
        if code:
            raise BuildError(
                f"locked dependencies could not be installed for target {target_name()} "
                f"(Python {sys.version_info.major}.{sys.version_info.minor}). The lock may have no "
                f"compatible artefact for this platform:\n{out[-6000:]}"
            )
    return vpython


async def validate(python: str, runtime: Path, source_dir: Path, manifest: Manifest) -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(runtime)
    env[CONFIG_ENV] = json.dumps({"source_dir": str(source_dir), "manifest": manifest.to_dict()})
    code, out = await _run([python, "-m", "hoshiko._validate"], env=env, cwd=str(source_dir))
    if code:
        message = f"validation failed in the deployment interpreter:\n{out[-6000:]}"
        if "ModuleNotFoundError" in out:
            message += (
                f"\nA deployment only has the packages in {LOCK_NAME}; the interpreter that runs "
                "`hoshiko dev` is not used. Add the missing packages to the lock, for example:\n"
                f"  uv pip compile requirements.txt --universal --python-version 3.13 "
                f"--only-binary :all: --generate-hashes -o {LOCK_NAME}"
            )
        raise BuildError(message)


def load_all_migrations(project: Path, manifest: Manifest) -> dict[str, list[Migration]]:
    result = {}
    for binding, spec in manifest.databases.items():
        result[binding] = load_migrations(project / spec.migrations) if spec.migrations else []
    return result
