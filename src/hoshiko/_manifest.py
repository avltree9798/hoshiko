"""hoshi.toml parsing and validation.

Hoshiko's own vocabulary is canonical: a project ("hoshi") is described by ``hoshi.toml`` with
``[kura.NAME]`` stateful objects, ``[[stores]]``, ``[[buckets]]`` and ``[[links]]``. The earlier
Workers-style spellings (``worker.toml``, ``[durable_objects]``, ``[[kv_namespaces]]``,
``[[r2_buckets]]``, ``[[services]]``) are still accepted. Internally (and in the wire format kept in
deployment records) the original key names are used, so existing data directories keep working.
"""

from __future__ import annotations

import keyword
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

MANIFEST_NAME = "hoshi.toml"
LEGACY_MANIFEST_NAME = "worker.toml"

# New section name -> internal (legacy) name, and renamed keys inside list sections.
_SECTION_ALIASES = {"kura": "durable_objects", "stores": "kv_namespaces", "buckets": "r2_buckets",
                    "links": "services"}
_KEY_ALIASES = {"buckets": ("bucket", "bucket_name"), "links": ("hoshi", "service")}
# Internal wording -> the canonical wording, for error messages.
_MESSAGE_WORDS = [("durable_objects", "kura"), ("kv_namespaces", "stores"), ("r2_buckets", "buckets"),
                  ("bucket_name", "bucket"), ("[[services]]", "[[links]]"), ("services.", "links."),
                  (".service must", ".hoshi must"), ("an object and a database", "a kura and a database")]


def manifest_path(project_dir: Path) -> Path:
    """``hoshi.toml``, or the legacy ``worker.toml`` when only that exists."""
    project_dir = Path(project_dir)
    path = project_dir / MANIFEST_NAME
    legacy = project_dir / LEGACY_MANIFEST_NAME
    if not path.exists() and legacy.exists():
        return legacy
    return path


def _canonical(data: dict, source: str) -> dict:
    """Map Hoshiko's section names onto the internal ones; reject a section given both ways."""
    data = dict(data)
    for new, old in _SECTION_ALIASES.items():
        if new not in data:
            continue
        if old in data:
            raise ManifestError(f"{source}: use either [{new}] or [{old}], not both")
        value = data.pop(new)
        renamed = _KEY_ALIASES.get(new)
        if renamed is not None:
            value = _rename_key(value, *renamed, source=source, section=new)
        data[old] = value
    return data


def _rename_key(value, new_key: str, old_key: str, *, source: str, section: str):
    def fix(spec):
        if isinstance(spec, dict) and new_key in spec:
            if old_key in spec:
                raise ManifestError(f"{source}: [{section}] use either {new_key!r} or {old_key!r}, not both")
            spec = dict(spec)
            spec[old_key] = spec.pop(new_key)
        return spec

    if isinstance(value, list):
        return [fix(v) for v in value]
    if isinstance(value, dict):
        return {k: fix(v) for k, v in value.items()}
    return value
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
class QueueConsumer:
    queue: str
    max_batch_size: int = 10
    max_batch_timeout: float = 5.0
    max_retries: int = 3
    retry_delay: float = 0.0
    dead_letter_queue: str | None = None
    handler: str | None = None  # default: the entry point module's ``queue``

    def to_dict(self) -> dict:
        d = {"queue": self.queue, "max_batch_size": self.max_batch_size, "max_batch_timeout": self.max_batch_timeout,
             "max_retries": self.max_retries, "retry_delay": self.retry_delay}
        if self.dead_letter_queue:
            d["dead_letter_queue"] = self.dead_letter_queue
        if self.handler:
            d["handler"] = self.handler
        return d


@dataclass(frozen=True)
class Manifest:
    name: str
    entrypoint: str
    python: str
    durable_objects: dict[str, ObjectBinding] = field(default_factory=dict)
    databases: dict[str, DatabaseBinding] = field(default_factory=dict)
    interface: str = "fetch"
    vars: dict[str, str] = field(default_factory=dict)
    routes: tuple[str, ...] = ()
    crons: tuple[str, ...] = ()
    scheduled_handler: str | None = None
    kv_namespaces: dict[str, str] = field(default_factory=dict)  # binding -> namespace id
    r2_buckets: dict[str, str] = field(default_factory=dict)  # binding -> bucket name
    queue_producers: dict[str, str] = field(default_factory=dict)  # binding -> queue name
    queue_consumers: dict[str, QueueConsumer] = field(default_factory=dict)  # queue name -> consumer
    services: dict[str, str] = field(default_factory=dict)  # binding -> application name

    workflows: dict = field(default_factory=dict)
    assets: dict = field(default_factory=dict)
    ratelimits: dict[str, dict] = field(default_factory=dict)

    def binding_names(self) -> set[str]:
        return (set(self.durable_objects) | set(self.databases) | set(self.kv_namespaces) | set(self.r2_buckets)
                | set(self.queue_producers) | set(self.services) | set(self.ratelimits) | set(self.workflows) | ({self.assets["binding"]} if self.assets.get("binding") else set()))

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "workflows":dict(self.workflows),
            "entrypoint": self.entrypoint,
            "python": self.python,
            "interface": self.interface,
            "vars": dict(self.vars),
            "routes": list(self.routes),
            "triggers": {"crons": list(self.crons),
                         **({"handler": self.scheduled_handler} if self.scheduled_handler else {})},
            "kv_namespaces": [{"binding": b, "id": i} for b, i in self.kv_namespaces.items()],
            "r2_buckets": [{"binding": b, "bucket_name": n} for b, n in self.r2_buckets.items()],
            "queues": {
                "producers": [{"binding": b, "queue": q} for b, q in self.queue_producers.items()],
                "consumers": [c.to_dict() for c in self.queue_consumers.values()],
            },
            **({"assets":dict(self.assets)} if self.assets else {}),
            "ratelimits": [{"binding": b, **s} for b, s in self.ratelimits.items()],
            "services": [{"binding": b, "service": n} for b, n in self.services.items()],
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
    path = manifest_path(project_dir)
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError:
        raise ManifestError(f"{path}: not found (a Hoshiko project needs a {MANIFEST_NAME})") from None
    except tomllib.TOMLDecodeError as exc:
        raise ManifestError(f"{path}: {exc}") from None
    return _validate(data, source=str(path))


def _target(value, what: str, source: str) -> str:
    if not isinstance(value, str) or not _TARGET.match(value):
        raise ManifestError(f"{source}: {what} must look like 'module:attribute', got {value!r}")
    return value


def _validate(data: dict, *, source: str) -> Manifest:
    try:
        return _validate_internal(_canonical(data, source), source=source)
    except ManifestError as exc:
        message = str(exc)
        for internal, canonical in _MESSAGE_WORDS:
            message = message.replace(internal, canonical)
        raise ManifestError(message) from None


def _validate_internal(data: dict, *, source: str) -> Manifest:
    known = {"name", "entrypoint", "python", "interface", "vars", "durable_objects", "databases", "routes",
             "triggers", "kv_namespaces", "r2_buckets", "queues", "services", "ratelimits", "assets", "workflows"}
    unknown = set(data) - known
    if unknown:
        names = {old: new for new, old in _SECTION_ALIASES.items()}
        raise ManifestError(f"{source}: unknown keys {sorted(names.get(k, k) for k in unknown)}")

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

    extra = _validate_extras(data, source, set(objects) | set(databases))

    raw_vars = data.get("vars", {})
    if not isinstance(raw_vars, dict):
        raise ManifestError(f"{source}: [vars] must be a table")
    variables: dict[str, str] = {}
    for key, value in raw_vars.items():
        _check_binding(key, source)
        if key in objects or key in databases or key in extra["bindings"]:
            raise ManifestError(f"{source}: var {key!r} has the same name as a binding")
        if not isinstance(value, (str, int, float, bool)):
            raise ManifestError(f"{source}: vars.{key} must be a string, number or boolean")
        variables[key] = value if isinstance(value, str) else str(value).lower() if isinstance(value, bool) else str(value)

    return Manifest(name=name, entrypoint=entrypoint, python=python, durable_objects=objects, databases=databases,
                    interface=interface, vars=variables, routes=extra["routes"], crons=extra["crons"],
                    scheduled_handler=extra["scheduled_handler"], kv_namespaces=extra["kv"], r2_buckets=extra["r2"],
                    queue_producers=extra["producers"], queue_consumers=extra["consumers"],
                    services=extra["services"], ratelimits=extra["ratelimits"], assets=extra["assets"], workflows=extra["workflows"])


_ROUTE = re.compile(r"^(\*|(\*\.)?[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*)$")
_QUEUE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_BUCKET = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,61}[a-z0-9])$")


def _table_list(data: dict, key: str, source: str) -> list[dict]:
    raw = data.get(key, [])
    if isinstance(raw, dict):  # [section.BINDING] style is accepted as well as [[section]]
        raw = [dict(v, binding=k) if isinstance(v, dict) else v for k, v in raw.items()]
    if not isinstance(raw, list) or not all(isinstance(x, dict) for x in raw):
        raise ManifestError(f"{source}: [[{key}]] must be an array of tables")
    return raw


def _keys(spec: dict, allowed: set[str], where: str, source: str) -> None:
    extra = set(spec) - allowed
    if extra:
        raise ManifestError(f"{source}: {where} unknown keys {sorted(extra)}")


def _number(spec: dict, key: str, default, lo, hi, where: str, source: str, integer: bool = False):
    value = spec.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (integer and not isinstance(value, int)):
        raise ManifestError(f"{source}: {where}.{key} must be a {'whole ' if integer else ''}number")
    if not lo <= value <= hi:
        raise ManifestError(f"{source}: {where}.{key} must be between {lo} and {hi}")
    return value


def _validate_extras(data: dict, source: str, taken: set[str]) -> dict:
    from ._cron import CronError, parse_cron

    used = set(taken)

    def claim(binding: str) -> None:
        _check_binding(binding, source)
        if binding in used:
            raise ManifestError(f"{source}: binding {binding!r} is declared more than once")
        used.add(binding)

    workflows=data.get("workflows",{})
    if not isinstance(workflows,dict): raise ManifestError(f"{source}: workflows must be a table")
    workflow_ids=set()
    for binding,spec in workflows.items():
        claim(binding)
        if not isinstance(spec,dict): raise ManifestError(f"{source}: workflow binding must be a table")
        _keys(spec,{"class","id"},"workflows",source)
        if 'id' in spec and (not isinstance(spec['id'],str) or not _NAMESPACE_ID.fullmatch(spec['id'])):
            raise ManifestError(f"{source}: workflow id must be a stable identifier")
        _target(spec.get("class"),"workflow class",source)
        identity=spec.get('id',spec.get('class'))
        if identity in workflow_ids: raise ManifestError(f"{source}: workflows with the same class need distinct explicit IDs")
        workflow_ids.add(identity)

    assets = data.get("assets", {})
    if not isinstance(assets,dict): raise ManifestError(f"{source}: assets must be a table")
    _keys(assets,{"directory","binding","worker_first","not_found_handling"},"assets",source)
    if assets:
        directory=assets.get("directory")
        if not isinstance(directory,str) or not directory or Path(directory).is_absolute() or any(p.startswith('.') for p in Path(directory).parts):
            raise ManifestError(f"{source}: assets.directory must be a relative public directory")
        if "binding" in assets: claim(assets["binding"])
        if type(assets.get("worker_first",False)) is not bool or assets.get("not_found_handling","404") not in ("404","spa"):
            raise ManifestError(f"{source}: invalid assets routing configuration")

    routes = data.get("routes", [])
    if not isinstance(routes, list) or not all(isinstance(r, str) and _ROUTE.match(r) for r in routes):
        raise ManifestError(f"{source}: routes must be a list of host names, '*.example.com' patterns or '*'")

    triggers = data.get("triggers", {})
    if not isinstance(triggers, dict):
        raise ManifestError(f"{source}: [triggers] must be a table")
    _keys(triggers, {"crons", "handler"}, "[triggers]", source)
    crons = triggers.get("crons", [])
    if not isinstance(crons, list) or not all(isinstance(c, str) for c in crons) or len(crons) > 20:
        raise ManifestError(f"{source}: triggers.crons must be a list of at most 20 cron expressions")
    for c in crons:
        try:
            parse_cron(c)
        except CronError as exc:
            raise ManifestError(f"{source}: triggers.crons: {exc}") from None
    handler = triggers.get("handler")
    if handler is not None:
        _target(handler, "triggers.handler", source)

    ratelimits = {}
    for spec in _table_list(data, "ratelimits", source):
        where = "[[ratelimits]]"
        _keys(spec, {"binding", "namespace_id", "simple"}, where, source)
        claim(spec.get("binding", ""))
        ns = spec.get("namespace_id")
        if not isinstance(ns, str) or not _NAMESPACE_ID.fullmatch(ns):
            raise ManifestError(f"{source}: ratelimits.namespace_id must be 1-128 letters, digits, '.', '_' or '-'")
        simple = spec.get("simple")
        if not isinstance(simple, dict):
            raise ManifestError(f"{source}: ratelimits.simple must be a table")
        _keys(simple, {"limit", "period"}, where + ".simple", source)
        limit = _number(simple, "limit", None, 1, 1_000_000_000, where, source, integer=True)
        period = _number(simple, "period", None, 10, 60, where, source, integer=True)
        if period not in (10, 60):
            raise ManifestError(f"{source}: ratelimits.simple.period must be 10 or 60")
        ratelimits[spec["binding"]] = {"namespace_id": ns, "simple": {"limit": limit, "period": period}}

    kv: dict[str, str] = {}
    for spec in _table_list(data, "kv_namespaces", source):
        _keys(spec, {"binding", "id"}, "[[kv_namespaces]]", source)
        claim(spec.get("binding", ""))
        ns = spec.get("id")
        if not isinstance(ns, str) or not _NAMESPACE_ID.match(ns):
            raise ManifestError(f"{source}: kv_namespaces.{spec['binding']}.id must be 1-128 letters, digits, '.', '_' or '-'")
        kv[spec["binding"]] = ns

    r2: dict[str, str] = {}
    for spec in _table_list(data, "r2_buckets", source):
        _keys(spec, {"binding", "bucket_name"}, "[[r2_buckets]]", source)
        claim(spec.get("binding", ""))
        bucket = spec.get("bucket_name")
        if not isinstance(bucket, str) or not _BUCKET.match(bucket):
            raise ManifestError(f"{source}: r2_buckets.{spec['binding']}.bucket_name must be 3-63 lowercase letters, digits or hyphens")
        r2[spec["binding"]] = bucket

    queues = data.get("queues", {})
    if not isinstance(queues, dict):
        raise ManifestError(f"{source}: [queues] must be a table")
    _keys(queues, {"producers", "consumers"}, "[queues]", source)
    producers: dict[str, str] = {}
    for spec in _table_list(queues, "producers", source):
        _keys(spec, {"binding", "queue"}, "[[queues.producers]]", source)
        claim(spec.get("binding", ""))
        q = spec.get("queue")
        if not isinstance(q, str) or not _QUEUE.match(q):
            raise ManifestError(f"{source}: queues.producers.{spec['binding']}.queue must be 1-63 lowercase letters, digits or hyphens")
        producers[spec["binding"]] = q
    consumers: dict[str, QueueConsumer] = {}
    for spec in _table_list(queues, "consumers", source):
        where = "[[queues.consumers]]"
        _keys(spec, {"queue", "max_batch_size", "max_batch_timeout", "max_retries", "retry_delay",
                     "dead_letter_queue", "handler", "binding"}, where, source)
        q = spec.get("queue")
        if not isinstance(q, str) or not _QUEUE.match(q):
            raise ManifestError(f"{source}: {where}.queue must be 1-63 lowercase letters, digits or hyphens")
        if q in consumers:
            raise ManifestError(f"{source}: queue {q!r} has more than one consumer")
        dlq = spec.get("dead_letter_queue")
        if dlq is not None and (not isinstance(dlq, str) or not _QUEUE.match(dlq) or dlq == q):
            raise ManifestError(f"{source}: {where}.dead_letter_queue must name another queue")
        h = spec.get("handler")
        if h is not None:
            _target(h, f"queues.consumers.{q}.handler", source)
        consumers[q] = QueueConsumer(
            queue=q,
            max_batch_size=_number(spec, "max_batch_size", 10, 1, 100, where, source, integer=True),
            max_batch_timeout=float(_number(spec, "max_batch_timeout", 5, 0, 60, where, source)),
            max_retries=_number(spec, "max_retries", 3, 0, 100, where, source, integer=True),
            retry_delay=float(_number(spec, "retry_delay", 0, 0, 43200, where, source)),
            dead_letter_queue=dlq,
            handler=h,
        )

    services: dict[str, str] = {}
    for spec in _table_list(data, "services", source):
        _keys(spec, {"binding", "service"}, "[[services]]", source)
        claim(spec.get("binding", ""))
        svc = spec.get("service")
        if not isinstance(svc, str) or not _APP_NAME.match(svc):
            raise ManifestError(f"{source}: services.{spec['binding']}.service must be an application name")
        services[spec["binding"]] = svc

    return {"routes": tuple(routes), "crons": tuple(crons), "scheduled_handler": handler, "kv": kv, "r2": r2,
            "producers": producers, "consumers": consumers, "services": services, "ratelimits": ratelimits, "assets": assets, "workflows": workflows, "bindings": used - set(taken)}


def _check_binding(binding: str, source: str) -> None:
    if binding == "caches":
        raise ManifestError(f"{source}: caches is reserved by the runtime")
    if not _BINDING.match(binding) or keyword.iskeyword(binding) or binding in _RESERVED_BINDINGS:
        raise ManifestError(f"{source}: invalid binding name {binding!r}")
    if binding.startswith("_"):
        raise ManifestError(f"{source}: binding names may not start with '_': {binding!r}")
