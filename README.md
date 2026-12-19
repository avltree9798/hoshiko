# Hoshiko (星子)

Hoshiko (星子, "star child") runs Python applications, each one a **hoshi** (星, star), in warm, native
CPython 3.13 processes on a single host. A hoshi addresses a **kura** (蔵, storehouse) by name, sends it a
request, and the kura keeps its state in its own SQLite database. Only one handler runs at a time for a
given kura, and acknowledged writes survive eviction, upgrades and restarts. A hoshi can also share named
SQLite databases, keep values in **stores** and files in **buckets**, use **queues** and cron
**triggers**, and call other hoshi through **links**.

The programming model will feel familiar if you know serverless edge platforms (a `fetch` entry point, an
`env` of bindings, a prepared-statement database API compatible with D1), but it runs on ordinary
CPython, so any wheel works. Applications are written
with [Kitsune](https://github.com/avltree9798/kitsune), the default framework, and its ORM
[Pyloquent](https://github.com/avltree9798/pyloquent), or as a bare `fetch` handler or any ASGI app.

| Hoshiko | Meaning | Configured with |
|---|---|---|
| hoshi | an application (a project with a `hoshi.toml`) | `hoshi.toml` |
| kura | a named, stateful object with its own SQLite database | `[kura.NAME]`, `class Counter(hoshiko.Kura)` |
| database | a SQLite database shared by a hoshi's workers | `[databases.NAME]` |
| store | a key-value store | `[[stores]]` (`hoshiko.Store`) |
| bucket | file (object) storage | `[[buckets]]` (`hoshiko.Bucket`) |
| queue | a durable message queue | `[[queues.producers]]`, `[[queues.consumers]]` |
| trigger | a cron schedule | `[triggers]` |
| link | a call to another hoshi on the same host | `[[links]]` (`hoshiko.Link`) |

Projects written with the earlier Workers-style names (`worker.toml`, `[durable_objects]`,
`DurableObject`, `[[kv_namespaces]]`, `[[r2_buckets]]`, `[[services]]`) keep working unchanged.

The full v1 specification is in [docs/SPEC.md](docs/SPEC.md) (written with the earlier names).

## Installation

Hoshiko is not on PyPI yet; install it from a clone. It needs CPython 3.13 and SQLite 3.35 or later on
Linux or macOS (amd64 or arm64).

```sh
git clone https://github.com/avltree9798/hoshiko.git
cd hoshiko
python3.13 -m venv .venv
source .venv/bin/activate
pip install -e ".[console]"         # the `hoshiko` command and its dashboard; add ",test" for the tests
pip install kitsune-framework       # (included in [console]) the default framework for `hoshiko new`
hoshiko --version
```

`-e` (editable) means a `git pull` updates the installed command. For a server, see
[Running with Docker](#running-with-docker), or install the same way and run `hoshiko serve` under your
service manager (systemd, launchd) as one dedicated user.

## Quick start

```sh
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

## Run the whole stack

The full setup is a server (`hoshiko serve`) that hosts your hoshi on port 8787, plus its dashboard and
remote-deploy API on port 8788.

### Locally

From a clone with the virtual environment active (see [Installation](#installation)):

```sh
# terminal 1: the server, with the dashboard on loopback
hoshiko serve --data-dir ./data --admin 127.0.0.1:8788

# terminal 2: a first hoshi
hoshiko deploy examples/counter --data-dir ./data
curl -X POST http://127.0.0.1:8787/counters/blue   # {"value":1}
```

Run `hoshiko console-setup --data-dir ./data`, then open <http://127.0.0.1:8788> and enter the
setup code to create the owner account.
You get the overview, versions and rollback, the code editor, secrets, the SQL console and live logs.
Deploy more hoshi from the dashboard's Deploy page, from its Code tab, or from any terminal with an API
token from the dashboard's API tokens page:

```sh
export HOSHIKO_REMOTE=http://127.0.0.1:8788 HOSHIKO_TOKEN=hsk_...
cd my-app && hoshiko deploy
```

Stop the server with Ctrl-C. Everything (versions, databases, kura, secrets) is kept in `./data`, and the
next `hoshiko serve --data-dir ./data` brings the same hoshi back.

### With Docker

```sh
docker compose up -d --build                                          # apps :8787, dashboard 127.0.0.1:8788
docker compose exec hoshiko hoshiko deploy /apps/counter --data-dir /data
curl -X POST http://127.0.0.1:8787/counters/blue
```

Run `docker compose exec hoshiko hoshiko console-setup --data-dir /data`, then open
<http://127.0.0.1:8788> and enter the setup code to create the owner account.
`compose.yaml` mounts `examples/` as `/apps`; point that
volume at your own projects, or deploy from your machine with `hoshiko deploy --remote
http://127.0.0.1:8788`. Data lives in the `hoshiko-data` volume, so `docker compose down` and `up` keep it.

To reach the dashboard from another machine, put an HTTPS proxy in front of port 8788 or give `serve`
a certificate (see [Dashboard and remote deploys](#dashboard-and-remote-deploys)).

## Writing an application

A project has a `hoshi.toml`, Python source and a hash-locked `requirements.lock` (it can be empty).

```toml
name = "counter-service"
entrypoint = "app:fetch"
interface = "fetch"        # or "asgi": the entry point is an ASGI 3 application (with lifespan)
python = "3.13"

[vars]                     # plain-text environment values, read as env.GREETING
GREETING = "hello"

[kura.counters]
class = "app:Counter"
namespace_id = "counters-v1"

[databases.catalogue]
database_id = "catalogue-v1"
migrations = "migrations/catalogue"
```

```python
from hoshiko import Kura, Request, Response

async def fetch(request: Request, env) -> Response:
    row = await env.catalogue.prepare("SELECT title FROM products WHERE sku = ?").bind("a1").first()
    return await env.counters.get_by_name("blue").fetch(request)

class Counter(Kura):
    def fetch(self, request: Request) -> Response:          # synchronous
        value = self.ctx.sql.execute("SELECT 1").fetchone()[0]
        return Response.json({"value": value})
```

### Vars and secrets

An application's configuration comes from two places, and both are read the same way: as attributes of
`env` (`env.GREETING`, `env.API_KEY`), or `hoshiko.get_env()` from code that isn't handed `env`.

| | Where it lives | Use it for |
|---|---|---|
| **Vars** | `[vars]` in `hoshi.toml`, deployed with the code | Non-sensitive settings: names, feature flags, URLs. |
| **Secrets** | The server's control database, set with `hoshiko secret` | Keys, passwords, tokens: anything that must not be in the repository. |

```sh
# on the server (secrets belong to the app name, so they can be set before its first deploy)
echo -n "sk_live_..." | hoshiko secret put API_KEY --app shop --data-dir /srv/hoshiko
hoshiko secret put DB_PASSWORD --app shop --data-dir /srv/hoshiko     # prompts, nothing echoed
hoshiko secret list   --app shop --data-dir /srv/hoshiko              # names only; values are never shown
hoshiko secret delete API_KEY --app shop --data-dir /srv/hoshiko
```

- Values are text. A var's number or boolean becomes a string (`true`, `42`).
- Secrets persist across deploys. Changing one restarts that app's processes so the new value takes
  effect; other apps keep serving.
- A secret can't share a name with a binding or a var (`hoshiko secret put` refuses; one that becomes a
  clash after a deploy is ignored with a warning).
- Locally, `hoshiko dev` also reads a `.dev.vars` file in the project (`NAME=value` lines, `#` comments,
  optional quotes) and gives its values precedence over stored secrets. Keep it out of version control;
  the notes example ships a `.dev.vars.example`.
- Hoshiko does not put vars or secrets in `os.environ`, so one application's secrets never reach another
  or a subprocess by accident. Kitsune reads them for its `env()` helper: set `APP_KEY` as a secret
  (`python shokunin key:generate --show | hoshiko secret put APP_KEY --app NAME`) instead of deploying a `.env`.
- Secrets are stored unencrypted in the data directory's control database, like the application data
  itself, so keep the data directory private (`0700`, owned by the service user).

### SDK

| Interface | Behaviour |
|---|---|
| `Request(url, method=, headers=, body=)` | `.method`, `.url`, `.path`, `.query_params`, `.headers` (repeated headers kept), `.body`, `.text()`, `.json()` |
| `Response(body, status=, headers=)` | `Response.text(...)`, `Response.json(...)`; read back with `.text_body()` / `.json_body()` |
| `env.<binding>.get_by_name(name)` | Returns a handle. No I/O, no database is created. Names are case-sensitive UTF-8, at most 1,024 encoded bytes. |
| `await handle.fetch(request)` | Returns after the object's transaction commits. Raises `Rejected`, `RolledBack` or `OutcomeUnknown`. |
| `self.ctx.sql.execute(sql, params)` | Bound parameters, `fetchone/fetchmany/fetchall`. Handles and cursors expire when the invocation ends. |
| `with self.ctx.sql.transaction():` | A savepoint inside the invocation's transaction: an exception rolls back only the block. |
| `Kura.fetch` | `def` or `async def`. |
| `db.prepare(sql).bind(*v)` | As in D1: `await .first()` (row or `None`), `await .first("col")` (one value), `await .all()` and `await .run()` (a `D1Result` with `.results`, `.success` and `.meta.changes / .last_row_id / .duration / .rows_read / .rows_written`), `await .raw(column_names=False)` (lists) |
| `await db.batch([stmts])` | One transaction; returns a list of `D1Result`. Any failure (`QueryError`) rolls back the whole batch. |
| `await db.exec(sql)` | Runs `;`-separated statements without parameters; returns `{"count", "duration"}`. |
| `await db.dump()` | The database as SQLite file bytes. |
| `hoshiko.get_env()` | The current `env` from anywhere in the process (for frameworks that do not pass it along). |
| `hoshiko.storage_path(*parts)` | The application's persistent directory (`HOSHIKO_STORAGE_DIR`), shared by versions. Use it for files; the deployment's source copy is replaced on upgrade. |

An ASGI app receives the env in `scope["extensions"]["hoshiko"]["env"]` as well. Buffered responses are
subject to the response body limit; `Response.stream(...)` (or an ASGI body sent with `more_body`) streams
instead, and ASGI `websocket` scopes are supported.

Hoshiko owns every transaction. `BEGIN`/`COMMIT`/`ROLLBACK`/`SAVEPOINT` (use `ctx.sql.transaction()`),
`ATTACH`/`DETACH`, state-changing pragmas (other than `user_version`), `load_extension` and Hoshiko's
`_hoshiko_*` tables are refused.

### Kitsune and Pyloquent

[examples/bookshelf](examples/bookshelf) is a complete Kitsune application with Pyloquent models on the
shared database, a kura using Pyloquent, and a queue consumer and cron job using the same models.

`hoshiko new NAME` runs `kitsune new NAME --hoshiko`: a Kitsune application with `interface = "asgi"`, a
shared database bound as `DB` and Pyloquent's `hoshiko` driver as the default connection. Models then work
unchanged; queries go through the database service and a Pyloquent transaction is sent as one atomic batch.

- `python shokunin hoshiko:migrations` (or `pyloquent hoshiko:migrations`) compiles Pyloquent migrations into
  the `NNNN_*.sql` files Hoshiko applies on activation. Compiled files are never renumbered or rewritten.
- Inside a kura, `pyloquent.hoshiko.object_manager(self.ctx)` runs models on the object's own
  database, with transactions as savepoints:

```python
from pyloquent import use_manager
from pyloquent.hoshiko import object_manager

class Board(Kura):
    async def fetch(self, request):
        with use_manager(object_manager(self.ctx)):
            note = await Note.create({"text": request.text()})
        return Response.json({"id": note.id})
```

- Kitsune's `storage/` (logs, sessions, caches, uploads) maps to `hoshiko.storage_path()`.
- Kitsune's `env()` sees the app's vars and secrets, so `APP_KEY` and credentials are set with
  `hoshiko secret put` rather than a deployed `.env` (see [Vars and secrets](#vars-and-secrets)).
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

## Development features

[examples/notes](examples/notes) uses every feature below, with
[examples/gateway](examples/gateway) in front of it through a link; its README lists a
command to try for each one.

### Bindings and events

```toml
routes = ["shop.example.com", "*.shop.example.com"]   # host routing when several apps share a host

[triggers]
crons = ["*/5 * * * *", "@daily"]                      # UTC; calls scheduled(event, env, ctx)

[[stores]]
binding = "CACHE"
id = "cache-v1"

[[buckets]]
binding = "FILES"
bucket = "files-v1"

[[queues.producers]]
binding = "JOBS"
queue = "jobs"

[[queues.consumers]]
queue = "jobs"                 # calls queue(batch, env, ctx)
max_batch_size = 10
max_batch_timeout = 5
max_retries = 3
dead_letter_queue = "jobs-dead"

[[links]]
binding = "AUTH"
hoshi = "auth"                 # another hoshi on this host
```

| Interface | Behaviour |
|---|---|
| `await env.CACHE.get(key, type="text"/"json"/"bytes")`, `.get_with_metadata`, `.put(key, value, expiration_ttl=, metadata=)`, `.delete`, `.list(prefix=, cursor=)` | Key-value store (TTL at least 60 s). |
| `await env.FILES.put(key, data, http_metadata=, custom_metadata=)`, `.get(key, range=)`, `.head`, `.delete`, `.list(prefix=, delimiter=)` | File storage; `get` returns an `R2ObjectBody` (`.bytes()`, `.text()`, `.json()`, `.write_http_metadata(headers)`). |
| `await env.JOBS.send(body)`, `.send_batch([...], delay_seconds=)` | Durable queue. In `queue(batch, env)`, call `message.ack()` / `message.retry(delay_seconds=)`; unacknowledged messages are acked when the handler returns and retried when it raises. |
| `async def scheduled(event, env, ctx)` | `event.cron`, `event.scheduled_time` (ms), `ctx.wait_until(coro)`. |
| `await env.AUTH.fetch(request)` | Calls the `auth` application in-process, without the network. |
| `self.ctx.storage.set_alarm(ms_or_datetime)`, `get_alarm()`, `delete_alarm()` | Kura alarms; `def alarm(self, info)` runs in a transaction and retries with backoff (up to 6 attempts). |
| `Response.stream(async_iterable)` | Chunked response, for server-sent events and large bodies. |
| `return hoshiko.websocket(handler)` | Accept a WebSocket upgrade; `async def handler(ws)`: `async for msg in ws`, `await ws.send(...)`, `await ws.close()`. |

### Default application URLs

Applications without explicit `routes` receive `<app-name>.<base-domain>`. Set the server's base
domain in a `.env` file in the directory where you start `hoshiko serve` (or `hoshiko dev`):

```dotenv
HOSHIKO_BASE_DOMAIN=localhost
```

For example, `notes` is available at `http://notes.localhost:8787` with the default listen port.
The dashboard displays the full generated address, including the actual port used locally.
For public hosting:

```dotenv
HOSHIKO_BASE_DOMAIN=apps.example.com
HOSHIKO_PUBLIC_URL=https://apps.example.com
```

This produces `https://notes.apps.example.com`, without the internal listener port. Public domains
use HTTPS by default; `HOSHIKO_PUBLIC_URL` optionally sets the public scheme and port and must match
the base domain. Point wildcard DNS (`*.apps.example.com`) to your server and configure your HTTPS
proxy/certificate for that wildcard, preserving the request's Host header. These settings configure
routing and links; they do not provision DNS or certificates.

Environment variables override `.env`; restart the server to apply changes. The server reads only
these routing settings from `.env`, without injecting its contents into app environments. See
`.env.example`. Explicit exact and wildcard routes take priority over generated addresses, followed
by an explicit `routes = ["*"]` catch-all. With multiple applications, unknown hosts return 404.
A single app keeps accepting any host during local development; public `serve` instances require
a matching host even with one app. Apps with explicit routes do not receive generated addresses.

### Rate limiting

Rate-limiting bindings enforce a fixed-window request budget across all HTTP workers of an
application on one Hoshiko server:

```toml
[[ratelimits]]
binding = "API_LIMITER"
namespace_id = "api-v1"
simple = { limit = 100, period = 60 }
```

```python
result = await env.API_LIMITER.limit(key=authenticated_user_id)
if not result.success:
    return Response.text("Too many requests", status=429)
```

`limit` is a positive integer (up to one billion); `period` is 10 or 60 seconds. Keys must be
non-empty strings of at most 1,024 UTF-8 bytes. Results support `.success` and `["success"]`.
Choose a key from a trusted identity, such as an authenticated user or API token identifier.

Counters are atomic and persist across deploys and server restarts until their window expires.
Bindings with the same namespace and period within an application share counters, even when their
thresholds differ; different applications are isolated. Windows align to Unix time boundaries,
so traffic can burst on either side of a boundary. Denied calls do not consume budget.
Expired counters are removed on the next limiter call. A server holds at most 100,000 live
namespace/key/period counters; exceeding capacity raises `BindingError`, as do storage errors.
This is a local, exact fixed-window limiter, with different scope and accuracy semantics from
Cloudflare's distributed rate limiter. Limits are enforced when application code calls the binding.

### Tooling

```sh
hoshiko dev app-a app-b                      # several apps on one port; reloads on file changes (--no-reload)
hoshiko trigger scheduled [--cron EXPR]      # run the scheduled handler now
hoshiko d1 execute DB --command "SELECT ..." # or --file schema.sql; --json for raw results
hoshiko tail [--search TEXT] [--status 500]  # live logs from the running server
echo -n value | hoshiko secret put API_KEY   # also: secret list, secret delete
```

These commands default to `--data-dir ./.hoshiko` (the `hoshiko dev` directory) and take `--app` when
several applications are active. See [Vars and secrets](#vars-and-secrets) for how secrets work.

`hoshiko.testing.DevServer` runs a project under `hoshiko dev` for tests, and pytest gets a
`hoshiko_dev` fixture automatically:

```python
def test_home(hoshiko_dev):
    server = hoshiko_dev("path/to/project")
    assert server.get("/").status == 200
    server.trigger_scheduled()
    assert server.execute_sql("DB", "SELECT count(*) AS n FROM jobs")[0]["rows"] == [{"n": 1}]
```

## Operating

`hoshiko deploy`, `status`, `health`, `backup`, `restore` and the other management commands talk to a
running server through its data directory, so start `hoshiko serve` first (in another terminal, or as a
service) and point both at the same `--data-dir`. `hoshiko dev` is different: it runs one project on its
own and needs no server. With `--remote URL` (see "Dashboard and remote deploys" below) the same
commands reach a server on another machine.

```sh
# terminal 1: the server
hoshiko serve --data-dir /srv/hoshiko
# terminal 2: deploy into it
hoshiko deploy ./my-app --data-dir /srv/hoshiko
curl http://127.0.0.1:8787/
```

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
migration leaves the current deployment serving. A data directory can serve several applications
(each deployed separately); requests are routed by `routes`, with `<app-name>.<base-domain>` as the
default host for an application without routes.

Migrations are `NNNN_description.sql` files. Each database's pending files apply in one transaction
with its checksummed ledger. Editing an applied file fails validation. A database ahead of the code (a
code rollback) is accepted; the code must be compatible with the schema.

The management socket is `DATA_DIR/run/manage.sock` (directory 0700, socket 0600, peer UID checked on Linux).

### Adding and updating applications

One server hosts any number of applications. `hoshiko deploy PROJECT` installs the project as a new
application if its `name` is new, or as the next version of that application if it already runs there.
Other applications keep serving throughout.

```sh
hoshiko deploy ./shop    --data-dir /srv/hoshiko   # name = "shop"  -> new app, version 1
hoshiko deploy ./blog    --data-dir /srv/hoshiko   # name = "blog"  -> a second app
hoshiko deploy ./shop    --data-dir /srv/hoshiko   # shop version 2, zero downtime
hoshiko status --data-dir /srv/hoshiko             # every app, its version and pools
```

Give each application `routes = ["shop.example.com"]` in its manifest so requests reach it by host
name; an application without routes is reachable at `<app-name>.<base-domain>`. With several apps,
unclaimed hosts return 404; use `routes = ["*"]` for an explicit catch-all. A single app remains
reachable through any host in `hoshiko dev` or when the base domain is `localhost`. Put a TLS-terminating
proxy (Caddy, nginx, a load balancer) in front and forward all hosts to Hoshiko's port.

### Dashboard and remote deploys

`hoshiko serve --admin 127.0.0.1:8788` adds an admin server next to the application port: a web
dashboard and an HTTP API that lets you deploy from another machine. It does everything the local
management commands do, through the same build, validation and zero-downtime activation.

```sh
# on the server
hoshiko serve --data-dir /srv/hoshiko --admin 127.0.0.1:8788
# then open the admin URL, create your account, and make an API token on the API tokens page
# (or, without the browser: hoshiko token create laptop --data-dir /srv/hoshiko)

# on your machine, in the project folder
export HOSHIKO_REMOTE=https://deploy.example.com HOSHIKO_TOKEN=hsk_...
hoshiko deploy                     # packs, uploads, builds, activates; progress streams back
hoshiko status
hoshiko tail --app shop
hoshiko secret put API_KEY --app shop < api_key.txt
hoshiko d1 execute catalogue --app shop --command "SELECT count(*) FROM books"
hoshiko rollback --app shop        # back to the previous version (or --version N)
```

The dashboard is itself a Kitsune hoshi, `hoshiko-console`, that the server builds and runs for you
(it needs `pip install 'hoshiko[console]'`, which the Docker image includes; without Kitsune the admin
URL says what is missing, and the API keeps working). It does not appear in `hoshiko status` or take
any of your routes. Its accounts, invites and sign-in sessions live in its own D1 database,
`hoshiko-console`, in the data directory.

- **Accounts**: on a new server, the operator runs `hoshiko console-setup --data-dir DIR` as the
  service user and enters the code on the dashboard registration page. The code expires after 15
  minutes, on restart, or when a replacement is issued. Once the owner exists, sign-up needs an
  invite: Team → "Create invite link" makes a one-time link that expires in 7
  days. Passwords (at least 10 characters) are stored as scrypt hashes. Five wrong passwords for an
  email from one address lock it out for five minutes. The owner can remove people, which also revokes
  their API tokens.
- **API tokens**: each person makes their own on the API tokens page for `hoshiko deploy --remote`
  and CI; a token is shown once. `hoshiko token create/list/revoke` on the server still works, for a
  first token or for machines.

Nothing needs configuring by hand: the server generates the dashboard's encryption key (`APP_KEY`)
and passes it, with the address of the management socket, straight into the dashboard's processes,
overriding any `APP_KEY` in the shell that started `hoshiko serve`. Do not run `shokunin key:generate`
in `src/hoshiko/console`; if you did, delete the `.env` it wrote there. If a dashboard page fails, its
error and traceback are printed in the `hoshiko serve` output (and `hoshiko tail --app hoshiko-console`).

Once signed in:

- **Applications**: search and filter hoshi, visit their URLs, and open a routes-to-bindings overview.
- **Deployments**: each build with its status and error, and one-click activation of an earlier version
  (rollback).
- **Code**: edit the hoshi's files in the browser with Monaco, the editor of VS Code, then "Save all
  and deploy" to build them as a new version (see below).
- **Variables & secrets**: a searchable table with add, edit, replace and delete modals. Secret input is
  masked by default and existing secret values are never returned. Variables are plain text.
- **Resources**: storage browsers with metadata, TTLs and binary upload/download; response cache inspection; transactional Kura RPC; and an SQL console for each database binding.
- **Schedules**: cron triggers with "Run now", and queue depths.
- **Settings**: compact summaries and modal editors for runtime, routes, resource bindings, assets,
  rate limits and cron triggers. "Download hoshi.toml" exports the deployed configuration without secret values.
- **Metrics**: HTTP request counts, 5xx error rate, mean duration, approximate P99, traffic charts and
  status/version breakdowns. Filter by deployment and the last hour, 6 hours or 24 hours.
- **Live logs**: the `hoshiko tail` stream, filterable by hoshi and text.
- **Deploy**: drop a `.tar.gz` or `.zip` of a project (with `hoshi.toml` at its top level).

The code editor works on an editable copy of each hoshi's source (`DATA_DIR/workspaces/`), made from
the active version the first time you open it; deployed versions themselves stay read-only. Saving
changes only that copy. Deploying it runs the usual build, validation and zero-downtime switch, so a
broken edit fails the build and the current version keeps serving, and every editor deploy is a
version you can roll back. If the hoshi is later deployed from somewhere else, the editor says so and
offers to load the active version's source. Files over 1 MiB and binary files are not editable.

Application manifests are hidden in the code editor; use Settings to change configuration. Settings
changes build a new version from the active source, without publishing pending code-editor changes.
They are validated like CLI deploys, leave the previous version active if the build fails, and reject
updates based on an outdated version. An unchanged editor manifest is brought forward after a successful
settings deploy while code edits are preserved. Download the deployed `hoshi.toml` into your local
project and commit it to keep dashboard changes in sync with source control. App names are fixed
identifiers; runtime fields and bindings are editable, and stored data is retained when bindings are removed.

Metrics are stored in `metrics.sqlite3` as minute rollups, retained for 24 hours and flushed every two
seconds (also on reads and clean shutdown). An abrupt crash may lose the last unflushed metrics. They
collect application ID, version, response status and duration histograms, without request URLs, headers
or bodies. Durations include response streaming; P99 is a histogram upper-bound estimate. WebSockets,
internal service calls, CPU time and startup time are not included.

Monaco is bundled with Hoshiko (`src/hoshiko/dashboard/monaco`), so the editor needs no internet
access and the dashboard loads nothing from other sites. To upgrade it, change `MONACO_VERSION` in
`src/hoshiko/_admin.py` and run `python scripts/vendor_monaco.py`, which checks the npm tarball against
the registry's SHA-512 before unpacking it.

`hoshiko deploy --remote` uploads the project as `deploy` would copy it, leaving out `.git`, virtual
environments, `__pycache__`, other dot-folders and the local-only `.dev.vars` and `.env` files. The
server builds with its own Python and package index (`--index-url` is passed through; `--find-links`,
`--no-index` and `--python` are local-only). Backups and restores read and write files on the server, so
they stay local commands.

Security:

- Existing unscoped operator tokens grant full control. New dashboard tokens can be scoped to
  applications and capabilities. Create one per person or CI job, and revoke it with `hoshiko token revoke NAME` (`hoshiko token list` shows when
  each was last used). Only a SHA-256 digest of each token is stored.
- Owners can grant per-application access through Team. Any grant that permits deploying or editing
  application code should go only to people and automation trusted with the service user's privileges. Run mutually untrusted applications in separate
  OS-isolated instances with separate data directories.
- The admin server refuses a non-loopback address without TLS. Either give it a certificate
  (`--admin-tls-cert cert.pem --admin-tls-key key.pem`; clients trust a private CA with `--cacert` or
  `HOSHIKO_CACERT`), or keep it on 127.0.0.1 behind an HTTPS reverse proxy, for example with Caddy:
  `deploy.example.com { reverse_proxy 127.0.0.1:8788 }`.
- Twenty failed API token attempts from one address within five minutes block that address for the
  rest of the window. Deploys, rollbacks and secret changes are logged with the token's name.
- Dashboard sessions use an HttpOnly, SameSite=Strict cookie (Secure when the admin server has TLS),
  every form and dashboard API call needs a CSRF token, and the pages forbid framing and inline
  scripts. The dashboard reaches the server through its management socket, which only it is given.
- Uploads are capped at 64 MiB (`--admin-max-upload MIB`). Archives may hold only regular files and
  folders, and paths that escape the project are rejected.
- Secrets are stored unencrypted by Hoshiko. Use encrypted storage and backups when you need
  encryption at rest. Run the service as a dedicated account that owns its private data directory.

### Running with Docker

The repository's `Dockerfile` runs `hoshiko serve` with the data directory on a volume. Applications are
not baked into the image: each deploy builds its own virtual environment inside the volume, so you add
and upgrade apps without rebuilding or restarting the container.

```sh
docker build -t hoshiko .
docker run -d --init --name hoshiko -p 8787:8787 \
    -v hoshiko-data:/data -v "$PWD/apps:/apps:ro" hoshiko

docker exec hoshiko hoshiko deploy /apps/shop --data-dir /data     # deploy (or upgrade) an app
docker exec hoshiko hoshiko status --data-dir /data
docker exec -i hoshiko hoshiko secret put API_KEY --app shop --data-dir /data < api_key.txt
docker exec hoshiko hoshiko tail --data-dir /data
```

Or with Compose (`compose.yaml` mounts `examples/` as `/apps`):

```sh
docker compose up -d
docker compose exec hoshiko hoshiko deploy /apps/counter --data-dir /data
curl -X POST localhost:8787/counters/blue
```

- Run management commands with `docker exec`: they must run as the container's `hoshiko` user, the
  only user the management socket accepts.
- The project directory only needs to be readable during `deploy`, which copies it into `/data`.
- `deploy` installs each app's `requirements.lock` from PyPI, so the container needs outbound access
  (or pass `--find-links` / `--index-url` to point at your own wheels).
- Keep `--init` (`init: true` in Compose) and allow at least the drain deadline (30 s by default) for
  `docker stop`, so requests finish before the container exits.
- For a whole-server backup, stop the service and copy the entire data directory or volume,
  including its control database. Rehearse restoring to a separate instance with the same data path
  and runtime version; verify sign-in, deployed versions, and a known application read. For an
  individual kura or database, use `hoshiko backup` online.
- The image also starts the admin server on port 8788 inside the container. Publish it only on the
  host's loopback (`-p 127.0.0.1:8788:8788`, as `compose.yaml` does) and put an HTTPS proxy in front to
  reach it from elsewhere; never publish it on a public interface, because inside the container it
  speaks plain HTTP. To set up the first owner, run
  `docker exec hoshiko hoshiko console-setup --data-dir /data`. A token without the browser is
  `docker exec hoshiko hoshiko token create NAME --data-dir /data`.

The image uses a digest-pinned Python base and installs hash-locked server dependencies. To refresh
the lock after reviewing dependency updates:

```sh
uv pip compile pyproject.toml requirements-server.in --extra console --universal --python-version 3.13 \
    --only-binary :all: --generate-hashes --no-annotate --no-header -o requirements-server.lock
```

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
uploads/                 projects received by the admin server while they build (removed afterwards)
workspaces/<app>/src/    the dashboard code editor's editable copy of each application's source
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
application using Pyloquent models on a shared database and inside kura. Some tests use the
`HOSHIKO_TEST_FAULTS` environment variable for fault injection; never set it in production.

## Platform console and SDK extensions

The console includes compact settings with modal editors, variables and write-only secrets,
HTTP metrics, a request playground, storage and queue browsers, cache inspection, Kura RPC,
scoped API tokens and team permissions, isolated previews, and durable workflow run inspection.
The Code editor groups source into a collapsible directory tree and preserves unsaved buffers while switching files.
Release Manager adds named frozen builds, change review, readiness checks, promotion and guarded rollback.
Configuration is edited through Settings and exported
with **Download hoshi.toml**. Use `hoshiko config diff` and `hoshiko config pull` to synchronize
local configuration after dashboard changes.

See [Platform API and SDK guide](docs/PLATFORM_API.md) for endpoint contracts, capability grants,
static assets, response caching, explicit RPC, workflow semantics, limits, and examples.


### Built-in documentation and security showcase

Open **Documentation** in the platform sidebar, or visit the admin listener’s `/docs/` path, for the
45-guide website with search, code examples, light/dark themes, and mobile navigation. It ships
inside the Hoshiko package and does not require deploying a documentation application. Start with
**Developer console guide**, **Release Manager**, and **Resource explorers** for the dashboard workflows.
See [Documentation website](docs/WEBSITE.md) for the guide index and update workflow.

[Watchtower](examples/watchtower/README.md) is a complete security web app that demonstrates the
runtime through simulated incidents, evidence, signed receipts, live connections, and interactive
lab controls. Its deployment script provisions isolated previews and an app-scoped reader token.

### Workspace resources and explorers

Open **Resources** in the console sidebar for independent **Databases**, **Buckets**, **KV stores**,
 and **Queues**. These resources retain their identity and data across deployments and binding
changes. Each resource has an explorer, application bindings, and access grants. Database explorers
include a table browser and SQL console; bucket explorers provide binary upload/download and
metadata; KV explorers provide values, metadata and TTL; queue explorers show messages, leases,
attempts, and provenance-checked replay. Forms use keyboard-accessible modal dialogs.

Create a resource, then attach one or more applications from its **Bindings** tab. The local binding
name becomes `env.DB`, `env.FILES`, etc. Read-only database grants are enforced by SQLite's
authorizer, including CTE writes and PRAGMA assignments. Applications sharing a database use one
service/locator, while one designated application owns schema migrations. New attachments by
members require explicit resource attachment and application grants. Resources are also available
through `hoshiko resources` and the catalog/explorer APIs documented in [PLATFORM_API.md](docs/PLATFORM_API.md).

Legacy storage is adopted without moving data: existing per-application databases stay separate;
existing global bucket/store/queue names retain their datasets. Removing a binding retains data.
Retiring an unbound resource removes its active identity and retains physical data for recovery.
The platform's own account database is excluded from resource explorers.


The current local Docker rollout, migrated state, URLs, and management commands are documented
in [DOCKER_STACK.md](docs/DOCKER_STACK.md).


### Developer workspace

Each application now has a **Developer** tab with MCP connection setup, typed client/binding
exports, disposable fixture tests, resource snapshots, request traces, an error inbox, Git/CI
history and environment promotion. Databases and buckets also expose a **Snapshots** explorer tab,
including for resources without application bindings.

```sh
hoshiko mcp --remote http://127.0.0.1:8788  # HOSHIKO_TOKEN; read-only by default
hoshiko tooling bindings --project ./app --output hoshiko_env.pyi
hoshiko test ./app  # hoshiko.test.json, fresh disposable state
hoshiko ci list --app my-app --data-dir .hoshiko
hoshiko traces list --app my-app --data-dir .hoshiko
```

The reserved console is itself a Hoshiko ASGI application; privileged management operations
remain in the supervisor and are shared by console, CLI, bearer API, generated clients and MCP.
The built-in **Platform architecture** guide explains the process and storage boundaries.
GitHub delivery requires connecting a repository and configuring a reachable HTTPS admin URL
and scoped CI token. A branch delivery builds a release candidate; production activation still
uses verification and promotion. Environment promotion reuses verified source and its dependency
environment while retaining target-specific configuration, resource bindings and stored secrets.
