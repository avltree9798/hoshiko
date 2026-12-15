"""The server's management socket, as seen from the dashboard.

Hoshiko hands the socket's path to this hoshi only (``HOSHIKO_MANAGEMENT_SOCKET``).
It speaks the same framed protocol as the ``hoshiko`` command.
"""

from __future__ import annotations

import asyncio
import os
import socket
from pathlib import Path
from typing import Any

from hoshiko import _protocol as proto


class ServerError(Exception):
    """The server refused an operation; the message is safe to show."""


def _connect(path: str) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        if len(os.fsencode(path)) < 100:
            sock.connect(path)
        elif os.path.isdir("/proc/self/fd"):  # Linux: reach a long path through a directory descriptor
            fd = os.open(os.path.dirname(path), os.O_RDONLY)
            try:
                sock.connect(f"/proc/self/fd/{fd}/{os.path.basename(path)}")
            finally:
                os.close(fd)
        else:
            cwd = os.open(".", os.O_RDONLY)
            try:
                os.chdir(Path(path).parent)
                sock.connect(Path(path).name)
            finally:
                os.fchdir(cwd)
                os.close(cwd)
    except OSError:
        sock.close()
        raise ServerError("the dashboard cannot reach the Hoshiko server") from None
    return sock


async def call(op: str, body: bytes = b"", **fields: Any) -> dict:
    path = os.environ.get("HOSHIKO_MANAGEMENT_SOCKET")
    if not path:
        raise ServerError("the dashboard is not running under `hoshiko serve --admin`")
    sock = _connect(path)
    reader, writer = await asyncio.open_unix_connection(sock=sock, limit=proto.MAX_HEADER)
    try:
        writer.write(proto.encode({"t": "op", "op": op, **fields}, body))
        await writer.drain()
        while True:
            frame = await proto.read_frame(reader)
            if frame is None:
                raise ServerError("the Hoshiko server closed the connection")
            header, _ = frame
            if header.get("t") == "progress":
                continue
            if not header.get("ok"):
                raise ServerError(header.get("error") or "the operation failed")
            return header.get("result") or {}
    finally:
        writer.close()
