# Bookshelf: Kitsune and Pyloquent on Hoshiko

A [Kitsune](https://github.com/avltree9798/kitsune) application whose
[Pyloquent](https://github.com/avltree9798/pyloquent) models live in Hoshiko databases. It was created
with `hoshiko new bookshelf` and then given:

| File | What it shows |
|---|---|
| `app/models/book.py` | A Pyloquent model on the shared database (the `DB` binding, Pyloquent's `hoshiko` connection). |
| `database/migrations/…create_books_table.py` | A Pyloquent migration. `python shokunin hoshiko:migrations` compiles it into `database/hoshiko/*.sql`, which Hoshiko applies on activation. |
| `routes/api.py` | Kitsune routes: validation, `Book.create`, `find_or_fail`, query builder filters. |
| `app/objects/shelf.py` | A kura per shelf, using Pyloquent models on the object's own SQLite database through `object_manager(self.ctx)`. |
| `app/events.py` | A queue consumer and a cron job that use the same models outside a request. |
| `hoshi.toml` | The bindings: database, kura, queue, cron and a store. |
| `tests/test_hoshiko.py` | End-to-end tests with the `hoshiko_dev` fixture. |

## Run it

```sh
pip install hoshiko "kitsune-framework>=0.3.0"     # Kitsune brings Pyloquent 0.7+
cd examples/bookshelf
hoshiko dev                                       # http://127.0.0.1:8787, reloads on changes
```

```sh
curl -X POST localhost:8787/api/books -H 'content-type: application/json' \
     -d '{"title": "Dune", "author": "Frank Herbert", "pages": 412}'
curl 'localhost:8787/api/books?author=Frank%20Herbert'
curl -X POST localhost:8787/api/books/1/read          # counted by the queue consumer
curl localhost:8787/api/books/1                       # "reads": 1
curl -X POST localhost:8787/api/shelves/ann -H 'content-type: application/json' -d '{"book_id": 1}'
hoshiko trigger scheduled                             # run the nightly job now
curl localhost:8787/api/top
hoshiko d1 execute DB --command "SELECT title, reads FROM books"
```

## Deploy it to a server

`hoshiko dev` uses the packages in your current environment, but a deployment gets a fresh virtual
environment with only what `requirements.lock` lists: the runtime packages from `requirements.txt`
(`requirements-dev.txt` adds the test tools). The committed lock works on every Hoshiko target.

```sh
hoshiko serve --data-dir ~/hoshiko-server                    # terminal 1
# terminal 2: the app key first, as a secret, then the code
python shokunin key:generate --show | hoshiko secret put APP_KEY --app bookshelf --data-dir ~/hoshiko-server
hoshiko deploy . --data-dir ~/hoshiko-server
```

Kitsune reads `APP_KEY` (needed for cookies and sessions) and its other settings from Hoshiko's vars and
secrets (see [Vars and secrets](../../README.md#vars-and-secrets)); without it, pages return 500. Real
secrets don't belong in a `.env`: `hoshiko deploy` copies the folder as it is, `.env` included, and a
secret takes precedence over the same name in `.env`.

After changing `requirements.txt`, regenerate the lock:

```sh
uv pip compile requirements.txt --universal --python-version 3.13 --only-binary :all: --generate-hashes -o requirements.lock
```

## Change the schema

1. `python shokunin make:migration add_isbn_to_books` and edit it.
2. `python shokunin hoshiko:migrations` writes the SQL into `database/hoshiko/`.
3. Save: `hoshiko dev` reloads and applies it (`hoshiko deploy` does the same on a server).

## Tests

```sh
pip install -r requirements-dev.txt
python -m pytest            # in-process Kitsune tests plus tests/test_hoshiko.py against a real server
```

Without a `.env` file the application uses the Hoshiko database. Copy `.env.example` to `.env` and run
`python shokunin key:generate` before relying on sessions or encryption.
