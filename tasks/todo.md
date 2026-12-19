# Implementation checklist

For every feature: API contract → failing tests (RED) → implementation (GREEN) → UI → verification.

- [x] Storage: paginated keys/objects, metadata, TTL editing, binary upload/download, binding isolation.
- [x] Playground: bounded direct app requests, response/timing/request ID, no arbitrary outbound target.
- [x] Configuration: pull, semantic diff, safe local overwrite and remote support.
- [x] Assets: directory validation, assets-first/worker-first, binding fetch, ETag/HEAD/SPA/path safety.
- [x] Queues: paginated messages, publish, remove, DLQ replay with stable IDs and lease protection.
- [x] Cache: app isolation, TTL/HTTP eligibility, match/put/delete SDK, inspect and purge UI.
- [x] RPC: decorated methods only, JSON inputs/results, commit/rollback and inspector.
- [x] Access: scoped tokens, per-app dashboard access, server-side authorization and restricted status.
- [x] Previews: isolated namespaces, independent URLs/settings, deployment and removal.
- [x] Workflows: durable named steps, retries, sleeps, restart recovery, run/step inspector.
- [x] Final checkpoint: full suite, browser journeys, docs and refreshed preview.

Settings refinement: replaced empty cards with a unified binding list, modal editors, summary rows, and a conditional draft save bar. Light/dark responsive browser checks passed at 320/768/1440px.

Verification: latest full run completed with 204 passing tests and one pre-request TCP connection reset in the 1,000-concurrent-connect stress test. That test passed unchanged on focused rerun. The earlier full run passed 200/200 before the final boundary tests were added. Browser journeys passed for compact settings editing/deployment, TOML export, masked/write-only secrets, storage metadata and binary roundtrips, cache purge, queue publishing, RPC, workflows, previews, scoped-token creation/revocation, and responsive light/dark layouts. Python compilation, JavaScript syntax checks, and git diff whitespace checks passed. User preview refreshed at http://127.0.0.1:8788/ without resetting application/account data.

## Developer platform expansion

- [x] MCP: protocol lifecycle/discovery and strict tool schemas; denied writes/identity injection tested; real local/remote API calls; connection setup UI/docs.
- [x] Git/CI: repository configuration, immutable revision build, CI status and PR previews; invalid/stale/unauthorized deliveries rejected; UI and generated workflow.
- [x] Dev/test: disposable data directories, resource fixtures and HTTP assertions; no production identifiers/secrets reused; CLI and run results.
- [x] Snapshots: database/bucket creation/list/restore, restore into isolated target, explicit guarded production replacement and schedules; data round-trip tests; explorer UI.
- [x] Tracing: persisted bounded spans, propagation across supported execution boundaries, scoped list/detail; trace timeline UI and retention tests.
- [x] Errors: persisted redacted groups, occurrence/version links, resolve/reopen; error inbox UI and scoped access tests.
- [x] Typed tooling: generated contracts/clients/binding types and completions; generated code validation and callable client tests; downloads UI.
- [x] Environment promotion: named environment bindings, review, frozen artifact and target version guards; isolation and stale-state tests; pipeline UI.
- [x] Final: runtime regression suite, browser journeys, docs, Docker rollout and preserved data inventory.


Developer expansion verification:
- Full disposable Docker regression: 289 passed in 193.45 seconds. The initial container missed the scripts mount; the corrected run includes generated documentation consistency.
- Browser journeys: all eight workspace views; typed artifact preview/download; isolated HTTP fixture run; trace timeline; redacted error details and resolve; database and bucket snapshot copies; snapshots on independent resources; pinned Git build and fixture checks; isolated PR preview; source verification and target stage/verify/promote.
- Promotion check: source still serves v1/development; target serves v2/staging and retains its stored secret. No production application was used for mutation tests.
- Browser checks: 320/768/1440px in light/dark, no document overflow or JavaScript errors. Architecture docs rendered in browser.
- Browser-discovered immutable-manifest bug: reproduced with read-only source test, fixed by chmod on the disposable copy only, focused testkit tests pass.
- Production Docker rollout healthy. All five user application IDs/active versions, ten user resources (plus console DB), and five secret records match the pre-rollout inventory. Control DB backup: /data/backups/before-developer-expansion. Inventory evidence: /data/developer-expansion-verification.json.
- Served developer.js and all 45 generated docs match workspace bytes. Installed MCP advertises 35 tools; external GitHub workflows still require the operator's repository connection and scoped CI secrets.
