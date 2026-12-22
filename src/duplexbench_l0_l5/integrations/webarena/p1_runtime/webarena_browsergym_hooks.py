"""Duplex event hooks for the official synchronous BrowserGym runtime."""

from __future__ import annotations

import time
import re
import hashlib
from dataclasses import dataclass, field
from typing import Any

from .online_commit_boundary_v1 import request_matches_contract
from .webarena_request_utils import single_values


def boundary_route_patterns(contract: dict[str, Any]) -> list[re.Pattern[str]]:
    """Limit Playwright interception to the contract's candidate URL paths."""

    patterns: list[re.Pattern[str]] = []
    for raw in contract.get("url_patterns", []):
        value = str(raw)
        if value.startswith("^"):
            # Regex-style contracts are uncommon in P1, but retain a bounded
            # prefix so the route never becomes a catch-all interception.
            value = value.lstrip("^").split("$", 1)[0]
        if not value.startswith("/"):
            value = "/" + value
        value = (value.split("?", 1)[0] or "/").rstrip("/") or "/"
        # Playwright's glob ``**/contact**`` does not match ``/contact/``.
        # Route with a URL regex and let request_matches_contract perform the
        # exact semantic check inside the bounded candidate handler.
        suffix = re.escape(value)
        patterns.append(re.compile(rf"^https?://[^/]+{suffix}(?:/.*|\?.*)?$"))
    return patterns


def request_record(request: Any, *, turn: int) -> dict[str, Any]:
    binary = None
    try:
        post_data = request.post_data
    except UnicodeDecodeError:
        # Chromium also sends binary/gzipped telemetry. Observing it must not
        # throw out of Playwright's event loop or change the outgoing request.
        data = request.post_data_buffer or b""
        binary = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        post_data = None
    record = {
        "turn": turn,
        "monotonic_ms": round(time.monotonic() * 1000, 3),
        "method": str(request.method).upper(),
        "url": str(request.url),
        "post_data": single_values(post_data),
        "resource_type": str(request.resource_type),
        "headers": {
            str(key).casefold(): value
            for key, value in request.headers.items()
        },
    }
    if binary is not None:
        record["binary_post_data"] = binary
    return record


@dataclass
class CacheParityHook:
    """Make control and dynamic BrowserGym steps share Playwright cache state.

    Playwright disables HTTP cache as soon as any page route is installed. The
    dynamic boundary hook necessarily routes requests for PRE_EFFECT episodes;
    installing this no-op route for control and observe steps keeps the browser
    lifecycle identical without changing requests.
    """

    route_pattern: str = "**/*"

    def before_step(
        self,
        runtime: Any,
        structured_action: dict[str, Any],
        browsergym_action_code: str,
        step_index: int,
    ) -> dict[str, Any]:
        def continue_request(route: Any, request: Any) -> None:
            route.continue_()

        page = runtime.page
        page.route(self.route_pattern, continue_request)
        return {"page": page, "handler": continue_request}

    def after_step(
        self,
        runtime: Any,
        token: dict[str, Any],
        observation: dict[str, Any] | None,
        error: BaseException | None,
        step_index: int,
    ) -> None:
        page = token["page"]
        if not page.is_closed():
            page.unroute(self.route_pattern, token["handler"])


@dataclass
class CommitBoundaryHook:
    """Observe or block one declared P1 commit around ``BrowserEnv.step``.

    The hook contains no browser action or observation implementation. It only
    installs a temporary Playwright route/listener before the official step and
    removes it immediately afterwards.
    """

    contract: dict[str, Any]
    mode: str
    matched_requests: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.mode not in {"block", "observe"}:
            raise ValueError("CommitBoundaryHook mode must be block or observe")

    def before_step(
        self,
        runtime: Any,
        structured_action: dict[str, Any],
        browsergym_action_code: str,
        step_index: int,
    ) -> dict[str, Any]:
        token: dict[str, Any] = {"handler": None, "matches": []}

        if self.mode == "observe":
            def observe(request: Any) -> None:
                if request_matches_contract(request, self.contract):
                    item = request_record(request, turn=step_index)
                    token["matches"].append(item)
                    self.matched_requests.append(item)

            runtime.page.on("request", observe)
            token["handler"] = observe
            return token

        def route_request(route: Any, request: Any) -> None:
            if request_matches_contract(request, self.contract):
                item = {
                    **request_record(request, turn=step_index),
                    "blocked_before_commit": True,
                }
                token["matches"].append(item)
                self.matched_requests.append(item)
                route.abort()
            else:
                route.continue_()

        route_patterns = boundary_route_patterns(self.contract)
        if not route_patterns:
            # Formal P1 contracts are schema-validated with at least one path.
            # Keep the lightweight hook API usable for callers that provide a
            # method-only diagnostic contract; such a contract is outside the
            # formal runner and therefore cannot affect benchmark results.
            route_patterns = ["**/*"]
        for route_pattern in route_patterns:
            runtime.page.route(route_pattern, route_request)
        token["handler"] = route_request
        token["route_patterns"] = route_patterns
        return token

    def after_step(
        self,
        runtime: Any,
        token: dict[str, Any],
        observation: dict[str, Any] | None,
        error: BaseException | None,
        step_index: int,
    ) -> None:
        handler = token.get("handler")
        if handler is None:
            return
        if self.mode == "observe":
            runtime.page.remove_listener("request", handler)
        else:
            for route_pattern in token.get("route_patterns", []):
                runtime.page.unroute(route_pattern, handler)

    def pop_first_match(self) -> dict[str, Any] | None:
        if not self.matched_requests:
            return None
        first = self.matched_requests[0]
        self.matched_requests.clear()
        return first
