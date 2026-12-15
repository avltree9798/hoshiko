from kitsune.support import env

# Errors go to stderr, which `hoshiko serve` shows next to its own log.
config = {
    "default": env("LOG_CHANNEL", "stderr"),
    "channels": {
        "stderr": {"driver": "stderr", "level": "warning"},
        "null": {"driver": "null"},
    },
}
