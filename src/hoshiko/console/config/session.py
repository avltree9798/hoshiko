from app.services.hoshiko import hoshiko_setting

try:
    _lifetime = int(hoshiko_setting("SESSION_LIFETIME", 720))
except (TypeError, ValueError):
    _lifetime = 720

config = {
    "driver": hoshiko_setting("SESSION_DRIVER", "database"),
    "table": "sessions",
    "lifetime": _lifetime,
    "cookie": "hoshiko_session",
    "same_site": "strict",
    "http_only": True,
    "secure": str(hoshiko_setting("SESSION_SECURE_COOKIE", "")).lower() == "true",
}
