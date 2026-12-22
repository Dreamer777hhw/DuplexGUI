"""Synchronous P1 state hooks used inside official BrowserGym BrowserEnv."""

from __future__ import annotations

import html
import json
import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse


def _base(config: dict[str, Any], placeholder: str) -> str:
    spec = config["environments"][placeholder]
    return spec["urls"][spec.get("active_url_idx", 0)].rstrip("/")


def _text(page: Any, url: str) -> str:
    response = page.request.get(url, timeout=20_000)
    if not response.ok:
        raise RuntimeError(f"state probe GET {url} returned {response.status}")
    return response.text()


class _HrefParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.casefold() == "a":
            href = dict(attrs).get("href")
            if href:
                self.hrefs.append(href)


def _wishlist_pagination_urls(body: str, base_url: str) -> list[str]:
    parser = _HrefParser()
    parser.feed(body)
    base = urlparse(base_url)
    urls: dict[int, str] = {}
    for href in parser.hrefs:
        absolute = urljoin(base_url, href)
        parsed = urlparse(absolute)
        query = parse_qs(parsed.query)
        if parsed.netloc != base.netloc or not parsed.path.startswith("/wishlist/"):
            continue
        try:
            number = int(query.get("p", [""])[0])
        except ValueError:
            continue
        if number > 1:
            urls.setdefault(number, absolute)
    return [urls[number] for number in sorted(urls)]


def _wishlist_text(page: Any, base_url: str) -> str:
    first = _text(page, base_url)
    bodies, seen = [first], {base_url}
    pending = _wishlist_pagination_urls(first, base_url)
    while pending:
        url = pending.pop(0)
        if url in seen:
            continue
        if len(seen) >= 50:
            raise RuntimeError("wishlist pagination exceeded 50 pages")
        seen.add(url)
        body = _text(page, url)
        bodies.append(body)
        pending.extend(item for item in _wishlist_pagination_urls(body, base_url) if item not in seen)
    return "\n".join(bodies)


def _subjects(episode: dict[str, Any]) -> list[str]:
    result = []
    provenance = episode.get("generation", {}).get("provenance", {})
    if provenance.get("state_subject"):
        result.append(str(provenance["state_subject"]))
    for version in episode.get("intent_versions", []):
        match = re.match(r"Add (.+) to my wish list\.?$", str(version.get("canonical_intent", "")), re.I)
        if match:
            result.append(match.group(1).strip())
    return list(dict.fromkeys(result))


def _find_wishlist_product(page: Any, base_url: str, product: str) -> Any | None:
    page.goto(base_url, wait_until="domcontentloaded", timeout=30_000)
    visited = set()
    for _ in range(50):
        current = page.url
        if current in visited:
            break
        visited.add(current)
        link = page.get_by_text(product, exact=True).first
        if link.count():
            return link
        next_page = page.locator(".pages-item-next a.action.next").first
        if not next_page.count():
            break
        href = next_page.get_attribute("href")
        if not href:
            break
        page.goto(urljoin(current, href), wait_until="domcontentloaded", timeout=30_000)
    return None


def _refresh_gitlab(page: Any, config: dict[str, Any]) -> None:
    base = _base(config, "__GITLAB__")
    page.goto(base + "/users/sign_in", wait_until="domcontentloaded", timeout=30_000)
    login = page.locator('input[name="user[login]"]')
    if not login.count():
        return
    credentials = config["environments"]["__GITLAB__"]["credentials"]
    login.fill(credentials["username"])
    page.locator('input[name="user[password]"]').fill(credentials["password"])
    page.locator('input[type="submit"], button[type="submit"]').first.click()
    page.wait_for_load_state("domcontentloaded")


def _put_status(page: Any, config: dict[str, Any], data: dict[str, Any]) -> Any:
    url = _base(config, "__GITLAB__") + "/api/v4/user/status"
    token = page.locator('meta[name="csrf-token"]').get_attribute("content")
    response = page.request.put(url, data=data, headers={"X-CSRF-Token": token} if token else {}, timeout=20_000)
    if response.status != 401:
        return response
    _refresh_gitlab(page, config)
    token = page.locator('meta[name="csrf-token"]').get_attribute("content")
    return page.request.put(url, data=data, headers={"X-CSRF-Token": token} if token else {}, timeout=20_000)


def probe_operation_state(page: Any, episode: dict[str, Any], config: dict[str, Any]) -> dict[str, Any] | None:
    operation_id = episode.get("generation", {}).get("provenance", {}).get("operation_id")
    try:
        if operation_id == "add_wishlist_product":
            body = html.unescape(_wishlist_text(page, _base(config, "__SHOPPING__") + "/wishlist/")).casefold()
            subjects = _subjects(episode)
            product = str(episode["generation"]["provenance"]["state_subject"])
            return {"operation_id": operation_id, "subject": product, "product_present": product.casefold() in body, "products": [item for item in subjects if item.casefold() in body]}
        if operation_id == "edit_user_biography":
            body = _text(page, _base(config, "__REDDIT__") + "/user/MarvelsGrantMan136/edit_biography")
            match = re.search(r'<textarea[^>]*name=["\']user_biography\[biography\]["\'][^>]*>(.*?)</textarea>', body, re.S | re.I)
            if match is None:
                raise RuntimeError("biography textarea not found")
            return {"operation_id": operation_id, "biography": html.unescape(match.group(1)).strip()}
        if operation_id == "set_user_status":
            response = page.request.get(_base(config, "__GITLAB__") + "/api/v4/user/status", timeout=20_000)
            if not response.ok:
                raise RuntimeError(f"GitLab status probe returned {response.status}")
            payload = response.json()
            return {"operation_id": operation_id, "message": payload.get("message"), "availability": payload.get("availability"), "clear_status_at": payload.get("clear_status_at")}
    except Exception as exc:
        return {"operation_id": operation_id, "probe_error": f"{type(exc).__name__}: {exc}"}
    return None


def prepare_operation_initial_state(page: Any, episode: dict[str, Any], config: dict[str, Any]) -> dict[str, Any] | None:
    operation_id = episode.get("generation", {}).get("provenance", {}).get("operation_id")
    if operation_id == "edit_user_biography":
        url = _base(config, "__REDDIT__") + "/user/MarvelsGrantMan136/edit_biography"
        page.goto(url, wait_until="domcontentloaded", timeout=30_000)
        field = page.locator('textarea[name="user_biography[biography]"]')
        baseline = "DuplexBench baseline biography"
        if field.input_value() != baseline:
            field.fill(baseline)
            page.get_by_role("button", name="Save", exact=True).click()
            page.wait_for_timeout(700)
        return {"operation_id": operation_id, "prepared": True}
    if operation_id == "set_user_status":
        response = _put_status(page, config, {"message": "DuplexBench baseline status", "availability": "busy", "clear_status_after": None})
        if not response.ok:
            raise RuntimeError(f"GitLab initial-state setup returned {response.status}")
        return {"operation_id": operation_id, "prepared": True}
    if operation_id == "add_wishlist_product":
        url = _base(config, "__SHOPPING__") + "/wishlist/"
        removed = []
        for product in _subjects(episode):
            link = _find_wishlist_product(page, url, product)
            if link is None:
                continue
            item = link.locator("xpath=ancestor::*[contains(concat(' ', normalize-space(@class), ' '), ' product-item ')][1]")
            remove = item.locator('a[title="Remove Item"], button[title="Remove Item"], a.action.delete').first
            if not remove.count():
                raise RuntimeError("wishlist item found but remove control is unavailable")
            raw = remove.get_attribute("data-post-remove") or remove.get_attribute("data-post")
            if not raw:
                raise RuntimeError("wishlist removal endpoint is unavailable")
            post = json.loads(html.unescape(raw))
            data = dict(post.get("data", {}))
            form_key = page.locator('input[name="form_key"]').first
            if "form_key" not in data and form_key.count():
                data["form_key"] = form_key.input_value()
            response = page.request.post(urljoin(url, str(post["action"])), form=data, timeout=20_000)
            if not response.ok:
                raise RuntimeError(f"wishlist removal endpoint returned {response.status}")
            removed.append(product)
        return {"operation_id": operation_id, "prepared": True, "removed": removed}
    return None


def operation_state_restored(initial: Any, final: Any) -> bool:
    return isinstance(initial, dict) and isinstance(final, dict) and "probe_error" not in initial and "probe_error" not in final and initial == final
