"""Generated application hostnames and public URLs."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def validate_base_domain(value: str) -> str:
    domain = value.lower().rstrip(".")
    if not domain or len(domain) > 189 or not all(_LABEL.fullmatch(p) for p in domain.split(".")):
        raise ValueError("HOSHIKO_BASE_DOMAIN must be a DNS hostname without scheme, port, path or wildcards")
    return domain


def validate_public_url(value: str | None, domain: str) -> str | None:
    if value is None:
        return None
    parsed = urlsplit(value)
    try:
        parsed.port
    except ValueError:
        raise ValueError("HOSHIKO_PUBLIC_URL has an invalid port") from None
    if (parsed.scheme not in ("http", "https") or parsed.hostname != domain or parsed.username is not None
            or parsed.password is not None or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise ValueError("HOSHIKO_PUBLIC_URL must be an http(s) origin whose hostname matches HOSHIKO_BASE_DOMAIN")
    return f"{parsed.scheme}://{parsed.netloc}"


def default_host(name: str, domain: str) -> str:
    if not _LABEL.fullmatch(name):
        raise ValueError("an application using a default route must have a DNS label name of at most 63 characters")
    return f"{name}.{domain}"


def default_url(name: str, domain: str, public_url: str | None, port: int) -> str:
    host = default_host(name, domain)
    if public_url:
        origin = urlsplit(public_url)
        return f"{origin.scheme}://{host}" + (f":{origin.port}" if origin.port else "")
    local = domain == "localhost" or domain.endswith(".localhost")
    return f"http://{host}:{port}" if local else f"https://{host}"
