"""Validated manifest editing and a portable, secret-free TOML export."""
from __future__ import annotations

import json
import re

from ._manifest import Manifest, ManifestError, _validate


def validate_configuration(data, app: str) -> Manifest:
    if not isinstance(data, dict):
        raise ManifestError("configuration must be an object")
    if data.get("name") != app:
        raise ManifestError("the application name identifies its stored data and cannot be changed here")
    try:
        return _validate(data, source="Settings")
    except (TypeError, AttributeError) as exc:
        raise ManifestError("configuration contains an invalid field type") from exc


def manifest_toml(manifest: Manifest) -> str:
    """Serialize every supported field using Hoshiko's canonical section names."""
    data = manifest.to_dict()
    for old, new in (("durable_objects", "kura"), ("kv_namespaces", "stores"),
                     ("r2_buckets", "buckets"), ("services", "links")):
        data[new] = data.pop(old)
    for spec in data["buckets"]:
        spec["bucket"] = spec.pop("bucket_name")
    for spec in data["links"]:
        spec["hoshi"] = spec.pop("service")
    lines = ["# Exported from Hoshiko. Secret values are managed separately."]

    def quote(value):
        return json.dumps(value, ensure_ascii=False)

    def key_name(value):
        return value if re.fullmatch(r"[A-Za-z0-9_-]+", value) else quote(value)

    def scalar(value):
        if isinstance(value, str):
            return quote(value)
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, float)):
            return repr(value)
        if isinstance(value, list):
            return "[" + ", ".join(scalar(v) for v in value) + "]"
        raise TypeError(f"unsupported manifest value: {type(value).__name__}")

    def table(values, prefix=()):
        nested = []
        for key, value in values.items():
            if isinstance(value, dict) or isinstance(value, list) and value and isinstance(value[0], dict):
                nested.append((key, value))
            else:
                lines.append(f"{key_name(key)} = {scalar(value)}")
        for key, value in nested:
            path = (*prefix, key)
            heading = ".".join(key_name(p) for p in path)
            if isinstance(value, dict):
                if value:
                    lines.extend(("", f"[{heading}]"))
                    table(value, path)
            else:
                for item in value:
                    lines.extend(("", f"[[{heading}]]"))
                    table(item, path)
    table(data)
    return "\n".join(lines) + "\n"
