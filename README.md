# Hoshiko (星子)

Hoshiko runs HTTP applications in warm, native CPython 3.13 processes on a single host. An application
addresses a **Durable Object** by name, sends it a request, and the object keeps its state in its own
SQLite database. Only one handler runs at a time for a given object, and acknowledged writes survive
eviction, upgrades and restarts. HTTP workers can also share named SQLite databases (D1-style).

It follows the Cloudflare Workers model (a `fetch` entry point, an `env` of bindings, Durable Objects, a
D1-compatible database API and `[vars]`) on ordinary CPython, so any wheel works. Applications are written
with [Kitsune](https://github.com/avltree9798/kitsune), the default framework, and its ORM
[Pyloquent](https://github.com/avltree9798/pyloquent), or as a bare `fetch` handler or any ASGI app.

The full v1 specification is in [docs/SPEC.md](docs/SPEC.md).

## Quick start

```sh
pip install -e . kitsune-framework
hoshiko new shop && cd shop                          # a Kitsune application (--template minimal for a bare one)
hoshiko dev                                          # http://127.0.0.1:8787
```

Or run the bare example:

```sh
hoshiko dev examples/counter
curl -X POST http://127.0.0.1:8787/counters/blue   # {"value":1}
curl -X POST http://127.0.0.1:8787/counters/blue   # {"value":2}
```

Stop and start `hoshiko dev` again and the next call returns `{"value":3}`. State lives in
`examples/counter/.hoshiko`.

## Writing an application

A project has a `worker.toml`, Python source and a hash-locked `requirements.lock` (it can be empty).

```toml
name = "counter-service"
entrypoint = "app:fetch"
interface = "fetch"        # or "asgi": the entry point is an ASGI 3 application (with lifespan)
python = "3.13"

[vars]                     # plain-text environment values, read as env.GREETING
GREETING = "hello"

[durable_objects.counters]
class = "app:Counter"
namespace_id = "counters-v1"

[databases.catalogue]
database_id = "catalogue-v1"
migrations = "migrations/catalogue"
```

```python
from hoshiko import DurableObject, Request, Response

async def fetch(request: Request, env) -> Response:
    row = await env.catalogue.prepare("SELECT title FROM products WHERE sku = ?").bind("a1").first()
    return await env.counters.get_by_name("blue").fetch(request)

class Counter(DurableObject):
    def fetch(self, request: Request) -> Response:          # synchronous
        value = self.ctx.sql.execute("SELECT 1").fetchone()[0]
        return Response.json({"value": value})
```

### SDK

| Interface | Behaviour |
|---|---|
| `Request(url, method=, headers=, body=)` | `.method`, `.url`, `.path`, `.query_params`, `.headers` (repeated headers kept), `.body`, `.text()`, `.json()` |
| `Response(body, status=, headers=)` | `Response.text(...)`, `Response.json(...)`; read back with `.text_body()` / `.json_body()` |
| `env.<binding>.get_by_name(name)` | Returns a handle. No I/O, no database is created. Names are case-sensitive UTF-8, at most 1,024 encoded bytes. |
| `await handle.fetch(request)` | Returns after the object's transaction commits. Raises `Rejected`, `RolledBack` or `OutcomeUnknown`. |
| `self.ctx.sql.execute(sql, params)` | Bound parameters, `fetchone/fetchmany/fetchall`. Handles and cursors expire when the invocation ends. |
| `with self.ctx.sql.transaction():` | A savepoint inside the invocation's transaction: an exception rolls back only the block. |
| `DurableObject.fetch` | `def` or `async def`. |
| `db.prepare(sql).bind(*v)` | As in D1: `await .first()` (row or `None`), `await .first("col")` (one value), `await .all()` and `await .run()` (a `D1Result` with `.results`, `.success` and `.meta.changes / .last_row_id / .duration / .rows_read / .rows_written`), `await .raw(column_names=False)` (lists) |
| `await db.batch([stmts])` | One transaction; returns a list of `D1Result`. Any failure (`QueryError`) rolls back the whole batch. |
| `await db.exec(sql)` | Runs `;`-separated statements without parameters; returns `{"count", "duration"}`. |
| `await db.dump()` | The database as SQLite file bytes. |
| `hoshiko.get_env()` | The current `env` from anywhere in the process (for frameworks that do not pass it along). |
| `hoshiko.storage_path(*parts)` | The application's persistent directory (`HOSHIKO_STORAGE_DIR`), shared by versions. Use it for files; the deployment's source copy is replaced on upgrade. |

An ASGI app receives the env in `scope["extensions"]["hoshiko"]["env"]` as well. Responses are buffered and
subject to the response body limit; WebSockets and streaming are not part of v1.

Hoshiko owns every transaction. `BEGIN`/`COMMIT`/`ROLLBACK`/`SAVEPOINT` (use `ctx.sql.transaction()`),
`ATTACH`/`DETACH`, state-changing pragmas (other than `user_version`), `load_extension` and Hoshiko's
`_hoshiko_*` tables are refused.

### Kitsune and Pyloquent

`hoshiko new NAME` runs `kitsune new NAME --hoshiko`: a Kitsune application with `interface = "asgi"`, a
shared database bound as `DB` and Pyloquent's `hoshiko` driver as the default connection. Models then work
unchanged; queries go through the database service and a Pyloquent transaction is sent as one atomic batch.

- `python shokunin hoshiko:migrations` (or `pyloquent hoshiko:migrations`) compiles Pyloquent migrations into
  the `NNNN_*.sql` files Hoshiko applies on activation. Compiled files are never renumbered or rewritten.
- Inside a Durable Object, `pyloquent.hoshiko.object_manager(self.ctx)` runs models on the object's own
  database, with transactions as savepoints:

```python
from pyloquent import use_manager
from pyloquent.hoshiko import object_manager

class Board(DurableObject):
    async def fetch(self, request):
        with use_manager(object_manager(self.ctx)):
            note = await Note.create({"text": request.text()})
        return Response.json({"id": note.id})
```

- Kitsune's `storage/` (logs, sessions, caches, uploads) maps to `hoshiko.storage_path()`.
- `hoshiko dev` uses the current interpreter and keeps its `PYTHONPATH`, so source checkouts work; `hoshiko
  deploy` installs `requirements.lock`, which must then include Kitsune, Pyloquent and their dependencies.

If the entry point lets a delivery error escape, the response is 503 (`Rejected`) or 500 (others) with a
`hoshiko-outcome` header. Every response carries `hoshiko-request-id`.

### Delivery semantics

Each object invocation: take ownership → `BEGIN IMMEDIATE` → run the handler and fully serialise the
response → announce *committing* → `COMMIT` → reply.

| Outcome | Exception | Meaning |
|---|---|---|
| rejected | `Rejected` | The handler did not run (overload, queue deadline, lock unavailable). |
| rolled back | `RolledBack` | Exception, invalid response, executor death or timeout before commit. Instance discarded. |
| committed | — | The response corresponds to a committed transaction. A returned 4xx/5xx still commits. |
| unknown | `OutcomeUnknown` | The executor died after announcing commit. Hoshiko never replays it. |

Use a request ID stored in the same transaction if you need retry-safe writes. Filesystem, subprocess and
outbound HTTP effects are outside these guarantees. Shared database calls follow the same rules.

## Operating

```sh
hoshiko serve --data-dir /srv/hoshiko             # start or recover; empty dir waits for a deploy
hoshiko deploy ./my-app --data-dir /srv/hoshiko   # build venv from the lock, validate, activate
hoshiko status --data-dir /srv/hoshiko
hoshiko health ready --data-dir /srv/hoshiko      # exit status 0/1 (also: live)
hoshiko backup  --data-dir D --namespace counters --name blue -o blue.sqlite3
hoshiko restore --data-dir D --namespace counters --name blue -i blue.sqlite3 --yes
hoshiko backup  --data-dir D --database catalogue -o catalogue.sqlite3
hoshiko restore --data-dir D --database catalogue -i catalogue.sqlite3 --yes
```

`deploy` copies the source into an immutable deployment directory, creates a virtual environment with
the operator's CPython 3.13, installs `requirements.lock` with `pip --require-hashes --only-binary=:all:
--no-deps` (so markers and hashes select artefacts for this OS and processor, and incompatible locks fail
before activation), imports the entry point and classes in that interpreter, checks migration ledgers,
and then activates:

1. start the new pools without traffic;
2. pause admissions (503 with `Retry-After`) and drain the old HTTP requests and their object calls;
3. if the drain deadline passes, abort and resume the old deployment;
4. close old objects (releasing their locks), apply pending migrations per database, and switch the
   persisted active pointer in one control-database transaction;
5. route to the new pools.

A crash before the switch recovers the old version and after it the new one. A failed build, import or
migration leaves the current deployment serving. One data directory serves one application.

Migrations are `NNNN_description.sql` files. Each database's pending files apply in one transaction
with its checksummed ledger. Editing an applied file fails validation. A database ahead of the code (a
code rollback) is accepted; the code must be compatible with the schema.

The management socket is `DATA_DIR/run/manage.sock` (directory 0700, socket 0600, peer UID checked on Linux).

### Data directory

```
supervisor.lock          exclusive lock for the supervisor's lifetime
control/control.sqlite3  application IDs, deployments, active pointer
deployments/<app>/vN/    src/, venv/, deployment.json
objects/<app>/<hh>/<sha256>.sqlite3   one database + WAL per object identity
databases/<app>/<sha256>.sqlite3      shared databases
storage/<app>/                        the application's persistent files (HOSHIKO_STORAGE_DIR)
locks/<hh>/<sha256>.lock              per-object ownership locks (never unlinked)
run/manage.sock
```

Object identity is `(application ID, namespace ID, object name)`; the storage key is the SHA-256 of the
length-prefixed tuple, and the identity is recorded inside the database and verified on open.

### Process model

The supervisor owns the listening socket, management socket, admission, per-object queues and the
ownership directory. HTTP workers (async) and object executors (one invocation at a time, several cached
instances) are separate pools spawned with the deployment interpreter over Unix socket pairs; a database
service process serves shared databases with one serialised writer per database. Children watch a
liveness pipe whose only writer is the supervisor and exit when it dies. An executor takes the object's
`flock` before opening its database and holds it until the connection closes, so a replacement never
overlaps a slow-exiting old owner. Timed-out executors are killed and reaped before their objects move.

### Limits and defaults

| Setting | Default | Flag |
|---|---|---|
| HTTP workers / executors | 1 / 1 | `--http-workers`, `--executors` |
| Admitted HTTP requests | 1,024 | `--max-admitted` |
| Request / response body | 1 MiB | `--max-body` (413 when exceeded) |
| Headers | 64 KiB, 100 fields | |
| Per-object / global object queue | 1,024 / 8,192 | `--max-object-queue`, `--max-global-queue` |
| Queue deadline / invocation deadline | 30 s / 30 s | `--queue-deadline`, `--invocation-deadline` |
| Drain deadline | 30 s | `--drain-deadline` |
| Object lock wait | 10 s | `--lock-wait` |
| Cached objects per executor / idle eviction | 64 / 60 s | `--idle-eviction` |
| Database queue per database | 1,024 | `--max-database-queue` |
| SQL length / parameters | 100 KiB / 100 | |
| Statement deadline / result rows / result bytes | 10 s / 10,000 / 8 MiB | |
| Object name | 1,024 UTF-8 bytes | |

Pre-dispatch overload returns 503. SQLite connections use WAL, `synchronous=FULL`, `foreign_keys=ON` and a
5 s busy timeout. Logs are JSON lines on stderr with request ID, version, namespace, hashed object
identity, queue and execution times and outcome.

## Platforms

| Target | CI runners |
|---|---|
| `linux-amd64` | ubuntu-24.04, ubuntu-22.04 (glibc 2.35, declared minimum) |
| `linux-arm64` | ubuntu-24.04-arm, ubuntu-22.04-arm (glibc 2.35, declared minimum) |
| `darwin-arm64` | macos-15 (declared minimum) |
| `darwin-amd64` | macos-15-intel (declared minimum) |

GitHub no longer offers macOS 14 runners, so macOS 15 is the tested minimum on both Mac targets.

Hoshiko needs CPython 3.13 and SQLite 3.35 or later (checked at start-up, along with WAL and file locking
in the data directory). Use local persistent storage, not a network file system.

## Tests

```sh
pip install -e ".[test]"
pytest
```

The suite runs real supervisors and covers the section 10 acceptance criteria: the reference counter
and restart, 1,000 concurrent first accesses, independent progress, rollback, executor death before
commit, lost acknowledgement, supervisor recovery without overlap, upgrade continuity with crashes on
both sides of the switch, failed activation, overload and cancellation, storage failure, backups,
shared-database visibility/atomicity/operations, a locked native wheel, ASGI apps, the D1-compatible
API, and (when Kitsune and Pyloquent are installed, as in the CI `frameworks` job) a scaffolded Kitsune
application using Pyloquent models on a shared database and inside Durable Objects. Some tests use the
`HOSHIKO_TEST_FAULTS` environment variable for fault injection; never set it in production.
