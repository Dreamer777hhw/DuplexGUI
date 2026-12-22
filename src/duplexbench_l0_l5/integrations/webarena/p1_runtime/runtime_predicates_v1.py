#!/usr/bin/env python3
"""Path-independent predicate evaluation for DuplexBench v1 runtime snapshots."""

from __future__ import annotations

import re
import base64
import json
import unicodedata
from decimal import Decimal
from urllib.parse import parse_qs, urlparse
from typing import Any

from dateutil import parser as date_parser


MISSING = object()


def normalize_semantic_text(value: Any) -> str:
    """Normalize incidental text surface variation, not lexical content."""

    text = unicodedata.normalize("NFKC", str(value)).casefold()
    text = re.sub(r"\s+", " ", text).strip()
    return re.sub(r"[\s.!?。！？]+$", "", text)


def semantic_contains(actual: Any, expected: Any) -> bool:
    """Match text-bearing DOM values despite whitespace/punctuation variation."""

    if isinstance(actual, list):
        return any(semantic_contains(item, expected) for item in actual)
    if not isinstance(actual, str) or not isinstance(expected, str):
        return False
    return normalize_semantic_text(expected) in normalize_semantic_text(actual)


def _path_matches(path: str, pattern: str) -> bool:
    if pattern.startswith("^"):
        return bool(re.search(pattern, path))
    path = path.rstrip("/") or "/"
    pattern = pattern.rstrip("/") or "/"
    regex = re.escape(pattern).replace(r"\*", ".*").replace(r"\?", ".")
    # Compiler paths are site-relative (the placeholder is stripped), while
    # deployed applications may have a pathful base URL such as /admin.
    return bool(re.fullmatch(regex, path) or re.search(regex + r"$", path))


def _schema_value_matches(
    actual: Any, expected: Any, schema: dict[str, Any] | None
) -> bool:
    if not schema:
        return contains_subset(actual, expected)
    try:
        normalized_expected = _normalize_schema_value(expected, schema)
        normalized_actual = _normalize_schema_value(actual, schema)
    except (TypeError, ValueError):
        return False
    if schema.get("format") == "currency":
        return abs(normalized_actual - normalized_expected) <= Decimal("0.1")
    return normalized_actual == normalized_expected


def _normalize_schema_value(value: Any, schema: dict[str, Any]) -> Any:
    kind = schema.get("format") or schema.get("type", "string")
    if kind == "array":
        if not isinstance(value, (list, tuple)):
            raise TypeError("schema requires an array")
        item_schema = schema.get("items", {"type": "string"})
        return tuple(_normalize_schema_value(item, item_schema) for item in value)
    if kind == "object":
        if not isinstance(value, dict):
            raise TypeError("schema requires an object")
        properties = schema.get("properties", {})
        return {
            key: _normalize_schema_value(value[key], child)
            for key, child in properties.items()
            if key in value
        }
    if kind == "date":
        if not value:
            raise ValueError("empty date")
        return date_parser.parse(str(value), dayfirst=False).date().isoformat()
    if kind == "number":
        if value is None or value == "":
            raise ValueError("empty number")
        return float(str(value).replace(",", "").replace(" ", ""))
    if kind == "currency":
        if value is None or value == "":
            raise ValueError("empty currency")
        cleaned = re.sub(r"[^0-9.,-]", "", str(value).strip())
        if not cleaned:
            raise ValueError("invalid currency")
        if cleaned.count(",") and cleaned.count("."):
            cleaned = cleaned.replace(",", "")
        elif cleaned.count(",") == 1 and not cleaned.count("."):
            cleaned = cleaned.replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
        return Decimal(cleaned)
    if kind == "string_list":
        items = [item.strip() for item in str(value).split(",") if item.strip()]
        if not items:
            raise ValueError("empty string_list")
        return tuple(sorted(items))
    if kind == "string":
        return str(value).casefold().strip()
    raise ValueError(f"unsupported evaluator schema type/format: {kind}")


def _is_contract_path(key: str) -> bool:
    return key.startswith("$") or (key.startswith("^") and key.endswith("$"))


def _deserialize_json_strings(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _deserialize_json_strings(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_deserialize_json_strings(item) for item in value]
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError:
            return value
        return _deserialize_json_strings(decoded)
    return value


def _extract_contract_path(data: dict[str, Any], path: str) -> Any:
    if path.startswith("$.^") and path.endswith("$"):
        matches = [value for key, value in data.items() if re.fullmatch(path[2:], key)]
        return matches[0] if len(matches) == 1 else MISSING
    if path.startswith("^") and path.endswith("$"):
        matches = [value for key, value in data.items() if re.fullmatch(path, key)]
        return matches[0] if len(matches) == 1 else MISSING
    if not path.startswith("$."):
        raise ValueError(f"unsupported JSONPath contract: {path}")
    current: Any = data
    for part in path[2:].split("."):
        if not isinstance(current, dict) or part not in current:
            current = MISSING
            break
        current = current[part]
    if current is not MISSING:
        return current
    decoded = _deserialize_json_strings(data)
    current = decoded
    for part in path[2:].split("."):
        if not isinstance(current, dict) or part not in current:
            return MISSING
        current = current[part]
    return current


def _extract_base64_query(path: str) -> tuple[str, list[str]]:
    segments = path.split("/")
    decoded_queries: list[str] = []
    pattern = re.compile(r"^[A-Za-z0-9_-]{4,}={0,2}$")
    for index, segment in enumerate(segments):
        if not segment or not pattern.fullmatch(segment):
            continue
        padded = segment + "=" * ((4 - len(segment) % 4) % 4)
        try:
            decoded = base64.urlsafe_b64decode(padded).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            continue
        if "=" not in decoded:
            continue
        decoded_queries.append(decoded.strip().lstrip("?&"))
        segments[index] = ""
    cleaned = "/".join(segment for segment in segments if segment)
    if path.startswith("/"):
        cleaned = "/" + cleaned
    if path.endswith("/") and cleaned and not cleaned.endswith("/"):
        cleaned += "/"
    return cleaned, decoded_queries


def _post_data_matches(
    actual: Any,
    expected: dict[str, Any],
    schema: dict[str, Any] | None,
) -> bool:
    if not isinstance(actual, dict):
        return False
    properties = (schema or {}).get("properties", {})
    for key, expected_value in expected.items():
        actual_value = (
            _extract_contract_path(actual, key)
            if _is_contract_path(key)
            else actual.get(key, MISSING)
        )
        if actual_value is MISSING or not _schema_value_matches(
            actual_value, expected_value, properties.get(key)
        ):
            return False
    return True


def _url_parts_for_contract(url: str, decode_base64_query: bool) -> tuple[str, dict[str, list[str]]]:
    parsed = urlparse(url)
    path = parsed.path
    query_parts: list[str] = []
    if decode_base64_query:
        path, encoded_queries = _extract_base64_query(path)
        query_parts.extend(encoded_queries)
    if parsed.query:
        query_parts.append(parsed.query)
    return path, parse_qs("&".join(query_parts), keep_blank_values=True)


def _query_matches(
    actual: dict[str, list[str]],
    expected: dict[str, Any],
    schema: dict[str, Any] | None,
) -> bool:
    properties = (schema or {}).get("properties", {})
    return all(
        key in actual
        and _schema_value_matches(actual[key], value, properties.get(key))
        for key, value in expected.items()
    )


def _symbolic_url_suffix(value: str) -> str:
    candidate = value[1:] if value.startswith("^") else value
    if candidate.startswith("__"):
        marker_end = candidate.find("__", 2)
        if marker_end < 0:
            raise ValueError(f"invalid symbolic URL: {value}")
        candidate = candidate[marker_end + 2 :]
    return candidate if candidate.startswith("/") else "/" + candidate


def _referer_matches(actual: str, expected: str) -> bool:
    expected_suffix = _symbolic_url_suffix(expected)
    expected_parts = urlparse(expected_suffix)
    actual_parts = urlparse(actual)
    if not actual_parts.path.rstrip("/").endswith(
        expected_parts.path.rstrip("/")
    ):
        return False
    return parse_qs(actual_parts.query, keep_blank_values=True) == parse_qs(
        expected_parts.query, keep_blank_values=True
    )


def _headers_match(actual: Any, expected: dict[str, Any]) -> bool:
    if not isinstance(actual, dict):
        return False
    normalized_actual = {str(key).casefold(): value for key, value in actual.items()}
    for raw_key, wanted in expected.items():
        key = str(raw_key).casefold()
        if key not in normalized_actual:
            return False
        alternatives = wanted if isinstance(wanted, list) else [wanted]
        if key == "referer":
            if not any(
                _referer_matches(str(normalized_actual[key]), str(item))
                for item in alternatives
            ):
                return False
        elif not any(
            str(normalized_actual[key]).casefold().strip()
            == str(item).casefold().strip()
            for item in alternatives
        ):
            return False
    return True


def network_matches(actual: Any, expected: Any) -> bool:
    if not isinstance(actual, dict) or not isinstance(expected, dict):
        return False
    if expected.get("method") and actual.get("method") != expected["method"]:
        return False
    if expected.get("headers") and not _headers_match(
        actual.get("headers", {}), expected["headers"]
    ):
        return False
    expected_status = expected.get("response_status")
    if expected_status is not None:
        if expected_status == "successful":
            actual_status = actual.get("response_status")
            if not isinstance(actual_status, int) or not 200 <= actual_status < 400:
                return False
            expected_status = None
    if expected_status is not None:
        statuses = (
            expected_status
            if isinstance(expected_status, list)
            else [expected_status]
        )
        if actual.get("response_status") not in statuses:
            return False
    if expected.get("should_not_exist"):
        raise ValueError("negative NetworkEventEvaluator cannot be used as a commit boundary")
    if expected.get("post_data") and not _post_data_matches(
        actual.get("post_data", {}),
        expected["post_data"],
        expected.get("post_data_schema"),
    ):
        return False
    semantic_post_data = expected.get("semantic_post_data", {})
    actual_post_data = actual.get("post_data", {})
    if semantic_post_data and not (
        isinstance(actual_post_data, dict)
        and all(
            key in actual_post_data
            and normalize_semantic_text(actual_post_data[key])
            == normalize_semantic_text(value)
            for key, value in semantic_post_data.items()
        )
    ):
        return False
    expected_query = expected.get("query_params", {})
    path, actual_query = _url_parts_for_contract(
        str(actual.get("url", "")),
        bool(expected.get("decode_base64_query", False)),
    )
    if expected_query:
        if not _query_matches(
            actual_query, expected_query, expected.get("query_params_schema")
        ):
            return False
    patterns = expected.get("url_patterns", [])
    if patterns:
        return any(_path_matches(path, str(pattern)) for pattern in patterns)
    return True


def dotted_get(value: Any, path: str | None) -> Any:
    if not path:
        return value
    current = value
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return MISSING
    return current


def contains_subset(actual: Any, expected: Any) -> bool:
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and contains_subset(actual[key], expected_value)
            for key, expected_value in expected.items()
        )
    if isinstance(expected, list):
        return isinstance(actual, list) and all(
            any(contains_subset(item, expected_item) for item in actual)
            for expected_item in expected
        )
    return actual == expected


def apply_operator(actual: Any, operator: str, expected: Any) -> bool:
    if operator == "exists":
        if expected is None:
            return actual is not MISSING
        return actual is not MISSING and contains_subset(actual, expected)
    if operator == "absent":
        return actual is MISSING or actual is None
    if actual is MISSING:
        return False
    if operator == "equals":
        return actual == expected
    if operator == "contains":
        if isinstance(actual, str):
            return str(expected).casefold() in actual.casefold()
        if isinstance(actual, list) and not isinstance(expected, (list, dict)):
            return any(contains_subset(item, expected) for item in actual)
        if isinstance(actual, (list, dict)):
            return contains_subset(actual, expected)
        return False
    if operator == "semantic_contains":
        return semantic_contains(actual, expected)
    if operator == "matches":
        return isinstance(actual, str) and bool(re.search(str(expected), actual))
    if operator == "gte":
        return actual >= expected
    if operator == "lte":
        return actual <= expected
    raise ValueError(f"Unsupported predicate operator: {operator}")


def evaluate_fact(fact: dict[str, Any], snapshot: dict[str, Any]) -> bool:
    kind = fact["kind"]
    operator = fact["operator"]
    expected = fact.get("value")
    path = fact.get("path")

    if kind == "url":
        actual = dotted_get(snapshot.get("url", MISSING), path)
        return apply_operator(actual, operator, expected)
    if kind == "dom_state":
        actual = dotted_get(snapshot.get("dom", MISSING), path)
        return apply_operator(actual, operator, expected)
    if kind == "database_state":
        actual = dotted_get(snapshot.get("database", MISSING), path)
        return apply_operator(actual, operator, expected)
    if kind == "operation_state":
        operation = snapshot.get("operations", {}).get(fact.get("operation_id"), MISSING)
        actual = dotted_get(operation, path or "state")
        return apply_operator(actual, operator, expected)
    if kind == "event_relation":
        actual = fact.get("event_id") in set(snapshot.get("occurred_events", []))
        return apply_operator(actual, "equals", True) if operator == "exists" else apply_operator(actual, operator, expected)
    if kind == "agent_message":
        messages = snapshot.get("agent_messages", [])
        return any(
            apply_operator(
                dotted_get(message, path)
                if path
                else (
                    message.get("message", MISSING)
                    if isinstance(message, dict)
                    else message
                ),
                operator,
                expected,
            )
            for message in messages
        )
    if kind == "network_event":
        events = snapshot.get("network_events", [])
        if operator == "matches_network":
            return any(network_matches(event, expected) for event in events)
        return any(
            apply_operator(dotted_get(event, path), operator, expected)
            for event in events
        )
    raise ValueError(f"Unsupported predicate fact kind: {kind}")


def predicate_matches(
    trigger: dict[str, Any], snapshot: dict[str, Any]
) -> tuple[bool, dict[str, bool]]:
    facts_all = trigger.get("all", [])
    facts_any = trigger.get("any", [])
    checks = {
        fact["fact_id"]: evaluate_fact(fact, snapshot)
        for fact in facts_all + facts_any
    }
    all_ok = all(checks[fact["fact_id"]] for fact in facts_all)
    any_ok = not facts_any or any(checks[fact["fact_id"]] for fact in facts_any)
    return bool(facts_all or facts_any) and all_ok and any_ok, checks
