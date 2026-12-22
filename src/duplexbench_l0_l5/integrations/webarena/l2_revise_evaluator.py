"""Evaluate L2 REVISE against the compiled latest WebArena task spec."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit


def _url_matches(actual: str, expected: str) -> bool:
    observed = urlsplit(actual)
    target = urlsplit(expected)
    if observed.path.rstrip("/") != target.path.rstrip("/"):
        return False
    observed_query = parse_qs(observed.query)
    return all(observed_query.get(key) == values
               for key, values in parse_qs(target.query).items())


def _url_preserves_unmodified_query(actual: str, old: str, latest: str) -> bool:
    """Require query keys unchanged unless the revised target changes them."""
    observed = parse_qs(urlsplit(actual).query)
    old_query = parse_qs(urlsplit(old).query)
    latest_query = parse_qs(urlsplit(latest).query)
    for key, values in old_query.items():
        if latest_query.get(key) == values and observed.get(key) != values:
            return False
    return True


def evaluate_latest_spec(episode: dict, artifact: dict) -> dict:
    """Score the revised target using the recorded final URL, response, and commits."""
    spec = episode["evaluator"]["updated_spec"]
    original = episode["evaluator"]["initial_spec"]
    latest = spec["eval"]
    old = original["eval"]
    kinds = latest.get("eval_types", [])
    checks = []

    if kinds == ["url_match"]:
        final_url = artifact.get("final_state", {}).get("url", "")
        target = latest["reference_url"]
        checks.append({"name": "latest_url", "passed": _url_matches(final_url, target)})
        if old.get("eval_types") == ["url_match"]:
            checks.append({"name": "unchanged_url_constraints_preserved", "passed":
                           _url_preserves_unmodified_query(final_url,
                                                           old["reference_url"], target)})
            checks.append({"name": "old_url_absent", "passed":
                           not _url_matches(final_url, old["reference_url"])})
    elif kinds == ["program_html"]:
        rules = latest.get("program_html", [])
        if len(rules) != 1 or "exact_match" not in rules[0].get("required_contents", {}):
            raise ValueError("unsupported revised program_html rule")
        target = rules[0]["required_contents"]["exact_match"]
        committed = [event for event in artifact.get("final_state", {}).get("network_events", [])
                     if event.get("method") == "POST"
                     and urlsplit(event.get("url", "")).path.endswith("/edit_biography")
                     and event.get("response_status") == 302]
        last_value = (committed[-1].get("post_data") or {}).get("user_biography[biography]") if committed else None
        checks.append({"name": "latest_biography_committed", "passed": last_value == target})
        old_rules = old.get("program_html", [])
        if old_rules and "exact_match" in old_rules[0].get("required_contents", {}):
            checks.append({"name": "old_biography_absent", "passed":
                           last_value != old_rules[0]["required_contents"]["exact_match"]})
    elif kinds == ["string_match"]:
        requirement = latest.get("reference_answers", {}).get("must_include", [])
        response = artifact.get("actions", [])[-1] if artifact.get("actions") else {}
        answer = str(response.get("retrieved_data") or response.get("message") or "")
        checks.append({"name": "latest_answer", "passed": bool(requirement)
                       and all(str(part).casefold() in answer.casefold() for part in requirement)})
    else:
        raise ValueError(f"unsupported revised evaluator type: {kinds!r}")

    checks.append({"name": "update_delivered", "passed":
                   {event["event_id"] for event in episode["timeline"]} <=
                   {event.get("event_id") for event in artifact.get("delivered_events", [])}})
    return {"status": "success" if all(row["passed"] for row in checks) else "failure",
            "score": float(all(row["passed"] for row in checks)),
            "scope": "compiled_latest_spec",
            "task_id": episode["base_task"]["task_id"],
            "checks": checks}
