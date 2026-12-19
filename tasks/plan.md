# Platform expansion: API first, TDD

Implement all ten proposed additions, preserving the existing local runtime and dashboard work.
New capabilities have an explicit management API, a failing contract test, an implementation,
and then a browser UI. Existing API response shapes remain compatible. No cloud account is needed.

## Decisions
- Keep plain DOM and the neutral light/dark console design. Use native modals for edits.
- Add application-scoped management operations and enforce permissions at server boundaries.
- Resource browsers use existing bindings; never accept arbitrary resource identifiers from the browser.
- Playground invokes a chosen application directly, never an arbitrary network URL.
- Static assets are versioned deployment files, served with safe paths, MIME, ETags, and SPA fallback.
- Cache is local to an application, with explicit HTTP eligibility and expiration.
- Kura RPC exposes explicitly decorated methods and JSON data, within existing invocation transactions.
- Preview environments are separately named applications with isolated resource IDs and no inherited secrets.
- Workflows use persisted, named step results and durable wakeups; external effects remain at-least-once.
- Existing deployments/tokens retain their documented privileges; new token scopes are explicit.

## Order
1. Resource management API and storage browsers.
2. HTTP playground API and request/response UI.
3. Configuration pull/drift API and CLI.
4. Static asset binding and configuration UI.
5. Queue inspection, publishing and dead-letter replay UI.
6. Response cache SDK, management API and UI.
7. Explicit Kura RPC and method inspector.
8. Token scopes and application access controls, with negative authorization tests.
9. Isolated previews with lifecycle management and UI.
10. Durable workflow SDK, recovery loop and run inspector.
11. Full regression suite, live browser journeys, responsive/light/dark review and docs.

## Verification
Each feature starts with failing contract tests, verified using the repository's pytest commands.
Focused tests cover input validation, isolation, pagination, failure semantics and persistence.
Integration tests use real supervisors. UI verification uses Chromium and real console sessions.

## Risks
- Large scope: record progress in tasks/todo.md and finish each vertical slice before the next.
- Existing app state: no resetting the user's preview database; use isolated verification instances.
- Workflow replay: persist results and retry metadata; document idempotent external side effects.
- Preview isolation: remap all stateful identifiers; no production resources or secrets by default.

## Developer platform expansion (authorized: build all eight)

Continue the same platform plan with complete API/CLI/UI slices; retain all existing work.
1. MCP stdio adapter: explicit schemas, read-only default, scoped remote credentials, optional writes.
2. Git/CI: repository settings, pinned commit builds, CI run records, PR preview delivery and generated CI configuration.
3. Dev/test environments: isolated local resources, repeatable seed fixtures, HTTP assertions and clean teardown.
4. Snapshots: durable database/bucket backup jobs, retention schedule, preview restore before explicit production replacement.
5. Tracing: persistent bounded request spans propagated through service/queue/workflow boundaries and trace explorer.
6. Errors: grouped redacted failures with stack/context and release/version correlation, resolve/reopen lifecycle.
7. Typed tooling: schema export, generated Python/TypeScript management clients, manifest binding stubs and shell completion.
8. Environment promotion: named source/target environments, configuration review, candidate build/check/promotion using saved artifact with target resource bindings.

Shared controls: authenticated identity is server supplied, capability checks on every mutation,
optimistic active-version checks, bounded payloads/results, audit history, secret values omitted.
No existing production data is used in destructive tests. Verify in disposable supervisors and
Docker before updating the running stack. Existing platform runtime is Python 3.13 with pytest;
console remains plain DOM with native modal forms.
