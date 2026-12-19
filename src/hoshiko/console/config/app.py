from app.services.hoshiko import hoshiko_setting, hoshiko_value


def _flag(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


config = {
    "name": hoshiko_setting("APP_NAME", "Hoshiko"),
    "env": hoshiko_setting("APP_ENV", "production"),
    "debug": _flag(hoshiko_setting("APP_DEBUG", False)),
    "url": hoshiko_setting("APP_URL", "http://127.0.0.1:8788"),
    "key": hoshiko_value("APP_KEY"),
    "timezone": "UTC",
    "trusted_proxies": [],
}
