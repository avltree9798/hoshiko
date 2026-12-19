# Application Release Manager and Code tree

- [x] API-first failing acceptance tests for durable metadata, authorization, frozen builds, checks, promotion, stale versions and guarded rollback.
- [x] Candidate builds leave live traffic unchanged; immutable source and asset digest verified before activation.
- [x] Named releases, notes/commit, idempotent creation, bounded diffs and audit events.
- [x] Secret rotation invalidates readiness; migration/schema changes block unsafe rollback.
- [x] Post-promotion failed health restores previous code when compatible; restart records interrupted operations.
- [x] CLI and console/bearer APIs; native modal UI with pipeline, readiness, changes, activity and version history.
- [x] Collapsible Code directories preserve editor models, selected full paths and unsaved buffers.
- [x] Built-in docs updated with release lifecycle and limitations.
- [x] Docker Linux regression suite: 260 passed in 380.85s; browser create/build/verify/promote/health/rollback/reload passed.
- [x] Deployed to Docker; readiness healthy. Five app IDs/versions, ten resource identities and five secret records match the pre-upgrade inventory. Current static assets verified byte-for-byte. Evidence: /data/release-verification.json; backup: /data/backups/before-release-manager/.

Code tree polish: aligned SVG folder/file icons, language accents, connected guides, quiet selection, compact Explorer toolbar, and dark/light visual review. Browser checks pass at 320/768/1440px and preserve unsaved editor models.
