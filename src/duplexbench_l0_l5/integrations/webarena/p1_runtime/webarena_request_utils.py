"""Request-body and page-state observation helpers for WebArena."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qs

from playwright.async_api import Page


def single_values(raw: str | None) -> dict[str, Any]:
    stripped = (raw or "").strip()
    if stripped.startswith("{"):
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError:
            pass
        else:
            if isinstance(payload, dict):
                return payload
    if raw and "Content-Disposition: form-data" in raw:
        fields = re.findall(
            r'Content-Disposition:\s*form-data;\s*name="([^"]+)"'
            r'(?:;\s*filename="[^"]*")?\r?\n'
            r'(?:Content-Type:[^\r\n]+\r?\n)?\r?\n'
            r'(.*?)\r?\n(?=--[-A-Za-z0-9]+)',
            raw,
            flags=re.DOTALL | re.IGNORECASE,
        )
        return {name: value for name, value in fields}
    parsed = parse_qs(raw or "", keep_blank_values=True)
    return {key: values[-1] if values else "" for key, values in parsed.items()}


async def address_snapshot(page: Page) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for name in (
        "firstname", "lastname", "street[0]", "street[1]",
        "country_id", "city", "postcode",
    ):
        locator = page.locator(f'[name="{name}"]')
        if await locator.count():
            values[name] = await locator.first.input_value()
    save = page.locator('button[title="Save Address"], button.action.save.primary')
    return {"address_form": {"values": values, "save_button": await save.count() > 0}}
