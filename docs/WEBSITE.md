# Platform documentation website

Hoshiko serves its documentation inside the admin platform at **`/docs/`**. The sidebar links
to Documentation, and the docs header links back to the dashboard. No separate Hoshi, database,
account, or documentation deployment is required. Reading docs is public; it grants no access
to protected console operations.

The site contains 45 guides with sidebar navigation, Cmd/Ctrl+K search, copyable examples,
light/dark appearance, mobile navigation, and on-page contents. Content follows the actual
console labels and APIs, including limits and recovery behavior.

## Developer guide index

These routes use the admin listener (locally `http://127.0.0.1:8788`).

| Guide | Route | Covers |
| --- | --- | --- |
| Developer console guide | `/docs/#developer-guide` | All application tabs, workspace controls and a daily development loop |
| Release Manager | `/docs/#releases` | Frozen candidates, health checks, states, review, promotion, rollback, recovery and CLI/API examples |
| Code editor & directory tree | `/docs/#code` | Explorer, unsaved buffers, save/deploy choices and workspace reconciliation |
| Configuration & source sync | `/docs/#configuration` | Settings drafts, bindings, active TOML download, config diff/pull |
| Variables & secrets | `/docs/#variables` | Modal forms, readable variables, write-only secret replacement and rotation |
| Resource explorers | `/docs/#explorers` | Shared database tables/SQL, bucket folders, KV entries, queues, bindings and grants |
| Isolated previews | `/docs/#previews` | Active-source copies, isolated state, same-environment service links and retained data |
| Request playground | `/docs/#playground` | Active HTTP requests, credentials, bounded responses and side effects |
| Metrics & live logs | `/docs/#metrics` | Measured HTTP rollups, filters and timing/retention limits |
| Live logs & diagnosis | `/docs/#logs` | Filtered streams, CLI tail, request context and log retention |
| Queues / Workflows / Scheduled events | `/docs/#queues`, `/docs/#workflows`, `/docs/#scheduled` | Message retries/replay, persisted steps, resume/cancel and manual UTC cron runs |
| Team & API access | `/docs/#access` | Capabilities, grants, scoped tokens and management boundaries |
| Docker operations | `/docs/#docker` | Stack services, ports, persistent volumes and package/docs updates |
| Troubleshooting | `/docs/#troubleshooting` | Stale versions, blocked rollback/workflows, permissions and missing data |
| Platform API reference | `/docs/#api` | Session/bearer envelopes, feature operations, jobs and pagination |

Runtime guides also cover fetch/ASGI, static assets, SQLite, Kura, RPC, alarms, TTL stores,
buckets, service links, response cache, rate limits, WebSockets and streaming. Watchtower is
the linked security web-app showcase.

## Updating the docs

- Content source: `scripts/build_docs.py`
- Generated searchable content: `src/hoshiko/dashboard/docs/pages.js`
- Site shell and assets: `src/hoshiko/dashboard/docs/`
- Native routes: the fixed docs whitelist in `src/hoshiko/_admin.py`
- Contract and navigation checks: `tests/test_docs_site.py`

Edit the generator rather than the generated content, then run:

```sh
python scripts/build_docs.py
python -m pytest tests/test_docs_site.py
```

The tests check shipped/generated consistency, related-page links, table shapes, JSON examples,
feature coverage, public serving, security headers and traversal rejection. Browser checks cover
page rendering, search and mobile navigation. To update a running Docker installation:

```sh
docker compose build
docker compose up -d --no-build --wait
```

Package rebuilding updates docs without changing user application versions. The persistent volume
is retained. The admin listener serves only its fixed HTML/CSS/JS paths; unknown paths return 404.


Developer expansion guides: `/docs/#mcp`, `/docs/#git-ci`, `/docs/#test-environments`,
`/docs/#snapshots`, `/docs/#traces`, `/docs/#errors`, `/docs/#tooling`, `/docs/#environments`,
and `/docs/#architecture`. These document the supported protocol revision, real execution paths,
permission checks, retention/size limits, isolation boundaries and recovery behavior.
