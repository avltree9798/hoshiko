# Resource model remediation

- [x] Add failing API contracts for independent identity, grants and explorers.
- [x] Close attachment, route claim and consumer ownership gaps.
- [x] Persist and verify dead-letter provenance, including shared DLQs.
- [x] Add a persistent resource catalog with safe legacy adoption and retained-data discovery.
- [x] Share one database locator across applications and enforce read-only grants.
- [x] Give shared databases one explicit migration authority.
- [x] Preserve preview resource graphs and stable workflow identities.
- [x] Add console and bearer APIs, CLI catalog operations and job polling.
- [x] Build database, bucket, KV and queue explorers, bindings and access views.
- [x] Verify browser interactions, binary roundtrip, keyboard dialogs and responsive color schemes.
- [x] Update platform API docs and native documentation.
- [x] Complete final release suite and live restart verification.

Full suite: 239 passed. Final focused regressions: 35 passed, plus 3 explicit workflow identity checks.
Live: five user applications preserved, ten resources discovered/readable, new console version active.
Full pre-upgrade backup: `/tmp/hoshiko-before-resource-catalog-20261219-022745`.
Live verification: `/tmp/hoshiko-live-preview/resource-remediation-verification.json`.
