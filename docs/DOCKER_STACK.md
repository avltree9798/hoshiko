# Running Hoshiko in Docker

The local stack runs under Docker Compose with the console, application workers, Kura executors,
database service, queues, workflows, and schedulers inside the `hoshiko` service. SQLite state and
bucket objects live in a named volume; no separate PostgreSQL or Redis service is needed by
Hoshiko's current storage architecture.

```sh
docker compose up -d --build --wait
docker compose ps
docker compose logs -f hoshiko
docker compose exec hoshiko hoshiko status --data-dir /data
docker compose exec hoshiko hoshiko resources list --data-dir /data
```

- Console and resource explorers: <http://127.0.0.1:8788/#/resources>
- Native platform documentation: <http://127.0.0.1:8788/docs/>
- Watchtower: <http://watchtower.localhost:8787/>
- Review preview: <http://watchtower--review.localhost:8787/>
- Persistent volume: `hoshiko_hoshiko-data`, mounted at `/data`.
- Application source mounts: `./examples` is read-only at `/apps`.

The console port is published only on the host loopback. Application port 8787 is published on
all host interfaces, matching the existing Compose configuration. The image and all worker
processes run as the non-root `hoshiko` user (UID 10001); Docker's init process reaps child
processes. The container health check calls Hoshiko's readiness command.

The Dockerfile uses a verified, digest-pinned Python 3.13 slim image and hash-pinned server
packages. The tested image runs CPython 3.13.18 / SQLite 3.46.1 on Linux/ARM64.

## Local state migration

The former native state at `/tmp/hoshiko-live-preview` was copied while its supervisor was
stopped. The original directory remains intact as an offline copy. All five user applications,
the console account database, secrets, resource identities and data, workflows, and deployment
history were preserved. All 24 saved deployment environments were rebuilt and validated for
Linux; deployment metadata now points to `/data/...` rather than macOS interpreter paths.
Application IDs and active versions were preserved, so stateful resource identities remain the
same. Both initial startup and a container restart were checked.

The migration archive and verification records are in
`/tmp/hoshiko-docker-migration-l3s7y7a2`, with private directory permissions. The migrated volume
contains `/data/docker-verification.json`. Existing login accounts and credentials still apply;
there is no need to create a new console owner.

The volume was created for the import before Compose startup. Compose may report that this
existing volume was not created by Compose; it still mounts and persists the imported state.

## Persistence and updates

```sh
docker compose restart -t 60
# Or stop and recreate containers while retaining the named volume:
docker compose down
docker compose up -d --wait
# Deploy a project mounted from ./examples:
docker compose exec hoshiko hoshiko deploy /apps/watchtower --data-dir /data
```

Container recreation preserves the named volume. `docker compose down -v` removes named-volume
data and should only be used when intentionally deleting the stack's state. The old native
copy is not synchronized with changes made in Docker; `/data` in the named volume is now the
running stack's source of persistent state.

## Bucket folder browsing

Buckets open in folder mode. Slash-separated key prefixes appear as directories with breadcrumb
navigation and bookmarkable paths. Flat list remains available. Uploads default to the current
folder. The live `watchtower-reports-v1` bucket was verified to retain all 14 objects under
`attachments/` and `reports/`; no object keys were changed. Browser checks covered nested
folders, special characters, reload/back navigation, folder-targeted uploads, and 55-folder
pagination at desktop and mobile widths.

## Verification result

The final full suite ran inside Linux/ARM64 Docker: **260 passed** in 380.85 seconds. The
verification container installed the test-only compiler, process inspection tools, pytest async
plugin, and parallel test runner. The production container retains the slim runtime image and
runs as UID 10001. The final Compose health/readiness check passed, with all five user
applications and ten resources preserved.


## Developer tools and documentation

The built-in docs include the Release Manager lifecycle, Code directory tree, settings/source
sync, variable and secret modals, previews, HTTP playground, metrics/logs, shared resource
explorers, background queues/workflows, and access grants. Start at
<http://127.0.0.1:8788/docs/#developer-guide> or open
<http://127.0.0.1:8788/docs/#releases>.

After editing `scripts/build_docs.py`, regenerate `pages.js`, rebuild the image and recreate
the service. This updates the docs without deploying or promoting a user application:

```sh
python scripts/build_docs.py
docker compose build
docker compose up -d --no-build --wait
```

The Release Manager rollout preserved all five application IDs/versions, ten resource identities
and five secret records. Its verification record is `/data/release-verification.json`;
the pre-rollout control backup is `/data/backups/before-release-manager/`.
