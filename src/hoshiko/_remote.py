"""Client for a remote Hoshiko admin server (``--remote URL``)."""

from __future__ import annotations

import http.client
import io
import json
import os
import ssl
import sys
import tarfile
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from ._build import _SKIP_DIRS

# Files that hold local-only secrets never leave the developer's machine.
_PRIVATE_FILES = {".dev.vars", ".env"}


class RemoteError(RuntimeError):
    pass


def pack_project(project: Path) -> tuple[bytes, int]:
    """Return a .tar.gz of the project (as `hoshiko deploy` would copy it) and its file count."""
    project = Path(project).resolve()
    buf = io.BytesIO()
    count = 0
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tf:
        for root, dirs, files in os.walk(project):
            dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS and not d.startswith(".")
                             and not os.path.islink(os.path.join(root, d)))
            for name in sorted(files):
                path = Path(root, name)
                if name in _PRIVATE_FILES or name.endswith((".pyc", ".pyo")) or path.is_symlink():
                    continue
                rel = path.relative_to(project).as_posix()
                info = tf.gettarinfo(str(path), arcname=rel)
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                info.mode = 0o644
                with open(path, "rb") as fh:
                    tf.addfile(info, fh)
                count += 1
    return buf.getvalue(), count


class Remote:
    def __init__(self, url: str, token: str | None, cacert: str | None = None, timeout: float = 600):
        parts = urlsplit(url.rstrip("/"))
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise RemoteError(f"--remote must be an http:// or https:// URL, not {url!r}")
        if not token:
            raise RemoteError("a remote server needs an access token: pass --token or set HOSHIKO_TOKEN "
                              "(create one on the server with `hoshiko token create NAME`)")
        self.scheme = parts.scheme
        self.host = parts.hostname
        self.port = parts.port
        self.token = token
        self.timeout = timeout
        self.context = ssl.create_default_context(cafile=cacert) if parts.scheme == "https" else None

    def _connection(self) -> http.client.HTTPConnection:
        if self.scheme == "https":
            return http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout, context=self.context)
        return http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)

    def _send(self, method: str, path: str, *, query: dict | None = None, body: bytes | None = None,
              content_type: str = "application/json"):
        q = {k: v for k, v in (query or {}).items() if v is not None}
        target = path + (f"?{urlencode(q)}" if q else "")
        conn = self._connection()
        headers = {"authorization": f"Bearer {self.token}", "accept": "application/json"}
        if body is not None:
            headers["content-type"] = content_type
        try:
            conn.request(method, target, body=body, headers=headers)
            resp = conn.getresponse()
        except ssl.SSLError as exc:
            conn.close()
            raise RemoteError(f"TLS failed: {exc} (for a self-signed certificate pass --cacert)") from None
        except OSError as exc:
            conn.close()
            raise RemoteError(f"cannot reach {self.scheme}://{self.host}:{self.port or ''}: {exc}") from None
        if resp.status != 200:
            data = resp.read()
            conn.close()
            try:
                message = json.loads(data)["error"]
            except (ValueError, KeyError, TypeError):
                message = data.decode(errors="replace").strip() or resp.reason
            raise RemoteError(f"{message} (HTTP {resp.status})")
        return conn, resp

    def call(self, method: str, path: str, *, query: dict | None = None, payload: dict | None = None) -> dict:
        body = json.dumps(payload).encode() if payload is not None else None
        conn, resp = self._send(method, path, query=query, body=body)
        try:
            return json.loads(resp.read())
        finally:
            conn.close()

    def stream(self, method: str, path: str, *, query: dict | None = None, body: bytes | None = None,
               content_type: str = "application/json"):
        conn, resp = self._send(method, path, query=query, body=body, content_type=content_type)
        try:
            for line in resp:
                if line.strip():
                    yield json.loads(line)
        finally:
            conn.close()

    # ------------------------------------------------------------ operations

    def request(self, request: dict, on_progress=None) -> dict:
        """Run a management-socket style request against the admin API."""
        op = request["op"]
        app = request.get("app")
        if op=='developer_manage':
            return self.call('POST','/api/platform/developer',payload={k:v for k,v in request.items() if k!='op'})
        if op=='release_manage':
            return self.call('POST','/api/platform/releases',payload={k:v for k,v in request.items() if k!='op'})
        if op in ('catalog_manage','resource_explore'):
            feature='catalog' if op=='catalog_manage' else 'explorer'
            return self.call('POST','/api/platform/'+feature,payload={k:v for k,v in request.items() if k!='op'})
        if op == "job_poll":
            return self.call("GET", "/api/jobs/"+str(request.get("id","")),query={"after":request.get("after",0)})
        if op == "configuration_get":
            return self.call("GET", "/api/configuration", query={"app":app})
        if op == "status":
            return self.call("GET", "/api/status")
        if op == "deploy":
            return self.deploy(Path(request["project"]), request.get("index_url"), on_progress)
        if op == "rollback":
            return self.call("POST", "/api/rollback", payload={"app": app, "version": request.get("version")})
        if op == "trigger_scheduled":
            return self.call("POST", "/api/trigger", payload={"app": app, "cron": request.get("cron")})
        if op == "db_execute":
            return self.call("POST", "/api/d1", payload={"app": app, "database": request["database"],
                                                         "sql": request["sql"]})
        if op == "secret_list":
            return self.call("GET", "/api/secrets", query={"app": app})
        if op == "secret_put":
            return self.call("PUT", "/api/secrets", payload={"app": app, "name": request["name"],
                                                             "value": request["value"]})
        if op == "secret_delete":
            return self.call("DELETE", "/api/secrets", query={"app": app, "name": request["name"]})
        raise RemoteError(f"`{op}` is not available on a remote server; run it on the server itself")

    def deploy(self, project: Path, index_url: str | None, on_progress=None) -> dict:
        data, count = pack_project(project)
        if on_progress:
            on_progress(f"uploading {count} files ({len(data) / 1024:.0f} KiB)")
        final = None
        for item in self.stream("POST", "/api/deploy", query={"index_url": index_url}, body=data,
                                content_type="application/gzip"):
            if item.get("t") == "progress":
                if on_progress:
                    on_progress(item["msg"])
            elif item.get("t") == "result":
                final = item
        if final is None:
            raise RemoteError("the server closed the connection before the deploy finished; "
                              "check `hoshiko status --remote ...`")
        if not final.get("ok"):
            raise RemoteError(final.get("error") or "deploy failed")
        return final["result"]

    def tail(self, app: str | None):
        for item in self.stream("GET", "/api/logs", query={"app": app}):
            if item.get("t") == "ready":
                print("hoshiko: tailing logs (Ctrl-C to stop)", file=sys.stderr, flush=True)
            elif item.get("t") == "log":
                yield item["entry"]
