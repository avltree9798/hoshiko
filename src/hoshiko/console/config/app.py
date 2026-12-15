from kitsune.support import env

from app.services.hoshiko import hoshiko_value

config = {
    "name": env("APP_NAME", "Hoshiko"),
    "env": env("APP_ENV", "production"),
    "debug": env("APP_DEBUG", False),
    "url": env("APP_URL", "http://127.0.0.1:8788"),
    "key": hoshiko_value("APP_KEY"),
    "timezone": "UTC",
    "trusted_proxies": [],
}
