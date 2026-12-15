"""worker.toml parsing and validation."""

from __future__ import annotations

import keyword
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

MANIFEST_NAME = "worker.toml"
SUPPORTED_PYTHON = "3.13"

_APP_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
_NAMESPACE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_BINDING = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_TARGET = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*$")
_RESERVED_BINDINGS = frozenset({"get", "items", "keys", "values"})


class ManifestError(ValueError):
    pass


@dataclass(frozen=True)
class ObjectBinding:
    binding: str
    class_target: str
    namespace_id: str


@dataclass(frozen=True)
class DatabaseBinding:
    binding: str
    database_id: str
    migrations: str | None  # project-relative directory


@dataclass(frozen=True)
class Manifest:
    name: str
    entrypoint: str
    python: str
    durable_objects: dict[str, ObjectBinding] = field(default_factory=dict)
    databases: dict[str, DatabaseBinding] = field(default_factory=dict)
    interface: str = "fetch"
    vars: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "entrypoint": self.entrypoint,
            "python": self.python,
            "interface": self.interface,
            "vars": dict(self.vars),
            "durable_objects": {
                b.binding: {"class": b.class_target, "namespace_id": b.namespace_id}
                for b in self.durable_objects.values()
            },
            "databases": {
                b.binding: {"database_id": b.database_id, **({"migrations": b.migrations} if b.migrations else {})}
                for b in self.databases.values()
            },
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Manifest":
        return _validate(data, source="<wire>")


def load_manifest(project_dir: Path) -> Manifest:
    path = Path(project_dir) / MANIFEST_NAME
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError:
        raise ManifestError(f"{path}: not found") from None
    except tomllib.TOMLDecodeError as exc:
        raise ManifestError(f"{path}: {exc}") from None
    return _validate(data, source=str(path))


def _target(value, what: str, source: str) -> str:
    if not isinstance(value, str) or not _TARGET.match(value):
        raise ManifestError(f"{source}: {what} must look like 'module:attribute', got {value!r}")
    return value


def _validate(data: dict, *, source: str) -> Manifest:
    known = {"name", "entrypoint", "python", "interface", "vars", "durable_objects", "databases"}
    unknown = set(data) - known
    if unknown:
        raise ManifestError(f"{source}: unknown keys {sorted(unknown)}")

    name = data.get("name")
    if not isinstance(name, str) or not _APP_NAME.match(name):
        raise ManifestError(
            f"{source}: name must be 1-64 lowercase letters, digits or hyphens, got {name!r}"
        )
    entrypoint = _target(data.get("entrypoint"), "entrypoint", source)

    python = data.get("python", SUPPORTED_PYTHON)
    if python != SUPPORTED_PYTHON:
        raise ManifestError(f"{source}: python must be {SUPPORTED_PYTHON!r}, got {python!r}")
    running = f"{sys.version_info.major}.{sys.version_info.minor}"
    if running != python:
        raise ManifestError(f"{source}: manifest requires Python {python} but Hoshiko is running on {running}")

    interface = data.get("interface", "fetch")
    if interface not in ("fetch", "asgi"):
        raise ManifestError(f"{source}: interface must be 'fetch' or 'asgi', got {interface!r}")

    objects: dict[str, ObjectBinding] = {}
    namespaces: dict[str, str] = {}
    raw_objects = data.get("durable_objects", {})
    if not isinstance(raw_objects, dict):
        raise ManifestError(f"{source}: [durable_objects] must be a table")
    for binding, spec in raw_objects.items():
        _check_binding(binding, source)
        if not isinstance(spec, dict):
            raise ManifestError(f"{source}: [durable_objects.{binding}] must be a table")
        extra = set(spec) - {"class", "namespace_id"}
        if extra:
            raise ManifestError(f"{source}: [durable_objects.{binding}] unknown keys {sorted(extra)}")
        class_target = _target(spec.get("class"), f"durable_objects.{binding}.class", source)
        namespace_id = spec.get("namespace_id")
        if not isinstance(namespace_id, str) or not _NAMESPACE_ID.match(namespace_id):
            raise ManifestError(
                f"{source}: durable_objects.{binding}.namespace_id must be 1-128 characters of "
                f"letters, digits, '.', '_' or '-', got {namespace_id!r}"
            )
        if namespace_id in namespaces:
            raise ManifestError(
                f"{source}: bindings {namespaces[namespace_id]!r} and {binding!r} share namespace_id {namespace_id!r}"
            )
        namespaces[namespace_id] = binding
        objects[binding] = ObjectBinding(binding, class_target, namespace_id)

    databases: dict[str, DatabaseBinding] = {}
    database_ids: dict[str, str] = {}
    raw_dbs = data.get("databases", {})
    if not isinstance(raw_dbs, dict):
        raise ManifestError(f"{source}: [databases] must be a table")
    for binding, spec in raw_dbs.items():
        _check_binding(binding, source)
        if binding in objects:
            raise ManifestError(f"{source}: binding {binding!r} is declared as both an object and a database")
        if not isinstance(spec, dict):
            raise ManifestError(f"{source}: [databases.{binding}] must be a table")
        extra = set(spec) - {"database_id", "migrations"}
        if extra:
            raise ManifestError(f"{source}: [databases.{binding}] unknown keys {sorted(extra)}")
        database_id = spec.get("database_id")
        if not isinstance(database_id, str) or not _NAMESPACE_ID.match(database_id):
            raise ManifestError(
                f"{source}: databases.{binding}.database_id must be 1-128 characters of "
                f"letters, digits, '.', '_' or '-', got {database_id!r}"
            )
        if database_id in database_ids:
            raise ManifestError(
                f"{source}: bindings {database_ids[database_id]!r} and {binding!r} share database_id {database_id!r}"
            )
        database_ids[database_id] = binding
        mig = spec.get("migrations")
        if mig is not None:
            if not isinstance(mig, str) or not mig or Path(mig).is_absolute() or ".." in Path(mig).parts:
                raise ManifestError(f"{source}: databases.{binding}.migrations must be a relative path inside the project")
        databases[binding] = DatabaseBinding(binding, database_id, mig)

    raw_vars = data.get("vars", {})
    if not isinstance(raw_vars, dict):
        raise ManifestError(f"{source}: [vars] must be a table")
    variables: dict[str, str] = {}
    for key, value in raw_vars.items():
        _check_binding(key, source)
        if key in objects or key in databases:
            raise ManifestError(f"{source}: var {key!r} has the same name as a binding")
        if not isinstance(value, (str, int, float, bool)):
            raise ManifestError(f"{source}: vars.{key} must be a string, number or boolean")
        variables[key] = value if isinstance(value, str) else str(value).lower() if isinstance(value, bool) else str(value)

    return Manifest(name=name, entrypoint=entrypoint, python=python, durable_objects=objects, databases=databases,
                    interface=interface, vars=variables)


def _check_binding(binding: str, source: str) -> None:
    if not _BINDING.match(binding) or keyword.iskeyword(binding) or binding in _RESERVED_BINDINGS:
        raise ManifestError(f"{source}: invalid binding name {binding!r}")
    if binding.startswith("_"):
        raise ManifestError(f"{source}: binding names may not start with '_': {binding!r}")
