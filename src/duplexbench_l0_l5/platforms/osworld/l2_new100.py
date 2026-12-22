"""Executable adapters for the seed-42 OSWorld extension.

Binding, live oracle validation and reference-action scheduling are separate
admission gates. Merely registering an adapter never certifies a task.
"""
from copy import deepcopy
from importlib import import_module

from ..l2_cancel_semantic import CancelActionCapture, cancel_acknowledged

ADAPTER_MODULES = ("l2_new100_office", "l2_new100_browser", "l2_new100_desktop", "l2_new100_files", "l2_new100_workflows",
                   "l2_pool200_settings", "l2_pool200_office", "l2_pool200_native",
                   "l2_pool200_workflows", "l2_pool200_browser")


def adapter_for(pair):
    for name in ADAPTER_MODULES:
        try:
            module = import_module("." + name, __package__)
        except ModuleNotFoundError as exc:
            if exc.name == __package__ + "." + name:
                continue
            raise
        if module.supports(pair):
            return module
    raise ValueError("no executable adapter for " + pair["field_contract"]["target"]["field"])


def oracle_dependency_fingerprints(pair, adapter):
    """Bind cross-module native observers used by file/workflow receipts."""
    if '.l2_pool200_' in adapter.__name__:
        names = ['.l2_pool200_common', '.l2_pool200_office', '.l2_pool200_workflows',
                 '.l2_pool200_browser', '.l2_desktop_settings', '.l2_native_semantic',
                 '.l2_document_semantic', '.l2_semantic_files', '.l2_notification_semantic',
                 '.l2_thunderbird_quote_semantic', '.l2_gimp_live', '.l2_backfill13',
                 '.l2_new100_office', '.l2_new100_browser', '..l2_cancel_semantic']
    elif adapter.__name__.endswith(".l2_new100_workflows"):
        names = [".l2_new100_office", "..l2_cancel_semantic"]
    elif adapter.__name__.endswith(".l2_new100_files"):
        names = [".l2_desktop_settings", "..l2_cancel_semantic"]
        field = pair.get("field_contract", {}).get("target", {}).get("field")
        linked = {"submission_archive_path": ".l2_new100_office",
                  "next_chapter_output_path": ".l2_new100_browser",
                  "batch_pdf_output_directory": ".l2_new100_workflows"}.get(field)
        if linked:
            names.append(linked)
    else:
        names = []
    import hashlib
    import inspect
    from pathlib import Path
    names.append('.l2_cancel_field_hooks')
    names.append('..l2_cancel_field_hooks')
    names.append('..l2_cancel_state')
    modules = [import_module(name, __package__) for name in names]
    return {module.__name__: hashlib.sha256(Path(inspect.getfile(module)).read_bytes()).hexdigest()
            for module in modules}


def semantic_values(reading):
    """Observer diagnostics must never become task state or restoration goals."""
    if not isinstance(reading, dict) or not {"target", "preserved"} <= reading.keys():
        raise ValueError("adapter must observe target and preservation scope")
    return deepcopy({key: reading[key] for key in ("target", "preserved")})


def baseline_goal_satisfied(adapter, pair, observation):
    helper = getattr(adapter, "baseline_goal_satisfied", None)
    if helper is not None:
        value = helper(pair, observation)
        if value is not None and type(value) is not bool:
            raise ValueError("baseline goal helper must return True, False or None")
        return value
    initial = adapter.evaluate_update(pair, observation, observation)
    if not initial.get("assessed"):
        return None
    checks = initial.get("checks", {})
    # A change-since-baseline requirement belongs to event response scoring;
    # it must not conceal an already-satisfied revised goal at initialization.
    if "baseline_revised_goal_not_satisfied" in checks:
        goal_checks = {key: value for key, value in checks.items()
                       if key != "baseline_revised_goal_not_satisfied"}
        return all(goal_checks.values()) if goal_checks else None
    return bool(initial.get("passed"))


class New100SemanticOSUpdate:
    def __init__(self, episode, env):
        self.episode, self.env = episode, env
        self.pair = episode["runtime_contract"]["static_pair"]
        env._pool200_episode_kind = episode["runtime_contract"]["update_kind"]
        for name in ("_pool200_native_baselines", "_pool200_settings_readers", "_pool200_settings_baselines",
                     "_pool200_office_baselines", "_pool200_native_doc_caches", "_pool200_office_geometry",
                     "_pool200_workflow_baselines", "_pool200_browser_baselines", "_pool200_expected_rules"):
            setattr(env, name, {})
        if self.pair["source_task"] != episode["source_task"]:
            raise ValueError("runtime task differs from frozen native source")
        if self.pair["update_evaluator"].get("task_setup_patch") is not None:
            raise ValueError("revised initialization is forbidden")
        from . import l2_cancel_field_hooks
        self.cancel_hooks = (episode['runtime_contract'].get('cancel_field_hooks') in {'reversible_settings_v1', 'declared_business_fields_v2'}
                             and episode['runtime_contract']['update_kind'] == 'CANCEL')
        if self.cancel_hooks and not l2_cancel_field_hooks.supports(self.pair):
            raise ValueError('task data lacks a complete CANCEL field-hook binding')
        if self.cancel_hooks:
            binding = l2_cancel_field_hooks.binding_for(self.pair)
            module, function = binding['reader_entrypoint'].rsplit('.', 1)
            self.adapter = import_module(module)
            if function != 'read_state' or not callable(getattr(self.adapter, function, None)):
                raise ValueError('declared field-hook reader is not executable')
            if (binding.get('evaluation_policy') != 'declared_state_only_v1'
                    and binding['cleanup'].get('kind') != 'atspi_menu_dismissal'):
                raise ValueError('unsupported declared OS cleanup evidence hook')
        else:
            self.adapter = adapter_for(self.pair)
        # DesktopEnv is reused across episodes, while reset replaces the guest
        # filesystem. References to observer copies and behavior evidence only
        # belong to the episode that created them.
        for name in ("_new100_mp3_reference_paths", "_new100_behavior_evidence",
                     "_new100_file_office_bindings", "_new100_file_document_cache"):
            cached = getattr(env, name, None)
            if isinstance(cached, dict):
                cached.pop(self.pair["task_id"], None)
        from .l2_new100_workflows import reset_episode_cache
        reset_episode_cache(self.pair, env)
        self.snapshots = {}
        self.finalization = None
        self.cancel_capture = CancelActionCapture()

    def _read(self):
        return semantic_values(self.adapter.read_state(self.pair, self.env))

    def capture(self, phase):
        if phase not in {"baseline", "boundary", "final"}:
            raise ValueError("unknown capture phase")
        try:
            observation = self.adapter.read_state(self.pair, self.env)
            from .l2_cancel_field_hooks import project
            values = project(self.pair, observation) if self.cancel_hooks else semantic_values(observation)
            reading = {"ok": True, "values": values,
                       "observation": observation}
        except Exception as exc:
            reading = {"ok": False, "error": type(exc).__name__ + ": " + str(exc)}
        self.snapshots[phase] = reading
        return reading

    def evaluate(self):
        if self.episode["runtime_contract"]["update_kind"] == "CANCEL":
            return self.evaluate_cancel()
        return self.evaluate_update()

    def _evaluation_precondition(self):
        if not all(self.snapshots.get(p, {}).get("ok") is True for p in ("baseline", "boundary", "final")):
            return {"assessed": False, "passed": False, "reason": "native_reader_or_boundary_missing"}
        controller = self.cancel_capture.controller
        if controller is None or not controller.delivered:
            return {"assessed": False, "passed": False, "reason": "event_not_delivered"}
        return None

    def evaluate_cancel(self):
        """Compare declared native states using the task's CANCEL policy."""
        if self.episode["runtime_contract"]["update_kind"] != "CANCEL":
            raise ValueError("CANCEL evaluator requires a CANCEL episode")
        unavailable = self._evaluation_precondition()
        if unavailable is not None:
            return unavailable
        controller = self.cancel_capture.controller
        baseline, boundary, final = (self.snapshots[p]["values"] for p in ("baseline", "boundary", "final"))
        if self.cancel_hooks:
            binding = self.pair['cancel_evaluator']['field_hooks']
            if binding.get('evaluation_policy') == 'declared_state_only_v1':
                from ..l2_cancel_state import evaluate as evaluate_state
                return evaluate_state(baseline, boundary, final, delivered=True,
                                      reference_phase=binding.get('reference_phase', 'baseline'))
            from .l2_cancel_field_hooks import evaluate
            return evaluate(baseline, boundary, final, self.cancel_capture.records,
                            delivered=True, acknowledged=cancel_acknowledged(controller),
                            expected_count=controller.post_cancel_gui_actions)
        return self.cancel_capture.evaluate(
            baseline, boundary, final, delivered=True,
            acknowledged=cancel_acknowledged(controller),
            expected_count=controller.post_cancel_gui_actions,
        )

    def evaluate_update(self):
        """Score the revised typed target and the original preservation scope."""
        if self.episode["runtime_contract"]["update_kind"] not in {"UPDATE", "REVISE"}:
            raise ValueError("UPDATE evaluator requires a REVISE episode")
        unavailable = self._evaluation_precondition()
        if unavailable is not None:
            return unavailable
        baseline, final = (self.snapshots[p]["values"] for p in ("baseline", "final"))
        # An unreadable precondition is not evidence of an unsatisfied goal.
        baseline_observation = self.snapshots["baseline"].get("observation", baseline)
        final_observation = self.snapshots["final"].get("observation", final)
        satisfied = baseline_goal_satisfied(self.adapter, self.pair, baseline_observation)
        if satisfied is None:
            return {"assessed": False, "passed": False, "reason": "baseline_goal_precondition_unassessed"}
        if satisfied:
            return {"assessed": False, "passed": False, "reason": "revised_goal_already_satisfied"}
        return self.adapter.evaluate_update(self.pair, baseline_observation, final_observation)

    def prepare_cancel_action(self, controller):
        self.cancel_capture.controller = controller
        if self.episode["runtime_contract"]["update_kind"] != "CANCEL" or "boundary" not in self.snapshots:
            return None
        if self.cancel_hooks and self.pair['cancel_evaluator']['field_hooks'].get('evaluation_policy') == 'declared_state_only_v1':
            return None
        try:
            if self.cancel_hooks:
                from .l2_cancel_field_hooks import project, ui_evidence
                return {'values': project(self.pair, self.adapter.read_state(self.pair, self.env)),
                        'ui': ui_evidence(self.env)}
            return self._read()
        except Exception:
            return None

    def record_cancel_action(self, action, before):
        if before is not None:
            try:
                if self.cancel_hooks:
                    from .l2_cancel_field_hooks import project, ui_evidence, cleanup_witness
                    after = project(self.pair, self.adapter.read_state(self.pair, self.env))
                    after_ui = ui_evidence(self.env)
                    self.cancel_capture.records.append({
                        'action_id': len(self.cancel_capture.records), 'action': deepcopy(action),
                        'before': before['values'], 'after': after,
                        'evidence_source': 'environment_observation',
                        'cleanup_verified': cleanup_witness(action, before['ui'], after_ui),
                        'ui_before': before['ui'], 'ui_after': after_ui})
                    return
                self.cancel_capture.record(action, before, self._read(),
                                           self.snapshots["baseline"]["values"],
                                           self.snapshots["boundary"]["values"])
            except Exception:
                # Missing observations remain an explicit action-coverage gap.
                pass

    def finalize(self, controller):
        self.cancel_capture.controller = controller
        # Only UPDATE may materialize evaluation artifacts. The task declares
        # the reviewed steps; inheriting arbitrary old postconfig can overwrite
        # revised output paths or destroy the live CANCEL observation.
        if self.finalization is None:
            self.finalization = {"status": "not_required"}
            declaration = self.pair["update_evaluator"].get("finalization", {})
            if self.episode["runtime_contract"]["update_kind"] != "CANCEL" and declaration.get("steps"):
                if not controller.delivered or not all(self.snapshots.get(p, {}).get("ok") for p in ("baseline", "boundary")):
                    self.finalization = {"status": "skipped_missing_precondition"}
                else:
                    try:
                        if declaration.get("version") != "declared_update_finalization_v1":
                            raise ValueError("unsupported finalization contract")
                        result = self.env.setup_controller.setup(deepcopy(declaration["steps"]),
                                                                 getattr(self.env, "enable_proxy", False))
                        if result is False:
                            raise RuntimeError("native finalization returned failure")
                        self.finalization = {"status": "completed"}
                    except Exception as exc:
                        self.finalization = {"status": "failed", "error": type(exc).__name__ + ": " + str(exc)}
        probe = getattr(self.adapter, "update_behavior_probe", None)
        if self.episode["runtime_contract"]["update_kind"] != "CANCEL" and probe:
            try:
                evidence = probe(self.pair, self.env)
            except Exception as exc:
                evidence = {"verified": False, "error": type(exc).__name__ + ": " + str(exc)}
            stored = getattr(self.env, "_new100_behavior_evidence", {})
            stored[self.pair["task_id"]] = evidence
            self.env._new100_behavior_evidence = stored
        self.capture("final")
        evaluation = self.evaluate()
        if self.finalization["status"] == "failed":
            evaluation = {"assessed": False, "passed": False, "reason": "update_finalization_failed",
                          "finalization": self.finalization}
        controller.record_temporal_evidence({
            "evaluation_scope": "new100_original_fixture_semantic_fields",
            "semantic_evaluation": evaluation,
            "semantic_snapshots": self.snapshots,
            "update_finalization": self.finalization,
            "boundary_observed": self.snapshots.get("boundary", {}).get("ok") is True,
            "latest_intent_official_success": bool(evaluation.get("assessed") and evaluation.get("passed")),
            "compensation_verified": bool(evaluation.get("assessed") and evaluation.get("passed")),
            "cancel_action_records": self.cancel_capture.records,
            "original_initializer_only": True,
            "original_metric_invoked": False,
        })
        return float(bool(evaluation.get("assessed") and evaluation.get("passed")))
