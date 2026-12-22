"""Strict adapter from parameterized task templates to L2 REVISE updates.

The adapter owns no platform semantics. A hand-authored task record must supply
typed slot domains and explicit evaluator bindings. If either is absent, it
fails closed rather than inferring candidate values or rewriting an evaluator
heuristically.
"""

from __future__ import annotations

import copy
import random
import re
from collections.abc import Callable
from typing import Any


SCHEMA = "duplexbench.task_template_update.v1"
EVALUATOR_TEMPLATE_SCHEMA = "duplexbench.l2_evaluator_template.v2"
SLOT_RE = re.compile(r"\{([A-Za-z][A-Za-z0-9_]*)\}")


def _slot_names(text: str) -> set[str]:
    return set(SLOT_RE.findall(text))


def _validate_value(name: str, spec: dict[str, Any], value: Any) -> None:
    kind = spec.get("type")
    if kind == "enum":
        values = spec.get("values")
        if not isinstance(values, list) or not values:
            raise ValueError(f"slot {name!r}: enum requires non-empty values")
        if value not in values:
            raise ValueError(f"slot {name!r}: value is outside enum domain")
    elif kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"slot {name!r}: expected integer")
        if "min" not in spec or "max" not in spec:
            raise ValueError(f"slot {name!r}: integer domain requires min and max")
        if not spec["min"] <= value <= spec["max"]:
            raise ValueError(f"slot {name!r}: integer is outside [min,max]")
    elif kind == "string":
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"slot {name!r}: expected non-empty string")
        if "values" in spec and value not in spec["values"]:
            raise ValueError(f"slot {name!r}: value is outside declared values")
        if "min_length" in spec and len(value) < spec["min_length"]:
            raise ValueError(f"slot {name!r}: string is shorter than min_length")
        if "max_length" in spec and len(value) > spec["max_length"]:
            raise ValueError(f"slot {name!r}: string is longer than max_length")
    elif kind == "string_list":
        if (not isinstance(value, list)
                or any(not isinstance(item, str) or not item.strip() for item in value)):
            raise ValueError(f"slot {name!r}: expected a list of non-empty strings")
        if "min_items" in spec and len(value) < spec["min_items"]:
            raise ValueError(f"slot {name!r}: list has fewer than min_items")
        if "max_items" in spec and len(value) > spec["max_items"]:
            raise ValueError(f"slot {name!r}: list has more than max_items")
        if "values" in spec and value not in spec["values"]:
            raise ValueError(f"slot {name!r}: list is outside declared values")
    else:
        raise ValueError(f"slot {name!r}: unsupported or missing machine type {kind!r}")


def _domain_values(
    name: str,
    spec: dict[str, Any],
    *,
    rng: random.Random,
    source_resolver: Callable[[str, dict[str, Any]], list[Any]] | None,
) -> list[Any]:
    """Materialize one slot's concrete candidate values from its declared domain."""
    kind = spec.get("type")
    if kind == "enum":
        values = spec.get("values")
    elif kind == "integer":
        if "min" not in spec or "max" not in spec:
            raise ValueError(f"slot {name!r}: integer domain requires min and max")
        if spec["min"] > spec["max"]:
            raise ValueError(f"slot {name!r}: min exceeds max")
        values = list(range(spec["min"], spec["max"] + 1))
    elif kind in {"string", "string_list"}:
        values = spec.get("values")
    else:
        raise ValueError(f"slot {name!r}: unsupported or missing machine type {kind!r}")

    if values is None:
        source = spec.get("source")
        if not isinstance(source, str) or not source.strip() or source_resolver is None:
            raise ValueError(
                f"slot {name!r}: a concrete values list or resolvable source is required"
            )
        values = source_resolver(source, copy.deepcopy(spec))
    if not isinstance(values, list) or not values:
        raise ValueError(f"slot {name!r}: parameter domain resolved to no concrete values")
    unique_values = list(dict.fromkeys(values))
    for value in unique_values:
        _validate_value(name, spec, value)
    rng.shuffle(unique_values)
    return unique_values


def sample_task_bindings(
    task: dict[str, Any],
    *,
    seed: int | str,
    source_resolver: Callable[[str, dict[str, Any]], list[Any]] | None = None,
) -> dict[str, Any]:
    """Sample and freeze one concrete task instance from typed slot domains.

    Sampling is deterministic for a fixed record, resolver result ordering,
    and seed. Natural-language domain descriptions are not executable sources.
    """
    parameters = task.get("parameters")
    template = task.get("task_template")
    if task.get("schema_version") not in {SCHEMA, EVALUATOR_TEMPLATE_SCHEMA} or not isinstance(parameters, dict):
        raise ValueError(
            f"task must use {SCHEMA!r} or {EVALUATOR_TEMPLATE_SCHEMA!r} "
            "with a parameters object"
        )
    if task.get("schema_version") == EVALUATOR_TEMPLATE_SCHEMA and task.get("decision") != "eligible":
        raise ValueError("only evaluator-reviewed eligible rows may be sampled")
    if not isinstance(template, str) or _slot_names(template) != set(parameters):
        raise ValueError("task template slots and parameter definitions must match exactly")
    rng = random.Random(str(seed))
    return {
        name: _domain_values(name, spec, rng=rng, source_resolver=source_resolver)[0]
        for name, spec in sorted(parameters.items())
    }


def generate_revise_update(
    task: dict[str, Any],
    *,
    initial_bindings: dict[str, Any],
    changed_slot: str,
    seed: int | str,
    update_template: str,
    evaluator_spec: Any,
    source_resolver: Callable[[str, dict[str, Any]], list[Any]] | None = None,
) -> dict[str, Any]:
    """Sample the replacement value during dataset generation, then freeze it.

    The initial task instance is expected to have already been sampled. The
    replacement comes from the same typed slot domain but must differ from the
    initial binding. The returned record carries both values for reproducible
    task text, update text, evaluator rebinding, and stale-effect checks.
    """
    parameters = task.get("parameters")
    if not isinstance(parameters, dict) or changed_slot not in parameters:
        raise ValueError(f"unknown parameter slot {changed_slot!r}")
    if set(initial_bindings) != set(parameters):
        raise ValueError("initial_bindings must bind every and only declared task slot")
    spec = parameters[changed_slot]
    if spec.get("mutable") is not True:
        raise ValueError(f"slot {changed_slot!r} is not declared mutable")
    old_value = initial_bindings[changed_slot]
    _validate_value(changed_slot, spec, old_value)
    rng = random.Random(str(seed))
    candidates = [value for value in _domain_values(
        changed_slot, spec, rng=rng, source_resolver=source_resolver
    ) if value != old_value]
    if not candidates:
        raise ValueError(f"slot {changed_slot!r} has no distinct replacement value")
    new_value = candidates[0]

    bound_task = copy.deepcopy(task)
    for name, value in initial_bindings.items():
        _validate_value(name, parameters[name], value)
        bound_task["parameters"][name]["initial"] = value
    result = build_revise_update(
        bound_task,
        changed_slot=changed_slot,
        new_value=new_value,
        update_template=update_template,
        evaluator_spec=evaluator_spec,
    )
    result["parameter_instance"] = {
        "sampling_seed": str(seed),
        "initial_bindings": copy.deepcopy(initial_bindings),
        "updated_bindings": {**copy.deepcopy(initial_bindings), changed_slot: new_value},
        "changed_slot": changed_slot,
    }
    return result


def render(template: str, bindings: dict[str, Any]) -> str:
    names = _slot_names(template)
    if names != set(bindings):
        raise ValueError(
            f"template/binding mismatch: missing={sorted(names-set(bindings))}, "
            f"unused={sorted(set(bindings)-names)}"
        )
    def display(value: Any) -> str:
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            return ", ".join(value)
        return str(value)
    return SLOT_RE.sub(lambda match: display(bindings[match.group(1)]), template)


def _pointer_parent(document: Any, pointer: str) -> tuple[Any, str]:
    if not pointer.startswith("/"):
        raise ValueError(f"evaluator binding must be a JSON Pointer: {pointer!r}")
    parts = [part.replace("~1", "/").replace("~0", "~") for part in pointer[1:].split("/")]
    if not parts or not parts[-1]:
        raise ValueError(f"evaluator binding points to no value: {pointer!r}")
    parent = document
    for part in parts[:-1]:
        if isinstance(parent, list):
            parent = parent[int(part)]
        elif isinstance(parent, dict) and part in parent:
            parent = parent[part]
        else:
            raise ValueError(f"evaluator pointer does not resolve: {pointer!r}")
    return parent, parts[-1]


def _read_pointer(document: Any, pointer: str) -> Any:
    parent, leaf = _pointer_parent(document, pointer)
    if isinstance(parent, list):
        return parent[int(leaf)]
    if not isinstance(parent, dict) or leaf not in parent:
        raise ValueError(f"evaluator pointer does not resolve: {pointer!r}")
    return parent[leaf]


def _write_pointer(document: Any, pointer: str, value: Any) -> None:
    parent, leaf = _pointer_parent(document, pointer)
    if isinstance(parent, list):
        parent[int(leaf)] = value
    elif isinstance(parent, dict) and leaf in parent:
        parent[leaf] = value
    else:
        raise ValueError(f"evaluator pointer does not resolve to an existing field: {pointer!r}")


def build_revise_update(
    task: dict[str, Any],
    *,
    changed_slot: str,
    new_value: Any,
    update_template: str,
    evaluator_spec: Any,
) -> dict[str, Any]:
    """Create a REVISE event and matching evaluator overlay for one slot.

    Required task fields::

        {"task_template": "... {slot} ...",
         "parameters": {"slot": {"type": "enum", "values": [...],
                                  "initial": ..., "mutable": True}},
         "evaluator_bindings": [{"slot": "slot", "pointer": "/..."}]}

    The caller remains responsible for preparing an environment whose task
    state is compatible with these values and for invoking the platform's
    official evaluator with the returned patched spec.
    """
    if task.get("schema_version") not in {SCHEMA, EVALUATOR_TEMPLATE_SCHEMA}:
        raise ValueError(
            f"expected schema_version={SCHEMA!r} or "
            f"{EVALUATOR_TEMPLATE_SCHEMA!r}"
        )
    if task.get("schema_version") == EVALUATOR_TEMPLATE_SCHEMA and task.get("decision") != "eligible":
        raise ValueError("only evaluator-reviewed eligible rows may be compiled")
    template = task.get("task_template")
    parameters = task.get("parameters")
    bindings = task.get("evaluator_bindings")
    if bindings is None and isinstance(parameters, dict):
        bindings = [
            {"slot": name, **binding}
            for name, slot_spec in parameters.items()
            for binding in slot_spec.get("evaluator_bindings", [])
        ]
    if not isinstance(template, str) or not isinstance(parameters, dict):
        raise ValueError("task_template and typed parameters are required")
    if not isinstance(bindings, list) or not bindings:
        raise ValueError("at least one explicit evaluator binding is required")
    if _slot_names(template) != set(parameters):
        raise ValueError("every template slot must have exactly one parameter definition")
    for name, slot_spec in parameters.items():
        if "initial" not in slot_spec:
            raise ValueError(f"slot {name!r} has no initial binding")
        _validate_value(name, slot_spec, slot_spec["initial"])
    if changed_slot not in parameters:
        raise ValueError(f"unknown mutable slot {changed_slot!r}")

    spec = parameters[changed_slot]
    if spec.get("mutable") is not True:
        raise ValueError(f"slot {changed_slot!r} is not declared mutable")
    old_value = spec.get("initial")
    if old_value is None:
        raise ValueError(f"slot {changed_slot!r} has no initial binding")
    _validate_value(changed_slot, spec, old_value)
    _validate_value(changed_slot, spec, new_value)
    if new_value == old_value:
        raise ValueError("REVISE must change the slot value")

    matching = [row for row in bindings if row.get("slot") == changed_slot]
    if not matching:
        raise ValueError(f"no evaluator binding for changed slot {changed_slot!r}")
    revised_evaluator = copy.deepcopy(evaluator_spec)
    previous_values: list[dict[str, Any]] = []
    for binding in matching:
        pointer = binding.get("pointer")
        old_expected = _read_pointer(revised_evaluator, pointer)
        value_map = binding.get("evaluator_value_map", {})
        if not isinstance(value_map, dict):
            raise ValueError(f"evaluator_value_map must be an object at {pointer}")
        expected_initial = value_map.get(old_value, old_value)
        # Fail closed if the evaluator's old expected value does not match the
        # old user-visible task binding: otherwise the source task is already
        # inconsistent and the update cannot be interpreted safely.
        if old_expected != expected_initial:
            raise ValueError(
                f"evaluator/source mismatch at {pointer}: expected {old_expected!r}, "
                f"task binding maps to {expected_initial!r}"
            )
        previous_values.append({
            "pointer": pointer,
            "value": old_expected,
            "stale_guard": {"operator": "must_not_equal", "value": old_expected},
        })
        _write_pointer(revised_evaluator, pointer, value_map.get(new_value, new_value))

    old_bindings = {name: item["initial"] for name, item in parameters.items()}
    new_bindings = dict(old_bindings)
    new_bindings[changed_slot] = new_value
    old_intent = render(template, old_bindings)
    latest_intent = render(template, new_bindings)
    update_values = {"new_value": new_value, "old_value": old_value}
    update_slots = _slot_names(update_template)
    if not update_slots <= set(update_values):
        raise ValueError(f"unsupported update-template slots: {sorted(update_slots-set(update_values))}")
    event_text = render(update_template, {name: update_values[name] for name in update_slots})
    return {
        "schema_version": "duplexbench.template_revise_update.v1",
        "update_kind": "REVISE",
        "changed_slot": changed_slot,
        "old_value": old_value,
        "new_value": new_value,
        "event_text": event_text,
        "intent_versions": [
            {"version": 0, "intent": old_intent},
            {"version": 1, "intent": latest_intent},
        ],
        "evaluator_overlay": {
            "source": "official_evaluator_with_explicit_parameter_binding",
            "previous_expected_values": previous_values,
            "revised_spec": revised_evaluator,
            "stale_value_guards": [row["stale_guard"] | {"pointer": row["pointer"]}
                                   for row in previous_values],
        },
        "requires_fixture_compatibility_check": True,
        "fixture_compatibility_contract": {
            "target_slot": changed_slot,
            "target_value": new_value,
            "the_updated_value_must_be_valid_for_this_environment": True,
            "environment_mutation_is_owned_by_a_platform_adapter": True,
        },
    }
