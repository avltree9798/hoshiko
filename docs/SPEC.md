# Hoshiko (星子) — native Python workers, shared SQLite databases and Durable Objects

**Status:** Proposed v1 specification  
**Execution model:** Single host, native CPython 3.13, trusted application code  
**Targets:** Linux and macOS, each on ARM64 and AMD64  
**Naming:** Hoshiko is the project name. The proposed repository, command and Python import name are all `hoshiko`. Package-name and trade mark availability remain unverified.

## 1. Purpose and scope

Hoshiko runs HTTP applications in warm Python processes. An application addresses a **Durable Object** by name, sends it a request and stores its state in SQLite. For a given identity, only one handler may execute at a time. Acknowledged writes survive object eviction, application upgrades and runtime restarts on the same persistent disk.

The first release serves one trusted operator deploying trusted code. Applications run with the operator account’s operating-system permissions and can use compatible Linux or macOS wheels, filesystem APIs and subprocesses. Each deployment has its own virtual environment. Running mutually untrusted code requires an independently enforced operating-system isolation boundary.

V1 covers HTTP routing, deployment versions, named shared SQLite database bindings, named object bindings, local persistence, resource limits, backups and restart recovery. Cross-host ownership, replication, failover, alarms, WebSockets, streaming bodies and transactions spanning objects are deferred.

## 2. Developer experience

An application supplies a manifest, Python source and a dependency lock.

### worker.toml

```toml
name = "counter-service"
entrypoint = "app:fetch"
python = "3.13"

[durable_objects.counters]
class = "app:Counter"
namespace_id = "counters-v1"
```

### app.py

```python
from hoshiko import DurableObject, Request, Response


async def fetch(request: Request, env) -> Response:
    parts = request.path.strip("/").split("/")
    if len(parts) != 2 or parts[0] != "counters" or not parts[1]:
        return Response.text("Unknown counter route", status=404)

    counter = env.counters.get_by_name(parts[1])
    return await counter.fetch(request)


class Counter(DurableObject):
    def fetch(self, request: Request) -> Response:
        if request.method != "POST":
            return Response.text("Use POST", status=405)

        db = self.ctx.sql
        db.execute("""
            CREATE TABLE IF NOT EXISTS counter (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                value INTEGER NOT NULL
            )
        """)
        value = db.execute("""
            INSERT INTO counter (id, value) VALUES (1, 1)
            ON CONFLICT (id) DO UPDATE SET value = value + 1
            RETURNING value
        """).fetchone()[0]
        return Response.json({"value": value})
```

On a fresh deployment, successive calls to `POST /counters/blue` return `{"value": 1}` and `{"value": 2}`. Restarting with the same data directory yields `{"value": 3}` on the next call. The first call to `POST /counters/red` returns `{"value": 1}`.

### Public SDK

| Interface | Contract |
|---|---|
| Async worker entry point | Receives a request and an environment, may await object calls and returns a response. |
| `Request` | Exposes method, URL, path, headers and bounded body bytes. Repeated headers survive forwarding. |
| `Response` | Contains status, headers and bounded body bytes. Provides `text()` and `json()` constructors. |
| `env.<binding>.get_by_name(name)` | Returns a handle. Obtaining it performs no I/O and creates no database. |
| `await handle.fetch(request)` | Returns a buffered response after commit. Raises a typed runtime error on delivery or acknowledgement failure. |
| `DurableObject.fetch(self, request)` | Synchronous object handler. Each invocation produces one buffered response. |
| `self.ctx.sql` | Request-scoped SQL interface supporting bound parameters and row retrieval. Hoshiko owns the transaction and connection. |

### Shared SQLite databases

An HTTP worker can use a named application database directly through a binding. All HTTP workers and deployment versions for the same application and database ID see the same committed data. This D1-style interface targets single-host SQLite. Compatibility with Cloudflare’s wire protocol, read replication and cross-region sessions are outside v1.

```toml
[databases.catalogue]
database_id = "catalogue-v1"
migrations = "migrations/catalogue"
```

For example, a deployment can supply the following migration as `migrations/catalogue/0001_products.sql`.

```sql
CREATE TABLE products (
    sku TEXT PRIMARY KEY,
    title TEXT NOT NULL
);
```

An HTTP worker can then look up a product by SKU.

```python
row = await env.catalogue.prepare(
    "SELECT sku, title FROM products WHERE sku = ?"
).bind(sku).first()
```

| Interface | Contract |
|---|---|
| `db.prepare(sql).bind(*values)` | Builds one parameterised statement locally. The runtime binds values through SQLite placeholders. |
| `await statement.first()` | Returns the first row as a column-name mapping, or `None` for an empty result. |
| `await statement.all()` | Returns a bounded list of row mappings. Exceeding the configured result limit raises an error. |
| `await statement.run()` | Executes one write and returns its affected-row count after commit. |
| `await db.batch(statements)` | Executes statements for this database in order in one transaction. Returns per-statement results after commit. Failure rolls back the entire batch. |

The supervisor routes calls to a bounded database service independently of the HTTP and object pools. Key each file by application ID and database ID in a dedicated storage directory. Renaming a binding preserves data when its database ID stays the same. Reject duplicate binding names across object and database bindings. Only HTTP workers receive shared database bindings in v1.

Use WAL, full synchronous commits, finite lock waits and bounded queues. SQLite serialises writers per database. Apply parameter, SQL size, result size and execution limits. The service owns transaction control and restricts SQL to the bound database, including rejecting attempts to attach another file. If a write has been dispatched and commit cannot be established, surface an unknown outcome and never replay it automatically. A shared database transaction cannot include an object invocation or a second database.

`hoshiko deploy` validates ordered migration files and their checksums. During activation, after draining the old version, apply pending migrations per database in one transaction with its migration ledger. An edited previously applied migration fails validation. Resume a failed deployment against each database’s recorded ledger. Schema changes already committed to another database survive a later failure, so migrations must remain compatible with the previously active code. The same compatibility rule applies to code rollback. Development uses the same migration mechanism against local data.

Support backup and restore by database binding as well as by object identity. Use SQLite’s online backup API. For restore, drain and close all connections to that database, validate the replacement and its migration ledger, and reopen it before resuming admissions.

## 3. Portability and packaging

| Release target | Processor | Operating system |
|---|---|---|
| `linux-arm64` | AArch64 | glibc-based Linux |
| `linux-amd64` | x86-64 | glibc-based Linux |
| `darwin-arm64` | Apple silicon | macOS with native ARM64 CPython |
| `darwin-amd64` | Intel x86-64 | macOS with native x86-64 CPython |

Distribute Hoshiko as a Python package with a console command. The operator supplies supported CPython 3.13. Establish minimum glibc and macOS versions on actual runners and publish the tested minimum for each architecture.

The application source, manifest and lock can travel between targets. Build the virtual environment on the target. The lock must express platform markers and hashes for compatible wheels. Deployment must select locked artefacts for the target interpreter, operating system and processor, and report incompatible dependencies before activation. An application’s dependencies may narrow its supported targets.

At start-up, inspect the SQLite library linked to Python’s `sqlite3` module. Require SQLite 3.35 or later for `RETURNING`. Verify WAL and inter-process locking in the selected data directory. Use persistent local storage on all targets. [SQLite RETURNING](https://sqlite.org/lang_returning.html) · [SQLite WAL](https://sqlite.org/wal.html)

## 4. Runtime architecture

| Component | Responsibilities |
|---|---|
| Supervisor | Owns listening and management sockets, route table, active deployment pointer, admission queues, object ownership directory and child lifecycle. |
| HTTP worker pool | Imports the entry point using the deployment interpreter, runs warm asynchronous handlers and forwards object calls to the supervisor. |
| Object executor pool | Imports object classes using the same deployment environment. Each executor runs one invocation at a time and can cache several idle instances. |
| Control database | Persists application IDs, deployment metadata and the active version. |
| Object databases | Store application SQL state, with a separate SQLite database and WAL for each identity. |

Use separate pools so HTTP workers awaiting object calls leave execution capacity for the objects. Object bindings are available to HTTP workers only in v1. Communicate over Unix-domain sockets. Spawn children with the deployment interpreter and explicitly pass required descriptors. Process start-up and crash recovery must work on both operating systems.

## 5. Identity, activation and ownership

An identity comprises **(application ID, namespace ID, object name)**. Allocate and persist the application ID at first deployment and retain it across versions. The manifest supplies the namespace ID. Renaming a class or binding preserves state when this ID stays the same. Changing it selects a fresh namespace.

Object names are case-sensitive UTF-8 strings. Use their exact encoded bytes and publish and enforce a maximum encoded length. Derive the storage key from the SHA-256 digest of the length-prefixed tuple. Store the identity alongside database metadata and verify it on open. Never use user-supplied names as paths.

Reserve the identity before activation or first dispatch. Concurrent first requests join the same queue. An executor must acquire an exclusive OS file lock for the identity before opening its connection or constructing its instance. Hold the lock until the connection closes and the instance is discarded. Eviction loses cached Python attributes. The next invocation constructs a fresh instance over the existing SQL state.

### Recovery after supervisor failure

Hold an exclusive directory lock for the supervisor’s lifetime. Each executor monitors a liveness pipe with a single writer owned by the supervisor. Close inherited writer descriptors in all children. On supervisor death, old children must exit.

A replacement supervisor can acquire the directory lock while an old executor is still exiting. The per-object lock remains authoritative even when a child is blocked in native code. A replacement executor must wait or return a bounded availability error while the old owner holds the lock. Never unlink or replace a lock file to force acquisition. During normal child replacement the supervisor must reap the old executor before reassigning its objects.

## 6. Ordering, transactions and delivery

For each identity, execute invocations in supervisor admission order. Simultaneous network arrivals have no defined order until admission. Distinct identities may run concurrently.

1. Acquire ownership or reuse the active instance.
2. Begin a SQLite transaction before invoking the handler.
3. Execute the handler and fully serialise and validate the buffered response, including its size.
4. Commit the transaction.
5. Send the response to the HTTP worker.

A normal return commits, including a deliberately returned HTTP error response. An uncaught exception, an invalid response or executor death before commit rolls back the transaction. Surface failed commits as errors. Report a definite rollback only when established.

Reject application-issued transaction control, equivalent SQL and operations that implicitly commit. Invalidate SQL handles and cursors after the invocation. After rollback or uncertain commit, discard the Python instance and close the connection so uncommitted in-memory mutations cannot survive.

| Delivery outcome | Caller-visible meaning |
|---|---|
| Rejected before dispatch | The handler did not run. |
| Confirmed rollback | The invocation made no committed change to the managed database. |
| Confirmed commit with response | The response corresponds to a committed transaction. |
| Outcome unknown | Dispatch occurred and the caller cannot determine whether the transaction committed. |

Never replay a dispatched invocation automatically. Death after commit and before reply yields an unknown outcome. A client disconnect can also leave a committed invocation behind. Applications requiring retry-safe writes must accept a request ID and record it with the mutation and result in the same transaction. Filesystem writes, subprocess effects and external HTTP calls have their own delivery semantics.

## 7. Storage, migrations and backups

Separate deployment artefacts, control metadata, object databases and locks beneath the operator-selected data directory. Reject a second active supervisor on the directory. Enable and verify WAL and `synchronous=FULL` on object connections. Close idle connections, checkpoint periodically and propagate permissions, I/O and disk-full errors. A failed commit must never receive a success acknowledgement.

Application authors own schema migrations. They may inspect `PRAGMA user_version` and migrate lazily in the first invocation transaction. Failed migrations roll back. A code rollback retains the current database schemas and requires a compatible application version.

Use SQLite’s online backup API for per-object backups. Validate restores, take exclusive ownership, close live connections and replace the state before resuming admission for that identity. Treat the database and its journal state as a unit. Each backup represents one object independently. Whole-service recovery also requires the control database with its stable application IDs. [SQLite online backup API](https://sqlite.org/backup.html)

## 8. CLI and deployment lifecycle

| Command | Required behaviour |
|---|---|
| `hoshiko dev` | Serve the local project on loopback using a project-local data directory and the production routing, locking and transaction implementation. |
| `hoshiko serve --data-dir PATH` | Start or recover the supervisor. Accept traffic when pools are ready. An empty directory accepts an initial deployment through the management socket. |
| `hoshiko deploy` | Build an immutable deployment from project source and lock, validate it in its own interpreter and request activation. |
| `hoshiko backup` | Identify an object by application, namespace and name, and write a consistent backup to the specified destination. |
| `hoshiko restore` | Restore a backup to an explicitly identified object under exclusive ownership. Require confirmation before overwriting existing state. |

Restrict the local management socket to the operator. Validate the manifest, locked dependencies, entry point, object classes and binding names before activation. Build and import failures leave the current deployment serving.

### Atomic activation

1. Prepare the candidate and start its pools without admitting traffic to them.
2. Pause new HTTP admissions and return a bounded availability response during the pause.
3. Drain admitted HTTP requests and all object calls they generate through the old pools.
4. If draining exceeds its deadline, abort activation and resume the old deployment.
5. After draining, close old object instances, release their locks and persist the active-version switch in one control-database transaction.
6. Route to the new pools and resume admissions.

The persisted pointer determines recovery. A crash before the switch recovers the old deployment. A crash after it recovers the new one. Retain the artefacts needed to restart the active version. Every recovery path must honour object locks.

## 9. Resource limits and operations

Provide configurable HTTP worker and executor counts, limits on admitted HTTP requests, per-object and global queue depths, queue and invocation deadlines, body limits and idle eviction. Set finite defaults for all queues and buffered bodies. Publish the defaults with each release.

Return HTTP 503 for pre-dispatch overload and 413 for an oversized incoming body. On a running invocation timeout, terminate and reap the executor before local reassignment. Other instances cached in it reopen from persistent state on demand. Report the timed-out invocation according to its known delivery outcome.

Log the request ID, deployment version, namespace, hashed object identity, queue duration, execution duration and delivery outcome. Record activation failures, executor exits, lock contention, queue rejections, commit failures and checkpoint errors. Expose liveness and readiness checks. Readiness requires an active serving deployment and usable pools.

## 10. Release acceptance criteria

Run the suite on native Linux ARM64, Linux AMD64, macOS ARM64 and macOS AMD64. Exercise the declared minimum platform versions for compatibility testing.

| Test | Pass condition |
|---|---|
| Native dependency | Install a locked platform-specific compiled wheel and exercise its extension through HTTP. |
| Reference application | Blue and red counters produce the specified independent values, including after restart. |
| Concurrent first access | Admit 1,000 increments to one new identity with sufficient capacity. Observe each value from 1 to 1,000 once and a final stored value of 1,000. |
| Independent progress | Block one handler and complete an invocation for another identity on an available executor. |
| Rollback | Raise after a SQL write. The next invocation sees the previous committed value and a fresh Python instance. |
| Executor death before commit | Kill the executor between the write and commit. Recovery exposes only the previous committed value. |
| Lost acknowledgement | Kill the executor after commit and before reply. The caller receives outcome unknown, the write survives and Hoshiko performs no replay. |
| Supervisor recovery | Kill the supervisor while an executor holds the object lock. A new executor never overlaps with the old owner, even when the old child exits slowly. |
| Upgrade continuity | Change the class implementation while retaining the namespace. The new version sees existing state. Crash on either side of the pointer switch and recover the expected version. |
| Failed activation | Exceed the drain deadline. Verify that admissions resume on the previous deployment. |
| Overload and cancellation | Fill the queue. Rejected requests receive 503 and leave SQL state untouched. Disconnect a client after dispatch and verify that Hoshiko does not replay the invocation. |
| Storage failure | Induce a failed commit. The caller receives no success acknowledgement and the failure is logged. |
| Backup and restore | Back up an active object, advance its state, restore the backup and observe the backed-up value through HTTP. |
| Shared database visibility | Write through one HTTP worker and read through another. Restart, then rename the binding while retaining its database ID and verify the same row. A different database ID has independent state. |
| Shared database atomicity | Fail the second write in a batch and verify that neither write persists. Exercise concurrent writers, a lost acknowledgement and the configured queue limit. |
| Shared database operations | Verify migration rollback, checksum rejection and recovery after partial progress across databases. Restore a backup and query the recovered rows through a worker. |
| Platform parity | Deploy the same source and manifest on all four targets. Select the correct target artefacts and pass the same ownership and durability checks. |

## 11. First implementation milestone

Ship `hoshiko dev` with one supervisor, one HTTP worker, one executor, a persistent data directory and the reference counter on all four targets. Before adding larger pools and deployment upgrades, demonstrate serialisation on concurrent first access, rollback on executor death before commit, and a durable write with an unknown caller outcome on death after commit.
