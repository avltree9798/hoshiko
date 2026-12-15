from kitsune.support import env

config = {
    "default": env("DB_CONNECTION", "hoshiko"),
    "connections": {
        "hoshiko": {"driver": "hoshiko", "binding": "DB"},
        "sqlite": {"driver": "sqlite", "database": env("DB_DATABASE", ":memory:")},
    },
    "migrations": "database/migrations",
    "hoshiko_migrations": "database/hoshiko",
}
