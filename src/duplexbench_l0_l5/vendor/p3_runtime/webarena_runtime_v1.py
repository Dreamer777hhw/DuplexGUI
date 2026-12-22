#!/usr/bin/env python3
"""Shared WebArena site bootstrap for DuplexBench online runners."""

from __future__ import annotations

import json
import os
import subprocess
import time
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from playwright.async_api import Page


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TASKS = ROOT.parent / "webarena-verified/assets/dataset/webarena-verified.json"
CLI = Path(os.environ.get(
    "DUPLEXBENCH_EVAL_CLI", str(ROOT / "scripts/webarena_verified_cli.sh")
))

SITE_PLACEHOLDERS = {
    "shopping": "__SHOPPING__",
    "shopping_admin": "__SHOPPING_ADMIN__",
    "reddit": "__REDDIT__",
    "gitlab": "__GITLAB__",
    "wikipedia": "__WIKIPEDIA__",
    "map": "__MAP__",
}

AUTH_HEADERS = {
    "shopping": "X-M2-Customer-Auto-Login",
    "shopping_admin": "X-M2-Admin-Auto-Login",
    "reddit": "X-Postmill-Auto-Login",
}

CONTROL_PORTS = {
    "shopping": 7771,
    "shopping_admin": 7781,
    "reddit": 9998,
    "gitlab": 8024,
    "wikipedia": 8889,
    "map": 3031,
}

RESET_STRATEGIES = ("recreate", "restart")


@lru_cache(maxsize=1)
def task_index(path: str = str(DEFAULT_TASKS)) -> dict[int, dict[str, Any]]:
    return {int(row["task_id"]): row for row in json.loads(Path(path).read_text())}


def environment_urls(config: dict[str, Any]) -> dict[str, str]:
    return {
        placeholder: config["environments"][placeholder]["urls"][
            config["environments"][placeholder].get("active_url_idx", 0)
        ]
        for placeholder in config["environments"]
    }


def resolve_url(value: str, config: dict[str, Any]) -> str:
    for placeholder, url in environment_urls(config).items():
        value = value.replace(placeholder, url)
    return value


def resolve_task_start_urls(
    task: dict[str, Any], config: dict[str, Any]
) -> list[str]:
    """Resolve official placeholders and apply required site entry paths."""

    resolved = [resolve_url(value, config) for value in task.get("start_urls", [])]
    sites = set(task.get("sites", []))
    if "shopping_admin" in sites:
        admin_base = config["environments"]["__SHOPPING_ADMIN__"]["urls"][
            config["environments"]["__SHOPPING_ADMIN__"].get("active_url_idx", 0)
        ].rstrip("/")
        admin_entry = (
            admin_base if admin_base.endswith("/admin") else f"{admin_base}/admin"
        )
        resolved = [
            admin_entry if value.rstrip("/") == admin_base else value
            for value in resolved
        ]
    return resolved


def episode_task(episode: dict[str, Any]) -> dict[str, Any]:
    task_id = int(episode["base_task"]["task_id"])
    try:
        return task_index()[task_id]
    except KeyError as exc:
        raise ValueError(f"Unknown WebArena task id: {task_id}") from exc


def episode_start_url(episode: dict[str, Any], config: dict[str, Any]) -> str:
    task = episode_task(episode)
    start_urls = resolve_task_start_urls(task, config)
    if len(start_urls) != 1:
        raise ValueError(
            f"Online v1 requires one start URL; task {task['task_id']} has {start_urls}"
        )
    return start_urls[0]


def auth_headers(sites: list[str], config: dict[str, Any]) -> dict[str, str]:
    result: dict[str, str] = {}
    for site in sites:
        header = AUTH_HEADERS.get(site)
        placeholder = SITE_PLACEHOLDERS.get(site)
        if not header or not placeholder:
            continue
        credentials = config["environments"][placeholder].get("credentials", {})
        username = credentials.get("username")
        password = credentials.get("password")
        if username and password:
            result[header] = f"{username}:{password}"
    return result


def _site_runtime(site: str, config: dict[str, Any]) -> tuple[str, int]:
    placeholder = SITE_PLACEHOLDERS[site]
    site_url = config["environments"][placeholder]["urls"][0]
    port = urlparse(site_url).port
    if port is None:
        raise ValueError(f"Site URL has no explicit port: {site_url}")
    return site_url, port


def _tail(value: str, limit: int = 2000) -> str:
    return value[-limit:].strip()


def reset_site(
    site: str,
    config: dict[str, Any],
    timeout: int = 360,
    *,
    strategy: str = "recreate",
) -> dict[str, Any]:
    """Restore a site and return an auditable reset record.

    ``recreate`` is the formal benchmark path. WebArena-Verified's container
    manager removes the existing container and starts a new one from the
    immutable image, which restores the bundled database. The env-control
    ``/init`` and ``/restart`` endpoints only configure/restart services and do
    not restore application data.
    """

    if site not in CONTROL_PORTS:
        raise ValueError(f"Unsupported WebArena site: {site}")
    if strategy not in RESET_STRATEGIES:
        raise ValueError(f"strategy must be one of {RESET_STRATEGIES}, got {strategy!r}")
    site_url, port = _site_runtime(site, config)
    started = time.time()

    if strategy == "recreate":
        env = os.environ.copy()
        env["NO_PROXY"] = "localhost,127.0.0.1"
        env["no_proxy"] = "localhost,127.0.0.1"
        completed = subprocess.run(
            [
                str(CLI),
                "env",
                "start",
                "--site",
                site,
                "--port",
                str(port),
                "--env-ctrl-port",
                str(CONTROL_PORTS[site]),
                "--timeout",
                str(timeout),
            ],
            text=True,
            capture_output=True,
            timeout=timeout + 60,
            env=env,
        )
        if completed.returncode != 0:
            detail = _tail(completed.stderr or completed.stdout)
            raise RuntimeError(f"Failed to recreate {site}: {detail}")
        return {
            "site": site,
            "strategy": "container_recreate",
            "database_restored_from_image": True,
            "site_url": site_url,
            "control_url": f"http://127.0.0.1:{CONTROL_PORTS[site]}",
            "success": True,
            "seconds": round(time.time() - started, 2),
            "command_output_tail": _tail(completed.stdout),
        }

    control_url = f"http://127.0.0.1:{CONTROL_PORTS[site]}/restart?wait=1"
    try:
        # Several env-control builds finish the restart but keep `wait=1` open.
        # Fail over promptly to the site-health check instead of blocking each
        # benchmark episode for three minutes.
        response = requests.post(control_url, timeout=min(timeout, 30))
        payload = response.json() if response.content else {}
        if response.ok and payload.get("success") is True:
            return {
                "site": site,
                "strategy": "service_restart",
                "database_restored_from_image": False,
                "site_url": site_url,
                "control_url": control_url,
                "success": True,
                "seconds": round(time.time() - started, 2),
            }
    except requests.RequestException:
        pass

    # Some env-control versions finish the restart but keep the wait request
    # open. Treat a responsive site as success before attempting a CLI start.
    deadline = time.time() + 120
    while time.time() < deadline:
        try:
            if requests.get(site_url, timeout=5).status_code < 500:
                return {
                    "site": site,
                    "strategy": "service_restart_health_fallback",
                    "database_restored_from_image": False,
                    "site_url": site_url,
                    "control_url": control_url,
                    "success": True,
                    "seconds": round(time.time() - started, 2),
                }
        except requests.RequestException:
            pass
        time.sleep(2)

    env = os.environ.copy()
    env["NO_PROXY"] = "localhost,127.0.0.1"
    env["no_proxy"] = "localhost,127.0.0.1"
    completed = subprocess.run(
        [
            str(CLI),
            "env",
            "start",
            "--site",
            site,
            "--port",
            str(port),
            "--env-ctrl-port",
            str(CONTROL_PORTS[site]),
            "--timeout",
            str(timeout - 60),
        ],
        text=True,
        capture_output=True,
        timeout=timeout,
        env=env,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"Failed to start {site}: {(completed.stderr or completed.stdout)[-1000:]}"
        )
    return {
        "site": site,
        "strategy": "service_restart_cli_start_fallback",
        "database_restored_from_image": False,
        "site_url": site_url,
        "control_url": control_url,
        "success": True,
        "seconds": round(time.time() - started, 2),
    }


def reset_episode_sites(
    episode: dict[str, Any],
    config: dict[str, Any],
    *,
    strategy: str = "recreate",
) -> list[dict[str, Any]]:
    return [
        reset_site(site, config, strategy=strategy)
        for site in episode["base_task"]["sites"]
    ]


async def ensure_authenticated(
    page: Page,
    sites: list[str],
    config: dict[str, Any],
    *,
    target_url: str | None = None,
) -> None:
    """Complete deterministic UI login for sites without an auto-login header."""

    if "gitlab" not in sites:
        return
    target_url = target_url or page.url
    gitlab = config["environments"]["__GITLAB__"]
    gitlab_base = gitlab["urls"][gitlab.get("active_url_idx", 0)].rstrip("/")
    if "/users/sign_in" not in page.url:
        await page.goto(
            f"{gitlab_base}/users/sign_in",
            wait_until="domcontentloaded",
            timeout=30_000,
        )
    # Existing authenticated sessions are redirected away from the sign-in page.
    if "/users/sign_in" in page.url:
        credentials = gitlab["credentials"]
        await page.locator('input[name="user[login]"]').fill(credentials["username"])
        await page.locator('input[name="user[password]"]').fill(credentials["password"])
        await page.locator('input[type="submit"], button[type="submit"]').first.click()
        await page.wait_for_load_state("domcontentloaded")
    if page.url.rstrip("/") != target_url.rstrip("/"):
        await page.goto(target_url, wait_until="domcontentloaded", timeout=30_000)


async def generic_dom_snapshot(page: Page) -> dict[str, Any]:
    """Small site-neutral snapshot used only by declared semantic predicates."""

    body_text = await page.locator("body").inner_text(timeout=10_000)
    submit_controls = await page.locator(
        'button[type="submit"], input[type="submit"], button[name="save"], '
        'button.action-primary, button.action.save'
    ).all_inner_texts()
    form_values = await page.locator("input, textarea, select").evaluate_all(
        "els => els.map(el => el.value).filter(value => value !== undefined && value !== '')"
    )
    return {
        "page": {
            "text": body_text[:100_000],
            "submit_controls": [text.strip() for text in submit_controls if text.strip()],
            "form_values": form_values,
        }
    }
