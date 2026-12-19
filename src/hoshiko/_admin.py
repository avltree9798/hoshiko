"""The admin server: an authenticated HTTP API and web dashboard for one supervisor.

``hoshiko serve --admin HOST:PORT`` starts it next to the application
listener. Everything it does goes through the same operations as the local
management socket, so a remote ``hoshiko deploy --remote`` and the dashboard
build, validate and activate deployments exactly like a local deploy.

Security model:

* Every ``/api`` request needs an access token (``Authorization: Bearer``).
  Tokens are created on the server with ``hoshiko token create`` over the
  operator-only management socket. Only a SHA-256 digest is stored.
* A token is full control of the server: it can deploy code that runs as the
  server's user. Treat it like an SSH key.
* The server refuses to listen on a non-loopback address without TLS, so
  tokens and secret values never cross a network in clear text.
* The dashboard keeps its token in the tab's ``sessionStorage`` and sends it
  as a header, never as a cookie, so other sites cannot make requests with it
  (no CSRF). Responses forbid framing and inline scripts.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import html
import io
import json
import logging
import os
import secrets
import shutil
from contextvars import ContextVar
import stat
import tarfile
import time
import uuid
import zipfile
from email.utils import formatdate
from http import HTTPStatus
from importlib import resources
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from ._log import event
from ._log import subscribe as log_subscribe
from ._log import unsubscribe as log_unsubscribe
from ._manifest import LEGACY_MANIFEST_NAME, MANIFEST_NAME

_TOKEN_PRINCIPAL = ContextVar("admin_token_principal", default=None)

if TYPE_CHECKING:
    from ._supervisor import Supervisor

log = logging.getLogger("hoshiko.admin")

TOKEN_PREFIX = "hsk_"
DEFAULT_MAX_UPLOAD = 64 * 1024 * 1024
MAX_JSON_BODY = 3 * 1024 * 1024
MAX_HEADER_BYTES = 32 * 1024
MAX_UNPACKED_BYTES = 512 * 1024 * 1024
MAX_ARCHIVE_FILES = 20_000
FAILURE_WINDOW = 300.0
MAX_FAILURES = 20
READ_TIMEOUT = 30.0
BODY_TIMEOUT = 300.0
MAX_CONNECTIONS = 256
MAX_UPLOADS = 8


def _trusted_proxies() -> set[str]:
    raw = os.environ.get("HOSHIKO_TRUSTED_PROXIES", "")
    return {item.strip() for item in raw.split(",") if item.strip()}


def _client_ip(peer: str, headers: dict[str, str], trusted: set[str]) -> str:
    """The caller's address: the forwarded-for client only when the peer is a trusted proxy."""
    if peer in trusted:
        forwarded = headers.get("x-forwarded-for")
        if forwarded:
            candidate = forwarded.rsplit(",", 1)[-1].strip()
            if candidate:
                return candidate
    return peer

_STATIC = {
    "/docs/": ("docs/index.html", "text/html; charset=utf-8"),
    "/docs/style.css": ("docs/style.css", "text/css; charset=utf-8"),
    "/docs/app.js": ("docs/app.js", "text/javascript; charset=utf-8"),
    "/docs/pages.js": ("docs/pages.js", "text/javascript; charset=utf-8"),
    "/static/dialogs.js": ("dialogs.js", "text/javascript; charset=utf-8"),
    "/static/dashboard.css": ("dashboard.css", "text/css; charset=utf-8"),
    "/static/developer.js": ("developer.js", "text/javascript; charset=utf-8"),
    "/static/releases.js": ("releases.js", "text/javascript; charset=utf-8"),
    "/static/explorers.js": ("explorers.js", "text/javascript; charset=utf-8"),
    "/static/platform.js": ("platform.js", "text/javascript; charset=utf-8"),
    "/static/metrics.js": ("metrics.js", "text/javascript; charset=utf-8"),
    "/static/settings.js": ("settings.js", "text/javascript; charset=utf-8"),
    "/static/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
    "/static/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/favicon.ico": ("favicon.svg", "image/svg+xml"),
}
_DROP_RESPONSE_HEADERS = {"content-security-policy", "x-frame-options", "x-content-type-options", "referrer-policy",
                          "cache-control"}

MONACO_VERSION = "0.52.2"  # bundled in hoshiko/dashboard/monaco by scripts/vendor_monaco.py

# The code editor (Monaco, the editor of VS Code) adds style elements at run time and runs its language
# services in web workers created from blob: URLs. Everything is served from this server.
_CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self' data:; "
        "img-src 'self' data:; connect-src 'self'; worker-src 'self' blob:; base-uri 'none'; form-action 'self'; "
        "frame-ancestors 'none'")


_SECURITY_HEADERS = [
    ("content-security-policy", _CSP),
    ("x-content-type-options", "nosniff"),
    ("x-frame-options", "DENY"),
    ("referrer-policy", "no-referrer"),
    ("cache-control", "no-store"),
]


_MIME = {"js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8", "ttf": "font/ttf",
         "json": "application/json", "svg": "image/svg+xml", "txt": "text/plain; charset=utf-8"}


class AdminError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------- tokens


def new_token() -> tuple[str, str, str]:
    """Return ``(token, token_id, digest)`` for a fresh access token."""
    token_id = secrets.token_hex(6)
    secret = secrets.token_urlsafe(32)
    return f"{TOKEN_PREFIX}{token_id}_{secret}", token_id, _digest(secret)


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def check_token(control, token: str) -> str | None:
    """Return the token's name when it is valid."""
    if not token.startswith(TOKEN_PREFIX):
        return None
    token_id, sep, secret = token[len(TOKEN_PREFIX):].partition("_")
    if not sep or not token_id or not secret:
        return None
    row = control.token(token_id)
    if row is None:
        hmac.compare_digest(_digest(secret), _digest(""))  # same work either way
        return None
    name, digest = row
    if not hmac.compare_digest(_digest(secret), digest):
        return None
    control.touch_token(token_id)
    return name


# ---------------------------------------------------------------- archives


def extract_project(data: bytes, dest: Path) -> Path:
    """Safely unpack an uploaded project (.tar.gz or .zip); return the project root."""
    dest.mkdir(mode=0o700, parents=True)
    if data[:2] == b"\x1f\x8b":
        _extract_tar(data, dest)
    elif data[:4] == b"PK\x03\x04":
        _extract_zip(data, dest)
    else:
        raise AdminError(415, "upload a project as a .tar.gz or .zip archive")
    for root in (dest, *[p for p in dest.iterdir() if p.is_dir()]):
        if (root / MANIFEST_NAME).is_file() or (root / LEGACY_MANIFEST_NAME).is_file():
            return root
    raise AdminError(400, f"the archive has no {MANIFEST_NAME} at its top level")


def _safe_name(name: str) -> PurePosixPath:
    path = PurePosixPath(name.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise AdminError(400, f"unsafe path in archive: {name!r}")
    return path


def _extract_tar(data: bytes, dest: Path) -> None:
    try:
        tf = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise AdminError(400, f"unreadable archive: {exc}") from None
    with tf:
        members = []
        total = 0
        try:
            for m in tf:
                if m.isdir() and not PurePosixPath(m.name).parts:
                    continue  # "./", from `tar -czf project.tar.gz -C project .`
                _safe_name(m.name)
                if not (m.isfile() or m.isdir()):
                    raise AdminError(400, f"archives may hold only files and folders: {m.name!r}")
                total += m.size
                members.append(m)
                if total > MAX_UNPACKED_BYTES or len(members) > MAX_ARCHIVE_FILES:
                    raise AdminError(413, "the archive unpacks to too much data")
            tf.extractall(dest, members=members, filter="data")
        except (tarfile.TarError, OSError, EOFError) as exc:
            raise AdminError(400, f"unreadable archive: {exc}") from None


def _extract_zip(data: bytes, dest: Path) -> None:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise AdminError(400, f"unreadable archive: {exc}") from None
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ARCHIVE_FILES or sum(i.file_size for i in infos) > MAX_UNPACKED_BYTES:
            raise AdminError(413, "the archive unpacks to too much data")
        for info in infos:
            if info.is_dir() and not PurePosixPath(info.filename).parts:
                continue
            rel = _safe_name(info.filename)
            mode = info.external_attr >> 16
            if stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):  # 0: no Unix type recorded
                raise AdminError(400, f"archives may hold only files and folders: {info.filename!r}")
            target = dest.joinpath(*rel.parts)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with zf.open(info) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
            except (zipfile.BadZipFile, OSError) as exc:
                raise AdminError(400, f"unreadable archive: {exc}") from None


# ---------------------------------------------------------------- HTTP


class _Request:
    def __init__(self, method: str, target: str, headers: dict[str, str], peer: str):
        self.method = method
        parts = urlsplit(target)
        self.path = parts.path
        self.target = target
        self.query = {k: v[-1] for k, v in parse_qs(parts.query).items()}
        self.headers = headers
        self.peer = peer
        self.body = b""
        self.token_name: str | None = None

    def json(self) -> dict:
        if not self.body:
            return {}
        try:
            value = json.loads(self.body)
        except ValueError:
            raise AdminError(400, "the request body is not JSON") from None
        if not isinstance(value, dict):
            raise AdminError(400, "the request body must be a JSON object")
        return value


def _head(status: int, headers: list[tuple[str, str]]) -> bytes:
    try:
        reason = HTTPStatus(status).phrase
    except ValueError:
        reason = "Unknown"
    lines = [f"HTTP/1.1 {status} {reason}", *[f"{k}: {v}" for k, v in headers + _SECURITY_HEADERS],
             f"date: {formatdate(usegmt=True)}"]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", errors="replace")


def _response(status: int, body: bytes, content_type: str, *, keep_alive: bool = True) -> bytes:
    headers = [("content-type", content_type), ("content-length", str(len(body)))]
    if not keep_alive:
        headers.append(("connection", "close"))
    return _head(status, headers) + body


def _json_response(status: int, value, *, keep_alive: bool = True) -> bytes:
    return _response(status, json.dumps(value).encode(), "application/json", keep_alive=keep_alive)


class _Stream:
    """A chunked newline-delimited JSON response."""

    def __init__(self, writer: asyncio.StreamWriter):
        self.writer = writer
        writer.write(_head(200, [("content-type", "application/x-ndjson"), ("transfer-encoding", "chunked"),
                                 ("connection", "close")]))

    async def send(self, value: dict) -> None:
        data = json.dumps(value).encode() + b"\n"
        self.writer.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        await self.writer.drain()

    async def close(self) -> None:
        self.writer.write(b"0\r\n\r\n")
        await self.writer.drain()


class AdminServer:
    def __init__(self, sup: "Supervisor", host: str, port: int, *, ssl_context=None,
                 max_upload: int = DEFAULT_MAX_UPLOAD):
        self.sup = sup
        self.host = host
        self.port = port
        self.ssl = ssl_context
        self.max_upload = max_upload
        self.server: asyncio.AbstractServer | None = None
        self.url = ""
        self._failures: dict[str, list[float]] = {}
        self.read_timeout = READ_TIMEOUT
        self.body_timeout = BODY_TIMEOUT
        self.max_connections = MAX_CONNECTIONS
        self.trusted_proxies = _trusted_proxies()
        self._connections = 0
        self._uploads = asyncio.Semaphore(MAX_UPLOADS)

    async def start(self) -> str:
        self.server = await asyncio.start_server(self._handle, self.host, self.port, ssl=self.ssl,
                                                 limit=MAX_HEADER_BYTES)
        host, port = self.server.sockets[0].getsockname()[:2]
        scheme = "https" if self.ssl else "http"
        self.url = f"{scheme}://{host}:{port}" if ":" not in host else f"{scheme}://[{host}]:{port}"
        event(log, "admin dashboard listening", url=self.url, tls=bool(self.ssl))
        return self.url

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.server.wait_closed(), 2)

    # ------------------------------------------------------------ connection

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        peer_ip = peer[0] if peer else "?"
        self._connections += 1
        try:
            if self._connections > self.max_connections:
                return
            while True:
                try:
                    req = await asyncio.wait_for(self._read_head(reader, peer_ip), timeout=self.read_timeout)
                except asyncio.TimeoutError:
                    return
                except AdminError as exc:
                    writer.write(_json_response(exc.status, {"error": exc.message}, keep_alive=False))
                    await writer.drain()
                    return
                if req is None:
                    return
                keep_alive = req.headers.get("connection", "").lower() != "close"
                try:
                    keep_alive = await self._serve(req, reader, writer, keep_alive)
                except AdminError as exc:
                    writer.write(_json_response(exc.status, {"error": exc.message}, keep_alive=False))
                    await writer.drain()
                    if req.token_name and req.method != "GET":
                        event(log, "admin request failed", logging.WARNING, token=req.token_name,
                              method=req.method, path=req.path, status=exc.status, error=exc.message)
                    return
                if not keep_alive:
                    return
        except (ConnectionError, asyncio.IncompleteReadError, OSError):
            pass
        finally:
            self._connections -= 1
            with contextlib.suppress(Exception):
                writer.close()

    async def _read_head(self, reader: asyncio.StreamReader, peer: str) -> _Request | None:
        try:
            line = await reader.readuntil(b"\r\n")
        except asyncio.IncompleteReadError as exc:
            if not exc.partial.strip():
                return None
            raise AdminError(400, "incomplete request") from None
        except asyncio.LimitOverrunError:
            raise AdminError(431, "request line too long") from None
        try:
            method, target, version = line.decode("latin-1").rstrip("\r\n").split(" ")
        except ValueError:
            raise AdminError(400, "malformed request line") from None
        if version not in ("HTTP/1.1", "HTTP/1.0") or not target.startswith("/"):
            raise AdminError(400, "malformed request")
        headers: dict[str, str] = {}
        budget = MAX_HEADER_BYTES
        while True:
            try:
                raw = await reader.readuntil(b"\r\n")
            except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                raise AdminError(400, "malformed headers") from None
            budget -= len(raw)
            if budget < 0 or len(headers) > 100:
                raise AdminError(431, "request headers too large")
            if raw == b"\r\n":
                break
            name, sep, value = raw.decode("latin-1").partition(":")
            if not sep or not name or name != name.strip():
                raise AdminError(400, "malformed header")
            key = name.lower()
            if key in headers and key in ("content-length", "authorization", "transfer-encoding"):
                raise AdminError(400, f"duplicate {key} header")
            headers[key] = value.strip()
        return _Request(method, target, headers, peer)

    async def _read_body(self, req: _Request, reader, writer, limit: int) -> None:
        if "transfer-encoding" in req.headers:
            raise AdminError(411, "send a Content-Length (chunked uploads are not supported)")
        raw = req.headers.get("content-length", "0")
        if not raw.isdigit():
            raise AdminError(400, "invalid Content-Length")
        length = int(raw)
        if length > limit:
            raise AdminError(413, f"the request body is larger than {limit} bytes")
        if req.headers.get("expect", "").lower() == "100-continue":
            writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
            await writer.drain()
        if not length:
            req.body = b""
            return
        try:
            req.body = await asyncio.wait_for(reader.readexactly(length), timeout=self.body_timeout)
        except asyncio.TimeoutError:
            raise AdminError(408, "request body timed out") from None

    # ------------------------------------------------------------ auth

    def _record_failure(self, client: str, now: float) -> None:
        recent = [t for t in self._failures.get(client, []) if now - t < FAILURE_WINDOW]
        recent.append(now)
        self._failures[client] = recent
        if len(self._failures) > 10_000:
            excess = len(self._failures) - 10_000
            oldest = sorted(self._failures, key=lambda peer: max(self._failures[peer]) if self._failures[peer] else 0.0)
            for peer in oldest[:excess]:
                del self._failures[peer]

    def _authenticate(self, req: _Request) -> None:
        client = _client_ip(req.peer, req.headers, self.trusted_proxies)
        req.client = client
        now = time.monotonic()
        recent = [t for t in self._failures.get(client, []) if now - t < FAILURE_WINDOW]
        if len(recent) >= MAX_FAILURES:
            raise AdminError(429, "too many failed sign-ins; try again in a few minutes")
        auth = req.headers.get("authorization", "")
        scheme, _, token = auth.partition(" ")
        name = check_token(self.sup.control, token.strip()) if scheme.lower() == "bearer" else None
        if name is None:
            self._record_failure(client, now)
            event(log, "admin sign-in rejected", logging.WARNING, peer=client, path=req.path)
            raise AdminError(401, "a valid access token is required (create one with `hoshiko token create`)")
        self._failures.pop(client, None)
        req.token_name = name

    # ------------------------------------------------------------ routing

    async def _serve(self, req: _Request, reader, writer, keep_alive: bool) -> bool:
        _TOKEN_PRINCIPAL.set(None)
        if req.method in ("GET","HEAD") and req.path == "/docs":
            headers=[("location","/docs/"),("content-length","0")]
            if not keep_alive: headers.append(("connection","close"))
            writer.write(_head(302,headers));await writer.drain()
            return keep_alive
        if req.path.startswith("/docs/") and req.path not in _STATIC:
            raise AdminError(404,"documentation page not found")
        if (req.method == "GET" or req.method == "HEAD" and req.path.startswith("/docs/")) and req.path in _STATIC:
            filename, ctype = _STATIC[req.path]
            body = resources.files("hoshiko").joinpath("dashboard", filename).read_bytes()
            if req.method=="HEAD":
                headers=[("content-type",ctype),("content-length",str(len(body)))]
                if not keep_alive:headers.append(("connection","close"))
                writer.write(_head(200,headers))
            else:writer.write(_response(200, body, ctype, keep_alive=keep_alive))
            await writer.drain()
            return keep_alive
        if req.method == "GET" and req.path.startswith("/monaco/"):
            await self._monaco(req, writer, keep_alive)
            return keep_alive
        if req.method == "POST" and req.path.startswith("/upload/"):
            return await self._ticket_upload(req, reader, writer, keep_alive)
        if not req.path.startswith("/api/"):
            return await self._proxy_console(req, reader, writer, keep_alive)
        self._authenticate(req)
        _TOKEN_PRINCIPAL.set("token:"+req.token_name)
        route = (req.method, req.path)
        if route == ("POST", "/api/deploy"):
            async with self._uploads:
                await self._read_body(req, reader, writer, self.max_upload)
                await self._deploy(req, writer)
            return False
        if route == ("POST", "/api/workspace/deploy"):
            await self._read_body(req, reader, writer, MAX_JSON_BODY)
            await self._deploy_workspace(req, writer)
            return False
        if route == ("GET", "/api/logs"):
            await self._logs(req, reader, writer)
            return False
        await self._read_body(req, reader, writer, MAX_JSON_BODY)
        if req.path.startswith("/api/workspace"):
            result = await self._workspace_api(req)
        else:
            result = await self._api(req)
        writer.write(_json_response(200, result, keep_alive=keep_alive))
        await writer.drain()
        if req.method != "GET":
            event(log, "admin request", token=req.token_name, method=req.method, path=req.path,
                  app=req.query.get("app") or req.json().get("app"))
        return keep_alive

    async def _ticket_upload(self, req: _Request, reader, writer, keep_alive: bool) -> bool:
        """A project archive from the dashboard, authorised by a one-time ticket the dashboard issued."""
        ticket = req.path[len("/upload/"):]
        entry = self.sup.upload_tickets.pop(ticket, None)
        if entry is None or entry[0] < time.monotonic():
            raise AdminError(403, "this upload link has expired; start the upload again")
        _, by, index_url, principal = entry
        token = _TOKEN_PRINCIPAL.set(principal)
        try:
            async with self._uploads:
                await self._read_body(req, reader, writer, self.max_upload)
                result = await self._op({"op": "job_deploy", "source": "upload", "by": by,
                                         "index_url": index_url}, body=req.body)
        finally:
            _TOKEN_PRINCIPAL.reset(token)
        writer.write(_json_response(200, result, keep_alive=keep_alive))
        await writer.drain()
        return keep_alive

    async def _proxy_console(self, req: _Request, reader, writer, keep_alive: bool) -> bool:
        """Everything that is not the token API or a static file is the dashboard hoshi."""
        from ._console_host import CONSOLE_APP

        dep = self.sup.apps.get(CONSOLE_APP)
        if not self.sup.console_ready or dep is None or CONSOLE_APP in self.sup.paused:
            problem = self.sup.console_problem
            text = (f"The Hoshiko dashboard is unavailable: {problem}" if problem
                    else "The Hoshiko dashboard is starting. This page refreshes by itself.")
            page = (f"<!DOCTYPE html><html><head><meta charset=utf-8><title>Hoshiko</title>"
                    f"{'' if problem else '<meta http-equiv=refresh content=2>'}</head>"
                    f"<body style='font:15px system-ui;padding:40px'><p>{html.escape(text)}</p></body></html>")
            writer.write(_response(503, page.encode(), "text/html; charset=utf-8", keep_alive=False))
            await writer.drain()
            return False
        await self._read_body(req, reader, writer, self.max_upload)
        scheme = "https" if self.ssl else "http"
        host = req.headers.get("host") or f"{self.host}:{self.port}"
        # Only the admin server sets forwarding headers: the dashboard trusts them for rate limits.
        headers = [(k, v) for k, v in req.headers.items() if not k.startswith(("x-forwarded-", "x-real-ip"))]
        headers.append(("x-forwarded-proto", scheme))
        headers.append(("x-forwarded-for", _client_ip(req.peer, req.headers, self.trusted_proxies)))
        rid = uuid.uuid4().hex
        dep.inflight += 1
        dep.drained.clear()
        try:
            meta, body = await dep.handle_http(rid, {"method": req.method, "url": f"{scheme}://{host}{req.target}",
                                                     "headers": headers}, req.body)
        finally:
            dep.inflight -= 1
            if dep.inflight == 0:
                dep.drained.set()
        if meta.get("outcome") in ("worker_exit", "unavailable") or meta.get("stream"):
            raise AdminError(502, "the dashboard did not answer")
        resp = meta["response"]
        out = [(k, v) for k, v in resp["headers"]
               if k.lower() not in _DROP_RESPONSE_HEADERS and k.lower() not in ("content-length", "connection",
                                                                                 "transfer-encoding", "date")]
        out.append(("content-length", str(len(body))))
        if not keep_alive:
            out.append(("connection", "close"))
        writer.write(_head(resp["status"], out) + (b"" if req.method == "HEAD" else body))
        await writer.drain()
        return keep_alive

    async def _monaco(self, req: _Request, writer, keep_alive: bool) -> None:
        base = resources.files("hoshiko").joinpath("dashboard", "monaco")
        parts = req.path[len("/monaco/"):].split("/")
        if not parts or any(p in ("", ".", "..") or "\\" in p for p in parts):
            raise AdminError(404, "not found")
        target = base.joinpath(*parts)
        if not target.is_file():
            raise AdminError(404, "not found")
        ctype = _MIME.get(parts[-1].rsplit(".", 1)[-1], "application/octet-stream")
        body = target.read_bytes()
        headers = [("content-type", ctype), ("content-length", str(len(body)))]
        writer.write(_head(200, headers).replace(b"cache-control: no-store", b"cache-control: max-age=86400") + body)
        await writer.drain()

    async def _op(self, request: dict, progress=lambda msg: None, body: bytes = b"") -> dict:
        from ._supervisor import MANAGEMENT_ERRORS

        try:
            return await self.sup._mgmt_op(dict(request, _principal=_TOKEN_PRINCIPAL.get()), progress, body)
        except MANAGEMENT_ERRORS as exc:
            raise AdminError(403 if str(exc).startswith("permission denied") else 400, str(exc)) from None

    async def _api(self, req: _Request) -> dict:
        q = req.query
        if req.method == "POST" and req.path.startswith("/api/platform/"):
            operations={"developer":"developer_manage","releases":"release_manage","catalog":"catalog_manage","explorer":"resource_explore","resources":"resource_manage","queues":"queue_manage","playground":"playground_request","cache":"cache_manage","rpc":"rpc_manage","access":"access_manage","previews":"preview_manage","workflows":"workflow_manage"}
            operation=operations.get(req.path.removeprefix("/api/platform/"))
            if operation is None: raise AdminError(404,"unknown platform feature")
            fields=req.json()
            if any(key in fields for key in ("op","t","_principal","operation","by")):
                raise AdminError(400,"reserved request field")
            return await self._op(dict(fields,op=operation))
        if req.method=="GET" and req.path.startswith("/api/jobs/"):
            return await self._op({"op":"job_poll","id":req.path.removeprefix("/api/jobs/"),"after":q.get("after",0)})
        match (req.method, req.path):
            case ("GET", "/api/configuration"):
                return await self._op({"op":"configuration_get","app":q.get("app")})
            case ("GET", "/api/session"):
                return {"token": req.token_name, "url": self.sup.url, "version": _version(), "monaco": "/monaco/vs"}
            case ("GET", "/api/status"):
                return await self._op({"op": "status"})
            case ("POST", "/api/rollback"):
                body = req.json()
                return await self._op({"op": "rollback", "app": body.get("app"), "version": body.get("version")})
            case ("GET", "/api/secrets"):
                return await self._op({"op": "secret_list", "app": q.get("app")})
            case ("PUT", "/api/secrets"):
                body = req.json()
                return await self._op({"op": "secret_put", "app": body.get("app"), "name": body.get("name"),
                                       "value": body.get("value")})
            case ("DELETE", "/api/secrets"):
                return await self._op({"op": "secret_delete", "app": q.get("app"), "name": q.get("name")})
            case ("POST", "/api/d1"):
                body = req.json()
                if not isinstance(body.get("sql"), str) or not isinstance(body.get("database"), str):
                    raise AdminError(400, "give database and sql")
                return await self._op({"op": "db_execute", "app": body.get("app"), "database": body["database"],
                                       "sql": body["sql"]})
            case ("POST", "/api/trigger"):
                body = req.json()
                return await self._op({"op": "trigger_scheduled", "app": body.get("app"), "cron": body.get("cron")})
        raise AdminError(404 if req.method in ("GET", "POST", "PUT", "DELETE") else 405, "not found")

    # ------------------------------------------------------------ streams

    def _require_deploy(self, req: _Request, app: str | None) -> None:
        if req.token_name is None:
            return
        try:
            self.sup.access.require("token:" + req.token_name, app or "*", "deploy")
        except ValueError as exc:
            raise AdminError(403, str(exc)) from None

    def _require_any_deploy(self, req: _Request) -> None:
        if req.token_name is None:
            return
        principal = "token:" + req.token_name
        if self.sup.access.allowed(principal, "*", "deploy"):
            return
        if any(self.sup.access.allowed(principal, name, "deploy") for name in self.sup.user_apps()):
            return
        raise AdminError(403, "permission denied: deploy access to an application is required")

    async def _deploy(self, req: _Request, writer: asyncio.StreamWriter) -> None:
        if self.sup.dev:
            raise AdminError(400, "`hoshiko dev` serves the local project; use `hoshiko serve` for deployments")
        self._require_any_deploy(req)
        work = self.sup.data.root / "uploads" / uuid.uuid4().hex
        try:
            project = await asyncio.to_thread(extract_project, req.body, work)
            req.body = b""
            await self._run_deploy(req, writer, project, {"index_url": req.query.get("index_url") or None},
                                   cleanup=work)
        finally:
            await asyncio.to_thread(_remove_tree, work)

    async def _deploy_workspace(self, req: _Request, writer: asyncio.StreamWriter) -> None:
        if self.sup.dev:
            raise AdminError(400, "`hoshiko dev` serves the local project; edit it there")
        body = req.json()
        app = body.get("app")
        from ._supervisor import ManagementError

        if not isinstance(app, str):
            raise AdminError(400, "give an application name")
        self._require_deploy(req, app)
        try:
            ws = await asyncio.to_thread(self.sup._workspace, app)
        except ManagementError as exc:
            raise AdminError(404, str(exc)) from None
        await self._run_deploy(req, writer, ws.src, {"index_url": body.get("index_url") or None},
                               on_success=lambda r: ws.set_base(r["version"]) if r["name"] == app else None)

    async def _run_deploy(self, req: _Request, writer: asyncio.StreamWriter, project: Path, opts: dict, *,
                          cleanup: Path | None = None, on_success=None) -> None:
        """Build and activate a project, streaming progress as NDJSON."""
        from ._supervisor import MANAGEMENT_ERRORS

        queue: asyncio.Queue = asyncio.Queue()
        stream = _Stream(writer)
        event(log, "admin deploy started", token=req.token_name, peer=req.peer, path=req.path)
        task = asyncio.create_task(self.sup.deploy(project, dict(opts,_principal="token:"+req.token_name), queue.put_nowait))
        client_gone = False
        while True:
            getter = asyncio.create_task(queue.get())
            done, _ = await asyncio.wait({getter, task}, return_when=asyncio.FIRST_COMPLETED)
            if getter in done:
                msg = getter.result()
                if not client_gone:
                    try:
                        await stream.send({"t": "progress", "msg": msg})
                    except (ConnectionError, OSError):
                        client_gone = True  # the deploy carries on without its watcher
                continue
            getter.cancel()
            break
        while not queue.empty() and not client_gone:
            with contextlib.suppress(ConnectionError, OSError):
                await stream.send({"t": "progress", "msg": queue.get_nowait()})
        if cleanup is not None:
            await asyncio.to_thread(_remove_tree, cleanup)  # the deployment has its own copy now
        try:
            result = task.result()
            if on_success is not None:
                on_success(result)
            final = {"t": "result", "ok": True, "result": result}
            event(log, "admin deploy finished", token=req.token_name, app=result["name"], version=result["version"])
        except MANAGEMENT_ERRORS as exc:
            final = {"t": "result", "ok": False, "error": str(exc)}
            event(log, "admin deploy failed", logging.WARNING, token=req.token_name, error=str(exc))
        except Exception as exc:  # noqa: BLE001
            log.exception("admin deploy failed")
            final = {"t": "result", "ok": False, "error": f"internal error: {exc!r}"}
        if not client_gone:
            with contextlib.suppress(ConnectionError, OSError):
                await stream.send(final)
                await stream.close()

    # ------------------------------------------------------------ workspaces

    async def _workspace_api(self, req: _Request) -> dict:
        q = req.query
        body = req.json() if req.method in ("PUT", "POST") else {}
        app = q.get("app") or body.get("app")
        if req.method=="GET" and req.path.startswith("/api/jobs/"):
            return await self._op({"op":"job_poll","id":req.path.removeprefix("/api/jobs/"),"after":q.get("after",0)})
        match (req.method, req.path):
            case ("GET", "/api/workspace"):
                return await self._op({"op": "workspace_info", "app": app})
            case ("GET", "/api/workspace/file"):
                return await self._op({"op": "workspace_read", "app": app, "path": q.get("path")})
            case ("PUT", "/api/workspace/file"):
                return await self._op({"op": "workspace_write", "app": app, "path": body.get("path"),
                                       "content": body.get("content")})
            case ("DELETE", "/api/workspace/file"):
                return await self._op({"op": "workspace_delete", "app": app, "path": q.get("path")})
            case ("POST", "/api/workspace/reset"):
                return await self._op({"op": "workspace_reset", "app": app})
        raise AdminError(404, "not found")

    async def _logs(self, req: _Request, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        app = req.query.get("app") or None
        try: self.sup.access.require('token:'+req.token_name,app or '*','read')
        except ValueError as exc: raise AdminError(403,str(exc)) from None
        if app is not None and app not in self.sup.apps:
            raise AdminError(404, f"application {app!r} is not active")
        queue = log_subscribe()
        closed = asyncio.create_task(reader.read())
        try:
            stream = _Stream(writer)
            await stream.send({"t": "ready"})
            while True:
                getter = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait({getter, closed}, timeout=15, return_when=asyncio.FIRST_COMPLETED)
                if closed in done:
                    getter.cancel()
                    return
                if getter not in done:
                    getter.cancel()
                    await stream.send({"t": "ping"})
                    continue
                entry = getter.result()
                if app is not None and entry.get("app", app if self.sup.access.allowed("token:"+req.token_name,"*","admin") else None) != app:
                    continue
                await stream.send({"t": "log", "entry": entry})
        finally:
            closed.cancel()
            log_unsubscribe(queue)


def _remove_tree(path: Path) -> None:
    if not path.exists():
        return

    def onexc(func, p, exc):
        os.chmod(p, 0o700)
        func(p)

    shutil.rmtree(path, onexc=onexc)


def _version() -> str:
    from . import __version__

    return __version__
