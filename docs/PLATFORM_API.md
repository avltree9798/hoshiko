# Platform API

The dashboard calls `POST /console/api/platform/{feature}` with `{ "payload": { ... } }`.
It requires an authenticated session and the `X-CSRF-Token` header. Bearer-token clients call
`POST /api/platform/{feature}` with the same payload directly, without the `payload` wrapper.
Both enter the same application-scoped management operations and capability checks. Local
management-socket clients use the operation names below. Errors return `{ "error": "..." }`.

| Feature | Management operation | Required inputs and actions |
|---|---|---|
| `developer` | `developer_manage` | Feature-specific developer operations below; snapshots use resource grants independently of apps |
| `catalog` | `catalog_manage` | Independent resource list/create/get/rename/grant/bind/detach/migration_owner/retire; see below |
| `explorer` | `resource_explore` | Resource `id`; schema/rows/query for databases; CRUD for buckets/KV; message actions for queues |
| `releases` | `release_manage` | `app`, action=list/get/create/build/verify/promote/rollback; see lifecycle below |
| `resources` | `resource_manage` | `app`, `kind=store/bucket`, `binding`, `action=list/get/put/delete`, `args`, optional `body_base64` |
| `playground` | `playground_request` | `app`, `method`, relative `path`, `headers` pairs, `body_base64` |
| `queues` | `queue_manage` | `app`, `queue`, `action=list/publish/delete/replay`; message `id` for delete/replay |
| `cache` | `cache_manage` | `app`, cache `name` (default `default`), `action=list/delete/purge`, `url` for delete |
| `rpc` | `rpc_manage` | `app`, Kura `binding`, object `name`, `method`, JSON `args` array and `kwargs` object |
| `access` | `access_manage` | `action=get/set`, `principal=user:ID/token:NAME`, `policy` mapping application names to capabilities |
| `previews` | `preview_manage` | `app`, `action=list/create/delete`, preview `name`, active parent `version` for create |
| `workflows` | `workflow_manage` | `app`, `binding`, `action=list/get/create/retry/cancel`, run `id`, JSON `params` for create |

Configuration remains `GET /console/api/configuration?app=NAME` and
`POST /console/api/configuration` with `{app, version, configuration}`. GET returns the deployed
configuration and portable `toml`. Configuration mutations and preview creation return a job ID;
poll `GET /console/api/jobs/ID` until `done`, then check `ok`. These deployments reject stale
versions. The token API exposes configuration reads at `GET /api/configuration?app=NAME`.

Lists accept `limit` (1–100) and a returned `cursor`; storage list options live under `args`.
Use returned cursors without interpreting them. Lists return `items`, `cursor`, and `has_more`.
Preview lists currently return every preview for the parent. Binary values use base64; storage
writes are limited to 1 MiB and queue messages to 128 KiB. Queue pages also cap encoded message bodies at 512 KiB, returning a cursor for the remaining messages. The internal console permits bounded 4 MiB management envelopes so a 1 MiB binary value can round-trip through base64; user application body limits stay unchanged.
Playground returns `status`, `headers`, `body_base64`, `duration_ms`, and `request_id`. It calls only
the selected application; console credentials are never added to requests. Explicitly entered
headers can include application credentials. Calls and RPC invocations may change live data and
are never automatically retried.

Queue replay atomically moves a message from a configured dead-letter queue back to its original
queue with the same ID. Leased messages cannot be removed or replayed. Resource APIs resolve
bindings from the active manifest; callers cannot choose arbitrary storage namespace IDs.

## Access

Owners and existing unscoped operator tokens retain server administration. Dashboard members
start with read-only access; owners can replace their grants per application through Team.
A policy is, for example, `{"shop":["read","deploy","invoke"]}`. The `*` application matches all
applications. Capabilities are `read`, `deploy`, `settings`, `secrets`, `storage`, `queues`, `invoke`,
`preview`, `workflow`, and `admin`; `*` grants all capabilities. Secrets require explicit `secrets`
access, including listing names. Personal member tokens inherit that member's current grants.
Changing member grants through Team revokes their existing personal tokens. Owners can create
read-only, deploy/invoke, or application-management tokens. Token hashes are retained; the raw
token is displayed once. Secret values are write-only and excluded from configuration exports.
Management access control does not sandbox Python application code from its host operating system.

## SDK additions

```python
# hoshi.toml: [assets] directory="public", binding="ASSETS" (optional)
# worker_first=true lets the worker run first; a worker 404 falls back to assets.
# not_found_handling="spa" enables index.html fallback.
response = await env.ASSETS.fetch(request)

# Public buffered GET/200 responses with max-age 1–86400; default cache is app-local.
await env.caches.default.put(request, response)
cached = await env.caches.default.match(request)
await env.caches.default.delete(request)
other_cache = env.caches.open("products")
```

Static assets reject hidden/traversal paths and symlinks. ETags, conditional requests, MIME types,
and HEAD are supported. Cache entries reject private/no-store/no-cache, credentialed requests,
Set-Cookie, and Vary. Cached bodies are limited to 1 MiB. The response cache is shared by workers
of an application and persists across restarts; deployments do not automatically purge it.

```python
from hoshiko import Kura, rpc

class Counter(Kura):
    @rpc
    def increment(self, amount):
        self.ctx.sql.execute("UPDATE counter SET value=value+?", (amount,))
        return self.ctx.sql.execute("SELECT value FROM counter").fetchone()[0]

value = await env.COUNTERS.get_by_name("blue").increment(1)
```

Only decorated public methods are exposed. Arguments/results must be JSON values. Methods run
inside the existing object transaction; exceptions and invalid results roll back the invocation.

```toml
[workflows.ORDERS]
class = "app:OrderWorkflow"
```

```python
from hoshiko import Workflow

class OrderWorkflow(Workflow):
    async def run(self, event, step):
        record = await step.do("prepare", lambda: {"order": event.params["order"]})
        await step.sleep("wait", 60)
        return await step.do("finish", lambda: record, retries=3, delay=2)

run = await env.ORDERS.create("order-123", {"order": 123})
status = await run.status()
```

Workflow run IDs make creation idempotent for identical parameters. Up to 64 named steps and
16 KiB per JSON value are supported. Results, retry attempts, and sleep deadlines persist in
`workflows.sqlite3`; interrupted runs resume after supervisor restart. At most four runs execute
concurrently per supervisor. A deployment version change blocks unfinished runs until explicitly
resumed after reviewing step compatibility. Completed steps are reused. External effects inside
an unfinished step can repeat; use idempotency keys for external services. Cancellation prevents
further journal commits but cannot undo an already executed external effect.

Previews deploy the parent's active source under a separate application name and URL, not pending
workspace edits. Stateful resource IDs are remapped; shared production references resolve to one
isolated resource per named environment. Variables and static files are copied, while production
secrets are excluded. Service links point to the corresponding application in the same named
environment, with no production fallback. Deploy linked previews together. Removing a preview stops its deployment and retains its data; recreating
the same preview reuses that isolated data. Preview permissions inherit parent application grants.

## Source synchronization

```sh
hoshiko config diff --project ./app --data-dir .hoshiko --json
hoshiko config pull --project ./app --data-dir .hoshiko --force
# Add --remote https://admin.example.com with HOSHIKO_TOKEN for a remote server.
```

Diff compares parsed configurations, ignoring formatting. It exits 0 for equal, 1 for drift,
and 2 for errors. Pull refuses to replace a different local file without `--force`; `--output`
can write an alternate path. The dashboard download always exports the deployed configuration,
including variables and excluding secret values. These commands synchronize configuration;
they do not download application source or automatically merge local edits.

## Independent resources and explorers

Session clients call `POST /console/api/platform/catalog` with `{payload: {...}}`.
Bearer clients call `POST /api/platform/catalog` with the payload directly.
Both use `catalog_manage` internally. Resource operations do not require an active application.

| Action | Inputs | Behavior |
|---|---|---|
| `list` | optional `kind`, `app`, `search`, `limit`, `cursor` | Visible resources with binding edges and effective permissions |
| `create` | `kind=database/bucket/store/queue`, `name` | Allocate an immutable `res-…` ID; administrator only |
| `get` | resource `id` | Details, attached applications, and authorized grant metadata |
| `rename` | `id`, `name` | Change display name without changing identity |
| `grant` | `id`, `principal=app:NAME/user:ID/token:NAME`, `mode=read/write/attach/admin` or null | Explicit runtime or management access; null revokes |
| `bind` | `id`, `app`, `binding`, active `version`, `mode=read/write` | Deploy an application binding; returns a job ID |
| `detach` | `id`, `app`, `binding`, active `version` | Deploy without this binding; resource data remains |
| `migration_owner` | database `id`, `app` | Explicitly transfer schema migration authority to a write-granted application |
| `retire` | `id` | Reject while bound; retire identity and retain physical data for recovery |

`POST .../platform/explorer` (`resource_explore`) uses the immutable resource `id`:

- Database `action=schema` returns user tables/views and their SQL. `action=rows` takes `table`,
  `limit`, `cursor`. `action=query` takes one `sql` statement, optional bound `params`, and
  `read_only` (default true). SQLite authorization enforces read-only queries, including CTEs,
  triggers, and PRAGMAs. Writes require a write grant and `read_only=false`.
- Buckets and stores support `list/get/put/delete`, `args` containing key/metadata/TTL,
  `body_base64` for put. `list` also accepts top-level `prefix`, `limit`, `cursor`.
- Queues support `list/publish/delete/replay`; use `message_id` for delete/replay. The top-level
  `id` continues to identify the resource. Replay verifies stored origin and write access to the
  original source. Legacy dead letters without provenance cannot be automatically replayed.

Every list is bounded. Binary writes are limited to 1 MiB; queue payloads to 128 KiB. Database
results retain configured server row/byte/deadline limits. Query and data mutations must not be
blindly retried. Attachment uses an active-version precondition; creation is not idempotent.

Resources are independent from binding aliases. New manifests can reference a catalog resource
ID as `database_id`, store `id`, bucket `bucket`, or producer/consumer `queue`. Existing global
bucket/store/queue names and per-application database locators are adopted without moving data.
Existing databases with identical textual IDs remain distinct. An administrator can deliberately
attach both applications to one chosen database ID; no automatic data merge takes place.

Members may explore resources attached to applications they can read, with writes constrained by
both the application capability and runtime resource grant. Direct user/token grants allow access
to unbound resources. New attachments by non-administrators require both an application grant and
an explicit actor `attach` grant. The platform console's own database is excluded from explorers.

CLI equivalents: `hoshiko resources list/create/get/rename/grant/revoke/bind/detach/retire`.
Each supports `--data-dir` or `--remote`/`--token`; bind and detach return deploy jobs. After a
console change, `hoshiko config pull` exports the deployed manifest for source control.

### Bucket directory listings

For `resource_explore` bucket lists, set `delimiter="/"` and an optional folder `prefix` ending
in `/`. The response includes `folders` (full logical key prefixes) alongside file `items`.
Folders and files share the requested page `limit`; a page may contain only folders and still
have `has_more=true`. Pass the returned cursor unchanged. Omitting the delimiter returns a
flat list. These are logical object-key prefixes; no keys are renamed and no directories
are created on the host filesystem.

## Application releases

`release_manage` is available on the local management socket, console
`POST /console/api/platform/releases` (`{payload: {...}}`, session + CSRF), and
bearer `POST /api/platform/releases` (direct JSON). All requests select `app`.

| Action | Fields | Result |
| --- | --- | --- |
| list | limit 1–100, cursor optional | items, has_more, cursor |
| get | id | release, bounded change review, last 100 events |
| create | name, notes optional, commit optional, checks optional, request_key optional | draft |
| build | id | job, release |
| verify | id | job, release |
| promote | id, expected_version | job, release |
| rollback | id, expected_version | job, release |

Checks are 1–5 `{path: "/health", status: 200}` objects. Only application-relative
GET paths and expected statuses 200–499 are accepted. A commit is an optional
7–64-character hex revision. Names are unique within an application. Repeating
`request_key` with identical creation metadata returns the original draft;
reusing it for different metadata is rejected. Poll mutation jobs with the
existing job polling API and inspect `done`, `ok`, and `error`.

Read actions require Read; creation/build require Deploy; checks, promotion and
rollback additionally require Invoke. Builds freeze saved workspace source and
assets without activation. Verification uses actual application bindings and
secrets without applying pending migrations: choose side-effect-free health
checks that work against the existing schema. Changed secrets or active versions
invalidate promotion readiness. Promotion revalidates artifact bytes, permissions
and migration ledgers and records its intent before activation.

Post-promotion checks can restore previous code automatically when the schema
compatibility guard permits it. Changed database schemas/ledgers or database/Kura
binding declarations block rollback. Data is retained, never rewound; the operator
must review semantic compatibility. Supervisor restart marks interrupted release
operations failed for review. Application releases do not upgrade the platform
container. CLI parity: `hoshiko releases --help`.


### Release jobs and outcomes

Creation returns the draft record (including `id`, `base_version`, `status="draft"`).
Operations return `{"job":"JOB_ID","release":"RELEASE_ID"}`. Poll bearer
`GET /api/jobs/JOB_ID?after=0` or session `GET /console/api/jobs/JOB_ID?after=0`.
The response includes `messages`, `count`, `done`, `ok`, `result`, and `error`;
use the returned `count` as `after` to read subsequent progress. Wait for `done`
and check `ok` before starting the next action. A job error alone does not prove
that activation never occurred: read release details and the active application version.

```json
{"app":"hello","action":"create","name":"v1.1.0","notes":"Health endpoint","request_key":"hello-v1.1.0","checks":[{"path":"/health","status":200}]}
```

Send each subsequent payload as a separate request, after the previous job completes:

```json
{"app":"hello","action":"build","id":"RELEASE_ID"}
```

```json
{"app":"hello","action":"verify","id":"RELEASE_ID"}
```

```json
{"app":"hello","action":"promote","id":"RELEASE_ID","expected_version":1}
```

Use the actual current version as `expected_version`. `get` returns artifact/version
metadata, `check_results`, bounded source/configuration/migration change review, the
latest 100 activity events, `is_active`, `can_rollback`, and compatibility blockers.
Secret revision hashes and internal schema baselines are not returned. Readiness
results retain path, expected/actual status, timing and success; response bodies are
not retained by the release record. The Git commit field is descriptive metadata,
not a verified checkout or source provenance guarantee.

| Stored state | Meaning |
| --- | --- |
| `draft` | No frozen artifact; build saved workspace files |
| `building`, `checking`, `promoting`, `rolling_back` | Operation in progress; duplicate operations rejected |
| `ready` | Built without activation; verification required |
| `verified` | Candidate checks passed; promotion still checks current version/secrets |
| `healthy` | Active promoted release passed its latest checks |
| `unhealthy` | Failed post-promotion checks; compatibility blocked automatic rollback |
| `failed` | Inspect error and actual active state; retry build only when no artifact exists, otherwise verify again |
| `rolled_back` | Previous code restored; create a new release for the next update |

Release names are 1–80 printable characters; notes are at most 4000 characters.
The Code editor's **Save all and deploy** and ordinary `hoshiko deploy` remain direct
activation paths. They do not create a named release or require its readiness checks.
Frozen candidates cannot be rebuilt in place. Later workspace changes require a new
release. The dashboard creates one GET check; the API accepts up to five.

The built-in documentation at `/docs/#developer-guide` links all console workflows;
`/docs/#releases` has the complete operator walkthrough and troubleshooting guidance.


## Developer workspace APIs

Session and bearer clients use `POST .../platform/developer`. The payload selects `feature`
and `action`; application-scoped features require `app` and Read access. The server derives the
principal from authentication. `_principal`, `op`, `operation`, `t` and `by` are reserved HTTP fields.

| Feature | Actions | Additional fields and permissions |
| --- | --- | --- |
| `mcp` | `get` | Read; protocol revision, stdio transport and tool schemas |
| `tooling` | `get`, `generate` | `kind=openapi/client/bindings/completion`; client `language=python/typescript`, completion `language=bash/zsh`; returns filename/content_type/content |
| `testing` | `template`, `run` | `spec`, `expected_version`; run requires Deploy + Invoke and returns a job |
| `metrics` | `get` | `window=1h/6h/24h`, optional deployment `version` |
| `logs` | `get` | `after` sequence offset, `limit` 1–200; app-only entries with stored secret/credential redaction |
| `traces` | `list`, `get` | `limit`, opaque `cursor`; `id=TRACE_ID` for authorized cross-app detail |
| `errors` | `list`, `get`, `resolve`, `reopen` | `state=open/resolved/all`, `limit`; group `id`; changing state requires Deploy |
| `git` | `get/list`, `configure`, `disconnect`, `workflow`, `deliver` | See below |
| `environments` | `list/get`, `set/remove`, `plan/build/verify/promote` | See below |
| `snapshots` | `list/get/create/delete/schedule/restore_copy/prepare_restore/restore` | Resource grants; `app` optional |

### Git and CI

`configure` requires server administration and application Deploy. Inputs: `repository` (HTTPS/SSH
without embedded credentials, or an operator-configured local repository directory), `branch`
(default main), `project_dir` (default .), `enable_previews` and `require_tests` booleans. `workflow`
exports a GitHub Actions YAML artifact. Use a reachable HTTPS admin URL and scoped token in CI
secrets; the generated workflow does not use `pull_request_target`.

`deliver` requires Deploy, a full 40/64-character `commit`, current `expected_version`, optional
`branch`, `pull_request` integer and `delivery_id`. Fixture checks additionally need Invoke;
PR delivery needs Preview and connection opt-in. The requested commit must equal the connected
branch or PR head. Delivery IDs are idempotent for the same intent and reject conflicting reuse.
The result has `run` and `job`. Terminal repeated deliveries include `completed`, `status`,
`error` and the saved `result`. Poll jobs before proceeding. Branch results identify a frozen
release candidate; PR results identify the isolated preview. `get` with run `id` returns its
persistent status; `list` returns connection settings and the latest 100 runs. A failed fixture
suite prevents release/preview delivery. Unfinished runs are marked failed after restart.

### Environment promotion

`set` maps environment `name` to `target_app` and requires Settings on both applications. The
target must be a separate active user application. `remove` removes that mapping, retaining apps/data.
`plan` requires Deploy on source and target, `name`, `source_release`, and target `expected_version`.
Only Verified/Healthy source releases qualify. Plans record source identity, target configuration,
changed sections, shared resource identities and an expiry 30 minutes later. Secret values are excluded.

`build` takes plan `id`, stages source/assets with target configuration and reuses the source virtual
environment. Target name/routes/variables/resource bindings/secrets are retained; source entrypoint,
interface and asset settings accompany its code. The target metadata records `artifact_parent`;
retain the source artifact and environment while targets reference them. `verify` and `promote`
operate on the resulting target release through the same Release API. Promotion additionally takes
target `expected_version`; a changed target requires a new plan. Existing target health, secret
revision and rollback guards apply. Operations return jobs; an already-built plan returns
`completed=true` and its saved result.

### Resource snapshots

Snapshots can be managed without an application binding. `list/create/schedule` select resource
`id`; `get/delete/restore_copy/prepare_restore` select `snapshot_id`; `restore` selects `plan_id`.
Current resource Read permits metadata access, Write permits creation, and resource Admin permits
schedule/delete/live replacement. `restore_copy` additionally requires server administration to
allocate a new independent unbound resource; it takes `name`. Creation and restore operations
return jobs. Resource-scoped job polling checks current resource grants.

`schedule` takes `interval_hours` 1–168 and `retain` 1–30. Set interval_hours null to disable.
Retention applies only to scheduled snapshots. `prepare_restore` creates a protective backup and
returns an operator-bound five-minute plan with a pinned data revision. `restore` also requires
`confirmation` equal to the exact resource ID. Plans are single-use, recheck permissions, and
reject data changed since preparation at the database/resource transaction boundary. Restoration
validates snapshot digests and database integrity/identity; target declared migrations are applied.
This is a per-resource data restore, not a cross-resource/code restore.

Snapshots are bounded to 256 MiB, 10,000 bucket objects, 100 records per resource and 16 MiB index
metadata. Bucket bytes and metadata are captured under the resource lock. Database backup uses
the shared database service. Snapshot paths are server-selected and stay under `/data/snapshots`.
Restore copies have new resource IDs. Protect snapshots as sensitively as their contents.

### Test specification

`testing/run` takes `spec={seeds:[...],requests:[...]}` and active `expected_version`. Seeds select
`kind=database/store/bucket/queue`, a declared `binding`, and SQL or key/value data. Optional
storage fields are `metadata` and store `ttl`. Requests select method/path/status with optional
exact `json`, `body_contains`, headers and body. Targets must be application-relative. Limits:
1 MiB spec, 100 seeds, 1–100 requests and a ten-minute budget. Runs use temporary source/data,
remapped resource identities and no copied conventional local credential files. They are not OS
sandboxes or automatic multi-application environments. Results include passed/failed counts,
request outcomes and duration, with no captured response body.

### Traces and errors

`traces/get` returns spans only from applications the caller may read. Queue/workflow causal
links persist; batch delivery preserves links to multiple origins. Trace metadata omits headers,
query strings, bodies and SQL text/parameters. Seven-day retention and a 100,000-span cap apply.
Error groups are scoped to an application, expose the latest 100 occurrences, redact known stored
secrets/credential fields, and reopen on a new occurrence. Retention caps are seven days,
100,000 occurrences and 10,000 groups. Logs remain a bounded runtime buffer; only the developer
log read endpoint adds credential redaction to those returned entries.
