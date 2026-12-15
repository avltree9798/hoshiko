# Notes example

A small service that uses every development feature. Start it (with the gateway in front) from the
repository root:

```sh
cp examples/notes/.dev.vars.example examples/notes/.dev.vars    # local secret: ADMIN_TOKEN
hoshiko dev examples/gateway examples/notes                      # edits reload automatically
```

| Feature | Try it |
|---|---|
| Shared database (D1) | `curl -X POST localhost:8787/api/notes -d '{"title":"Hi","body":"hello there"}'` |
| Queue consumer | the note's `words` field is filled in by `queue()` a moment later: `curl localhost:8787/api/notes/1` |
| Store (key-value cache) | the second read says `x-cache: hit` |
| Bucket (files) | `curl -X PUT --data-binary @README.md localhost:8787/api/notes/1/attachment`, then `GET` it |
| Kura alarm | `curl -X POST localhost:8787/api/notes/1/remind -d '{"in_seconds":5}'` |
| Cron trigger | `hoshiko trigger scheduled --app notes --data-dir examples/gateway/.hoshiko` |
| Secrets | `curl -H 'authorization: Bearer dev-token' localhost:8787/api/admin/stats` |
| Streaming | `curl -N localhost:8787/api/events` (server-sent events) |
| WebSockets | `websocat ws://notes.localhost:8787/live` (WebSockets go straight to the app, not through the gateway) |
| Link and host routing | the gateway takes every host; `notes.localhost` goes to notes directly |
| SQL from the shell | `hoshiko d1 execute DB --app notes --command "SELECT * FROM notes" --data-dir examples/gateway/.hoshiko` |
| Live logs | `hoshiko tail --app notes --data-dir examples/gateway/.hoshiko` |
| Tests | `cd examples/notes && python -m pytest tests` (uses the `hoshiko_dev` fixture) |

In production, set the secret with `echo -n value | hoshiko secret put ADMIN_TOKEN --app notes --data-dir DIR`.
