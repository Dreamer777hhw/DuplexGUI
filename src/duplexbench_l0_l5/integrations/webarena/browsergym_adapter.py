"""Shared BrowserGym observation and structured-action adapter."""

from __future__ import annotations

import io
import json
from typing import Any

from browsergym.utils.obs import flatten_axtree_to_str
from PIL import Image
from duplexbench_l0_l5.integrations.webarena.visual_config import pure_visual, coordinate_action, qwen_visual


def sanitize_browsergym_frame_axtrees(
    frame_axtrees: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Normalize malformed Chromium AX nodes before BrowserGym merges frames."""

    for ax_tree in frame_axtrees.values():
        nodes = ax_tree.get("nodes", [])
        by_id = {
            str(node.get("nodeId")): node
            for node in nodes
            if node.get("nodeId") is not None
        }
        for node in nodes:
            role = node.get("role")
            if not isinstance(role, dict) or not role.get("value"):
                node["role"] = {"value": "generic"}
            node_id = str(node.get("nodeId"))
            children = node.get("childIds", [])
            node["childIds"] = [
                child for child in children
                if str(child) in by_id and str(child) != node_id
            ] if isinstance(children, list) else []

        # Chromium occasionally exposes an AX graph instead of a tree on
        # complex external pages. BrowserGym flattens recursively, so remove
        # only back-edges; all non-cyclic accessibility content is retained.
        visiting: set[str] = set()
        visited: set[str] = set()

        def prune_back_edges(node_id: str) -> None:
            if node_id in visited:
                return
            visiting.add(node_id)
            node = by_id[node_id]
            kept = []
            for child in node["childIds"]:
                child_id = str(child)
                if child_id in visiting:
                    continue
                kept.append(child)
                prune_back_edges(child_id)
            node["childIds"] = kept
            visiting.remove(node_id)
            visited.add(node_id)

        for node_id in by_id:
            prune_back_edges(node_id)
    return frame_axtrees


def install_robust_axtree_extraction() -> None:
    """Install the shared null-role guard once for every BrowserGym runner."""

    import browsergym.core.observation as observation

    current = observation.extract_all_frame_axtrees
    if getattr(current, "_duplexbench_robust", False):
        return

    def robust(page: Any) -> dict[str, dict[str, Any]]:
        return sanitize_browsergym_frame_axtrees(current(page))

    robust._duplexbench_robust = True  # type: ignore[attr-defined]
    observation.extract_all_frame_axtrees = robust


def browsergym_action(action: dict[str, Any], *, viewport=None) -> str | None:
    kind = str(action.get("action", "")).casefold()
    if kind == "stop":
        return None
    if pure_visual():
        return coordinate_action(action, viewport)
    if kind == "noop":
        return f"noop({float(action.get('wait_ms', 1000))!r})"
    if kind in {"click", "hover", "check", "uncheck"}:
        return f"{kind}({str(action['bid'])!r})"
    if kind == "fill":
        return f"fill({str(action['bid'])!r}, {str(action.get('text', ''))!r})"
    if kind == "select_option":
        options = action.get("options", "")
        options = [str(item) for item in options] if isinstance(options, list) else str(options)
        return f"select_option({str(action['bid'])!r}, {options!r})"
    if kind == "scroll":
        return f"scroll(0, {-700 if action.get('direction') == 'up' else 700})"
    if kind == "keyboard_press":
        return f"keyboard_press({str(action.get('key', 'Enter'))!r})"
    if kind in {"go_back", "go_forward", "new_tab", "tab_close"}:
        return f"{kind}()"
    if kind == "goto":
        return f"goto({str(action['url'])!r})"
    if kind == "tab_focus":
        return f"tab_focus({int(action['index'])})"
    raise ValueError(f"Unsupported BrowserGym action: {kind!r}")


def normalize_select_action(
    action: dict[str, Any], target_tag_name: str | None
) -> tuple[dict[str, Any], str | None]:
    """Open custom ARIA comboboxes instead of calling native select_option.

    BrowserGym's ``select_option`` primitive intentionally accepts only an HTML
    ``<select>``.  WebArena also contains React-style combobox triggers (usually
    spans or divs).  Clicking such a trigger exposes ordinary option nodes for
    the model's next grounded action.
    """

    if (
        str(action.get("action", "")).casefold() == "select_option"
        and str(target_tag_name or "").casefold() != "select"
    ):
        return (
            {"action": "click", "bid": str(action["bid"])},
            "Opened a custom combobox; click the desired visible option next.",
        )
    return dict(action), None


def repeated_action_loop(
    actions: list[dict[str, Any]], urls: list[str]
) -> str | None:
    """Detect deterministic action loops without treating browsing as infra.

    Exact one/two-action cycles are stopped after four repetitions.  Repeated
    writes to the same target are caught structurally after eight attempts even
    when the generated value changes (for example, repeatedly increasing one
    price field).  URL equality keeps ordinary repeated scrolling/navigation
    across changing pages out of this guard.
    """

    if len(actions) != len(urls):
        raise ValueError("actions and urls must have equal length")
    for period in range(1, 5):
        repeats = 4 if period == 1 else 3
        width = period * repeats
        if len(actions) < width or len(set(urls[-width:])) != 1:
            continue
        tail = [json.dumps(item, sort_keys=True) for item in actions[-width:]]
        pattern = tail[:period]
        if tail == pattern * repeats:
            # Four viewport-height scrolls can be legitimate on long product
            # tables. The structural guard below still stops eight identical
            # scrolls, far below the 29-step loops observed in QC.
            all_scroll = all(
                str(item.get("action", "")).casefold() == "scroll"
                for item in actions[-width:]
            )
            if all_scroll and len(actions) < 8:
                continue
            return f"exact action cycle (period={period}, repeats={repeats})"

    if len(actions) >= 8 and len(set(urls[-8:])) == 1:
        def structural(item: dict[str, Any]) -> tuple[str, str]:
            return (
                str(item.get("action", "")).casefold(),
                str(item.get("bid", item.get("url", ""))),
            )

        structures = [structural(item) for item in actions[-8:]]
        if len(set(structures)) == 1:
            return "same action target repeated 8 times"
    return None


def _sanitize_axtree(tree: dict[str, Any]) -> dict[str, Any]:
    """Keep one malformed BrowserGym node from aborting an episode."""
    sanitized = dict(tree)
    nodes = []
    for raw_node in tree.get("nodes", []):
        node = dict(raw_node)
        role = node.get("role")
        if not isinstance(role, dict) or not role.get("value"):
            node["role"] = {"value": "generic"}
        name = node.get("name")
        if not isinstance(name, dict) or not isinstance(name.get("value"), str):
            node.pop("name", None)
        if not isinstance(node.get("childIds"), list):
            node["childIds"] = []
        nodes.append(node)
    sanitized["nodes"] = nodes
    return sanitized


def observation_text(obs: dict[str, Any]) -> str:
    from .visual_config import baseline_visual
    if pure_visual() and not baseline_visual():
        height, width = obs["screenshot"].shape[:2]
        if qwen_visual():
            return f"Unannotated browser screenshot: {width} x {height} pixels."
        return f"Unannotated browser screenshot: {width} x {height} pixels. Model coordinates are normalized 0-999."
    tree = '' if baseline_visual() else flatten_axtree_to_str(
        _sanitize_axtree(obs["axtree_object"]),
        extra_properties=obs.get("extra_element_properties"),
    )
    tabs = [
        {"index": index, "url": url, "title": obs["open_pages_titles"][index]}
        for index, url in enumerate(obs["open_pages_urls"])
    ]
    active = int(obs["active_page_index"][0])
    last_error = str(obs.get("visual_action_error") or obs.get("last_action_error", "") or "(none)")
    return (
        f"URL: {obs['url']}\n"
        f"ACTIVE TAB: {active}\n"
        f"OPEN TABS: {json.dumps(tabs, ensure_ascii=False)}\n"
        f"LAST ACTION ERROR: {last_error}"
        + (f"\n\nSCREENSHOT SIZE: {obs['screenshot'].shape[1]} x {obs['screenshot'].shape[0]} pixels."
           if baseline_visual() else f"\n\nACCESSIBILITY TREE (BrowserGym bids):\n{tree}")
    )


def screenshot_jpeg(obs: dict[str, Any], quality: int = 85) -> bytes:
    buffer = io.BytesIO()
    Image.fromarray(obs["screenshot"]).save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()
