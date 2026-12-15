"""Validate a deployment by importing it in its own interpreter."""

from __future__ import annotations

import inspect
import sys

from ._child import import_target, load_config, prepare_source
from ._sdk import DurableObject


def main() -> int:
    config = load_config()
    prepare_source(config["source_dir"])
    manifest = config["manifest"]
    errors = []
    try:
        entry = import_target(manifest["entrypoint"])
        if manifest.get("interface", "fetch") == "asgi":
            if not callable(entry):
                errors.append(f"entrypoint {manifest['entrypoint']} is not an ASGI application")
        elif not inspect.iscoroutinefunction(entry):
            errors.append(f"entrypoint {manifest['entrypoint']} must be an async function")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"cannot import entrypoint {manifest['entrypoint']}: {type(exc).__name__}: {exc}")
    for binding, spec in manifest["durable_objects"].items():
        try:
            cls = import_target(spec["class"])
        except Exception as exc:  # noqa: BLE001
            errors.append(f"cannot import {spec['class']} for binding {binding!r}: {type(exc).__name__}: {exc}")
            continue
        if not (isinstance(cls, type) and issubclass(cls, DurableObject)):
            errors.append(f"{spec['class']} (binding {binding!r}) is not a hoshiko.DurableObject subclass")
    for e in errors:
        print(e, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
