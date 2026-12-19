window.DOC_PAGES = [
  {
    "id": "overview",
    "title": "Build something that stays yours.",
    "description": "Native Python applications. Durable state. A familiar developer experience, on a server you control.",
    "group": "Start here",
    "sections": [
      {
        "title": "Meet Hoshiko",
        "text": [
          "Hoshiko runs Python applications as independently deployed workers on a single host. An application—called a hoshi—has its own source snapshot, virtual environment, version, and resource bindings.",
          "The supervisor handles routing, worker processes, shared databases, queues, alarms, and deployment activation. The dashboard brings the same management operations into a browser."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "quickstart",
          "runtime",
          "database",
          "workflows"
        ]
      },
      {
        "title": "A platform, with the pieces included",
        "text": [
          "Use SQLite for shared records, Kura for named transactional objects, stores for TTL data, and buckets for files. Add queues, service links, rate limits, static assets, and durable workflows as your application grows."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "kura",
          "stores",
          "buckets",
          "queues",
          "assets",
          "services"
        ]
      },
      {
        "title": "Find your developer workflow",
        "text": [
          "Follow the console guide to edit code, configure bindings, test a preview, ship a release, and inspect live behavior."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "developer-guide",
          "releases",
          "explorers",
          "docker"
        ]
      },
      {
        "title": "See a real application",
        "text": [
          "Watchtower is a security web app built on this instance. Submit a simulated alert, follow its workflow, upload evidence, verify a signed receipt, and try real runtime controls."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": "Hoshiko is a single-host Python runtime. Management permissions do not sandbox application code from the host operating system.",
        "cards": [
          "showcase",
          "access"
        ]
      }
    ]
  },
  {
    "id": "developer-guide",
    "title": "Developer console guide",
    "description": "Find the right control for editing, testing, releasing and operating a hoshi.",
    "group": "Start here",
    "sections": [
      {
        "title": "A daily development loop",
        "text": [
          "Create a project and run dev locally, deploy a first version to a persistent server, then use the console to manage it. Save code, test in an isolated preview when needed, build a named release, verify it and promote. After activation, inspect metrics, logs and background work."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "quickstart",
          "code",
          "previews",
          "releases",
          "mcp",
          "git-ci",
          "environments"
        ]
      },
      {
        "title": "Application tabs",
        "text": [
          "Open Applications and select a hoshi. Tabs depend on your capabilities."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": {
          "headers": [
            "Tab",
            "Use it for"
          ],
          "rows": [
            [
              "Overview",
              "Routes, resource bindings and runtime status."
            ],
            [
              "Metrics",
              "HTTP request count, errors, duration and status/version breakdowns."
            ],
            [
              "Releases",
              "Named candidates, checks, promotion, guarded rollback and version history."
            ],
            [
              "Code",
              "Folder tree, editable source files and immediate Save all and deploy."
            ],
            [
              "Variables & secrets",
              "Readable configuration and write-only credentials in modal editors."
            ],
            [
              "Resources",
              "Binding links, response cache and Kura RPC."
            ],
            [
              "Queues",
              "Messages, attempts, delays, leases and dead-letter replay."
            ],
            [
              "Playground",
              "A bounded request to the active application."
            ],
            [
              "Schedules",
              "Configured UTC cron triggers and manual runs."
            ],
            [
              "Previews",
              "Separate application URLs with remapped resource identities."
            ],
            [
              "Workflows",
              "Run parameters, steps, results, resume and cancellation."
            ],
            [
              "Developer",
              "MCP connections, typed tooling, fixture tests, snapshots, traces/errors, Git/CI and environment promotion."
            ],
            [
              "Settings",
              "Typed configuration drafts, deployment and TOML download."
            ]
          ]
        },
        "note": null,
        "cards": null
      },
      {
        "title": "Workspace-wide controls",
        "text": [
          "Resources → All resources, Databases, Buckets, KV stores and Queues manage resources independently of any one application. Live logs filters events by application. Team and API tokens manage management access. Documentation remains inside the platform."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "explorers",
          "access",
          "logs"
        ]
      },
      {
        "title": "Keep your project in sync",
        "text": [
          "Download hoshi.toml or use config pull after browser configuration changes. Review and commit the resulting manifest. Code-editor changes remain in the server workspace; configuration pull does not fetch source files."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "configuration"
        ]
      },
      {
        "title": "Choose a safe testing surface",
        "text": [
          "Playground and RPC operate on live application data. Release checks also use real bindings. Preview applications remap stateful resource identifiers for separate test data. Apply the matching tool deliberately."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "playground",
          "previews",
          "rpc"
        ]
      }
    ]
  },
  {
    "id": "quickstart",
    "title": "Your first hoshi",
    "description": "Go from a Python function to a running application.",
    "group": "Start here",
    "sections": [
      {
        "title": "Create a project",
        "text": [
          "A deployable project needs hoshi.toml, application source, and a requirements.lock file. An empty lock file is valid when no third-party dependencies are needed."
        ],
        "code": "name = \"hello\"\nentrypoint = \"app:fetch\"\npython = \"3.13\"",
        "language": "toml",
        "filename": "hoshi.toml",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Write a handler",
        "text": [
          "The fetch interface receives a Request and env. Return a Response. Import Hoshiko from the runtime; it does not need to be listed as an application dependency."
        ],
        "code": "from hoshiko import Response\n\nasync def fetch(request, env):\n    return Response.json({\"message\": \"Hello from Hoshiko\"})",
        "language": "python",
        "filename": "app.py",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Run locally",
        "text": [
          "Hoshiko requires CPython 3.13 and supported local SQLite storage. Start the development server from your repository checkout."
        ],
        "code": "python -m pip install -e \".[test,console]\"\npython -m hoshiko dev ./hello\n# Open the listening URL printed by the command.",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Deploy a version",
        "text": [
          "Run a persistent supervisor, then deploy your project to its data directory. A failed build leaves the active deployment serving."
        ],
        "code": "hoshiko serve --data-dir .hoshiko --admin 127.0.0.1:8788\n# In another terminal:\nhoshiko deploy ./hello --data-dir .hoshiko --no-index",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "runtime",
    "title": "Python runtime",
    "description": "Use fetch or ASGI, with per-application dependencies and bounded requests.",
    "group": "Build",
    "sections": [
      {
        "title": "The fetch interface",
        "text": [
          "Implement async fetch(request, env). The runtime supplies manifest variables, secrets, and resource bindings as attributes of env. HTTP fetch handlers currently take two arguments; background execution contexts are supplied to scheduled and queue handlers."
        ],
        "code": "from hoshiko import Response\n\nasync def fetch(request, env):\n    if request.path == \"/health\":\n        return Response.json({\"ok\": True})\n    return Response.text(\"Not found\", status=404)",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Requests and responses",
        "text": [
          "Read request.method, path, query_params, headers, and body. Use request.json() for decoded JSON. Response.json(), text(), stream(), and websocket() cover buffered, streaming, and upgraded connections."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "ASGI applications",
        "text": [
          "Set interface=\"asgi\" and point the entrypoint to an ASGI application. Hoshiko provides an adapter for supported Python web frameworks."
        ],
        "code": "name = \"web\"\nentrypoint = \"app:application\"\ninterface = \"asgi\"\npython = \"3.13\"",
        "language": "toml",
        "filename": "hoshi.toml",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Runtime boundaries",
        "text": [
          "HTTP workers and object executors are separate processes. Defaults include 1 MiB request/response bodies, a 30-second invocation deadline, bounded queues, and one HTTP worker and executor. Configure limits on the supervisor; they are not arbitrary per-app settings."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": "Use local persistent storage. Deploy mutually untrusted Python applications in separate OS-isolated instances.",
        "cards": null
      }
    ]
  },
  {
    "id": "code",
    "title": "Code editor & directory tree",
    "description": "Edit source in a persistent server workspace while preserving the active deployment until you deploy.",
    "group": "Build",
    "sections": [
      {
        "title": "Browse the Explorer",
        "text": [
          "Open an application → Code. The Explorer groups slash-separated paths into folders with file-type icons and indentation guides. Expand or collapse folders, use Collapse all folders, and select a file. The editor header shows its full path. A dot marks unsaved changes; folders also indicate dirty descendants."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Save files",
        "text": [
          "Switching files or collapsing folders preserves open editor models and unsaved buffers. Use Save or Ctrl/Command+S to write the current file to the server workspace. Save before leaving Code. Saving alone does not build or change live traffic. New file accepts a relative path such as public/components/card.js; folders are derived from file paths."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Choose immediate deploy or a reviewed release",
        "text": [
          "Save all and deploy saves editor changes, builds a new version and activates it after validation. To use readiness-gated promotion, save files first, open Releases and create/build a candidate. Release builds use saved workspace files; edits made afterward stay outside that frozen artifact."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "releases"
        ]
      },
      {
        "title": "Reconcile versions",
        "text": [
          "If the workspace base differs from the active version, Code shows a notice. Load version N resets the workspace to active source; reconcile and preserve pending edits before resetting. The editor is not a Git merge tool. Release promotion and rollback advance a matching workspace base without discarding saved pending files."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Configuration and dependencies",
        "text": [
          "Root hoshi.toml and worker.toml are hidden from Code. Use Settings and Variables & secrets, then download the active manifest for source control. requirements.lock and migration files remain source files; dependency installation and migration validation happen during the build."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "configuration",
          "variables",
          "database"
        ]
      }
    ]
  },
  {
    "id": "assets",
    "title": "Static assets",
    "description": "Ship HTML, CSS, JavaScript, and files with the application version.",
    "group": "Build",
    "sections": [
      {
        "title": "Configure a public directory",
        "text": [
          "The asset directory must be inside the project. Hidden paths, traversal, and symlinks are rejected. Content types, ETags, conditional requests, and HEAD are supported."
        ],
        "code": "[assets]\ndirectory = \"public\"\nbinding = \"ASSETS\"\nworker_first = true\nnot_found_handling = \"404\"",
        "language": "toml",
        "filename": "hoshi.toml",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Choose request ordering",
        "text": [
          "Assets-first is the default: matching assets are served before the worker. With worker_first=true, the worker runs first; a 404 falls back to assets. SPA mode falls back to index.html for missing files."
        ],
        "code": "async def fetch(request, env):\n    if request.path.startswith(\"/api/\"):\n        return Response.json({\"ok\": True})\n    return Response.text(\"Not found\", status=404)",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Fetch an asset from code",
        "text": [
          "An optional ASSETS binding makes the asset directory callable from your worker."
        ],
        "code": "response = await env.ASSETS.fetch(request)\nreturn response",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Deploy the docs themselves",
        "text": [
          "This documentation website ships with Hoshiko at the console’s /docs/ path. Watchtower separately demonstrates versioned application assets."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "variables",
    "title": "Variables & secrets",
    "description": "Separate ordinary configuration from values that must stay out of source control.",
    "group": "Build",
    "sections": [
      {
        "title": "Plain-text variables",
        "text": [
          "Declare string values in [vars]. Variables are readable configuration and appear in downloaded TOML."
        ],
        "code": "[vars]\nBRAND = \"Watchtower\"\nREGION = \"Local security lab\"",
        "language": "toml",
        "filename": "hoshi.toml",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Write-only secrets",
        "text": [
          "Use the dashboard Variables & secrets tab or the CLI. Secret inputs are masked, current values are not returned, and saving restarts the application. Never put a real secret into a checked-in command or manifest."
        ],
        "code": "hoshiko secret put RECEIPT_KEY --app watchtower --data-dir .hoshiko\n# Enter the value at the hidden prompt.\nhoshiko secret list --app watchtower --data-dir .hoshiko",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Manage from the console",
        "text": [
          "Open Variables & secrets, search by name, and choose Add variable or Add secret. Forms open in modal dialogs. Variables show their current values and can be edited; secrets show names only and can be replaced or deleted. Show entered value reveals only the new input, never a saved secret. Variables are deployed configuration; saving a secret restarts the application with the new value. Secret rotation requires fresh release verification."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Read through env",
        "text": [
          "Variables and secrets are both available through env. Keep secret values out of HTTP responses, logs, exception messages, and frontend bundles."
        ],
        "code": "import hashlib, hmac\n\ndigest = hmac.new(\n    env.RECEIPT_KEY.encode(),\n    message.encode(),\n    hashlib.sha256,\n).hexdigest()",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Local development",
        "text": [
          "A .dev.vars file can supply local values during development. Local secret files are excluded from remote project packing. Store production values through the secret manager."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": "Write-only management does not imply encryption of every application artifact or a sandbox against other host processes. Protect the data directory and host account.",
        "cards": null
      }
    ]
  },
  {
    "id": "resources",
    "title": "Workspace resources",
    "description": "Create persistent resources once, then attach authorized applications through local bindings.",
    "group": "Storage & state",
    "sections": [
      {
        "title": "Independent identity",
        "text": [
          "Databases, buckets, KV stores, and queues have immutable resource IDs and editable display names. Removing a binding does not delete data. Open the Resources navigation to create, browse, and manage resources independently of application deployments."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Attach applications",
        "text": [
          "Open a resource → Bindings → Attach application. Choose an application, a local binding name, and read or write access. Attachment deploys a new application version and rejects stale version numbers. Share one database ID between several hoshi to share the actual database, rather than copying tables."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Explore data",
        "text": [
          "Databases show tables, paginated rows, and a SQL console. Queries are read-only by default; write queries require permission and explicit confirmation. Buckets support prefix search, metadata, binary uploads and downloads. KV stores support values, metadata and TTL. Queue explorers show attempts, delays and leases, and provide publish, delete and provenance-checked dead-letter replay."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Grants and migration authority",
        "text": [
          "Application grants govern runtime reads and writes. User and token grants govern explorer and attachment access. New attachments by members require an explicit attach grant and an application grant. One application owns a shared database’s migration directory; transferring authority is an explicit resource administration operation."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Manage with the CLI",
        "text": [
          "The CLI supports the same independent catalog and attachment operations locally or through the bearer API."
        ],
        "code": "hoshiko resources create database customer-records --data-dir .hoshiko\nhoshiko resources list --kind database --data-dir .hoshiko\nhoshiko resources bind res-RESOURCE_ID --app reporting --binding DB --version 1 --mode read --data-dir .hoshiko\nhoshiko config pull --app reporting --project ./reporting --force --data-dir .hoshiko",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Existing data is retained",
        "text": [
          "Legacy databases with equal names remain separate by application. Legacy buckets, stores and queues retain their global identities. Catalog adoption preserves storage locations. Retiring an unbound resource retains its physical data for operator recovery."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "explorers",
    "title": "Resource explorers",
    "description": "Browse shared storage, inspect messages and manage bindings without coupling resource lifetime to application code.",
    "group": "Storage & state",
    "sections": [
      {
        "title": "Create and attach a resource",
        "text": [
          "Open Resources, choose a kind and create a resource. Creation requires administration. Its immutable resource ID is separate from its editable display name. Under Bindings, attach an application with a local alias and read/write mode; attachment deploys a version-checked configuration change. Detaching preserves resource data."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "resources",
          "access"
        ]
      },
      {
        "title": "Database explorer",
        "text": [
          "Explorer lists user tables/views, supports paginated rows, and provides a SQL console. Queries default to read-only. Write SQL requires effective write permission and explicit confirmation. Results are bounded. Shared applications resolve to the same database; only the designated migration owner should declare migrations."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "database"
        ]
      },
      {
        "title": "Bucket explorer",
        "text": [
          "Folder view groups slash-separated object keys and supports breadcrumb navigation, prefix filtering, pagination and bookmarkable locations. Flat list shows full keys under the current prefix. Upload object defaults to the current folder; object details expose metadata, byte-preserving download and authorized delete. Folders are logical key prefixes, not host directories."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "buckets"
        ]
      },
      {
        "title": "KV explorer",
        "text": [
          "Inspect names, values, custom metadata and expiration; create, replace or remove values with the appropriate grant. Text and binary data are supported. Set TTL deliberately and use pagination for large namespaces."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "stores"
        ]
      },
      {
        "title": "Queue explorer",
        "text": [
          "Inspect queued messages, attempt counts, delayed availability and leases. Publish a test message or delete an eligible message. Replay is for configured dead letters with known origin and permission on the original queue; leased messages cannot be removed or replayed."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "queues"
        ]
      },
      {
        "title": "Bindings, access and retirement",
        "text": [
          "Bindings shows attached applications. Settings & access manages resource display metadata and authorized grants. Resources can be explored while unbound when you have a direct grant. Retiring an unbound resource retains physical data for operator recovery. Resource grants, application capabilities and runtime read/write mode all matter; a writable UI action does not override a read-only binding."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "database",
    "title": "Shared SQLite databases",
    "description": "Use prepared queries and explicitly share a database across workers and applications.",
    "group": "Storage & state",
    "sections": [
      {
        "title": "Declare a database",
        "text": [
          "Create a database in Resources and reference its immutable resource ID to share it across applications. Legacy textual IDs remain scoped to the application. Put SQL migration files only in the configured migration-owner application; deployments validate and apply them through the database service."
        ],
        "code": "[databases.DB]\ndatabase_id = \"watchtower-ledger-v1\"\nmigrations = \"migrations\"",
        "language": "toml",
        "filename": "hoshi.toml",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Write a migration",
        "text": [
          "Use ordered SQL files to create or evolve tables. Review destructive schema changes before deployment."
        ],
        "code": "CREATE TABLE incidents (\n    id TEXT PRIMARY KEY,\n    title TEXT NOT NULL,\n    status TEXT NOT NULL DEFAULT 'queued'\n);",
        "language": "sql",
        "filename": "migrations/0001_incidents.sql",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Use bound parameters",
        "text": [
          "Use prepare().bind() rather than interpolating user input. first() returns one row; all().results returns the result rows; run() executes a write."
        ],
        "code": "await env.DB.prepare(\n    \"INSERT INTO incidents(id, title) VALUES (?, ?)\"\n).bind(incident_id, title).run()\n\nrow = await env.DB.prepare(\n    \"SELECT * FROM incidents WHERE id=?\"\n).bind(incident_id).first()",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Inspect in the dashboard",
        "text": [
          "Open Resources → Databases to browse tables and rows, or run read-only SQL. Write SQL requires a write grant and explicit confirmation. The explorer also works when no application is attached."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "kura",
    "title": "Kura: named stateful objects",
    "description": "Serialize changes to a named object with SQLite-backed transactions.",
    "group": "Storage & state",
    "sections": [
      {
        "title": "Declare a class binding",
        "text": [
          "Object identity includes the application, namespace ID, and object name. Keep namespace IDs stable when stored state should remain attached."
        ],
        "code": "[kura.COUNTERS]\nclass = \"app:Counter\"\nnamespace_id = \"counters-v1\"",
        "language": "toml",
        "filename": "hoshi.toml",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Store object state",
        "text": [
          "A Kura method uses self.ctx.sql. Successful invocations commit. Exceptions and rejected results roll back, and the runtime discards the failed instance."
        ],
        "code": "from hoshiko import Kura, Response\n\nclass Counter(Kura):\n    def fetch(self, request):\n        self.ctx.sql.execute(\n            \"CREATE TABLE IF NOT EXISTS hits (at TEXT)\"\n        )\n        self.ctx.sql.execute(\"INSERT INTO hits VALUES (CURRENT_TIMESTAMP)\")\n        count = self.ctx.sql.execute(\"SELECT count(*) FROM hits\").fetchone()[0]\n        return Response.json({\"hits\": count})",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Address a named object",
        "text": [
          "Different names progress independently; invocations for the same object are serialized."
        ],
        "code": "return await env.COUNTERS.get_by_name(\"home\").fetch(request)",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Transaction boundaries",
        "text": [
          "An object transaction does not make calls to external services or other resource bindings part of the same atomic SQLite transaction. Use idempotency keys for cross-resource side effects."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "rpc",
    "title": "Explicit RPC",
    "description": "Call decorated public methods on a Kura object with JSON arguments and results.",
    "group": "Storage & state",
    "sections": [
      {
        "title": "Expose a method",
        "text": [
          "Only explicitly decorated methods are callable. Private and undecorated methods are rejected. Method execution uses the existing object transaction."
        ],
        "code": "from hoshiko import Kura, rpc\n\nclass Counter(Kura):\n    @rpc\n    def increment(self, amount):\n        self.ctx.sql.execute(\"UPDATE state SET value=value+?\", (amount,))\n        return self.ctx.sql.execute(\"SELECT value FROM state\").fetchone()[0]",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Call from a worker",
        "text": [
          "Arguments and return values must be JSON-compatible. The SDK also supports handle.call(method, *args, **kwargs)."
        ],
        "code": "counter = env.COUNTERS.get_by_name(\"main\")\nvalue = await counter.increment(1)\n# Equivalent:\nvalue = await counter.call(\"increment\", 1)",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Inspect live methods",
        "text": [
          "Open Resources → Kura RPC in the console, choose a binding and object name, then inspect methods. Invoking a method can change live data. Exceptions and non-JSON results roll back."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "alarms",
    "title": "Durable alarms",
    "description": "Wake a Kura object later, even when no HTTP request arrives.",
    "group": "Storage & state",
    "sections": [
      {
        "title": "Set an alarm",
        "text": [
          "Inside an object invocation, set an alarm in Unix milliseconds. The scheduling state belongs to the object."
        ],
        "code": "import time\n\nself.ctx.storage.set_alarm(int(time.time() * 1000) + 1000)\nwhen = self.ctx.storage.get_alarm()",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Handle the wake-up",
        "text": [
          "Implement alarm(self, info). The object receives the alarm in its normal execution context, with transactional state and retry metadata."
        ],
        "code": "def alarm(self, info):\n    self.ctx.sql.execute(\n        \"INSERT INTO wakeups(at) VALUES (?)\",\n        (time.time(),),\n    )",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Try it in Watchtower",
        "text": [
          "Security lab → Wake a durable alarm schedules a real alarm on the incident ledger. The counter on Overview changes after the wake-up commits."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "stores",
    "title": "TTL stores",
    "description": "Keep small text, JSON, and binary values in a key-value namespace.",
    "group": "Storage & state",
    "sections": [
      {
        "title": "Declare a store",
        "text": [
          "The store binding resolves to a configured namespace ID. API clients cannot pick arbitrary namespace IDs."
        ],
        "code": "[[stores]]\nbinding = \"STATE\"\nid = \"watchtower-state-v1\"",
        "language": "toml",
        "filename": "hoshi.toml",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Write and read values",
        "text": [
          "Use a TTL of at least 60 seconds. JSON values can be decoded by get(type=\"json\"). Metadata travels separately from the value."
        ],
        "code": "import json\n\nawait env.STATE.put(\n    \"incident:abc\", json.dumps({\"status\": \"resolved\"}),\n    expiration_ttl=3600, metadata={\"source\": \"triage\"},\n)\nsnapshot = await env.STATE.get(\"incident:abc\", type=\"json\")\nwith_metadata = await env.STATE.get_with_metadata(\"incident:abc\", type=\"json\")",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "List, inspect, and remove",
        "text": [
          "Use list(prefix=...) or Resources → KV stores. The dashboard provides pagination, metadata and TTL editing, and binary upload/download."
        ],
        "code": "page = await env.STATE.list(prefix=\"incident:\")\nawait env.STATE.delete(\"incident:abc\")",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "buckets",
    "title": "Object buckets",
    "description": "Store files and binary evidence with HTTP and custom metadata.",
    "group": "Storage & state",
    "sections": [
      {
        "title": "Declare a bucket",
        "text": [
          "Bucket names identify retained storage. Use a distinct bucket for data that must be isolated."
        ],
        "code": "[[buckets]]\nbinding = \"EVIDENCE\"\nbucket = \"watchtower-evidence-v1\"",
        "language": "toml",
        "filename": "hoshi.toml",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Upload an object",
        "text": [
          "Store bytes or text. Separate content metadata from application metadata."
        ],
        "code": "obj = await env.EVIDENCE.put(\n    \"reports/incident-123.txt\", report,\n    http_metadata={\"content_type\": \"text/plain; charset=utf-8\"},\n    custom_metadata={\"incident_id\": \"123\"},\n)",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Read or download",
        "text": [
          "Get returns None for a missing object. Copy trusted metadata to response headers and set attachment disposition for untrusted uploads."
        ],
        "code": "obj = await env.EVIDENCE.get(\"reports/incident-123.txt\")\nif obj is None:\n    return Response.text(\"Missing\", status=404)\nreturn Response(obj.bytes(), headers={\n    \"content-type\": \"application/octet-stream\",\n    \"content-disposition\": 'attachment; filename=\"evidence.bin\"',\n    \"x-content-type-options\": \"nosniff\",\n})",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Inspect storage",
        "text": [
          "Resources → Buckets groups slash-separated keys into folders with breadcrumbs. Open folders to browse their contents, or select Flat list to see full keys under the current prefix. Prefix filtering, pagination, uploads into the current folder, metadata, and byte-preserving downloads remain available."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "queues",
    "title": "Queues & dead letters",
    "description": "Decouple incoming work from processing, with retries and inspectable failures.",
    "group": "Background work",
    "sections": [
      {
        "title": "Declare producers and consumers",
        "text": [
          "A producer binding sends to a queue name. A consumer configures batches, retry policy, and an optional dead-letter queue."
        ],
        "code": "[[queues.producers]]\nbinding = \"OUTBOX\"\nqueue = \"watchtower-outbox\"\n\n[[queues.consumers]]\nqueue = \"watchtower-outbox\"\nmax_batch_size = 5\nmax_batch_timeout = 0.1\nmax_retries = 2\nretry_delay = 1\ndead_letter_queue = \"watchtower-undelivered\"",
        "language": "toml",
        "filename": "hoshi.toml",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Send and settle",
        "text": [
          "Acknowledge successful messages. Request a retry for failures. Make work idempotent because delivery can repeat."
        ],
        "code": "await env.OUTBOX.send({\"id\": incident_id})\n\nasync def queue(batch, env):\n    for message in batch:\n        await env.TRIAGE.create(message.body[\"id\"], message.body)\n        message.ack()",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Inspect and replay",
        "text": [
          "The Queues dashboard lists messages, attempts, delays, and lease state. Publish test messages, remove eligible messages, and replay a configured dead-letter queue back to its source. Replay moves the same message ID atomically."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": "Leased messages cannot be removed or replayed. Every dead letter records its original queue; replay checks authorization on that source. Legacy messages without provenance are not guessed. Each queue has one consumer application; several producer applications may publish to it.",
        "cards": null
      }
    ]
  },
  {
    "id": "workflows",
    "title": "Durable workflows",
    "description": "Break a long-running process into named steps with persisted results and wake-ups.",
    "group": "Background work",
    "sections": [
      {
        "title": "Declare a workflow",
        "text": [
          "The class extends Workflow and exposes run(event, step). Set a stable id to retain the journal across class and binding renames. Without an explicit id, the implementation class is the default identity. Use distinct explicit IDs for independent workflows implemented by the same class."
        ],
        "code": "[workflows.TRIAGE]\nclass = \"app:Triage\"\nid = \"incident-triage\"",
        "language": "toml",
        "filename": "hoshi.toml",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Persist steps and sleeps",
        "text": [
          "Completed step results are reused after a restart. Sleep records a wake-up deadline rather than keeping a worker waiting."
        ],
        "code": "from hoshiko import Workflow\n\nclass Triage(Workflow):\n    async def run(self, event, step):\n        signal = await step.do(\"enrich\", lambda: {\"risk\": 86})\n        await step.sleep(\"review-window\", 2)\n        return await step.do(\"seal\", lambda: signal, retries=3, delay=2)",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Create and inspect a run",
        "text": [
          "A caller-chosen ID makes creation idempotent for matching parameters. Use Workflows in the console to inspect parameters, results, named steps, errors, and retry counts."
        ],
        "code": "run = await env.TRIAGE.create(incident_id, {\"id\": incident_id})\nstatus = await run.status()",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Operate runs in the console",
        "text": [
          "Open Workflows, choose a binding and Start run with a stable ID and JSON parameters. Inspect a run to see named steps, attempts, parameters and results. Failed or blocked runs offer Resume run; active runs offer cancellation. Review step compatibility before resuming after a deployment."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Know the execution model",
        "text": [
          "The journal supports up to 64 named steps and 16 KiB per JSON value. At most four runs execute concurrently per supervisor. A deployment-version change blocks unfinished runs until explicitly resumed after reviewing compatibility."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": "External effects in an unfinished step can repeat. Use idempotency keys. Cancelling stops future journal commits; it cannot undo an external effect already performed.",
        "cards": null
      }
    ]
  },
  {
    "id": "services",
    "title": "Service bindings",
    "description": "Call another deployed hoshi directly through an explicit application binding.",
    "group": "Background work",
    "sections": [
      {
        "title": "Declare a link",
        "text": [
          "The service name is another deployed application. Deploy that application before using the link."
        ],
        "code": "[[links]]\nbinding = \"INTEL\"\nhoshi = \"watchtower-intel\"",
        "language": "toml",
        "filename": "hoshi.toml",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Call the linked service",
        "text": [
          "Use Hoshiko Request and the service binding’s fetch(). The worker does not need an arbitrary outbound URL for the local service."
        ],
        "code": "from hoshiko import Request\n\nresponse = await env.INTEL.fetch(\n    Request(\"http://intel/assess?category=Credential%20abuse\")\n)\nassessment = response.json_body()",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Watchtower example",
        "text": [
          "The security web app and its intelligence provider are separate deployments. The provider applies a small local rule catalog; it performs no external scans. Preview service links resolve to the corresponding application in the same named environment. Deploy linked previews together; production targets are not a fallback."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "cache",
    "title": "Response cache",
    "description": "Cache eligible public GET responses inside an application-local cache.",
    "group": "Networking",
    "sections": [
      {
        "title": "Put a public response",
        "text": [
          "Only buffered 200 responses to GET requests are eligible. Provide max-age or s-maxage from 1 to 86,400 seconds. Cache bodies are limited to 1 MiB."
        ],
        "code": "response = Response.json(\n    {\"categories\": [\"Credential abuse\"]},\n    headers={\"cache-control\": \"public,max-age=60\"},\n)\nawait env.caches.default.put(\"http://app/catalog\", response)",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Match and delete",
        "text": [
          "The cache supports GET/HEAD, generated ETags, conditional matching, and explicit deletion. Named caches are available through caches.open(name)."
        ],
        "code": "cached = await env.caches.default.match(\"http://app/catalog\")\nawait env.caches.default.delete(\"http://app/catalog\")\nother = env.caches.open(\"catalog-v2\")",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Eligibility and management",
        "text": [
          "Private, no-store, no-cache, varying, Set-Cookie, and credentialed requests/responses are rejected. Cache data survives restarts and is not automatically purged on deployment. Use Resources → Response cache to inspect or purge."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": "Use a credential-free internal cache key only for genuinely public response data. Do not strip credentials in order to cache private data.",
        "cards": null
      }
    ]
  },
  {
    "id": "ratelimits",
    "title": "Rate limiting",
    "description": "Enforce shared fixed-window budgets across an application’s workers.",
    "group": "Networking",
    "sections": [
      {
        "title": "Declare the policy",
        "text": [
          "Policies support 10- or 60-second windows. The deployed policy is authoritative; child requests cannot replace it."
        ],
        "code": "[[ratelimits]]\nbinding = \"LIMITER\"\nnamespace_id = \"watchtower-submit-v1\"\nsimple = { limit = 12, period = 60 }",
        "language": "toml",
        "filename": "hoshi.toml",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Choose the budget key",
        "text": [
          "Use a trusted identity or an explicit operation key. Different keys separate sign-in, alert submission, and demonstration probes."
        ],
        "code": "result = await env.LIMITER.limit(key=\"incident-create\")\nif not result.success:\n    return Response.json({\"error\": \"Try again later\"}, status=429)",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Try a bounded probe",
        "text": [
          "Watchtower’s Security lab sends 14 local requests against its 12-request probe budget and displays the accepted/rate-limited counts."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "scheduled",
    "title": "Scheduled events",
    "description": "Run cron jobs in UTC and keep follow-up work alive with an execution context.",
    "group": "Background work",
    "sections": [
      {
        "title": "Set a schedule",
        "text": [
          "The scheduled handler defaults to scheduled() in the entrypoint module. A handler target can be declared explicitly."
        ],
        "code": "[triggers]\ncrons = [\"* * * * *\"]",
        "language": "toml",
        "filename": "hoshi.toml",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Handle the event",
        "text": [
          "The event includes cron and scheduled_time. The execution context supports wait_until() for background work after the handler returns."
        ],
        "code": "async def scheduled(event, env, ctx):\n    await env.STATE.put(\"last-cron\", event.cron, expiration_ttl=3600)\n    ctx.wait_until(write_audit_event(env, event.cron))",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Trigger a test run",
        "text": [
          "Use Schedules → Run now in the console or the CLI. Watchtower also has a manual digest button; its configured cron runs automatically each minute."
        ],
        "code": "hoshiko trigger scheduled --app watchtower --data-dir .hoshiko",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "websockets",
    "title": "WebSockets",
    "description": "Upgrade an HTTP connection and exchange text or binary messages.",
    "group": "Networking",
    "sections": [
      {
        "title": "Return a WebSocket response",
        "text": [
          "Use websocket(callback). The callback receives a WebSocket with send(), close(), and asynchronous iteration."
        ],
        "code": "from hoshiko import websocket\n\nasync def echo(ws):\n    await ws.send(\"connected\")\n    async for message in ws:\n        await ws.send(message)\n\nasync def fetch(request, env):\n    if request.headers.get(\"upgrade\", \"\").lower() == \"websocket\":\n        return websocket(echo)\n    return Response.text(\"Not found\", status=404)",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Authenticate before upgrading",
        "text": [
          "Check session cookies and the Origin header before returning a WebSocket response. A socket upgrade is not a replacement for application authentication."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Watchtower live connection",
        "text": [
          "The live badge establishes an authenticated WebSocket. Security lab → Ping the live connection sends a real message and displays the server’s pong."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "streaming",
    "title": "Streaming responses",
    "description": "Send incremental response chunks without buffering the entire response first.",
    "group": "Networking",
    "sections": [
      {
        "title": "Return an async generator",
        "text": [
          "Response.stream() accepts a synchronous or asynchronous iterable of bytes or strings. The HTTP transport uses chunked responses."
        ],
        "code": "import asyncio\nfrom hoshiko import Response\n\nasync def stages():\n    for stage in (\"connected\", \"processing\", \"complete\"):\n        yield stage + \"\\n\"\n        await asyncio.sleep(0.15)\n\nresponse = Response.stream(stages(), headers={\n    \"content-type\": \"text/plain\",\n    \"cache-control\": \"no-store\",\n})",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Use the browser stream reader",
        "text": [
          "Watchtower’s audit-stream control uses response.body.getReader() and TextDecoder to display chunks as they arrive. Streaming still follows runtime limits and cancellation handling."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "deployments",
    "title": "Deployments & rollback",
    "description": "Build immutable source versions and activate them without replacing the data directory.",
    "group": "Operate",
    "sections": [
      {
        "title": "Deploy locally",
        "text": [
          "Hoshiko builds a virtual environment, validates the entrypoint and migrations, starts worker pools, and activates the new version. A build failure leaves the prior version active."
        ],
        "code": "hoshiko deploy ./examples/watchtower-intel --data-dir .hoshiko --no-index\nhoshiko deploy ./examples/watchtower --data-dir .hoshiko --no-index",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Use the browser editor",
        "text": [
          "Code edits are saved in an editable workspace. Save all and deploy builds and activates that workspace immediately. To review and verify before activation, save files and create a named release instead. Manifest files are hidden from Code; edit typed configuration in Settings."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "code",
          "configuration",
          "releases"
        ]
      },
      {
        "title": "Review and roll back a release",
        "text": [
          "Open Releases for named candidates and guarded promotion or rollback. Version history lists ordinary deployments and candidate builds; it does not activate rows directly. Use the Release Manager guide for readiness checks, stale-version protection and database compatibility gates."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "releases"
        ]
      },
      {
        "title": "Remote deployment",
        "text": [
          "Use the admin URL and a scoped bearer token. The CLI packs source and excludes local secret files."
        ],
        "code": "HOSHIKO_TOKEN=\"…\" hoshiko deploy ./app \\\n    --remote https://admin.example.com",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": "Deploy permissions allow Python code to run with the service user’s host privileges. Scope management access and isolate untrusted workloads at the OS level.",
        "cards": null
      }
    ]
  },
  {
    "id": "previews",
    "title": "Isolated previews",
    "description": "Try a separate deployment with its own URL and stateful resource identifiers.",
    "group": "Operate",
    "sections": [
      {
        "title": "Create a preview",
        "text": [
          "Open Previews → Create preview. The parent’s active source is copied into a separately named application. Creation rejects a stale parent version."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "What is isolated",
        "text": [
          "Databases, Kura namespaces, stores, buckets, queues, and rate-limit IDs are remapped. Variables and static files are copied. Production secrets are excluded. Service links target the corresponding application in the same named environment; production resources are never used as a fallback."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": "Shared production resource references map to one isolated resource per named environment. Create linked applications in the same environment. Existing previews with separate datasets are never silently merged; use a new environment name when migration would be ambiguous.",
        "cards": null
      },
      {
        "title": "Retained data and access",
        "text": [
          "Preview permissions inherit parent grants. Removing a preview stops the deployment and retains stored data; recreating the same name reattaches that isolated data."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Work on preview code",
        "text": [
          "Creation copies active source, not pending Code edits. Open the preview application to edit and deploy code or add preview-only secrets. A preview is not automatically merged or promoted to its parent; move reviewed source changes into the parent project or workspace and create a parent release."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "access",
    "title": "Team & API access",
    "description": "Grant management capabilities per application and keep raw tokens out of logs and source.",
    "group": "Operate",
    "sections": [
      {
        "title": "Owner and member access",
        "text": [
          "The first dashboard account is the owner. Members start read-only. Owners manage application grants in Team. Changing a member’s grants through Team revokes their existing personal tokens."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Scope a token",
        "text": [
          "The dashboard provides read-only, deploy/invoke, and application-management scopes. Member tokens inherit the member’s current grants. The raw token is displayed once; only its hash is retained."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": {
          "headers": [
            "Capability",
            "Allows"
          ],
          "rows": [
            [
              "read",
              "Application status and permitted resource reads"
            ],
            [
              "deploy / settings",
              "Code deployment / configuration changes"
            ],
            [
              "secrets",
              "Manage secret names and values"
            ],
            [
              "storage / queues",
              "Mutate resource data / queue messages"
            ],
            [
              "invoke",
              "Playground, scheduled runs, and Kura RPC"
            ],
            [
              "preview / workflow",
              "Manage preview environments / workflow runs"
            ],
            [
              "admin / *",
              "Server administration / all capabilities"
            ]
          ]
        },
        "note": null,
        "cards": null
      },
      {
        "title": "Use the HTTP API",
        "text": [
          "Send Authorization: Bearer with an app-scoped token. The API overwrites authenticated identity and rejects caller-supplied principal fields."
        ],
        "code": "curl -H \"Authorization: Bearer $HOSHIKO_TOKEN\" \\\n  http://127.0.0.1:8788/api/status",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Separate app sign-in from console access",
        "text": [
          "Watchtower’s workspace session and Hoshiko’s administration session are separate. The web app never receives a console management token or access to the management socket."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": "Existing unscoped operator tokens keep full server control. Application code runs as the host service user; capability checks are management authorization, not process sandboxing.",
        "cards": null
      }
    ]
  },
  {
    "id": "metrics",
    "title": "Metrics & live logs",
    "description": "See measured HTTP traffic and structured application events.",
    "group": "Operate",
    "sections": [
      {
        "title": "HTTP metrics",
        "text": [
          "Metrics includes invocation count, 5xx error rate, mean duration, approximate P99, traffic history, and status/version breakdowns. Choose a deployment and a 1-, 6-, or 24-hour window."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "What is measured",
        "text": [
          "Minute rollups retain 24 hours. HTTP duration includes response streaming. WebSockets and internal service calls are excluded. P99 is a histogram estimate; CPU and startup timings are not collected."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Live logs",
        "text": [
          "Application events and runtime logs appear in Live logs. Filter by hoshi and text. Scoped readers do not receive other applications’ or unattributed server events."
        ],
        "code": "hoshiko tail --app watchtower --data-dir .hoshiko",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Request playground",
        "text": [
          "Playground sends a bounded request directly to the selected active application. It shows status, headers, body, timing, and request ID. Console credentials are not automatically forwarded."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": "Playground and RPC calls can change live data. They are not automatically retried. Enter app credentials explicitly when an endpoint requires them.",
        "cards": null
      }
    ]
  },
  {
    "id": "playground",
    "title": "Request playground",
    "description": "Exercise an active HTTP handler and inspect its bounded response without leaving the console.",
    "group": "Operate",
    "sections": [
      {
        "title": "Send a request",
        "text": [
          "Open an application → Playground, select an HTTP method, enter an application-relative path and optional headers or body, then Send request. Header rows use Name: value. Results show status, timing, request ID, response headers and text or binary-response indication."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Authentication and side effects",
        "text": [
          "Hoshiko does not forward console session credentials. Enter application credentials explicitly when the endpoint requires them. Calls reach the selected active deployment and can change real data; requests are not automatically retried. Use a preview application for isolated data experiments."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "previews",
          "access"
        ]
      },
      {
        "title": "API equivalent",
        "text": [
          "Bearer clients use POST /api/platform/playground. Headers are name/value pairs and the request/response body is base64. The target stays within the selected application; this is not a general external URL fetcher."
        ],
        "code": "{\"app\":\"hello\",\"method\":\"GET\",\"path\":\"/health\",\"headers\":[],\"body_base64\":\"\"}",
        "language": "json",
        "filename": "POST /api/platform/playground",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "From a request to a diagnosis",
        "text": [
          "Match the request ID to live logs and inspect the Metrics window for measured HTTP traffic. A release health check is a separate, recorded readiness operation; a manual Playground success does not mark a release Verified."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "logs",
          "metrics",
          "releases"
        ]
      }
    ]
  },
  {
    "id": "logs",
    "title": "Live logs & diagnosis",
    "description": "Inspect structured application and runtime events while a request or background task runs.",
    "group": "Operate",
    "sections": [
      {
        "title": "Open the live stream",
        "text": [
          "Use the global Live logs page or the application header’s Live logs link. Filter by application and text. Readers scoped to one application cannot read another application’s or unattributed server events. Runtime events may include request identifiers, deployment versions and outcomes."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Use the terminal",
        "text": [
          "Tail locally against the same data directory or add --remote and an authorized token. Stop with Ctrl+C."
        ],
        "code": "hoshiko tail --app watchtower --data-dir .hoshiko\n# Remote access uses HOSHIKO_TOKEN and the admin URL:\nhoshiko tail --app watchtower --remote https://admin.example.com",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Understand retention",
        "text": [
          "The dashboard reads a bounded runtime log buffer. It is not an unlimited or permanent log archive. For durable operator logs in Compose, use docker compose logs and configure host-side retention appropriate to your deployment."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "docker"
        ]
      },
      {
        "title": "Keep credentials out of logs",
        "text": [
          "Write-only secret management cannot prevent an application from logging a credential. Log request IDs and safe error context, and redact application tokens, cookies and private payloads."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Background failures",
        "text": [
          "Use Queues to inspect retries and dead letters, Workflows to inspect persisted steps, and Releases to inspect operation errors and health-check results. These views retain their own structured state and are more useful than guessing from a single log line."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "queues",
          "workflows",
          "releases"
        ]
      }
    ]
  },
  {
    "id": "configuration",
    "title": "Configuration & source sync",
    "description": "Edit settings in the browser and bring the deployed manifest back into your project.",
    "group": "Operate",
    "sections": [
      {
        "title": "Typed configuration",
        "text": [
          "Settings uses runtime summaries, a unified bindings list, and modal editors. Applying changes creates a draft; Save and deploy builds a new version from active source. Pending Code-editor changes are not published."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Download the active manifest",
        "text": [
          "Download hoshi.toml exports the deployed configuration, including variables and excluding secret values. Commit it to your project after a clickops change."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Compare and pull",
        "text": [
          "Diff compares parsed configuration rather than formatting. Exit 0 means equal, 1 means drift, and 2 means error. Pull refuses to overwrite a different local file without --force."
        ],
        "code": "hoshiko config diff --project ./app --data-dir .hoshiko --json\nhoshiko config pull --project ./app --data-dir .hoshiko --force",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Version checks",
        "text": [
          "Settings, resource attachment, preview creation and release promotion use active-version preconditions. Refresh after a stale-version error and review the new configuration before resubmitting. App names are fixed because they identify stored data. Configuration synchronization does not download or merge source code."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "What settings include",
        "text": [
          "Modal editors cover runtime entrypoint/interface, static assets, domains/routes, variables, Kura, database/store/bucket bindings, service links, queue producers and consumers, rate limits, scheduled triggers, and workflow bindings. Resource identities and grants are managed independently under Resources. Save settings and deploy activates the settings draft; it does not create a named release."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "releases",
    "title": "Release Manager",
    "description": "Build once, review changes, verify readiness, and promote the same application artifact.",
    "group": "Operate",
    "sections": [
      {
        "title": "Choose a deployment path",
        "text": [
          "Releases adds a named review and verification record around a frozen application build. Direct CLI deployments and Code → Save all and deploy activate immediately after build validation; they do not pass through the named-release verification gate. Version history shows both kinds of builds."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "code",
          "deployments",
          "previews"
        ]
      },
      {
        "title": "Prepare a health endpoint",
        "text": [
          "Add a side-effect-free GET endpoint that returns a predictable status without changing data. Verification uses real application bindings and secrets before pending migrations run, so the endpoint must work against the currently deployed schema."
        ],
        "code": "from hoshiko import Response\n\nasync def fetch(request, env):\n    if request.path == \"/health\":\n        return Response.json({\"ok\": True})\n    return Response.text(\"Hello\")",
        "language": "python",
        "filename": "app.py",
        "table": null,
        "note": "A release candidate is not an isolated preview. Checks can affect production data if the endpoint writes to its bindings.",
        "cards": null
      },
      {
        "title": "Create a draft",
        "text": [
          "Save your Code changes, then open the application → Releases → Create release. Enter a unique name, release notes, an optional hexadecimal Git commit, a readiness path such as /health, and the expected status. The modal creates a draft without switching traffic. Unsaved editor buffers are excluded from builds. The Git commit is descriptive metadata; Hoshiko does not fetch or verify a Git repository."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Build and review",
        "text": [
          "Build candidate freezes saved workspace source, static assets and dependency declarations into a version. Live traffic remains on the old version. Review changed files, available text diffs, changed configuration sections and pending migration filenames. Later saved workspace edits do not alter this frozen candidate. Diff previews are bounded; binary files and large changes require separate inspection."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Verify, then promote",
        "text": [
          "Verify candidate starts the frozen candidate and runs its GET checks without applying migrations or making it the active application. Successful checks enable Promote release. Promotion requires the expected active version and unchanged secret revision, validates artifact bytes, resource access and migration ledgers, applies pending migrations, activates the candidate, then checks health again. The UI records progress and the activity trail. A healthy active release offers Run health checks."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Read release states",
        "text": [
          "Use the state and activity trail together; a built version number alone does not mean the release is live."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": {
          "headers": [
            "State",
            "Meaning / next action"
          ],
          "rows": [
            [
              "Draft",
              "No artifact yet; save Code changes and Build candidate."
            ],
            [
              "Building / Checking / Promoting / Rolling back",
              "An operation is running; refresh or inspect its job."
            ],
            [
              "Ready for checks",
              "Frozen artifact built; Verify candidate."
            ],
            [
              "Verified",
              "Checks passed; review the active version before promotion."
            ],
            [
              "Healthy",
              "Active release passed its latest health checks."
            ],
            [
              "Needs attention",
              "Post-promotion checks failed and automatic rollback was blocked. Inspect compatibility and fix forward."
            ],
            [
              "Failed",
              "Inspect the error and activity. Retry a failed build only if no artifact exists; built candidates can be verified again."
            ],
            [
              "Rolled back",
              "Previous code restored; create a new release for the next update."
            ]
          ]
        },
        "note": null,
        "cards": null
      },
      {
        "title": "Roll back safely",
        "text": [
          "For an active promoted release, Roll back to vN restores the previous code and configuration when the compatibility guard permits it. Database schema or migration-ledger changes, changed database declarations, or changed Kura namespace/class mappings block automatic rollback. Post-promotion failed checks automatically restore previous code only when this same guard permits it."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": "Rollback retains database rows, bucket objects, KV values, Kura state and workflow journals. It does not restore data. Review semantic compatibility even when the guard allows rollback. Keep a backup before destructive migrations.",
        "cards": null
      },
      {
        "title": "Recover from stale or interrupted operations",
        "text": [
          "If the active version or secrets changed after verification, refresh, review the new context, and verify again before promotion. If a draft build reports an older active or workspace base version, reconcile saved work and create a fresh draft. Supervisor restart marks interrupted operations Failed; inspect the actual active version and activity before retrying. Do not assume an error means traffic never switched. Pending saved editor files are retained when release promotion or rollback advances the workspace base."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Use the CLI",
        "text": [
          "The commands work through a local data directory or with --remote and HOSHIKO_TOKEN. Copy the id returned by create into RELEASE_ID. Read the current active version from status and pass it as --expected-version; this example assumes v1 is active."
        ],
        "code": "hoshiko releases create --app hello --name v1.1.0 --notes \"Add health endpoint\" --check-path /health --data-dir .hoshiko\nRELEASE_ID=REPLACE_WITH_RETURNED_ID\nhoshiko releases build \"$RELEASE_ID\" --app hello --data-dir .hoshiko\nhoshiko releases get \"$RELEASE_ID\" --app hello --data-dir .hoshiko\nhoshiko releases verify \"$RELEASE_ID\" --app hello --data-dir .hoshiko\nhoshiko status --data-dir .hoshiko\nhoshiko releases promote \"$RELEASE_ID\" --app hello --expected-version 1 --data-dir .hoshiko\nhoshiko releases list --app hello --data-dir .hoshiko",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Automate with the API",
        "text": [
          "POST /api/platform/releases accepts direct JSON with a bearer token. Console clients use POST /console/api/platform/releases with a payload wrapper, a session and CSRF header. Create returns the draft id; build, verify, promote and rollback return job and release identifiers. Poll GET /api/jobs/JOB_ID?after=0 until done, then inspect ok and error. The CLI waits for each operation. Creation accepts request_key for idempotent retries with identical metadata."
        ],
        "code": "{\"app\":\"hello\",\"action\":\"create\",\"name\":\"v1.1.0\",\"notes\":\"Add health endpoint\",\"request_key\":\"hello-v1.1.0\",\"checks\":[{\"path\":\"/health\",\"status\":200}]}",
        "language": "json",
        "filename": "POST /api/platform/releases",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Limits and permissions",
        "text": [
          "Read permits list/get. Deploy permits draft creation/build; verify, promote and rollback additionally require Invoke. Names are 1–80 printable characters, notes up to 4000 characters, commits 7–64 hexadecimal characters, and checks 1–5 relative GET paths with expected statuses 200–499. The dashboard creation form configures one check; the API accepts up to five. Lists use opaque cursors. Activity exposes the latest 100 events."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": "Release Manager manages application versions. Platform image upgrades, automated Git integration, traffic splitting and approval policies are separate from this workflow.",
        "cards": null
      }
    ]
  },
  {
    "id": "api",
    "title": "Platform API reference",
    "description": "The console, bearer-token HTTP API, and local management socket share the same operations.",
    "group": "Reference",
    "sections": [
      {
        "title": "Console and token envelopes",
        "text": [
          "Console calls POST /console/api/platform/{feature} with {payload: {...}} and a session plus X-CSRF-Token. Bearer clients call POST /api/platform/{feature} with the payload directly."
        ],
        "code": "curl -X POST http://127.0.0.1:8788/api/platform/resources \\\n  -H \"Authorization: Bearer $HOSHIKO_TOKEN\" \\\n  -H \"Content-Type: application/json\" \\\n  -d '{\"app\":\"watchtower\",\"kind\":\"store\",\"binding\":\"STATE\",\"action\":\"list\",\"args\":{\"limit\":20}}'",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Feature operations",
        "text": [
          "All operations resolve the requested application and enforce capabilities. Resource targets come from declared bindings."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": {
          "headers": [
            "Feature",
            "Actions / inputs"
          ],
          "rows": [
            [
              "developer",
              "tooling / testing / snapshots / traces / errors / git / environments / MCP setup"
            ],
            [
              "catalog",
              "independent resources · list / create / get / grant / bind / detach / retire"
            ],
            [
              "explorer",
              "resource ID · database schema / rows / SQL, object CRUD, queue actions"
            ],
            [
              "resources",
              "store/bucket binding · list / get / put / delete"
            ],
            [
              "queues",
              "queue name · list / publish / delete / replay"
            ],
            [
              "cache",
              "cache name · list / delete / purge"
            ],
            [
              "rpc",
              "Kura binding, object name, method, JSON args/kwargs"
            ],
            [
              "playground",
              "method, relative path, headers, base64 body"
            ],
            [
              "releases",
              "list / get / create / build / verify / promote / rollback"
            ],
            [
              "previews",
              "list / create / delete · parent version"
            ],
            [
              "workflows",
              "binding · list / get / create / retry / cancel"
            ],
            [
              "access",
              "get / set · principal and capability policy"
            ]
          ]
        },
        "note": null,
        "cards": null
      },
      {
        "title": "Binary data and pagination",
        "text": [
          "Binary values use strict base64. Writes are bounded to 1 MiB for storage and 128 KiB for queue messages. Lists accept limit 1–100 and a returned cursor; storage list options live inside args. Queue pages also cap encoded message bodies at 512 KiB. Preview lists return all previews for a parent."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Configuration and jobs",
        "text": [
          "GET /console/api/configuration?app=NAME returns configuration, TOML, and version. POST /console/api/configuration deploys a version-checked edit. Poll GET /console/api/jobs/ID until done and inspect ok. Token clients can read GET /api/configuration?app=NAME."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Errors and side effects",
        "text": [
          "Errors return an error string with a non-success HTTP status. Do not automatically retry an uncertain invocation that can change state. Consult the repository’s docs/PLATFORM_API.md for the detailed contract."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "backups",
    "title": "Backups & operating limits",
    "description": "Keep durable data, deployment source, and host boundaries in view.",
    "group": "Reference",
    "sections": [
      {
        "title": "Persistent data",
        "text": [
          "The data directory contains control metadata, deployment source snapshots and environments, object databases, shared databases, resources, workflow journals, and editable workspaces. Do not discard it when restarting a supervisor."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Back up deliberately",
        "text": [
          "The CLI includes object and database backup/restore commands. Run hoshiko backup --help and the relevant database maintenance command help for required selectors and paths. Backups and restores are local operations; verify restoration before relying on a backup."
        ],
        "code": "hoshiko backup --help\nhoshiko restore --help\nhoshiko --help",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Defaults and hard boundaries",
        "text": [
          "Defaults include 1 MiB HTTP bodies, 64 KiB/100-field headers, 30-second invocations, bounded object queues, and local SQLite WAL storage. Workflow JSON values are limited to 16 KiB and runs to 64 named steps."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Protect the host",
        "text": [
          "Run as a dedicated service user, protect the data directory, and terminate HTTPS appropriately. Management permissions do not turn Python into an isolation boundary. Separate mutually untrusted apps with OS isolation."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      }
    ]
  },
  {
    "id": "docker",
    "title": "Docker operations",
    "description": "Run the console and application subsystems together with retained local state.",
    "group": "Reference",
    "sections": [
      {
        "title": "Start the stack",
        "text": [
          "Compose runs the supervisor, console, HTTP workers, Kura executors, database service, queues, workflow engine and schedulers inside the hoshiko service. The current implementation uses local SQLite and filesystem storage; separate PostgreSQL or Redis services are not required."
        ],
        "code": "docker compose up -d --build --wait\ndocker compose ps\ndocker compose exec hoshiko hoshiko status --data-dir /data\ndocker compose logs -f hoshiko",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "URLs and project mounts",
        "text": [
          "With the repository Compose configuration, the console is http://127.0.0.1:8788, documentation is /docs/, and application traffic uses port 8787. The console port is loopback-only; application traffic is published on host interfaces. examples is mounted read-only at /apps. Use configured application URLs from the console."
        ],
        "code": "docker compose exec hoshiko hoshiko deploy /apps/watchtower --data-dir /data\ndocker compose exec hoshiko hoshiko resources list --data-dir /data",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Persist and upgrade",
        "text": [
          "The named hoshiko-data volume is mounted at /data and contains application state, secrets, deployment snapshots, environments and editable workspaces. Rebuild/recreate the service to update the platform package and its bundled docs. Application Release Manager does not upgrade the container."
        ],
        "code": "docker compose build\ndocker compose up -d --no-build --wait\ndocker compose exec hoshiko hoshiko health ready --data-dir /data",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": "Back up persistent state before upgrades. docker compose down -v removes named volumes and deletes their state; an ordinary restart or container recreation retains the volume.",
        "cards": null
      },
      {
        "title": "Runtime and isolation",
        "text": [
          "The image runs as the hoshiko service user and uses Docker init to reap children. User applications within this service share its OS security boundary. Keep mutually untrusted workloads in separate isolated instances. Do not run two supervisors against one data directory."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "backups",
          "access"
        ]
      }
    ]
  },
  {
    "id": "troubleshooting",
    "title": "Troubleshooting developer workflows",
    "description": "Recover from stale workspaces, failed releases, missing grants and blocked background work.",
    "group": "Reference",
    "sections": [
      {
        "title": "Find the right next step",
        "text": [
          "Read the active version and the operation’s recorded outcome before resubmitting a mutation."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": {
          "headers": [
            "Symptom",
            "Next step"
          ],
          "rows": [
            [
              "Release build failed",
              "Inspect its activity/job error. Fix saved files and retry only when no frozen artifact exists; otherwise create a fresh release."
            ],
            [
              "Readiness check failed",
              "Check path/status and application logs. Verify the endpoint works before migrations and does not depend on console authentication."
            ],
            [
              "Active version or secrets changed",
              "Refresh, review and verify again; promotion rejects stale readiness."
            ],
            [
              "Rollback compatibility blocked",
              "Review schema/ledger/binding changes. Fix forward or perform an explicitly planned data recovery; code rollback is not a data restore."
            ],
            [
              "Code workspace is based on an older version",
              "Preserve pending edits, compare with active source and reconcile before reset or a new release."
            ],
            [
              "A tab or action is missing / permission denied",
              "Check application capability, resource grant and binding mode. Owners manage grants in Team and resource Settings & access."
            ],
            [
              "Preview service call fails",
              "Create the linked application in the same named preview environment. Production is not a fallback."
            ],
            [
              "Workflow is blocked after deployment",
              "Review named step compatibility, then inspect the run and Resume run."
            ],
            [
              "Queue cannot delete/replay a message",
              "Inspect lease status and dead-letter provenance; do not bypass an active lease."
            ],
            [
              "Metrics has no data",
              "Check the chosen window/version and generate an external HTTP request. WebSockets and internal service calls are excluded."
            ],
            [
              "Docker is not ready",
              "Inspect Compose logs, configured applications, resource availability and hoshiko health ready."
            ]
          ]
        },
        "note": null,
        "cards": null
      },
      {
        "title": "Do not blindly repeat writes",
        "text": [
          "A transport error can occur after a mutation completed. Poll a known job ID and inspect active state. Release creation has request_key idempotency; arbitrary SQL, Playground and RPC calls do not promise automatic safe retries."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "releases",
          "api",
          "logs"
        ]
      },
      {
        "title": "Bring configuration back to code",
        "text": [
          "After a successful browser settings or binding change, download hoshi.toml or use config pull and review the diff. Source files and data are separate; pulling configuration does not synchronize either."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "configuration",
          "backups"
        ]
      }
    ]
  },
  {
    "id": "showcase",
    "title": "Explore Watchtower",
    "description": "A real, deployed security web app using Hoshiko’s building blocks.",
    "group": "Start here",
    "sections": [
      {
        "title": "Enter the workspace",
        "text": [
          "Open Watchtower and use the workspace access code saved by the demo deployment. The app uses a signed, HttpOnly, SameSite session. Neither the access code nor receipt-signing key is sent back by the app."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Submit a simulated alert",
        "text": [
          "New alert opens a modal. The worker validates the input, applies a rate limit, writes a database record and TTL snapshot, archives a report in the bucket, and sends an outbox message."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Follow the investigation",
        "text": [
          "The queue creates an idempotent workflow run. The workflow calls a separate local intelligence Hoshi, stores an assessment, records a durable review sleep, and signs the final receipt. A Kura RPC method updates an idempotent resolution ledger."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Use the evidence vault",
        "text": [
          "Open an incident to inspect the workflow, download its report, upload a sample attachment, and verify its HMAC receipt. The signing key stays server-side."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Try the security lab",
        "text": [
          "Wake a durable alarm, exercise a separate rate-limit budget, stream audit stages, refresh the cron digest, inspect cache hits, send a WebSocket ping, and create a dead-letter test message."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Inspect the platform",
        "text": [
          "Under the hood maps every feature to the application code and links to the Hoshiko control plane. There you can inspect metrics, logs, queues, storage, workflow steps, permissions, configuration, and isolated previews."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": "Watchtower is a demonstration using synthetic alerts and a local rule catalog. It is not a threat-detection product, an external vulnerability scanner, or a production SOC deployment.",
        "cards": null
      }
    ]
  },
  {
    "id": "mcp",
    "title": "MCP server",
    "description": "Connect an editor or agent to scoped platform tools through stdio.",
    "group": "Operate",
    "sections": [
      {
        "title": "Connect a client",
        "text": [
          "Install the updated Hoshiko CLI where your MCP client runs. Open an application → Developer → Agent connections for a copyable configuration. The adapter uses MCP revision 2025-11-25 over newline-delimited stdio, including initialize, notifications/initialized, tools/list and tools/call."
        ],
        "code": "hoshiko mcp --remote http://127.0.0.1:8788\n# Set HOSHIKO_TOKEN in the client environment.\n# A local operator can instead use: hoshiko mcp --data-dir .hoshiko",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Example configuration",
        "text": [
          "Replace the placeholder with a scoped token, and adapt the configuration envelope to your editor. The CLI writes protocol messages to stdout and diagnostics to stderr."
        ],
        "code": "{\"mcpServers\":{\"hoshiko\":{\"command\":\"hoshiko\",\"args\":[\"mcp\",\"--remote\",\"http://127.0.0.1:8788\"],\"env\":{\"HOSHIKO_TOKEN\":\"REPLACE_WITH_SCOPED_TOKEN\"}}}}",
        "language": "json",
        "filename": "MCP client configuration",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Read before changing state",
        "text": [
          "Read tools cover application status, installed documentation, deployed configuration, resource schemas, releases, jobs, traces, redacted logs, metrics, errors, CI history, environments and snapshot metadata. Configuration reads include ordinary variables. No tool reads stored secret values or executes arbitrary SQL."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Enable mutations deliberately",
        "text": [
          "The default adapter exposes read tools only. Add --allow-writes to expose release operations, isolated tests, snapshot creation/restore copies, CI delivery, error resolution and environment promotion. This flag does not grant server permissions; your scoped token still governs every operation. Read-only annotations are descriptive; the adapter and target server enforce the restrictions."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": "Release verification calls real bindings. Snapshot restore-copy creates a separate resource; replacing live resource data uses the explicit restore-plan flow in the API or dashboard.",
        "cards": null
      },
      {
        "title": "Authentication and compatibility",
        "text": [
          "This is a client-launched stdio adapter using existing local-socket or bearer API credentials. It is not an HTTP MCP endpoint or an OAuth authorization server. Clients using newer MCP revisions must support the advertised 2025-11-25 handshake. Tool arguments cannot override management operation names or authenticated identity."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "access",
          "releases",
          "traces"
        ]
      }
    ]
  },
  {
    "id": "git-ci",
    "title": "Git & CI delivery",
    "description": "Build pinned branch revisions and trusted PR previews without publishing dirty workspace files.",
    "group": "Operate",
    "sections": [
      {
        "title": "Connect a repository",
        "text": [
          "Open Developer → Git & CI → Connect repository. An administrator chooses an HTTPS or SSH repository, branch, project directory and whether PR previews or required fixture checks are enabled. The manifest in that directory must retain this application name. Credentials cannot be embedded in URLs. Private SSH access is configured by the server operator."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Build a pinned revision",
        "text": [
          "Build revision accepts a full 40- or 64-character commit ID. The server fetches the configured branch, verifies that its head equals that commit, exports the committed files and ignores uncommitted checkout changes. If hoshiko.test.json exists, checks run in a disposable runtime. A required missing or failed suite blocks delivery. Branch delivery creates a frozen release candidate; it does not activate production."
        ],
        "code": "hoshiko ci configure --app hello --repository https://github.com/team/project.git --branch main --project-dir . --data-dir .hoshiko\nhoshiko ci deliver --app hello --commit FULL_COMMIT_ID --expected-version 1 --data-dir .hoshiko\nhoshiko ci list --app hello --data-dir .hoshiko",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Automate from GitHub",
        "text": [
          "Download GitHub workflow and place it in .github/workflows/hoshiko.yml. Configure CI secrets HOSHIKO_REMOTE (a reachable HTTPS admin URL) and HOSHIKO_TOKEN. The token needs Read/Deploy, Invoke for fixture tests, and Preview for PR deliveries. The workflow reports success/failure through its job and the Hoshiko CI history. It uses Python’s standard library; the server performs the Git fetch."
        ],
        "code": "hoshiko ci workflow --app hello --output hoshiko.yml --data-dir .hoshiko",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Pull-request previews",
        "text": [
          "With previews enabled, a PR delivery fetches refs/pull/N/head and verifies the exact requested revision, then deploys an isolated pr-N environment. Production secrets are not copied and stateful identifiers are remapped. Service links resolve within the same named environment. Ordinary branch delivery still requires separate release verification and promotion."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": "Run only trusted code on this instance. A preview isolates Hoshiko resource identity, not OS privileges or network access. Fork pull-request workflows do not receive repository deployment secrets; the generated workflow does not use pull_request_target.",
        "cards": null
      },
      {
        "title": "Trace deliveries and retries",
        "text": [
          "Developer → Git & CI shows the latest 100 runs, commit IDs, refs, checks and release/preview links. delivery_id makes identical submissions idempotent and rejects a different intent under the same ID. A changed repository connection, mismatched ref head or changed active version rejects stale work. Restart marks interrupted deliveries failed for inspection."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "releases",
          "test-environments",
          "previews",
          "architecture"
        ]
      }
    ]
  },
  {
    "id": "test-environments",
    "title": "Disposable test environments",
    "description": "Seed resources and assert HTTP behavior in a real, fresh runtime.",
    "group": "Build",
    "sections": [
      {
        "title": "Create a specification",
        "text": [
          "Add hoshiko.test.json to your project. Seeds can target declared database, store, bucket or queue producer bindings. Database seeds execute SQL; storage seeds accept key/value, optional metadata and store TTL. Requests assert status and optionally an exact JSON body or body_contains."
        ],
        "code": "{\n  \"seeds\": [\n    {\n      \"kind\": \"database\",\n      \"binding\": \"DB\",\n      \"sql\": \"INSERT INTO records(value) VALUES ('fixture');\"\n    },\n    {\n      \"kind\": \"store\",\n      \"binding\": \"STATE\",\n      \"key\": \"fixture\",\n      \"value\": \"ready\"\n    }\n  ],\n  \"requests\": [\n    {\n      \"method\": \"GET\",\n      \"path\": \"/health\",\n      \"status\": 200\n    }\n  ]\n}",
        "language": "json",
        "filename": "hoshiko.test.json",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Run locally",
        "text": [
          "The runner copies source into a temporary directory, remaps resource identifiers, starts a real DevServer, applies seeds and runs assertions. It exits nonzero if an assertion fails. Each invocation gets fresh state and cleans up its runtime afterward."
        ],
        "code": "hoshiko test ./project\nhoshiko test ./project --spec ./fixtures/smoke.json",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Run in the dashboard",
        "text": [
          "Open Developer → Test environments → Run tests and edit the JSON in a modal. The server copies the active saved version, runs it separately and returns a job. Results show expected/actual status, duration and failed assertions. Deploy and Invoke permissions are required. Unsaved Code edits are not tested."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Isolation and limits",
        "text": [
          "Production Hoshiko resource identifiers and stored secrets are not reused. Conventional .env, .env.* and .dev.vars files are excluded. Source may still contain explicitly embedded credentials; this is not an OS or outbound-network sandbox. Runs support up to 100 seeds, 1–100 requests, a 1 MiB spec and a ten-minute run budget. Each request uses a bounded timeout."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Multi-application tests",
        "text": [
          "This fixture runner starts one project. It does not automatically provision linked services. For explicit multi-project integration tests, use the existing hoshiko.testing.DevServer and hoshiko_dev pytest fixture, or create the linked applications in a preview environment."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "previews",
          "git-ci"
        ]
      }
    ]
  },
  {
    "id": "snapshots",
    "title": "Snapshots & restore",
    "description": "Capture database or bucket restore points, review copies, and guard live replacement.",
    "group": "Storage & state",
    "sections": [
      {
        "title": "Create a restore point",
        "text": [
          "Open Resources → a database or bucket → Snapshots, or Developer → Snapshots & restore. Create snapshot captures database data through SQLite backup or bucket bytes and metadata under the resource lock. Snapshot status and errors are persisted. Snapshot files stay under /data/snapshots; callers cannot choose arbitrary host paths."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Inspect a separate restore copy",
        "text": [
          "Restore copy creates an independent, unbound resource with the captured data. Open its explorer, query or download sample data, and attach it to a preview application if needed. The source resource is unchanged. Creating this new resource requires server administration."
        ],
        "code": "hoshiko snapshots create --app hello --id RESOURCE_ID --data-dir .hoshiko\nhoshiko snapshots list --app hello --id RESOURCE_ID --data-dir .hoshiko\nhoshiko snapshots restore-copy --app hello --snapshot-id SNAPSHOT_ID --name restore-review --data-dir .hoshiko",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Prepare, review, replace",
        "text": [
          "Replace live data first creates a protective snapshot and a five-minute restore plan. Review it and type the exact resource ID to confirm. The actual restore compares the current data revision atomically; writes after the plan was prepared reject it. Plans are operator-bound and single-use. Resource administration is required. All attached applications see restored data."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": "Resource restore does not restore application code and is not a cross-resource transaction. Database restoration validates integrity and identity, and applies currently declared migrations. Keep code/schema compatibility in view before replacing live data.",
        "cards": null
      },
      {
        "title": "Schedule backups",
        "text": [
          "Backup schedule accepts a 1–168 hour interval and retains 1–30 scheduled snapshots. The supervisor rechecks the saved operator’s resource authority. Failures appear with the schedule. Retention removes scheduled restore points only; manual and protective snapshots are retained until explicitly deleted."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Permissions and limits",
        "text": [
          "Current resource read grants govern snapshot metadata; creation needs write access, while scheduling, deleting and replacing live data need resource administration. Direct resource grants work for unbound resources without application access through the API. Snapshots support databases/buckets up to 256 MiB and buckets up to 10,000 objects. A resource retains at most 100 snapshot records. Protect snapshot files as sensitively as the resource contents."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "explorers",
          "backups",
          "environments"
        ]
      }
    ]
  },
  {
    "id": "traces",
    "title": "Request tracing",
    "description": "Follow HTTP work across service, resource, queue and workflow boundaries.",
    "group": "Operate",
    "sections": [
      {
        "title": "Open a trace",
        "text": [
          "Developer → Request traces lists recent requests and operations. Inspect a timeline or enter a trace ID. HTTP responses include hoshiko-trace-id alongside the request ID. Playground’s request ID identifies the same ingress trace."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Execution boundaries",
        "text": [
          "The supervisor records HTTP and service calls, Kura/database/resource operations and background tasks. Queue publication persists links to delivery; workflow creation persists links to execution and retries. Batches retain links to multiple originating traces. Workers propagate invocation metadata to child asyncio tasks."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Scope and retention",
        "text": [
          "Trace details include only applications you may read. The store keeps seven days and at most 100,000 spans. Timelines show versions, durations and outcomes. Headers, query strings, request/response bodies and SQL parameters are not captured. This is local Hoshiko tracing, not an external OpenTelemetry exporter."
        ],
        "code": "hoshiko traces list --app hello --data-dir .hoshiko\nhoshiko traces get --app hello --id TRACE_ID --data-dir .hoshiko",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Connect signals",
        "text": [
          "Use the error inbox for grouped exceptions, Metrics for aggregate HTTP rates and duration, and Live logs for event details. Spans left running at supervisor restart are marked interrupted rather than appearing active forever."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "errors",
          "metrics",
          "logs"
        ]
      }
    ]
  },
  {
    "id": "errors",
    "title": "Error inbox",
    "description": "Group runtime failures, inspect redacted stacks, and correlate deployment versions.",
    "group": "Operate",
    "sections": [
      {
        "title": "Investigate a group",
        "text": [
          "Open Developer → Error inbox. Filter open, resolved or all groups; inspect occurrence counts, affected versions and recent stack traces. Named release links connect an occurrence to its build, and trace identifiers connect it to execution context."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Resolve and reopen",
        "text": [
          "Deploy access permits marking a group resolved or reopening it. Resolution records the actor and timestamp; it does not change code. A new occurrence automatically reopens a resolved group. Readers can inspect groups without changing their state."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Redaction and retention",
        "text": [
          "Stored secret values and recognizable credential fields are redacted before error details are persisted. Avoid logging private user payloads or credentials under arbitrary labels. The store retains seven days of occurrences, at most 100,000 occurrences and 10,000 groups. A group returns its latest 100 occurrences."
        ],
        "code": "hoshiko errors list --app hello --state open --data-dir .hoshiko\nhoshiko errors get --app hello --id GROUP_ID --data-dir .hoshiko\nhoshiko errors resolve --app hello --id GROUP_ID --data-dir .hoshiko",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "What belongs elsewhere",
        "text": [
          "Release and CI operation errors also remain visible in their own activity/job histories. Request traces show outcomes without recording response bodies. An empty inbox does not prove an application is healthy; correlate these views."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "releases",
          "git-ci",
          "traces"
        ]
      }
    ]
  },
  {
    "id": "tooling",
    "title": "Typed clients & tooling",
    "description": "Generate management clients, binding stubs, API envelopes and shell completion.",
    "group": "Build",
    "sections": [
      {
        "title": "Download artifacts",
        "text": [
          "Open Developer → SDK & types to preview or download Python and TypeScript clients, a Python TypedEnv stub, an OpenAPI envelope, and Bash/Zsh completion. Binding stubs come from the active manifest and contain names/types rather than variable or secret values."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Generate from a project",
        "text": [
          "The CLI writes to stdout by default. --output creates a file; an existing file is not overwritten without --force. Project binding generation reads your local manifest."
        ],
        "code": "hoshiko tooling bindings --project ./hello --output hoshiko_env.pyi\nhoshiko tooling client --language python --output hoshiko_client.py\nhoshiko tooling client --language typescript --output hoshiko_client.ts\nhoshiko tooling openapi --output hoshiko.openapi.json\nhoshiko tooling completion --shell zsh --output _hoshiko",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Call the standalone client",
        "text": [
          "The Python client uses the standard library. Both clients enforce HTTPS remotely, reject embedded URL credentials and redirects, and require explicit expected versions for promotion/rollback. Use scoped tokens at runtime and keep them out of public browser bundles."
        ],
        "code": "from hoshiko_client import HoshikoClient\n\nclient = HoshikoClient(\"https://admin.example.com\")  # HOSHIKO_TOKEN\npage = client.releases(\"hello\")\ndraft = client.create_release(\"hello\", \"v1.2.0\", request_key=\"hello-v1.2.0\")\njob = client.release_operation(\"hello\", draft[\"id\"], \"build\")\nprogress = client.job(job[\"job\"])",
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Contract coverage",
        "text": [
          "Clients expose typed release/job operations and a generic call(feature, payload) for the remaining management APIs. The OpenAPI export describes endpoint/action envelopes, authentication and job polling; feature-specific validation remains on the server. TypedEnv describes declared SDK bindings and ordinary variables; dynamically stored secrets are intentionally absent."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "api",
          "mcp",
          "code"
        ]
      }
    ]
  },
  {
    "id": "environments",
    "title": "Environment promotion",
    "description": "Stage verified code with target-specific configuration, then verify and promote it.",
    "group": "Operate",
    "sections": [
      {
        "title": "Link a target",
        "text": [
          "Create a separate application for staging or production, then open Developer → Environment promotion → Link environment. The operator needs Settings access to both applications. Linking records a target; it does not deploy code or copy data. Existing preview applications can serve as staging targets."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Review a plan",
        "text": [
          "Choose a source release that is Verified or Healthy and a target environment. A plan pins the source artifact and target active version, displays configuration differences and target TOML, and highlights shared resource identities. Plans expire after 30 minutes. Read/Deploy permissions are enforced on both source and target."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Stage the same tested code",
        "text": [
          "Stage candidate copies frozen source/assets rather than the current editor workspace and reuses the source’s original virtual environment. Dependencies are not re-resolved. Target name, routes, variables, resource bindings and stored secrets remain target-specific. The source entrypoint/interface/assets configuration accompanies its code; review remaining binding and handler compatibility."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Verify and promote the target",
        "text": [
          "Verify target runs the release’s readiness checks using target bindings and secrets. Promote then applies pending target migrations, activates the staged candidate and performs health checks. Existing Release Manager stale-version and rollback guards still apply. A changed target requires a new reviewed plan. Open the target release for health checks or guarded rollback after activation."
        ],
        "code": "hoshiko environments set --app hello --name staging --target-app hello--staging --data-dir .hoshiko\nhoshiko environments plan --app hello --name staging --source-release RELEASE_ID --expected-version 1 --data-dir .hoshiko\nhoshiko environments build --app hello --id PLAN_ID --data-dir .hoshiko\nhoshiko environments verify --app hello --id PLAN_ID --data-dir .hoshiko\nhoshiko environments promote --app hello --id PLAN_ID --expected-version 1 --data-dir .hoshiko",
        "language": "sh",
        "filename": "Terminal",
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Artifact lifetime and boundaries",
        "text": [
          "Target metadata records its source artifact dependency. Keep source deployment directories and virtual environments while targets reference them. No automatic artifact garbage collection is performed. Promotion is between applications on this instance; it does not provision another server or copy source resource data or stored secret values."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "releases",
          "previews",
          "snapshots"
        ]
      }
    ]
  },
  {
    "id": "architecture",
    "title": "Platform architecture",
    "description": "Understand what runs as a worker and what belongs to the privileged supervisor.",
    "group": "Reference",
    "sections": [
      {
        "title": "The console is a hoshi",
        "text": [
          "The reserved hoshiko-console application is a Kitsune ASGI worker built and deployed by Hoshiko. Users, sessions and invites use its Hoshiko database binding. HTML and authenticated console routes execute in this worker; the native admin listener serves fixed static assets and the built-in docs."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "One management path",
        "text": [
          "Browser requests reach the admin listener on port 8788. Authenticated console controllers attach the user identity and call the local management socket. Local CLI calls use that socket. Remote CLI, generated clients and CI use the authenticated bearer API; the MCP stdio adapter uses the same local/remote operations. The supervisor enforces capabilities and resource grants."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": {
          "headers": [
            "Layer",
            "Responsibilities"
          ],
          "rows": [
            [
              "Console worker",
              "HTML, session authentication, modal UI/API controllers, account DB binding"
            ],
            [
              "Native admin listener",
              "Admin HTTP transport, bearer auth, fixed assets/docs and console forwarding"
            ],
            [
              "Supervisor control plane",
              "Authorization, jobs, immutable builds, activation, Git/CI, promotion and resource control"
            ],
            [
              "HTTP workers",
              "Application fetch/ASGI handlers, scheduled/queue/workflow handlers"
            ],
            [
              "Kura executors",
              "Serialized named object invocations and object transactions"
            ],
            [
              "Data services",
              "Shared SQLite databases, bucket/KV/queue storage, workflow journals and telemetry"
            ]
          ]
        },
        "note": null,
        "cards": null
      },
      {
        "title": "Durability and failure boundaries",
        "text": [
          "The supervisor owns routing and process lifecycle. Persistent state, snapshots, workspaces and deployment artifacts live under /data. A console failure does not inherently stop application workers or the native bearer API. A supervisor failure triggers worker liveness handling; restart recovers active deployments and persisted state. Interrupted management operations require inspection rather than assuming they completed."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": null
      },
      {
        "title": "Single-host operating model",
        "text": [
          "The Compose stack currently runs these processes in one service with a retained volume. Independent resource IDs let applications share a database or bucket intentionally; they do not imply separate database containers. Application code shares the service user’s OS privileges. Management permissions are not an OS sandbox for mutually untrusted code."
        ],
        "code": null,
        "language": "python",
        "filename": null,
        "table": null,
        "note": null,
        "cards": [
          "docker",
          "resources",
          "access"
        ]
      }
    ]
  }
];
