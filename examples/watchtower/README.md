# Watchtower

A complete security web app demonstrating Hoshiko. It processes **synthetic alerts only**; the
local enrichment service does not scan, attack, or contact external systems.

## Deploy the whole showcase

Start Hoshiko with the console extra installed. From the repository root, use the same Python
interpreter as your supervisor:

```sh
python examples/watchtower/deploy_demo.py --data-dir /path/to/your/hoshiko-data
```

The script deploys Watchtower and the separate `watchtower-intel` service, then links to the platform’s built-in `/docs/` site. It also
creates isolated review previews, configures distinct signing keys, seeds three incidents through
the real API, triggers a summary, demonstrates an alarm/dead letter, creates an application-scoped
read-only token, and pulls the deployed manifest back into the source project.

The workspace access code is saved to `DATA_DIR/demo/watchtower-access.txt` (mode 0600). The same
operator access code is explicitly provisioned for the review workspace; its receipt-signing key
and all stateful resources are separate. Internal generated credentials and the scoped reader
token stay in the private data directory, outside source and static assets.

## Use the web app

- **Overview**: actual incident counts, live activity, and the execution pipeline.
- **New alert**: a modal submits a synthetic alert into the durable queue and workflow.
- **Incident details**: local assessment, workflow status, signed-receipt verification, report download,
  binary evidence upload/download.
- **Evidence vault**: browse reports tied to their incident records.
- **Security lab**: durable alarm, a rate-limit probe, streaming output, cron digest, response cache,
  WebSocket ping, a failure/dead-letter test, and TTL snapshots.
- **Under the hood**: maps every feature to its use and links to Hoshiko, docs, and the isolated preview.

## Platform feature map

| Feature | Where it is exercised |
|---|---|
| Versioned static assets | `public/` HTML, CSS, JavaScript |
| Variables and write-only secrets | Branding, workspace code, receipt-signing key |
| Shared database and migrations | Incident ledger and audit events |
| Kura + explicit RPC | Idempotent resolution ledger and wake-up counter |
| Durable alarms | Security lab alarm control |
| TTL store + metadata | Incident snapshots and scheduled digest |
| Bucket + binary metadata | Original reports and uploaded evidence |
| Queue, retries, dead letters | Alert outbox and lab failure probe |
| Workflow + persisted sleep/results | Enrich → triage → review window → seal |
| Service binding | Separate local enrichment application |
| HTTP response cache | Public category catalog |
| Rate limits | Independent login, submission, and probe budgets |
| Cron + background context | Minute digest and follow-up audit event |
| WebSockets | Authenticated live connection and ping/pong |
| Streaming HTTP | Incremental audit-stage output |
| Metrics, logs, request playground | Console inspection of this live application |
| Preview isolation | Separate app, service, namespaces, and signing key |
| Scoped API token | Reader token for this application only |
| Configuration export/drift/pull | Provisioning script and console settings |

Console administration remains separate from application sign-in. The web app never has access
to the management socket or an administrator token. Host-level permissions and backups remain
operator actions; Python application code is not OS-sandboxed by Hoshiko.

## Tests

```sh
python -m pytest tests/test_showcase.py tests/test_docs_site.py
```

Tests launch real supervisors, deploy both service applications, verify signed sessions and origin
checks, complete the queue/workflow journey, round-trip binary evidence, fire an alarm/cron, and
exercise cache/rate-limit/streaming behavior. The docs test checks all 27 built-in guides and native serving without an application deployment.

## Verify the deployed subsystems

```sh
python examples/watchtower/verify_demo.py --data-dir /path/to/data
```

The live verification creates one synthetic incident, round-trips binary evidence, checks independent
SQL visibility and Kura consistency, observes queue retries/replay, validates preview isolation,
and waits for real KV/cache expiry and the automatic minute cron. It writes a credential-free JSON
report to `DATA_DIR/demo/watchtower-verification.json`. It does not restart the user's live instance.
