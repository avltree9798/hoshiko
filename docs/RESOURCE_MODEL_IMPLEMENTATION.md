# Resource model remediation and explorers

This implements the eight findings in the [resource audit](RESOURCE_MODEL_AUDIT.md).
The audit and its characterization probes describe the earlier worktree; current acceptance
criteria live in the regression and catalog tests below.

| Finding | Resolution |
|---|---|
| RM-01: attachment authorization | Resource grants distinguish actors from applications. New non-admin attachments require an actor attachment grant and an application grant. Existing bindings retain their authorized targets. Service attachment checks target invocation permission. The console account database is excluded. |
| RM-02: route claims | Deployment, settings, rollback, development and recovery validate claims. Exact and domain-wildcard claims cannot overlap another application's claims or generated hostname. A single final catch-all fallback remains supported and requires administrator permission to introduce. |
| RM-03: duplicate consumers | Consumer ownership compares canonical storage identity, so a catalog ID cannot bypass ownership of its legacy queue name. Consumers cannot lose required write grants while bound. |
| RM-04: dead-letter provenance | New dead-letter transitions persist the source queue. Replay checks that source and its write permission, including multiple sources sharing one DLQ. Unknown legacy provenance fails closed. |
| RM-05: database sharing | Bindings resolve through catalog storage locators. Several hoshi use one database connection/queue when attached to one resource. Read-only grants use SQLite authorization. Migration authority belongs to one application and transfers explicitly. |
| RM-06: independent lifecycle | A persistent catalog records resource identity, names, grants and binding edges. Unbound resources remain manageable; retained legacy KV/bucket/queue data and historical database identities are discoverable. Retirement requires all bindings detached and retains data. Console, bearer API and CLI expose the same model. |
| RM-07: preview topology | A named environment maps each original resource to one isolated resource. Shared DB, bucket, KV and queue relationships are preserved. Service links point to corresponding preview applications. Existing divergent preview datasets are not automatically merged. |
| RM-08: workflow identity | Workflow IDs are independent of binding aliases. Legacy alias journals are adopted transactionally and persist through restart. An optional explicit workflow `id` also survives implementation class changes. |

## User interface

The console sidebar has workspace resource pages for databases, buckets, KV stores and queues.
Each resource provides Explorer, Bindings, and Settings & access views.

- Database: tables/views, schema dialog, paginated rows, bounded parameterized SQL API,
  read-only default, explicit write confirmation, migration-owner controls.
- Bucket: prefix filter, paginated metadata, object inspection, uploads and byte-preserving downloads.
- KV: prefix filter, value inspection/editing, metadata and expiration.
- Queue: message inspection, publish/delay, lease state, eligible deletion and origin-checked replay.
- Shared management: search, create/rename, runtime and actor grants, attach/detach deployments,
  effective access and retirement dependency checks. Application resource tabs link to the same
  independent explorers, while Kura RPC and response caches retain their application scope.

Forms and confirmations use native dialogs with focus trapping and Escape handling. Both color
schemes use the existing design tokens. Data is inserted as text, including SQL results, uploaded
content, queue messages and resource names.

The API and CLI contracts are in [PLATFORM_API.md](PLATFORM_API.md). Configuration export continues
to serialize the deployed resource IDs without secrets, so clickops can be pulled into source control.
Native `/docs/` includes a Workspace resources guide and updated database, preview, queue and workflow behavior.

## Storage adoption

No legacy database is merged, copied, or renamed. Each old `(application_id, database_id)` keeps
its locator and identity record. Existing global buckets/KV namespaces/queues retain their storage
keys. New resources receive immutable `res-…` identifiers. A display-name change never changes a
storage key. Data remains in the original data directory, including after detachment or retirement.

A named preview is empty isolated storage, not a production data copy. Existing preview datasets
are adopted when their identity can be established; ambiguous sharing migration requires a new
environment name rather than merging unrelated state. Production credentials are not copied.

## Validation

API-first tests were observed failing before implementation. Acceptance coverage includes:

- `tests/test_catalog.py`: adoption, grants, detached discovery, migration ownership, preview DB
  sharing and read-only SQLite authorization.
- `tests/test_resource_api.py`: unbound resource CRUD, pagination and authorization.
- `tests/test_resource_regressions.py`: host ownership, consumer exclusivity, provenance,
  preview relationships and durable workflow identity.
- `tests/test_resource_review_edges.py`: canonical queue identities, queue capability enforcement,
  consumer downgrade protection and several sources sharing a dead-letter queue.
- `tests/test_shared_resources.py`: two real hoshi sharing a DB, read-only writes rejected,
  cross-resource attachment denied, schema/rows/queries and persistence across supervisor restart.
- `tests/test_resource_cli.py`: independent CRUD, bearer job polling and attachment/detachment
  waiting for activation.

Browser verification exercised creation, SQL, schema, binary upload/download, KV editing, queue
publish/delete, application attachment, grants, migration authority and write-query confirmation.
Light/dark layouts and 320/768/1024/1440 px widths were checked without browser errors or document overflow.

These changes address ownership, access and lifecycle correctness. The existing single-host
execution model, store-wide KV/bucket/queue lock, storage quota behavior and HTTP-only metrics
coverage remain as described in the audit. Application management grants are not OS isolation.
Console binary writes retain the 1 MiB limit; queue messages retain the 128 KiB limit and SQL
retains the server's result/deadline limits.

## Live rollout evidence

The full suite passed 239 tests. The final focused resource/workflow regression run passed 35
tests; three explicit workflow-identity checks also passed after the final identity refinement.
Browser checks reported no errors or horizontal overflow.

The local platform was gracefully restarted after a full data-directory backup at
`/tmp/hoshiko-before-resource-catalog-20261219-022745`. All five user applications retained their
versions. Ten existing resources were registered (two databases, two buckets, two KV stores,
four queues), and all ten passed explorer read checks after the final reload. Native docs and
explorer assets returned HTTP 200. The evidence file is
`/tmp/hoshiko-live-preview/resource-remediation-verification.json`.

Open the updated console at `http://127.0.0.1:8788/#/resources`.
