from kitsune.support import env

config = {
    "name": env("APP_NAME", "Hoshiko"),
    "env": env("APP_ENV", "production"),
    "debug": env("APP_DEBUG", False),
    "url": env("APP_URL", "http://127.0.0.1:8788"),
    "key": env("APP_KEY"),
    "timezone": "UTC",
    "trusted_proxies": [],
}
