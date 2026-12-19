# Hoshiko resource ownership and feature audit

**Historical findings:** the eight numbered findings are addressed by the [resource model remediation](RESOURCE_MODEL_IMPLEMENTATION.md). The evidence below records the pre-remediation worktree.

## Decision

**Databases, buckets, KV namespaces, and queues should be platform resources that exist independently
of a hoshi. A hoshi should receive authorized bindings to those resources.** Several hoshi should
be able to bind the same database or bucket intentionally.

The current implementation does not have a consistent model:

- Databases are **application-scoped**, even when two manifests use the same database ID.
- Buckets, stores, and queues are **server-global by name/ID**, with implicit sharing.
- Permissions authorize applications, but do not authorize attaching the underlying global resource.
- Resource administration lives under an active application; there is no independent resource catalog.

The previous 208-test pass and live subsystem checks established individual feature operation. They
**did not establish cross-hoshi resource ownership, sharing authorization, or complete lifecycle safety**.
This audit adds explicit cross-hoshi characterization checks.

## Scope and evidence

Reviewed worktree: base commit `b670dca10b96788aec1241844436cb105f047f46`, including the current
uncommitted implementation. Findings refer to this dirty worktree, not only that commit.

Coverage includes every existing feature family: databases/migrations; buckets; KV; queues and
DLQs; Kura/RPC/alarms; workflows; service bindings; response cache; rate limits; variables/secrets;
cron/background execution; assets; HTTP/ASGI/WebSockets/streaming; routing; previews;
accounts/tokens; metrics/logs; deployment/rollback/editor; configuration sync; backups; native docs.

Reproduction command:

```sh
/tmp/hoshiko-console-verify/bin/python -m pytest tests/resource_model_audit.py -q -s
```

**Result: 4 characterization tests passed in 9.00 seconds.** These assertions deliberately record
current behavior, including defects; they are not acceptance criteria for the proposed design.
The file is explicitly named outside pytest's default test-file pattern to avoid codifying these
defects as permanent product requirements.

One test deploys two disposable hoshi on a new supervisor/data directory. The other tests use
scratch SQLite stores and manifests. All identities and records are dummy values. The audit did
not mutate the running Watchtower, platform accounts, or live resources. Application-principal
checks are exercised through the canonical management dispatcher with a restricted dummy
principal; the principal is supplied by the trusted harness, as the console supplies it after auth.
This is not an external hostile-code/OS-isolation penetration test.

## Findings, ordered by priority

### RM-01 — High: app-scoped settings can attach and mutate another app's global bucket

**Evidence:** `src/hoshiko/_access.py:42` authorizes `configuration_deploy` against the app's
`settings` capability. `src/hoshiko/_supervisor.py:1663` validates the edited manifest but has no
resource-attachment grant. `src/hoshiko/_platform.py:55` resolves the resulting bucket name and
`src/hoshiko/_supervisor.py:348` passes raw bucket/KV/queue identifiers into the global store.

**Reproduced:** a dummy principal with `read`, `settings`, and `storage` on `audit-alpha` only was
refused direct access to `audit-beta`. It then edited alpha's existing bucket binding to beta's
private bucket name, deployed those settings, read beta's dummy record through alpha, and deleted
it. No source-code upload or host filesystem access was used.

**Impact:** application-scoped management grants do not provide a resource boundary. Knowledge of
a global bucket name is enough once a caller can edit their own bindings. KV and queue targets use
the same attachment model; service targets likewise lack a separate inbound attachment grant.

**Fix:** authorize resource attachment and each resource operation against stable resource IDs.
Separate `resource.bind`, `data.read`, `data.write`, `queue.publish`, and `queue.consume` from app
settings permissions. Validate bindings on deploy, settings changes, imports, and rollback; enforce
revocation in the supervisor's data-plane dispatch. Keep console principal derivation trusted.

This finding concerns the narrower management boundary already offered by app-scoped grants.
Hoshiko also explicitly does not OS-sandbox arbitrary deployed Python; resource grants would not
replace that separate host-isolation requirement.

### RM-02 — High: a restricted app editor can claim another app's generated hostname

**Evidence:** `src/hoshiko/_supervisor.py:1278` checks explicit routes before generated application
hostnames. There is no platform route-ownership/attachment check in configuration deployment.

**Reproduced:** the same alpha-only editor set alpha's route to `audit-beta.localhost`. A subsequent
HTTP request to beta's former default hostname returned alpha's database value. Beta itself was
still deployed and unchanged.

**Impact:** app-level settings can redirect another app's incoming traffic. Exact route collisions
also depend on application iteration order rather than an explicit ownership decision.

**Fix:** maintain authoritative route claims. Reserve generated hostnames for their owning app;
require an explicit operator-authorized transfer for overrides. Reject conflicting claims before
activation. Apply the same check to CLI deploys, settings, preview creation, and rollback.

### RM-03 — High: multiple hoshi can independently register consumers for one queue

**Evidence:** `src/hoshiko/_manifest.py:439` rejects duplicate consumers only within one manifest.
`src/hoshiko/_supervisor.py:1164` tracks delivery tasks by `(app_name, queue_name)` and independently
leases from the same global queue for every configured application.

**Reproduced:** both audit apps successfully deployed as consumers of `same-queue-name`. One
message was consumed by alpha; beta was also configured to compete for it. The winning app is not
a guaranteed routing decision, and each app can declare different retry/DLQ policies.

**Impact:** an unintended attachment can drain another application's jobs; delivery policy has no
single owner. This is competing consumption, not a broadcast of each message to every app.

**Fix:** make the queue a platform resource with an explicit consumer registration. For the
Cloudflare-style model, enforce one active consumer application per queue, with concurrency within
that consumer. Multiple producers should be explicitly authorized. If competing applications are
a deliberate product feature, model them as an explicit consumer group with one policy instead.

### RM-04 — Medium: shared dead-letter queues lose replay provenance

**Evidence:** `src/hoshiko/_resources.py:79` stores the current queue but no original source queue.
`src/hoshiko/_platform.py:86` derives a DLQ's replay destination from the currently selected app's
manifest, and line 128 uses that derived destination.

**Reproduced:** a message from `queue-b` moved to `common-dead`. Replaying it through alpha's binding
sent the same message ID to `queue-a`, not back to `queue-b`.

**Impact:** sharing a DLQ across source queues can silently reroute a failed job. An app-local map
can also collapse two source queues that use the same DLQ within one manifest.

**Fix:** persist immutable source queue/resource ID and failure context on dead-lettering. Replay
must use stored provenance and verify permission on both queues. Legacy ambiguous messages need
an explicit operator-selected destination; do not infer one silently.

### RM-05 — Product blocker: database IDs cannot currently identify shared platform databases

**Evidence:** `src/hoshiko/_storage.py:101` hashes `(app_id, database_id)`.
`src/hoshiko/_storage.py:71` places the file under the app directory.
`src/hoshiko/_dbservice.py:382` keys database instances by `(app_id, database_id)` and verifies that
identity inside the file. The dispatcher supplies the invoking app ID at
`src/hoshiko/_supervisor.py:329`.

**Reproduced:** two apps declared `same-database-id` and identical migrations. Alpha wrote `alpha`;
beta saw no row, wrote `beta`, and alpha still read `alpha`.

**Impact:** “shared database” currently means shared among workers of one hoshi. It does not mean
shared across hoshi, which is the requested product behavior.

**Fix:** introduce a resource identity separate from the app, plus authorized bindings and a stable
storage locator. Make schema migrations a resource-owned operation with an explicit authority,
resource lock, and compatibility plan for all attached applications. Simply removing `app_id`
from the hash is unsafe: existing equal textual IDs can contain different datasets.

### RM-06 — Medium: resources have no independent management/lifecycle object

**Evidence:** `src/hoshiko/_platform.py:46` requires an active app before resource operations.
The control schema has applications/deployments/grants but no typed resource/binding catalog.
The dashboard resource views are nested under an active app, and the CLI has no independent
resource create/list/attach/detach/delete model.

**Impact:** operators cannot reliably discover unbound resources, see all connected hoshi, grant
resource access, rename a display label safely, or manage deletion dependencies. Implicit writes
provision global namespaces. Removing a binding retains data but can leave it undiscoverable.
The `_resources.py` module docstring incorrectly describes per-app storage, while the supervisor
constructs one global ResourceStore at `src/hoshiko/_supervisor.py:717`.

**Fix:** introduce a platform resource catalog, binding edges, connection inspection, lifecycle
states, and dependency-aware deletion. Bindings should select existing authorized resources or
invoke an explicit resource-create operation. Detaching a binding must not delete its resource.

### RM-07 — Medium: per-app preview cloning breaks shared-resource topology

**Evidence:** `src/hoshiko/_previews.py:20` derives clone IDs from the parent app plus preview slug.
Service links are removed, rather than mapped across an environment graph.

**Reproduced:** two production manifests referenced the same bucket and KV namespace. Their two
`review` previews received different bucket and KV IDs, so their intentionally shared edge disappeared.

**Impact:** each preview is isolated, but a multi-hoshi system's collaboration can stop working.
This is a topology limitation, not a production-data isolation failure.

**Fix:** give preview environments a stable identity and clone resources once per
`(environment_id, original_resource_id)`. Reuse that clone across authorized apps in the same
preview environment. Make shared production access, secret provisioning, and service remapping
explicit policies with a preview summary.

### RM-08 — Medium: workflow binding aliases are durable identity

**Evidence:** `src/hoshiko/_supervisor.py:354` and line 818 construct workflow namespaces from
`app_id + ':' + binding_name`. The scheduler visits only currently declared bindings.

**Reproduced:** a pending run under `app-id:OLD_BINDING` remained in the old namespace and was absent
from `app-id:NEW_BINDING`. Renaming the binding does not move or re-expose that run.

**Impact:** a cosmetic-looking binding rename can strand unfinished work and remove it from normal
management views. Kura/database binding renames instead have stable explicit namespace/database IDs.

**Fix:** define a stable workflow ID separate from its local binding alias and owning app/version.
Until then, reject or warn on removal/rename with unfinished runs and expose orphan run inspection.
Continue keeping execution owned by a particular application/class; sharing invocation rights is
different from giving two apps ownership of the same workflow implementation.

## Coverage of every existing feature family

“Correct scope” below means appropriate architectural ownership, not a claim that every possible
implementation defect has been excluded.

| Feature | Current ownership / sharing | Architectural decision |
|---|---|---|
| Shared SQLite database | `(app_id, database_id)`; shared only within a hoshi | Promote to platform resource with explicit cross-hoshi bindings; RM-05 |
| Database migrations | Files in app source; applied during app activation | Resource-owned migration authority and compatibility across attached apps |
| Bucket objects | Global bucket name; any matching binding shares it | Platform bucket identity + grants/catalog; RM-01, RM-06 |
| KV/TTL namespace | Global namespace ID | Platform resource + explicit read/write bindings; RM-01, RM-06 |
| Queue producer | Global queue name | Platform queue with publish grant; many producers are useful |
| Queue consumer | App manifest, no cross-app uniqueness | One registered consumer app or explicit consumer group; RM-03 |
| Dead-letter queue/replay | Global name; destination inferred from app | Store original queue provenance and authorize replay; RM-04 |
| Kura namespace/object | `(app_id, namespace_id, object_name)` | Keep one owning class/app; allow explicit external references or service/RPC delegation instead of silently merging class state |
| Kura RPC | Decorated methods on the owning object's transaction | Keep transactional ownership; add authorized external namespace/invocation binding if direct cross-hoshi RPC is offered |
| Durable alarms | Object identity and owning app | Correctly object-owned; no standalone global alarm bucket needed |
| Workflow definition/run | App/class/version + binding alias | Stable workflow identity, owner, and explicit invocation rights; RM-08 |
| Service links | App-local alias → another active app name | Explicit cross-hoshi service is useful today; require binding/target authority and optional exported entrypoint policy |
| Response cache | `app_id:cache_name` | Correct to remain app-local by default; shared caching should be a separate explicit resource |
| Rate limits | `app_id:namespace_id`, key, period | Correct default isolation; shared organizational budgets should be opt-in resources/policies |
| Variables | Deployment manifest | Correctly deployment/app configuration; not an independently shared mutable global namespace |
| Secrets | App ID + name in control DB | Correct app-local default; shared secret vault/reference would require separate explicit grants, not same-name sharing |
| Cron triggers | App manifest + current deployment handler | App-owned trigger is reasonable; ownership and schedule history should be visible; catch-up/overlap semantics should stay explicit |
| Background context | Scheduled/queue handler's worker lifecycle | Correct execution-local scope, not a shared resource |
| Static assets | Immutable deployed source directory | Correctly version-owned; a shared bucket is a separate storage binding |
| HTTP fetch / ASGI | App deployment and worker processes | Correct app/process ownership; resource sharing must not collapse app isolation |
| WebSockets | Request/session on an app worker | Correct ephemeral app scope; restart/disconnect handling stays separate from durable resources |
| HTTP streaming | App invocation/response lifecycle | Correct ephemeral scope; does not become durable or shared just because storage is shared |
| Hostnames/routes | Per-app manifest, resolved globally | Platform-owned claim and authorized app assignment; RM-02 |
| Preview environments | Per-parent-app derived names and storage IDs | Environment graph with shared-resource clone mapping; RM-07 |
| Users/tokens/permissions | Server principal → application capabilities | Add resource-level and binding-attachment grants; RM-01 |
| HTTP metrics | App ID/version; 24h HTTP rollups | Keep app views; add resource and caller-app dimensions for shared resource operations |
| Live logs | App-scoped management filtering | Preserve app isolation; add resource-attributed audit events without logging payloads/secrets |
| Deployment and rollback | App versions; migrations affect retained state | Correct app ownership; activation/rollback must revalidate resource grants and route/consumer claims |
| Browser Code workspace | Editable source copy per app ID | Correct; changing code must not implicitly create/claim unrelated resources |
| Settings / TOML export / pull | Per-app binding configuration snapshot | Export resource references; separate resource provisioning from attachment; validate all configuration entry points |
| Online backup/restore | One Kura object or app-scoped DB | Preserve existing support; add resource-level backups and shared-resource restore coordination |
| Whole-server recovery | Stop-and-copy full data directory, documented | Valid current recovery option; not a replacement for per-resource lifecycle/restore controls |
| Native documentation | Platform package under `/docs/` | Correctly platform-owned; document actual scope and explicitly distinguish local worker sharing from cross-hoshi sharing |

## Additional operational gaps

These are source-confirmed design constraints, not reproduced load-test incidents:

- KV, buckets, queues, response cache, and rate limits share one ResourceStore SQLite connection and
  lock. Bucket file writes/fsync occur under that resource-operation lock. There are item/body limits,
  but no resource-owned storage quotas, fair-use accounting, or independent resource health views.
- HTTP metrics do not attribute storage operations to both the shared resource and invoking app.
  They intentionally exclude internal service calls and WebSockets; CPU/startup metrics are not collected.
- A resource removed from every manifest has no catalog entry through which an operator can manage
  its retained data. Workflows and queue dependencies need similar discovery and cleanup policies.
- Existing online backup commands target Kura/DB, while KV/bucket/queue/workflow recovery depends on
  the documented whole-directory backup. Shared resources need coordinated restore semantics across
  every attached app, not restore initiated through whichever app happened to be selected.

## Recommended resource model

```text
Platform / workspace
  Resource: immutable resource_id, type, display_name, owner, storage_locator, lifecycle
  ResourceGrant: principal/application, resource_id, permitted operations
  Binding: hoshi_id, local_alias, resource_id, granted mode
  QueueConsumer: queue_resource_id, owning_hoshi_id, delivery policy
  RouteClaim: hostname/pattern, owning_hoshi_id, authorized assignment
  PreviewEnvironment: environment_id, parent environment
  PreviewResourceMap: environment_id, original_resource_id, cloned_resource_id
```

A local alias such as `env.DB` should not be the physical identity of a resource. Neither should
changing an application's display name alter a platform database's identity. Human-readable names
are labels or scoped lookup names; authorization must not depend on keeping them secret.

Example desired behavior:

```text
Platform database: customer-data (resource_id=db_...)
  checkout hoshi  → env.DB, read/write
  reporting hoshi → env.CUSTOMERS, read-only

Platform bucket: receipts (resource_id=bucket_...)
  checkout hoshi  → env.RECEIPTS, write
  reporting hoshi → env.FILES, read
```

Kura/workflow implementations remain owned by a particular app/class. Other apps can receive an
explicit reference/invocation capability. Assets, variables, response cache, sessions, and execution
contexts should not all be turned into globally shared resources merely for symmetry.

## Safe implementation order

1. **Close attachment, route-claim, and queue-consumer authorization gaps.** Validate all deployment,
   settings, rollback, and import entry points; reject ambiguous shared DLQ replay.
2. **Add the catalog and resource grants before expanding the UI.** Supply platform APIs for create,
   list, inspect, attach/detach, dependency-aware delete, and connected-hoshi discovery.
3. **Adopt existing state without changing its identity.** Register each legacy `(app_id, database_id)`
   as a separate database resource. Register each existing global KV/bucket/queue once with all its
   known bindings. Do not merge DB files or clone a global bucket per app automatically.
4. **Coordinate lifecycle operations.** Give migrations a resource owner and lock; preserve checksummed
   ledgers. Backups/restores and quota enforcement must account for all attached hoshi.
5. **Add platform resource pages.** Global Databases, Buckets, Stores, Queues, and workflow-definition
   views should show connected apps, permissions, health, usage, retention, and destructive actions.
   App Settings becomes an authorized binding selector, with explicit resource creation when allowed.
6. **Make previews graph-aware and workflow IDs stable.** Preserve intended sharing within a review
   environment while keeping production resources and secrets isolated by default.
7. **Update examples, documentation, and regression tests.** Turn the audit probes into target-model
   acceptance tests, including read-only consumers, revocation, route collisions, duplicate consumers,
   correct DLQ replay, alias rename continuity, unbound resources, and shared restore/migration behavior.

## Cloudflare comparison sources

- [D1 getting started](https://developers.cloudflare.com/d1/get-started/) describes creating a database
  and binding a Worker to it; the database and the Worker binding are distinct concepts.
- [R2 from Workers](https://developers.cloudflare.com/r2/api/workers/workers-api-usage/) describes binding
  an existing bucket by bucket name. The binding is a runtime reference to a resource.
- [Queues: how it works](https://developers.cloudflare.com/queues/reference/how-queues-works/) specifies
  one active consumer per queue; multiple producer/consumer invocation concurrency is a different concept.

The goal is the same separation of resource lifecycle and application bindings, adapted to Hoshiko's
single-host architecture—not a claim of Cloudflare's distributed implementation or durability scale.
