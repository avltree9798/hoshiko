from kitsune.support import env

from app.services.hoshiko import hoshiko_value

config = {
    "driver": env("SESSION_DRIVER", "database"),
    "table": "sessions",
    "lifetime": int(env("SESSION_LIFETIME", 720)),
    "cookie": "hoshiko_session",
    "same_site": "strict",
    "http_only": True,
    "secure": hoshiko_value("SESSION_SECURE_COOKIE") == "true",
}
