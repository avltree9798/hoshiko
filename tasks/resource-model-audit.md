# Resource model audit

- [x] Expand scope to every existing feature family after the user's steering.
- [x] Compare first-class resource/binding concepts with primary Cloudflare documentation.
- [x] Trace physical identity, application bindings, resource dispatch, grants, migrations, previews, lifecycle, UI/CLI and backup behavior.
- [x] Reproduce database non-sharing and KV/bucket sharing using two disposable hoshi.
- [x] Reproduce app-only settings/storage authority reaching another app's bucket and claiming its generated hostname.
- [x] Confirm duplicate cross-app queue consumers are accepted and compete for work.
- [x] Reproduce shared-DLQ replay to the wrong source, per-app preview topology breakage, and workflow alias namespace discontinuity.
- [x] Run four explicit characterization probes: 4 passed in 9.00s.
- [x] Write findings, every-feature ownership matrix, safe adoption/migration plan and implementation order to docs/RESOURCE_MODEL_AUDIT.md.

Runtime implementation and the live deployment were not changed for this audit. Added only a report,
this checklist, and explicitly invoked characterization tests (outside default test discovery).
