"""Ordered SQL migrations for shared databases, with a checksummed ledger."""

from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

LEDGER_TABLE = "_hoshiko_migrations"
_FILE = re.compile(r"^(\d{1,9})_([A-Za-z0-9._-]+)\.sql$")


class MigrationError(ValueError):
    pass


@dataclass(frozen=True)
class Migration:
    number: int
    name: str  # full file name
    checksum: str
    sql: str

    def to_wire(self) -> dict:
        return {"number": self.number, "name": self.name, "checksum": self.checksum, "sql": self.sql}

    @classmethod
    def from_wire(cls, d: dict) -> "Migration":
        m = cls(d["number"], d["name"], d["checksum"], d["sql"])
        if checksum(m.sql.encode("utf-8")) != m.checksum:
            raise MigrationError(f"migration {m.name} checksum does not match its contents")
        return m


def checksum(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_migrations(directory: Path) -> list[Migration]:
    """Read ``NNNN_name.sql`` files in numeric order. Numbers must be unique."""
    directory = Path(directory)
    if not directory.is_dir():
        raise MigrationError(f"migrations directory {directory} does not exist")
    found: dict[int, Migration] = {}
    for path in sorted(directory.iterdir()):
        if path.name.startswith(".") or path.is_dir():
            continue
        m = _FILE.match(path.name)
        if not m:
            if path.suffix == ".sql":
                raise MigrationError(f"{path}: migration files must be named NNNN_description.sql")
            continue
        number = int(m.group(1))
        if number < 1:
            raise MigrationError(f"{path}: migration numbers start at 1")
        if number in found:
            raise MigrationError(f"{path}: duplicate migration number {number} (also {found[number].name})")
        raw = path.read_bytes()
        try:
            sql = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise MigrationError(f"{path}: migration files must be UTF-8") from None
        split_statements(sql)  # validates that every statement is complete
        found[number] = Migration(number, path.name, checksum(raw), sql)
    return [found[n] for n in sorted(found)]


def split_statements(sql: str) -> list[str]:
    """Split a script into complete SQL statements (trigger bodies stay intact)."""
    statements: list[str] = []
    buf: list[str] = []
    for ch in sql:
        buf.append(ch)
        if ch == ";":
            text = "".join(buf)
            if sqlite3.complete_statement(text):
                if _has_content(text):
                    statements.append(text.strip())
                buf = []
    rest = "".join(buf)
    if _has_content(rest):
        if not sqlite3.complete_statement(rest + ";"):
            raise MigrationError("migration ends with an incomplete SQL statement")
        statements.append(rest.strip())
    return statements


def _has_content(text: str) -> bool:
    stripped = re.sub(r"--[^\n]*", "", text)
    stripped = re.sub(r"/\*.*?\*/", "", stripped, flags=re.S)
    return bool(stripped.strip(" \t\r\n;"))


def ensure_ledger(conn: sqlite3.Connection) -> None:
    conn.execute(
        f"""CREATE TABLE IF NOT EXISTS {LEDGER_TABLE} (
            number INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            checksum TEXT NOT NULL,
            applied_at REAL NOT NULL
        )"""
    )


def read_ledger(conn: sqlite3.Connection) -> list[tuple[int, str, str]]:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (LEDGER_TABLE,)
    ).fetchone()
    if not exists:
        return []
    return [tuple(r) for r in conn.execute(f"SELECT number, name, checksum FROM {LEDGER_TABLE} ORDER BY number")]


def pending(ledger: list[tuple[int, str, str]], migrations: list[Migration], *, label: str) -> list[Migration]:
    """Validate the ledger against the files and return the migrations still to apply."""
    by_number = {m.number: m for m in migrations}
    newest_file = max(by_number, default=0)
    applied = set()
    for number, name, digest in ledger:
        m = by_number.get(number)
        if m is None:
            if number > newest_file:
                # The database is ahead of this code (a code rollback). Allowed:
                # rollbacks keep the current schema and need compatible code.
                applied.add(number)
                continue
            raise MigrationError(f"{label}: applied migration {name} is missing from the deployment")
        if m.name != name or m.checksum != digest:
            raise MigrationError(
                f"{label}: previously applied migration {name} has been edited (checksum mismatch)"
            )
        applied.add(number)
    high = max(applied, default=0)
    todo = [m for m in migrations if m.number not in applied]
    late = [m.name for m in todo if m.number < high]
    if late:
        raise MigrationError(f"{label}: migrations {late} sort before already applied migration {high}")
    return todo


def apply(conn: sqlite3.Connection, todo: list[Migration], authorizer=None) -> None:
    """Apply migrations inside the caller's open transaction and record them."""
    ensure_ledger(conn)
    for m in todo:
        for statement in split_statements(m.sql):
            if authorizer is not None:
                authorizer.app_mode = True
                authorizer.last_denial = None
            try:
                conn.execute(statement)
            except sqlite3.Error as exc:
                reason = getattr(authorizer, "last_denial", None) or str(exc)
                raise MigrationError(f"migration {m.name} failed: {reason}") from exc
            finally:
                if authorizer is not None:
                    authorizer.app_mode = False
        conn.execute(
            f"INSERT INTO {LEDGER_TABLE} (number, name, checksum, applied_at) VALUES (?, ?, ?, ?)",
            (m.number, m.name, m.checksum, time.time()),
        )
