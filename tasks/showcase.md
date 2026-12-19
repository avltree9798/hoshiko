# Security web app and native platform documentation

- [x] Preserve API-first TDD: failing showcase, authentication, docs-content, and native-route tests before implementation.
- [x] Build Watchtower as a real web app: sign-in, incident inbox, submission modal, workflow detail, evidence vault, signed receipts, and interactive security lab.
- [x] Deploy the main app and a separate local intelligence service on the running user instance.
- [x] Provision separate review app/service resources and signing keys, plus an app-scoped reader token.
- [x] Integrate the 27-guide documentation website at the platform's /docs/ path and add its sidebar link; retire the separate docs application.
- [x] Check real Chromium workflows, all docs pages, search, clipboard, themes, and 320/768/1512px layouts. No page errors or overflow.
- [x] Verify packaged wheel contains all four native documentation assets.
- [x] Run the complete regression suite: 208 passed.
- [x] Run live subsystem verification: 19 passed, including observed 60-second KV/cache expiration and an automatic cron event. Report: /tmp/hoshiko-live-preview/demo/watchtower-verification.json.
- [x] Independently verify app-scoped token visibility and denied secret reads; private credential files have mode 0600.
- [x] Independently verify readiness, attributed logs, and measured HTTP metrics (253 requests, zero 5xx at verification time).

Deployment URLs:
- App: http://watchtower.localhost:8787
- Isolated review: http://watchtower--review.localhost:8787
- Native docs: http://127.0.0.1:8788/docs/
- Operator access code: /tmp/hoshiko-live-preview/demo/watchtower-access.txt (not in source/static assets).

The live audit creates synthetic incidents and replays a deliberate failing demo message. Restart/crash recovery is exercised by isolated regression tests, without restarting the user's live instance for the audit.
