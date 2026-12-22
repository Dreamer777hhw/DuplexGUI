"""Per-worker URLs and identities for isolated WebArena container replicas."""

from __future__ import annotations

from copy import deepcopy
from urllib.parse import urlsplit, urlunsplit
from typing import Any


PORT_STRIDE = 1000

# placeholder -> (canonical service URL port, canonical env-control port)
SITE_PORTS = {
    "__SHOPPING__": (7770, 7771),
    "__SHOPPING_ADMIN__": (7780, 7781),
    "__REDDIT__": (9999, 9998),
    "__GITLAB__": (8023, 8024),
    "__WIKIPEDIA__": (8888, 8889),
    "__MAP__": (3000, 3031),
}

SITE_PLACEHOLDERS = {
    "shopping": "__SHOPPING__",
    "shopping_admin": "__SHOPPING_ADMIN__",
    "reddit": "__REDDIT__",
    "gitlab": "__GITLAB__",
    "wikipedia": "__WIKIPEDIA__",
    "map": "__MAP__",
}


def config_for_worker(config: dict[str, Any], slot: int) -> dict[str, Any]:
    """Return a WebArena config whose host ports are unique to ``slot``."""
    if slot < 0:
        raise ValueError("worker slot must be non-negative")
    result = deepcopy(config)
    if slot == 0:
        return result
    offset = PORT_STRIDE * slot
    for placeholder, (default_site_port, _) in SITE_PORTS.items():
        entry = result.get("environments", {}).get(placeholder)
        if not isinstance(entry, dict):
            continue
        urls = entry.get("urls")
        if not isinstance(urls, list) or not urls:
            continue
        worker_urls = []
        for raw_url in urls:
            parts = urlsplit(str(raw_url))
            host = parts.hostname or "localhost"
            port = parts.port or default_site_port
            if not 1 <= port + offset <= 65535:
                raise ValueError(f'worker slot {slot} exceeds the TCP port range for {placeholder}')
            worker_urls.append(urlunsplit((
                parts.scheme,
                f"{host}:{port + offset}",
                parts.path,
                parts.query,
                parts.fragment,
            )))
        entry["urls"] = worker_urls
    return result


def worker_container_name(site: str, slot: int) -> str:
    """Use the official name for slot zero and a private name for each replica."""
    if slot < 0:
        raise ValueError("worker slot must be non-negative")
    canonical = f"webarena_verified_{site}"
    return canonical if slot == 0 else f"{canonical}_duplexbench_w{slot}"


def worker_env_control_port(site: str, slot: int) -> int:
    placeholder = SITE_PLACEHOLDERS[site]
    base = SITE_PORTS[placeholder][1]
    return base + PORT_STRIDE * slot
