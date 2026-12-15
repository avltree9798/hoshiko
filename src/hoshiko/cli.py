"""The ``hoshiko`` command."""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import socket
import sys
from pathlib import Path

from . import __version__
from . import _protocol as proto
from ._limits import Limits

DEFAULT_DEV_DIR = ".hoshiko"


def _limit_args(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("limits")
    d = Limits()
    g.add_argument("--http-workers", type=int, default=d.http_workers)
    g.add_argument("--executors", type=int, default=d.executors)
    g.add_argument("--max-admitted", type=int, default=d.max_admitted_http, help="admitted HTTP requests")
    g.add_argument("--max-body", type=int, default=d.max_request_body, help="request/response body bytes")
    g.add_argument("--max-object-queue", type=int, default=d.max_object_queue)
    g.add_argument("--max-global-queue", type=int, default=d.max_global_object_queue)
    g.add_argument("--queue-deadline", type=float, default=d.queue_deadline)
    g.add_argument("--invocation-deadline", type=float, default=d.invocation_deadline)
    g.add_argument("--drain-deadline", type=float, default=d.drain_deadline)
    g.add_argument("--idle-eviction", type=float, default=d.idle_eviction)
    g.add_argument("--lock-wait", type=float, default=d.lock_wait)
    g.add_argument("--max-database-queue", type=int, default=d.max_database_queue)


def _limits(args) -> Limits:
    return Limits(
        http_workers=args.http_workers,
        executors=args.executors,
        max_admitted_http=args.max_admitted,
        max_request_body=args.max_body,
        max_response_body=args.max_body,
        max_object_queue=args.max_object_queue,
        max_global_object_queue=args.max_global_queue,
        queue_deadline=args.queue_deadline,
        invocation_deadline=args.invocation_deadline,
        drain_deadline=args.drain_deadline,
        idle_eviction=args.idle_eviction,
        lock_wait=args.lock_wait,
        max_database_queue=args.max_database_queue,
    )


def _print_ready(url: str) -> None:
    print(f"hoshiko: listening on {url}", flush=True)


# ---------------------------------------------------------------- server commands


def cmd_dev(args) -> int:
    from ._supervisor import ServeOptions, run_supervisor

    try:
        if not ipaddress.ip_address(args.host).is_loopback:
            print("hoshiko dev only listens on loopback addresses", file=sys.stderr)
            return 2
    except ValueError:
        if args.host != "localhost":
            print("hoshiko dev only listens on loopback addresses", file=sys.stderr)
            return 2
    project = Path(args.project).resolve()
    data_dir = Path(args.data_dir) if args.data_dir else project / DEFAULT_DEV_DIR
    return run_supervisor(
        ServeOptions(data_dir=data_dir, host=args.host, port=args.port, limits=_limits(args),
                     dev_project=project, on_ready=_print_ready)
    )


def cmd_serve(args) -> int:
    from ._supervisor import ServeOptions, run_supervisor

    return run_supervisor(
        ServeOptions(data_dir=Path(args.data_dir), host=args.host, port=args.port, limits=_limits(args),
                     python=args.python, on_ready=_print_ready)
    )


# ---------------------------------------------------------------- management client


class ManagementClientError(RuntimeError):
    pass


def _connect(data_dir: Path) -> socket.socket:
    path = Path(data_dir).resolve() / "run" / "manage.sock"
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        if len(os.fsencode(path)) < 100:
            sock.connect(str(path))
        else:
            cwd = os.open(".", os.O_RDONLY)
            try:
                os.chdir(path.parent)
                sock.connect(path.name)
            finally:
                os.fchdir(cwd)
                os.close(cwd)
    except (FileNotFoundError, ConnectionRefusedError):
        sock.close()
        raise ManagementClientError(f"no Hoshiko supervisor is running for {data_dir}") from None
    return sock


def management_request(data_dir: Path, request: dict, on_progress=None) -> dict:
    sock = _connect(data_dir)
    try:
        proto.send_frame(sock, dict(request, t="op"))
        while True:
            frame = proto.recv_frame(sock)
            if frame is None:
                raise ManagementClientError("the supervisor closed the connection")
            header, _ = frame
            if header["t"] == "progress":
                if on_progress:
                    on_progress(header["msg"])
                continue
            if not header.get("ok"):
                raise ManagementClientError(header.get("error", "request failed"))
            return header.get("result") or {}
    finally:
        sock.close()


def _mgmt(args, request: dict) -> int:
    try:
        result = management_request(Path(args.data_dir), request, on_progress=lambda m: print(f"  {m}", file=sys.stderr))
    except ManagementClientError as exc:
        print(f"hoshiko: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


def cmd_deploy(args) -> int:
    return _mgmt(args, {
        "op": "deploy",
        "project": str(Path(args.project).resolve()),
        "find_links": [str(Path(f).resolve()) if os.path.exists(f) else f for f in args.find_links],
        "no_index": args.no_index,
        "index_url": args.index_url,
        "python": args.python,
    })


def cmd_status(args) -> int:
    return _mgmt(args, {"op": "status"})


def cmd_health(args) -> int:
    try:
        result = management_request(Path(args.data_dir), {"op": "health"})
    except ManagementClientError as exc:
        print(f"hoshiko: {exc}", file=sys.stderr)
        return 1
    ok = result["live"] if args.check == "live" else result["ready"]
    print(json.dumps(result))
    return 0 if ok else 1


def _confirm(args, what: str) -> bool:
    if args.yes:
        return True
    if not sys.stdin.isatty():
        return False
    answer = input(f"Overwrite the existing state of {what}? [y/N] ")
    return answer.strip().lower() in ("y", "yes")


def cmd_backup(args) -> int:
    if args.database:
        req = {"op": "backup_database", "database": args.database}
    else:
        if not (args.namespace and args.name is not None):
            print("hoshiko backup: give --database, or --namespace and --name", file=sys.stderr)
            return 2
        req = {"op": "backup_object", "namespace": args.namespace, "name": args.name}
    req.update(app=args.app, dest=str(Path(args.output).resolve()), overwrite=args.force)
    return _mgmt(args, req)


def cmd_restore(args) -> int:
    src = str(Path(args.input).resolve())
    if args.database:
        req = {"op": "restore_database", "database": args.database, "src": src}
        what = f"database {args.database!r}"
    else:
        if not (args.namespace and args.name is not None):
            print("hoshiko restore: give --database, or --namespace and --name", file=sys.stderr)
            return 2
        req = {"op": "restore_object", "namespace": args.namespace, "name": args.name, "src": src}
        what = f"object {args.namespace}/{args.name!r}"
    req.update(app=args.app, overwrite=False)
    try:
        return_code = None
        try:
            result = management_request(Path(args.data_dir), req)
        except ManagementClientError as exc:
            if "already has state" not in str(exc):
                raise
            if not _confirm(args, what):
                print(f"hoshiko: {exc}", file=sys.stderr)
                return 1
            req["overwrite"] = True
            result = management_request(Path(args.data_dir), req)
        print(json.dumps(result, indent=2))
        return return_code or 0
    except ManagementClientError as exc:
        print(f"hoshiko: {exc}", file=sys.stderr)
        return 1


# ---------------------------------------------------------------- project scaffolding

_MINIMAL_WORKER = """name = "{name}"
entrypoint = "app:fetch"
python = "3.13"

[vars]
GREETING = "Hello from Hoshiko"

[durable_objects.COUNTERS]
class = "app:Counter"
namespace_id = "{name}-counters-v1"
"""

_MINIMAL_APP = '''from hoshiko import DurableObject, Request, Response


async def fetch(request: Request, env) -> Response:
    parts = request.path.strip("/").split("/")
    if parts == [""]:
        return Response.text(env.GREETING)
    if len(parts) == 2 and parts[0] == "counters" and parts[1]:
        return await env.COUNTERS.get_by_name(parts[1]).fetch(request)
    return Response.text("Not found", status=404)


class Counter(DurableObject):
    def fetch(self, request: Request) -> Response:
        db = self.ctx.sql
        db.execute("CREATE TABLE IF NOT EXISTS counter (id INTEGER PRIMARY KEY CHECK (id = 1), value INTEGER NOT NULL)")
        if request.method == "POST":
            db.execute("INSERT INTO counter VALUES (1, 1) ON CONFLICT (id) DO UPDATE SET value = value + 1")
        row = db.execute("SELECT value FROM counter").fetchone()
        return Response.json({"value": row[0] if row else 0})
'''

_MINIMAL_LOCK = """# Hash-locked dependencies for `hoshiko deploy` (none yet). Generate it from requirements.txt, for example:
#   uv pip compile requirements.txt --universal --generate-hashes -o requirements.lock
"""


def cmd_new(args) -> int:
    if args.template == "kitsune":
        try:
            from kitsune.console.installer import create_project
        except ImportError:
            print("the kitsune template needs Kitsune: pip install kitsune-framework "
                  "(or use --template minimal)", file=sys.stderr)
            return 1
        try:
            target = create_project(args.name, Path(args.directory) if args.directory else None, hoshiko=True)
        except ValueError as exc:
            print(f"hoshiko new: {exc}", file=sys.stderr)
            return 1
    else:
        import tomllib

        from ._manifest import ManifestError, _validate

        target = (Path(args.directory) if args.directory else Path.cwd()) / args.name
        if target.exists() and any(target.iterdir()):
            print(f"hoshiko new: {target} is not empty", file=sys.stderr)
            return 1
        try:
            _validate(tomllib.loads(_MINIMAL_WORKER.format(name=args.name)), source="worker.toml")
        except ManifestError as exc:
            print(f"hoshiko new: {exc}", file=sys.stderr)
            return 1
        target.mkdir(parents=True, exist_ok=True)
        (target / "worker.toml").write_text(_MINIMAL_WORKER.format(name=args.name))
        (target / "app.py").write_text(_MINIMAL_APP)
        (target / "requirements.txt").write_text("")
        (target / "requirements.lock").write_text(_MINIMAL_LOCK)
    print(f"created {target}\n\n  cd {target}\n  hoshiko dev\n")
    return 0


# ---------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="hoshiko", description="Native Python workers with SQLite Durable Objects")
    p.add_argument("--version", action="version", version=f"hoshiko {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    new = sub.add_parser("new", help="create a project (a Kitsune application by default)")
    new.add_argument("name")
    new.add_argument("--template", choices=["kitsune", "minimal"], default="kitsune",
                     help="kitsune: a full Kitsune web application; minimal: a fetch handler and a Durable Object")
    new.add_argument("--directory", help="parent directory (default: the current directory)")
    new.set_defaults(func=cmd_new)

    dev = sub.add_parser("dev", help="serve the local project on loopback")
    dev.add_argument("project", nargs="?", default=".")
    dev.add_argument("--host", default="127.0.0.1")
    dev.add_argument("--port", type=int, default=8787)
    dev.add_argument("--data-dir", help=f"default: PROJECT/{DEFAULT_DEV_DIR}")
    _limit_args(dev)
    dev.set_defaults(func=cmd_dev)

    serve = sub.add_parser("serve", help="start or recover the supervisor")
    serve.add_argument("--data-dir", required=True)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8787)
    serve.add_argument("--python", default=sys.executable, help="CPython 3.13 used to build deployments")
    _limit_args(serve)
    serve.set_defaults(func=cmd_serve)

    deploy = sub.add_parser("deploy", help="build, validate and activate a deployment")
    deploy.add_argument("project", nargs="?", default=".")
    deploy.add_argument("--data-dir", required=True)
    deploy.add_argument("--find-links", action="append", default=[], help="extra wheel location for pip")
    deploy.add_argument("--no-index", action="store_true", help="do not use the package index")
    deploy.add_argument("--index-url")
    deploy.add_argument("--python", help="CPython 3.13 for the deployment's virtual environment")
    deploy.set_defaults(func=cmd_deploy)

    status = sub.add_parser("status", help="show the active deployment and pools")
    status.add_argument("--data-dir", required=True)
    status.set_defaults(func=cmd_status)

    health = sub.add_parser("health", help="liveness or readiness check (exit status)")
    health.add_argument("check", choices=["live", "ready"])
    health.add_argument("--data-dir", required=True)
    health.set_defaults(func=cmd_health)

    for name, help_text in (("backup", "write a consistent backup"), ("restore", "restore a backup")):
        c = sub.add_parser(name, help=help_text)
        c.add_argument("--data-dir", required=True)
        c.add_argument("--app", help="application name or ID (checked against the active deployment)")
        c.add_argument("--namespace", help="object binding name or namespace ID")
        c.add_argument("--name", help="object name")
        c.add_argument("--database", help="database binding name or database ID")
        if name == "backup":
            c.add_argument("--output", "-o", required=True)
            c.add_argument("--force", action="store_true", help="overwrite the output file")
            c.set_defaults(func=cmd_backup)
        else:
            c.add_argument("--input", "-i", required=True)
            c.add_argument("--yes", action="store_true", help="confirm overwriting existing state")
            c.set_defaults(func=cmd_restore)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
