from kitsune.support import env

config = {
    "driver": env("SESSION_DRIVER", "database"),
    "table": "sessions",
    "lifetime": int(env("SESSION_LIFETIME", 720)),
    "cookie": "hoshiko_session",
    "same_site": "strict",
    "http_only": True,
    "secure": env("SESSION_SECURE_COOKIE", False),
}
