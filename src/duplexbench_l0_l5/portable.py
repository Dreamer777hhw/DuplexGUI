"""Resolve the portable task catalog into native DuplexGUI episode dictionaries."""
import hashlib
import json
from pathlib import Path


def android_params(value):
    """Recreate typed AndroidWorld parameters inside its interpreter, without pickle."""
    if isinstance(value, list):
        return [android_params(item) for item in value]
    if not isinstance(value, dict):
        return value
    if set(value) == {"__tuple__"}:
        return tuple(android_params(value["__tuple__"]))
    if set(value) == {"__items__"}:
        return {android_params(k): android_params(v) for k, v in value["__items__"]}
    if set(value) == {"__android_record__", "fields"}:
        from android_world.task_evals.utils import sqlite_schema_utils as schema
        classes = {"Recipe": schema.Recipe, "Expense": schema.Expense, "CalendarEvent": schema.CalendarEvent}
        return classes[value["__android_record__"]](**android_params(value["fields"]))
    return {k: android_params(v) for k, v in value.items()}


def read_catalog(path, digest):
    data = Path(path).read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"{path} differs from the version pinned in the code release")
    seen = set()
    for line in data.splitlines():
        row = json.loads(line)
        if row["id"] in seen:
            raise ValueError(f"Duplicate ID {row['id']}")
        seen.add(row["id"])
        config = json.loads(row.pop("config_json"))
        yield row, config


def resolve(episode, workspace, manifest):
    """Restore checked OSWorld references before sending an episode to a worker."""
    if episode.get("level") not in {"L0", "L1", "L2"}:
        raise ValueError("Expected a native episode with a bound initial state")
    base = episode["base_task"]
    platform = base["platform"]
    if platform == "osworld":
        rel = base["official_config"]
        root = (workspace / "vendor/OSWorld").resolve()
        file = (root / rel).resolve()
        if not file.is_relative_to(root) or rel not in manifest["osworld"]:
            raise ValueError("Unknown OSWorld task configuration")
        data = file.read_bytes()
        if hashlib.sha256(data).hexdigest() != manifest["osworld"][rel]:
            raise ValueError(f"Upstream configuration drift in {rel}")
        task = json.loads(data)
        if task["id"] != base["task_id"] or task["instruction"] != base["intent"]:
            raise ValueError("Task ID or goal mismatch")
        base["official_config"] = str(file)

        def expand(value):
            if value == {"__osworld_task__": task["id"]}:
                return task
            if isinstance(value, list):
                return list(map(expand, value))
            if isinstance(value, dict):
                return {k: expand(v) for k, v in value.items()}
            return value

        episode = expand(episode)
    elif platform == "androidworld":
        if "params" not in base or "params_pickle_file" in base:
            raise ValueError("Missing AndroidWorld JSON parameters")
    elif platform == "webarena":
        if not base.get("sites") or not base.get("start_urls"):
            raise ValueError("Missing WebArena site binding")
    else:
        raise ValueError("Unknown platform")
    if episode["level"] == "L1":
        from .l1_native import event_spec
        event_spec(episode)
    if episode["level"] == "L2":
        event, = episode["timeline"]
        if event["schedule"]["step"] < 1 or not event["payload"]["text"]:
            raise ValueError("Missing event trigger or message")
        if episode["runtime_contract"]["update_kind"] not in ("REVISE", "CANCEL"):
            raise ValueError("Unknown adaptation contract")
    return episode
