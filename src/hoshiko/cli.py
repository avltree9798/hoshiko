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


def _routing_options() -> dict:
    # Server configuration only: never load this file into application environments.
    from ._supervisor import read_dev_vars
    from ._routing import validate_base_domain, validate_public_url
    values = read_dev_vars(Path.cwd() / ".env")
    domain = validate_base_domain(os.environ.get("HOSHIKO_BASE_DOMAIN", values.get("HOSHIKO_BASE_DOMAIN", "localhost")))
    public_url = os.environ.get("HOSHIKO_PUBLIC_URL", values.get("HOSHIKO_PUBLIC_URL")) or None
    return {"base_domain": domain, "public_url": validate_public_url(public_url, domain)}


def cmd_config(args) -> int:
    from ._remote import RemoteError
    from ._manifest import load_manifest, manifest_path
    try:
        project=Path(args.project).resolve()
        local=load_manifest(project)
        remote=_request(args,{"op":"configuration_get","app":args.app or local.name})
        equal=local.to_dict()==remote["configuration"]
        changes=[key for key in sorted(set(local.to_dict())|set(remote["configuration"])) if local.to_dict().get(key)!=remote["configuration"].get(key)]
        if args.action=="diff":
            result={"equal":equal,"version":remote["version"],"changed_sections":changes}
            print(json.dumps(result,indent=2) if args.json else "Configuration is in sync." if equal else "Different sections: "+", ".join(changes))
            return 0 if equal else 1
        target=Path(args.output).resolve() if args.output else manifest_path(project)
        if target.exists() and not args.force:
            if target==manifest_path(project) and equal:
                print("Configuration is already in sync.")
                return 0
            raise ValueError(f"{target} exists; use --force to replace it")
        target.parent.mkdir(parents=True,exist_ok=True)
        temp=target.with_name(target.name+".tmp")
        temp.write_text(remote["toml"],encoding="utf-8")
        os.replace(temp,target)
        print(f"Pulled version {remote['version']} configuration to {target}")
        return 0
    except (OSError,ValueError,ManagementClientError,RemoteError) as exc:
        print(f"hoshiko config: {exc}",file=sys.stderr)
        return 2


def cmd_dev(args) -> int:
    from ._supervisor import ServeOptions, run_supervisor
    from ._manifest import ManifestError
    try:
        routing = _routing_options()
    except (ValueError, ManifestError) as exc:
        print(f"hoshiko: {exc}", file=sys.stderr)
        return 2

    try:
        if not ipaddress.ip_address(args.host).is_loopback:
            print("hoshiko dev only listens on loopback addresses", file=sys.stderr)
            return 2
    except ValueError:
        if args.host != "localhost":
            print("hoshiko dev only listens on loopback addresses", file=sys.stderr)
            return 2
    projects = [Path(p).resolve() for p in (args.project or ["."])]
    if len(set(projects)) != len(projects):
        print("hoshiko dev: a project is listed twice", file=sys.stderr)
        return 2
    data_dir = Path(args.data_dir) if args.data_dir else projects[0] / DEFAULT_DEV_DIR
    return run_supervisor(
        ServeOptions(data_dir=data_dir, **routing, host=args.host, port=args.port, limits=_limits(args),
                     dev_projects=projects, reload=not args.no_reload, on_ready=_print_ready)
    )


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _parse_admin(value: str) -> tuple[str, int]:
    host, sep, port = value.rpartition(":")
    if not sep:
        host, port = "127.0.0.1", value
    host = host.strip("[]") or "127.0.0.1"
    if not port.isdigit() or int(port) > 65535:
        raise ValueError(f"--admin takes [HOST:]PORT, not {value!r}")
    return host, int(port)


def _print_admin_ready(url: str) -> None:
    print(f"hoshiko: admin dashboard on {url}", flush=True)


def cmd_serve(args) -> int:
    from ._supervisor import ServeOptions, run_supervisor
    from ._manifest import ManifestError
    try:
        routing = _routing_options()
    except (ValueError, ManifestError) as exc:
        print(f"hoshiko: {exc}", file=sys.stderr)
        return 2

    admin_host, admin_port, admin_ssl = None, 0, None
    if args.admin:
        try:
            admin_host, admin_port = _parse_admin(args.admin)
        except ValueError as exc:
            print(f"hoshiko serve: {exc}", file=sys.stderr)
            return 2
        if bool(args.admin_tls_cert) != bool(args.admin_tls_key):
            print("hoshiko serve: give both --admin-tls-cert and --admin-tls-key", file=sys.stderr)
            return 2
        if args.admin_tls_cert:
            import ssl

            admin_ssl = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            admin_ssl.minimum_version = ssl.TLSVersion.TLSv1_2
            try:
                admin_ssl.load_cert_chain(args.admin_tls_cert, args.admin_tls_key)
            except (OSError, ssl.SSLError) as exc:
                print(f"hoshiko serve: cannot load the admin TLS certificate: {exc}", file=sys.stderr)
                return 2
        elif not _is_loopback(admin_host) and not args.admin_allow_plain_http:
            print(
                f"hoshiko serve: the admin server would listen on {admin_host} without TLS, so access tokens "
                "and secrets would cross the network unencrypted. Give --admin-tls-cert and --admin-tls-key, "
                "put it behind an HTTPS reverse proxy on 127.0.0.1, or (inside a container whose port is "
                "published only on loopback) pass --admin-allow-plain-http.",
                file=sys.stderr,
            )
            return 2
    return run_supervisor(
        ServeOptions(data_dir=Path(args.data_dir), **routing, host=args.host, port=args.port, limits=_limits(args),
                     python=args.python, on_ready=_print_ready, admin_host=admin_host, admin_port=admin_port,
                     admin_ssl=admin_ssl, admin_max_upload=args.admin_max_upload * 1024 * 1024,
                     on_admin_ready=_print_admin_ready)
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
        raise ManagementClientError(
            f"no Hoshiko server is running for {data_dir}. Start one first with "
            f"`hoshiko serve --data-dir {data_dir}` (in another terminal or as a service), "
            "then run this command again. For local development, `hoshiko dev` in the "
            "project folder needs no server."
        ) from None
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


def _remote(args):
    from ._remote import Remote

    return Remote(args.remote, args.token or os.environ.get("HOSHIKO_TOKEN"),
                  cacert=args.cacert or os.environ.get("HOSHIKO_CACERT"))


def _request(args, request: dict, on_progress=None) -> dict:
    """Send a request to the local management socket, or to the admin server given by --remote."""
    from ._remote import RemoteError

    if getattr(args, "remote", None):
        try:
            return _remote(args).request(request, on_progress)
        except RemoteError as exc:
            raise ManagementClientError(str(exc)) from None
    if not args.data_dir:
        raise ManagementClientError("give --data-dir (a server on this machine) or --remote URL")
    return management_request(Path(args.data_dir), request, on_progress=on_progress)


def _mgmt(args, request: dict) -> int:
    try:
        result = _request(args, request, on_progress=lambda m: print(f"  {m}", file=sys.stderr))
    except ManagementClientError as exc:
        print(f"hoshiko: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


def cmd_deploy(args) -> int:
    if args.remote and (args.find_links or args.no_index or args.python):
        print("hoshiko deploy: --find-links, --no-index and --python apply to local servers only; the remote "
              "server builds with its own Python and package index", file=sys.stderr)
        return 2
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


def cmd_trigger(args) -> int:
    return _mgmt(args, {"op": "trigger_scheduled", "app": args.app, "cron": args.cron})


def cmd_d1_execute(args) -> int:
    if (args.command is None) == (args.file is None):
        print("hoshiko d1 execute: give exactly one of --command and --file", file=sys.stderr)
        return 2
    sql = args.command if args.command is not None else Path(args.file).read_text()
    try:
        result = _request(args, {"op": "db_execute", "app": args.app, "database": args.database, "sql": sql})
    except ManagementClientError as exc:
        print(f"hoshiko: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result["results"], indent=2))
        return 0
    for res in result["results"]:
        if res["columns"]:
            _print_table(res["columns"], res["rows"])
        else:
            print(f"{res['changes']} row(s) changed")
    return 0


def _cell(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, dict):
        return json.dumps(value)
    return str(value)


def _print_table(columns: list[str], rows: list[dict]) -> None:
    cells = [[_cell(r.get(c)) for c in columns] for r in rows]
    widths = [max([len(c)] + [len(row[i]) for row in cells]) for i, c in enumerate(columns)]
    line = "+".join("-" * (w + 2) for w in widths)
    print("+" + line + "+")
    print("| " + " | ".join(c.ljust(w) for c, w in zip(columns, widths)) + " |")
    print("+" + line + "+")
    for row in cells:
        print("| " + " | ".join(v.ljust(w) for v, w in zip(row, widths)) + " |")
    print("+" + line + "+")
    print(f"{len(rows)} row(s)")


def _keep_entry(args, entry: dict, search: str | None) -> bool:
    if args.status and str(entry.get("status", "")) != args.status and not (
            args.status == "error" and entry.get("level") in ("error", "critical")):
        return False
    return not (search and search not in json.dumps(entry).lower())


def _tail_remote(args, search: str | None) -> int:
    from ._remote import RemoteError

    try:
        for entry in _remote(args).tail(args.app):
            if _keep_entry(args, entry, search):
                print(json.dumps(entry) if args.json else _format_entry(entry), flush=True)
    except RemoteError as exc:
        print(f"hoshiko: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


def cmd_tail(args) -> int:
    search = args.search.lower() if args.search else None
    if args.remote:
        return _tail_remote(args, search)
    try:
        sock = _connect(Path(args.data_dir))
    except ManagementClientError as exc:
        print(f"hoshiko: {exc}", file=sys.stderr)
        return 1
    try:
        proto.send_frame(sock, {"t": "op", "op": "tail", "app": args.app})
        while True:
            frame = proto.recv_frame(sock)
            if frame is None:
                return 0
            header, _ = frame
            if header["t"] == "reply":
                if not header.get("ok"):
                    print(f"hoshiko: {header.get('error')}", file=sys.stderr)
                    return 1
                print("hoshiko: tailing logs (Ctrl-C to stop)", file=sys.stderr, flush=True)
                continue
            entry = header["entry"]
            if not _keep_entry(args, entry, search):
                continue
            print(json.dumps(entry) if args.json else _format_entry(entry), flush=True)
    except KeyboardInterrupt:
        return 0
    finally:
        sock.close()


def _format_entry(entry: dict) -> str:
    skip = {"ts", "level", "proc", "logger", "msg"}
    extra = " ".join(f"{k}={v}" for k, v in entry.items() if k not in skip and k != "traceback")
    line = f"{entry.get('ts', '')} {entry.get('level', '').upper():5} {entry.get('proc', '')} {entry.get('msg', '')}"
    if extra:
        line += f" {extra}"
    if entry.get("traceback"):
        line += "\n" + entry["traceback"].rstrip()
    return line


def cmd_secret(args) -> int:
    if args.action == "list":
        return _mgmt(args, {"op": "secret_list", "app": args.app})
    if args.action == "delete":
        return _mgmt(args, {"op": "secret_delete", "app": args.app, "name": args.name})
    if sys.stdin.isatty():
        import getpass

        value = getpass.getpass(f"Value for {args.name}: ")
    else:
        value = sys.stdin.read()
        if value.endswith("\n"):
            value = value[:-1]
    return _mgmt(args, {"op": "secret_put", "app": args.app, "name": args.name, "value": value})


def cmd_rollback(args) -> int:
    return _mgmt(args, {"op": "rollback", "app": args.app, "version": args.version})


def cmd_console_setup(args) -> int:
    try:
        result = management_request(Path(args.data_dir), {"op": "console_setup_issue"})
    except ManagementClientError as exc:
        print(f"hoshiko: {exc}", file=sys.stderr)
        return 1
    print(result["code"])
    print("hoshiko: enter this code on the dashboard's registration page within 15 minutes.", file=sys.stderr)
    return 0


def cmd_token(args) -> int:
    if args.action == "list":
        return _mgmt(args, {"op": "token_list"})
    if args.action == "revoke":
        return _mgmt(args, {"op": "token_revoke", "name": args.name})
    try:
        result = management_request(Path(args.data_dir), {"op": "token_create", "name": args.name})
    except ManagementClientError as exc:
        print(f"hoshiko: {exc}", file=sys.stderr)
        return 1
    print(result["token"])
    print(f"hoshiko: created token {result['name']!r}. It is shown only once; store it like a password. "
          "Anyone holding it can deploy code to this server.", file=sys.stderr)
    return 0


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

_MINIMAL_MANIFEST = """name = "{name}"
entrypoint = "app:fetch"
python = "3.13"

[vars]
GREETING = "Hello from Hoshiko"

# A kura (蔵): one SQLite-backed counter per name.
[kura.COUNTERS]
class = "app:Counter"
namespace_id = "{name}-counters-v1"
"""

_MINIMAL_APP = '''from hoshiko import Kura, Request, Response


async def fetch(request: Request, env) -> Response:
    parts = request.path.strip("/").split("/")
    if parts == [""]:
        return Response.text(env.GREETING)
    if len(parts) == 2 and parts[0] == "counters" and parts[1]:
        return await env.COUNTERS.get_by_name(parts[1]).fetch(request)
    return Response.text("Not found", status=404)


class Counter(Kura):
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
        from ._console_host import old_kitsune

        if problem := old_kitsune():
            print(f"hoshiko new: {problem}", file=sys.stderr)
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
            _validate(tomllib.loads(_MINIMAL_MANIFEST.format(name=args.name)), source="hoshi.toml")
        except ManifestError as exc:
            print(f"hoshiko new: {exc}", file=sys.stderr)
            return 1
        target.mkdir(parents=True, exist_ok=True)
        (target / "hoshi.toml").write_text(_MINIMAL_MANIFEST.format(name=args.name))
        (target / "app.py").write_text(_MINIMAL_APP)
        (target / "requirements.txt").write_text("")
        (target / "requirements.lock").write_text(_MINIMAL_LOCK)
    print(f"created {target}\n\n  cd {target}\n  hoshiko dev\n")
    return 0


# ---------------------------------------------------------------- parser


def _remote_args(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("remote server")
    g.add_argument("--remote", default=os.environ.get("HOSHIKO_REMOTE"), metavar="URL",
                   help="admin URL of a remote server, e.g. https://host:8788 (env: HOSHIKO_REMOTE)")
    g.add_argument("--token", help="access token for --remote (env: HOSHIKO_TOKEN, preferred)")
    g.add_argument("--cacert", help="CA certificate that signs the remote server's (env: HOSHIKO_CACERT)")


def cmd_resources(args) -> int:
    action=args.action
    fields={key:getattr(args,key) for key in ('id','kind','name','principal','mode','app','binding','version','cursor','limit','search') if hasattr(args,key) and getattr(args,key) is not None}
    if action=='revoke': action='grant';fields['mode']=None
    if action=='retire' and not args.yes:
        print('hoshiko: pass --yes to retire this resource identity (stored data is retained)',file=sys.stderr)
        return 2
    request=dict(op='catalog_manage',action=action,**fields)
    if action not in ('bind','detach'): return _mgmt(args,request)
    import time
    try:
        result=_request(args,request);after=0;deadline=time.monotonic()+600
        while True:
            job=_request(args,{'op':'job_poll','id':result['job'],'after':after})
            for line in job['messages']:print('  '+line,file=sys.stderr)
            after=job['count']
            if job['done']:
                if not job['ok']:raise ManagementClientError(job.get('error') or 'binding deployment failed')
                print(json.dumps(job['result'],indent=2));return 0
            if time.monotonic()>deadline:raise ManagementClientError('deployment is still running; inspect job '+result['job'])
            time.sleep(.25)
    except ManagementClientError as exc:
        print('hoshiko: '+str(exc),file=sys.stderr);return 1


def cmd_releases(args) -> int:
    fields={key:getattr(args,key) for key in ('app','id','name','notes','commit','request_key','expected_version','cursor','limit') if hasattr(args,key) and getattr(args,key) is not None}
    if args.action=='create':fields['checks']=[dict(path=args.check_path,status=args.check_status)]
    request=dict(op='release_manage',action=args.action,**fields)
    if args.action in ('list','get','create'):return _mgmt(args,request)
    import time
    try:
        result=_request(args,request);after=0;deadline=time.monotonic()+600
        while True:
            job=_request(args,dict(op='job_poll',id=result['job'],after=after))
            for line in job['messages']:print('  '+line,file=sys.stderr)
            after=job['count']
            if job['done']:
                if not job['ok']:raise ManagementClientError(job.get('error') or 'release operation failed')
                print(json.dumps(job['result'],indent=2));return 0
            if time.monotonic()>deadline:raise ManagementClientError('operation is still running; inspect release '+args.id)
            time.sleep(.25)
    except ManagementClientError as exc:
        print('hoshiko: '+str(exc),file=sys.stderr);return 1


def cmd_developer(args) -> int:
    import time
    keys=('id','snapshot_id','plan_id','name','target_app','source_release','expected_version','repository','branch','project_dir','enable_previews','require_tests','commit','pull_request','delivery_id','interval_hours','retain','confirmation','state','cursor','limit')
    fields={key:getattr(args,key) for key in keys if hasattr(args,key) and getattr(args,key) is not None}
    request=dict(op='developer_manage',app=args.app,feature=args.feature,action=args.action.replace('-','_'),**fields)
    try:
        if args.feature=='git' and args.action=='deliver' and 'expected_version' not in fields:
            snapshot=_request(args,{'op':'status'})
            request['expected_version']=next(app['version'] for app in snapshot['apps'] if app['name']==args.app)
        result=_request(args,request)
        if result.get('completed'):
            if result.get('status')=='failed':raise ManagementClientError(result.get('error') or 'previous operation failed')
            result=result.get('result') or result
        elif result.get('job'):
            after=0;deadline=time.monotonic()+1200
            while True:
                job=_request(args,dict(op='job_poll',id=result['job'],after=after))
                for line in job['messages']:print('  '+line,file=sys.stderr)
                after=job['count']
                if job['done']:
                    if not job['ok']:raise ManagementClientError(job.get('error') or 'operation failed')
                    result=job['result'];break
                if time.monotonic()>deadline:raise ManagementClientError('operation still running; inspect its job in the console')
                time.sleep(.25)
        if isinstance(result,dict) and 'content' in result:
            if getattr(args,'output',None):
                with Path(args.output).open('w' if args.force else 'x',encoding='utf-8') as stream:stream.write(result['content'])
                print('Wrote '+args.output)
            else:print(result['content'])
        else:print(json.dumps(result,indent=2))
        return 0
    except (ManagementClientError,OSError,ValueError,StopIteration) as exc:
        print('hoshiko: '+(str(exc) or 'application unavailable'),file=sys.stderr);return 1


def cmd_test(args) -> int:
    from ._testkit import run_project
    try:
        spec=json.loads(Path(args.spec).read_text()) if args.spec else None
        result=run_project(args.project,spec);print(json.dumps(result,indent=2));return 1 if result['failed'] else 0
    except (ValueError,OSError,RuntimeError) as exc:
        print('hoshiko: '+str(exc),file=sys.stderr);return 1


def cmd_tooling(args) -> int:
    from ._tooling import artifact
    from ._manifest import load_manifest
    try:
        manifest=load_manifest(Path(args.project)) if args.kind=='bindings' else None
        result=artifact(args.kind,manifest,args.shell if args.kind=='completion' else args.language)
        if args.output=='-':print(result['content']);return 0
        target=Path(args.output)
        with target.open('w' if args.force else 'x',encoding='utf-8') as stream:stream.write(result['content'])
        print('Wrote '+str(target));return 0
    except (ValueError,OSError) as exc:
        print('hoshiko: '+str(exc),file=sys.stderr);return 1


def cmd_mcp(args) -> int:
    from ._mcp import serve
    return serve(lambda request:_request(args,request),args.allow_writes)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="hoshiko", description="Hoshiko: run hoshi (Python apps) with SQLite-backed kura on native CPython")
    p.add_argument("--version", action="version", version=f"hoshiko {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    for command,feature,actions in (
        ('ci','git',('list','get','configure','disconnect','deliver','workflow')),
        ('environments','environments',('list','get','set','remove','plan','build','verify','promote')),
        ('snapshots','snapshots',('list','get','create','delete','schedule','restore-copy','prepare-restore','restore')),
        ('traces','traces',('list','get')),('errors','errors',('list','get','resolve','reopen'))):
        group=sub.add_parser(command,help=command+' developer operations')
        operations=group.add_subparsers(dest='action',required=True)
        for action in actions:
            parser=operations.add_parser(action);parser.add_argument('--app',required=feature!='snapshots');parser.add_argument('--data-dir',default='.hoshiko');_remote_args(parser)
            parser.set_defaults(func=cmd_developer,feature=feature)
            if feature=='git':
                if action=='get':parser.add_argument('--id',required=True)
                if action=='configure':
                    parser.add_argument('--repository',required=True);parser.add_argument('--branch',default='main');parser.add_argument('--project-dir',default='.')
                    parser.add_argument('--enable-previews',action='store_true');parser.add_argument('--require-tests',action='store_true')
                if action=='deliver':
                    parser.add_argument('--commit',required=True);parser.add_argument('--branch');parser.add_argument('--pull-request',type=int);parser.add_argument('--delivery-id');parser.add_argument('--expected-version',type=int)
                if action=='workflow':parser.add_argument('--output');parser.add_argument('--force',action='store_true')
            elif feature=='environments':
                if action in ('get','build','verify','promote'):parser.add_argument('--id',required=True)
                if action in ('set','remove','plan'):parser.add_argument('--name',required=True)
                if action=='set':parser.add_argument('--target-app',required=True)
                if action=='plan':parser.add_argument('--source-release',required=True)
                if action in ('plan','promote'):parser.add_argument('--expected-version',required=True,type=int)
            elif feature=='snapshots':
                if action in ('list','create','schedule'):parser.add_argument('--id',required=True)
                if action in ('get','delete','restore-copy','prepare-restore'):parser.add_argument('--snapshot-id',required=True)
                if action=='restore-copy':parser.add_argument('--name',required=True)
                if action=='restore':parser.add_argument('--plan-id',required=True);parser.add_argument('--confirmation',required=True)
                if action=='schedule':parser.add_argument('--interval-hours',type=int);parser.add_argument('--retain',type=int,default=7)
            else:
                if action!='list':parser.add_argument('--id',required=True)
                if feature=='errors' and action=='list':parser.add_argument('--state',choices=('open','resolved','all'),default='open')
                if action=='list':parser.add_argument('--limit',type=int,default=50);parser.add_argument('--cursor')

    tests=sub.add_parser('test',help='run HTTP assertions and seeded resources in a disposable runtime')
    tests.add_argument('project',nargs='?',default='.');tests.add_argument('--spec');tests.set_defaults(func=cmd_test)

    tooling=sub.add_parser('tooling',help='generate API contracts, typed clients, binding stubs and completions')
    tooling.add_argument('kind',choices=('openapi','client','bindings','completion'))
    tooling.add_argument('--language',choices=('python','typescript'),default='python')
    tooling.add_argument('--shell',choices=('bash','zsh'),default='bash');tooling.add_argument('--project',default='.')
    tooling.add_argument('--output',default='-');tooling.add_argument('--force',action='store_true');tooling.set_defaults(func=cmd_tooling)

    mcp=sub.add_parser('mcp',help='MCP stdio server (read-only unless --allow-writes)')
    mcp.add_argument('--data-dir',default='.hoshiko');_remote_args(mcp)
    mcp.add_argument('--allow-writes',action='store_true');mcp.set_defaults(func=cmd_mcp)

    releases=sub.add_parser('releases',help='named application builds, readiness checks, promotion and rollback')
    release_sub=releases.add_subparsers(dest='action',required=True)
    for action in ('list','get','create','build','verify','promote','rollback'):
        r=release_sub.add_parser(action)
        r.add_argument('--app',required=True);r.add_argument('--data-dir',default='.hoshiko');_remote_args(r)
        if action=='list':r.add_argument('--limit',type=int,default=30);r.add_argument('--cursor')
        elif action=='create':
            r.add_argument('--name',required=True);r.add_argument('--notes',default='');r.add_argument('--commit',default='')
            r.add_argument('--request-key');r.add_argument('--check-path',default='/health');r.add_argument('--check-status',type=int,default=200)
        else:r.add_argument('id')
        if action in ('promote','rollback'):r.add_argument('--expected-version',type=int,required=True)
        r.set_defaults(func=cmd_releases)

    resources=sub.add_parser('resources',help='independent databases, buckets, KV stores and queues')
    resource_sub=resources.add_subparsers(dest='action',required=True)
    for action in ('list','create','get','rename','grant','revoke','retire','bind','detach','migration_owner'):
        r=resource_sub.add_parser(action)
        r.add_argument('--data-dir',default='.hoshiko')
        _remote_args(r)
        if action=='list':
            r.add_argument('--kind',choices=('database','bucket','store','queue'))
            r.add_argument('--limit',type=int,default=100);r.add_argument('--cursor');r.add_argument('--search',default='')
        elif action=='create':
            r.add_argument('kind',choices=('database','bucket','store','queue'));r.add_argument('name')
        else:
            r.add_argument('id')
            if action=='rename': r.add_argument('name')
            if action in ('grant','revoke'):
                r.add_argument('principal')
                if action=='grant': r.add_argument('mode',choices=('read','write','attach','admin'))
            if action=='retire': r.add_argument('--yes',action='store_true')
            if action in ('bind','detach','migration_owner'): r.add_argument('--app',required=True)
            if action in ('bind','detach'):
                r.add_argument('--binding',required=True);r.add_argument('--version',required=True,type=int)
                if action=='bind': r.add_argument('--mode',choices=('read','write'),default='write')
        r.set_defaults(func=cmd_resources)

    new = sub.add_parser("new", help="create a project (a Kitsune application by default)")
    new.add_argument("name")
    new.add_argument("--template", choices=["kitsune", "minimal"], default="kitsune",
                     help="kitsune: a full Kitsune web application; minimal: a fetch handler and a kura")
    new.add_argument("--directory", help="parent directory (default: the current directory)")
    new.set_defaults(func=cmd_new)

    configuration=sub.add_parser("config",help="pull or compare deployed configuration")
    configuration_sub=configuration.add_subparsers(dest="action",required=True)
    for action in ("pull","diff"):
        parser=configuration_sub.add_parser(action)
        parser.add_argument("--project",default=".")
        parser.add_argument("--app")
        parser.add_argument("--data-dir",default=".hoshiko")
        parser.add_argument("--json",action="store_true")
        parser.add_argument("--output")
        parser.add_argument("--force",action="store_true")
        _remote_args(parser)
        parser.set_defaults(func=cmd_config)

    dev = sub.add_parser("dev", help="serve local projects on loopback, reloading on changes")
    dev.add_argument("project", nargs="*", help="project directories (default: the current directory)")
    dev.add_argument("--no-reload", action="store_true", help="do not restart when project files change")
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
    adm = serve.add_argument_group("admin dashboard and remote deploys")
    adm.add_argument("--admin", metavar="[HOST:]PORT",
                     help="serve the admin API and dashboard here (for example 127.0.0.1:8788)")
    adm.add_argument("--admin-tls-cert", help="PEM certificate chain for the admin server")
    adm.add_argument("--admin-tls-key", help="PEM private key for the admin server")
    adm.add_argument("--admin-max-upload", type=int, default=64, metavar="MIB",
                     help="largest project upload in MiB (default: 64)")
    adm.add_argument("--admin-allow-plain-http", action="store_true",
                     help="allow a non-loopback admin address without TLS (only behind a private port mapping)")
    _limit_args(serve)
    serve.set_defaults(func=cmd_serve)

    deploy = sub.add_parser("deploy", help="build, validate and activate a deployment")
    deploy.add_argument("project", nargs="?", default=".")
    deploy.add_argument("--data-dir", help="data directory of a server on this machine")
    _remote_args(deploy)
    deploy.add_argument("--find-links", action="append", default=[], help="extra wheel location for pip")
    deploy.add_argument("--no-index", action="store_true", help="do not use the package index")
    deploy.add_argument("--index-url")
    deploy.add_argument("--python", help="CPython 3.13 for the deployment's virtual environment")
    deploy.set_defaults(func=cmd_deploy)

    status = sub.add_parser("status", help="show the active deployment and pools")
    status.add_argument("--data-dir", help="data directory of a server on this machine")
    _remote_args(status)
    status.set_defaults(func=cmd_status)

    rollback = sub.add_parser("rollback", help="re-activate an earlier version of an application")
    rollback.add_argument("--version", type=int, help="version to activate (default: the one before the active one)")
    rollback.add_argument("--app", help="application name, when several are active")
    rollback.add_argument("--data-dir", help="data directory of a server on this machine")
    _remote_args(rollback)
    rollback.set_defaults(func=cmd_rollback)

    token = sub.add_parser("token", help="manage access tokens for the admin dashboard and remote deploys")
    token_sub = token.add_subparsers(dest="action", required=True)
    for action, help_text in (("create", "create a token and print it once"), ("list", "list token names"),
                              ("revoke", "revoke a token")):
        a = token_sub.add_parser(action, help=help_text)
        if action != "list":
            a.add_argument("name")
        a.add_argument("--data-dir", required=True)
        a.set_defaults(func=cmd_token, remote=None)

    console_setup = sub.add_parser("console-setup", help="issue a short-lived code to create the dashboard owner")
    console_setup.add_argument("--data-dir", required=True)
    console_setup.set_defaults(func=cmd_console_setup)

    health = sub.add_parser("health", help="liveness or readiness check (exit status)")
    health.add_argument("check", choices=["live", "ready"])
    health.add_argument("--data-dir", required=True)
    health.set_defaults(func=cmd_health)

    data_default = {"default": DEFAULT_DEV_DIR, "help": f"data directory (default: ./{DEFAULT_DEV_DIR})"}

    trigger = sub.add_parser("trigger", help="run a handler now (scheduled)")
    trigger.add_argument("event", choices=["scheduled"])
    trigger.add_argument("--cron", help="cron expression passed to the handler (default: the first one)")
    trigger.add_argument("--app", help="application name, when several are active")
    trigger.add_argument("--data-dir", **data_default)
    _remote_args(trigger)
    trigger.set_defaults(func=cmd_trigger)

    d1 = sub.add_parser("d1", help="shared SQLite databases")
    d1_sub = d1.add_subparsers(dest="d1_command", required=True)
    execute = d1_sub.add_parser("execute", help="run SQL against a database binding")
    execute.add_argument("database", help="database binding name or database ID")
    execute.add_argument("--command", help="SQL to run (several statements are allowed)")
    execute.add_argument("--file", help="file of SQL statements")
    execute.add_argument("--json", action="store_true", help="print results as JSON")
    execute.add_argument("--app", help="application name, when several are active")
    execute.add_argument("--data-dir", **data_default)
    _remote_args(execute)
    execute.set_defaults(func=cmd_d1_execute)

    tail = sub.add_parser("tail", help="stream live logs from the running server")
    tail.add_argument("--search", help="only entries containing this text")
    tail.add_argument("--status", help="only requests with this HTTP status (or 'error' for errors)")
    tail.add_argument("--json", action="store_true", help="print raw JSON log entries")
    tail.add_argument("--app", help="only entries for this application")
    tail.add_argument("--data-dir", **data_default)
    _remote_args(tail)
    tail.set_defaults(func=cmd_tail)

    secret = sub.add_parser("secret", help="manage application secrets (bound on env like vars; values are never shown back)")
    secret_sub = secret.add_subparsers(dest="action", required=True)
    for action, help_text in (("put", "set a secret (value from stdin or a prompt)"),
                              ("delete", "remove a secret"), ("list", "list secret names")):
        a = secret_sub.add_parser(action, help=help_text)
        if action != "list":
            a.add_argument("name")
        a.add_argument("--app", help="application name, when several are active")
        a.add_argument("--data-dir", **data_default)
        _remote_args(a)
        a.set_defaults(func=cmd_secret)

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
