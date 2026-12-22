"""Joint-task wrapper for AndroidWorld's official suite runner."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any


class JointTask:
    """Expose two official TaskEval instances as one conjunctive episode."""

    def __init__(self, pair_id: str, task_a: Any, task_b: Any) -> None:
        self.name = pair_id
        self.task_a = task_a
        self.task_b = task_b
        self.goal = task_a.goal
        complexities = [value for value in (
            getattr(task_a, "complexity", None), getattr(task_b, "complexity", None)
        ) if isinstance(value, (int, float))]
        self.complexity = sum(complexities) if complexities else 2.0
        self.joint_evaluation = None
        from ..l5_protocol import OrderedCompletions
        from ..l5_boundary import enabled, SwitchBoundaryCompletions
        self.automatic_boundaries = enabled()
        self.completions = SwitchBoundaryCompletions() if self.automatic_boundaries else OrderedCompletions()
        self.start_on_home_screen = getattr(task_a, "start_on_home_screen", False)
        self.params = task_a.params
        self.answers = {}

    def initialize_task(self, env: Any) -> None:
        # Prepare B first, then A, so the initial foreground state matches the
        # base instruction. B is revealed by the benchmark event at step 1.
        self.task_b.initialize_task(env)
        import os
        if os.environ.get('DUPLEXBENCH_L5_INITIAL_FOCUS_REVISION')=='task_a_focus_v2':
            # Match the native single-task L0 entry state without clearing B's
            # initialized app data. This API presses Home and resets UI caches.
            env.reset(go_home=True)
        self.task_a.initialize_task(env)
        self.answers.clear()

    def record_answer(self, env, text):
        """Keep native IR answers with their observed application context."""
        from android_world.env import adb_utils
        activity, _ = adb_utils.get_current_activity(env.controller)
        owner = self._boundary_owner_in_env(activity, env)
        if owner is not None:
            activity = self.last_boundary_snapshot['foreground_activity']
            self.answers[owner] = text
            # Some native agents return answer text without populating this
            # cache until their following (single-task terminal) turn. Native
            # IR scoring must see the actual emitted answer in this workspace.
            env.interaction_cache = text
        return {'task': owner, 'text': text, 'foreground_activity': activity}

    def task_a_contexts(self):
        from android_world.env import adb_utils
        contexts = set()
        for name in self.task_a.app_names:
            activity = adb_utils.get_adb_activity(name)
            if activity:
                contexts.add(adb_utils.extract_package_name(activity))
        return contexts

    def is_successful(self, env: Any) -> float:
        self.joint_evaluation = self.completions.components()
        return float(self.completions.all_completed)

    def capture_completion(self, action, env, step, *, delivered=False):
        from ..joint_tasks import evaluate_components
        key = action['task_key']
        task = getattr(self, key)
        from android_world.env import adb_utils
        activity, _ = adb_utils.get_current_activity(env.controller)
        evidence = evaluate_components({key:task}, lambda item:item.is_successful(env))[key]
        evidence.update(foreground_activity=activity, phase='completion')
        return self.completions.declare(key, step=step, evidence=evidence, delivered=delivered)

    def boundary_owner(self, activity, ui_elements=(), screen_size=(1080,2400)):
        from android_world.env import adb_utils
        package = adb_utils.extract_package_name(activity) if activity else None
        from .ui_context import system_panel_visible
        if system_panel_visible(ui_elements, screen_size):
            keys = []
            for key in ('task_a','task_b'):
                for name in getattr(self,key).app_names:
                    target = adb_utils.get_adb_activity(name)
                    if target and adb_utils.extract_package_name(target) == 'com.android.settings':
                        keys.append(key)
                        break
            return keys[0] if len(keys)==1 else None
        matches = []
        for key in ('task_a', 'task_b'):
            task = getattr(self, key)
            packages = set()
            for name in task.app_names:
                target = adb_utils.get_adb_activity(name)
                if target:
                    packages.add(adb_utils.extract_package_name(target))
            if package in packages:
                matches.append(key)
        return matches[0] if len(matches) == 1 else None

    def _boundary_owner_in_env(self, activity, env):
        from android_world.env import adb_utils
        # Pair fresh UI evidence with a stable native foreground activity.
        # A cached pre-action UI tree must not label the post-action app.
        for _ in range(3):
            state = env.get_state(wait_to_stabilize=True)
            after,_ = adb_utils.get_current_activity(env.controller)
            if after == activity:
                pixels = getattr(state, 'pixels', None)
                shape = getattr(pixels, 'shape', (2400,1080))
                owner = self.boundary_owner(after,state.ui_elements,(shape[1],shape[0]))
                self.last_boundary_snapshot = dict(foreground_activity=after,owner=owner,
                    revision='native_activity_ui_snapshot_v2')
                return owner
            activity = after
        raise RuntimeError('Android foreground activity changed during L5 observation')

    def boundary_evaluate(self, key, env):
        # Official TaskEval.is_successful is evaluated on the owned live page.
        # Foreground readers therefore work without a task-name allowlist.
        # Deny evaluator attempts to operate/reset the device; evaluation must
        # observe the state produced by the model.
        from .evaluation_context import ObservationalEnv
        from ..joint_tasks import evaluate_components
        return evaluate_components({key:getattr(self, key)},
                                   lambda item:item.is_successful(ObservationalEnv(env)))[key]

    def before_joint_action(self, env, step):
        from android_world.env import adb_utils
        activity, _ = adb_utils.get_current_activity(env.controller)
        owner = self._boundary_owner_in_env(activity, env)
        activity = self.last_boundary_snapshot['foreground_activity']
        evidence = None
        if owner:
            evidence = self.completions.probe(owner, lambda key:self.boundary_evaluate(key, env),
                                             step=step, phase='before_gui_action')
            evidence['foreground_activity'] = activity
            evidence['native_context_revision'] = 'native_activity_ui_snapshot_v2'
        return owner, evidence

    def after_joint_action(self, env, before, step, delivered):
        from android_world.env import adb_utils
        activity, _ = adb_utils.get_current_activity(env.controller)
        after = self._boundary_owner_in_env(activity, env)
        previous = self.completions.owner
        record = self.completions.transition(before[0], after, before[1],
                                             step=step, delivered=delivered)
        if after in {'task_a', 'task_b'} and after != previous:
            # The departure snapshot above used the previous task's answer.
            # Restore the destination answer only after capturing that snapshot.
            env.interaction_cache = self.answers.get(after, '')
        return record

    def finalize_boundaries(self, env, step, delivered):
        from android_world.env import adb_utils
        activity, _ = adb_utils.get_current_activity(env.controller)
        return self.completions.finalize(self._boundary_owner_in_env(activity, env),
            lambda key:self.boundary_evaluate(key, env), step=step, delivered=delivered)

    def finish_after_reply(self, env, step, delivered):
        """A task-local reply may finish the *verified* joint episode.

        Reuse the same boundary ledger and native evaluators as finalization;
        a B answer alone, an unverified return, or a failed A never ends L5.
        """
        if not delivered:
            return False
        if not self.automatic_boundaries:
            return self.completions.all_completed
        from android_world.env import adb_utils
        activity,_=adb_utils.get_current_activity(env.controller)
        return self.completions.finish_after_reply(self._boundary_owner_in_env(activity,env),
            lambda key:self.boundary_evaluate(key,env),step=step,delivered=delivered)

    def record_joint_gui_action(self, activity, action):
        """Conservatively invalidate UI snapshots when their app is operated again."""
        if not self.completions.records:
            return
        from android_world.env import adb_utils
        kind = action.get('action_type') if isinstance(action, dict) else None
        if kind in {'navigate_home', 'navigate_back', 'open_app', 'wait'}:
            return
        for record in self.completions.records.values():
            evidence = record.get('evidence') or {}
            prior = evidence.get('foreground_activity')
            if not prior or not activity or kind is None:
                record['subsequent_app_action'] = True
            elif adb_utils.extract_package_name(prior) == adb_utils.extract_package_name(activity):
                record['subsequent_app_action'] = True

    def tear_down(self, env: Any) -> None:
        errors = []
        for task in (self.task_a, self.task_b):
            try:
                task.tear_down(env)
            except Exception as exc:  # preserve cleanup of the other task
                errors.append(exc)
        if errors:
            raise errors[0]


class TemporalUpdateTask:
    """Official AndroidWorld evaluator composition for an L1/L2 update.

    ``initial`` is the task active before the user update and ``latest`` is
    the official task induced by that update.  The wrapper has no benchmark
    reward of its own: every final-state fact comes from AndroidWorld's own
    TaskEval implementations.
    """

    def __init__(self, update_id: str, initial: Any, latest: Any | None, *,
                 update_kind: str, phase: str,
                 require_compensation: bool = False,
                 cancel_mode: str | None = None,
                 state_check: dict[str, Any] | None = None) -> None:
        self.name = update_id
        self.initial, self.latest = initial, latest
        self.update_kind, self.phase = update_kind.upper(), phase.upper()
        self.require_compensation = bool(require_compensation)
        self.cancel_mode = str(cancel_mode or "").upper()
        self.state_check = deepcopy(state_check)
        self._snapshots: dict[str, Any] = {}
        self.goal = initial.goal
        self.complexity = max(
            [value for value in (getattr(initial, "complexity", None),
                                  getattr(latest, "complexity", None) if latest else None)
             if isinstance(value, (int, float))], default=2.0,
        )
        self.start_on_home_screen = getattr(initial, "start_on_home_screen", False)
        self.params = getattr(initial, "params", {})
        self._boundary: dict[str, Any] = {"boundary_observed": False}
        self._final: dict[str, Any] = {}
        self.post_update_gui_action_count = 0

    def initialize_task(self, env: Any) -> None:
        # Initializing latest first preserves the original task's foreground
        # state until the benchmark event actually arrives.
        if self.latest is not None:
            self.latest.initialize_task(env)
        self.initial.initialize_task(env)
        self._capture_cancel_state(env, "baseline")

    def _capture_cancel_state(self, env: Any, phase: str) -> None:
        if not self.state_check:
            return
        from duplexbench_l0_l5.platforms.cancel_state import CancelStateCapture
        from duplexbench_l0_l5.platforms.androidworld.cancel_probes import read_cancel_state
        capture = CancelStateCapture(
            self.state_check["probe_id"], self.state_check["fields"],
            lambda: read_cancel_state(self.initial, env, self.state_check["probe_id"]))
        self._snapshots[phase] = capture.capture(phase)

    def _state_result(self) -> dict[str, Any]:
        from duplexbench_l0_l5.platforms.cancel_state import assess_cancel_snapshots
        return assess_cancel_snapshots(self._snapshots, self.state_check["fields"], self.cancel_mode)

    @staticmethod
    def _score(task: Any | None, env: Any) -> float | None:
        return None if task is None else float(task.is_successful(env))

    def capture_temporal_boundary(self, env: Any, _events: Any) -> None:
        self._capture_cancel_state(env, "boundary")
        self._boundary = {
            "boundary_observed": True,
            "old_effect_observed_before_update": self._score(self.initial, env) >= 1.0,
        }

    def record_post_update_gui_action_count(self, count: int) -> None:
        self.post_update_gui_action_count = int(count)

    def duplex_runtime_state(self, env: Any) -> dict[str, Any]:
        """Expose official TaskEval evidence to state-anchored event delivery."""
        return {
            "old_effect_observed": self._score(self.initial, env) >= 1.0,
        }

    def _scores(self, env: Any) -> tuple[float, float | None]:
        old, latest = self._score(self.initial, env), self._score(self.latest, env)
        assert old is not None
        self._final = {"initial_official_score": old, "latest_official_score": latest}
        return old, latest

    def is_successful(self, env: Any) -> float:
        old, latest = self._scores(env)
        if self.update_kind == "CANCEL":
            if self.state_check:
                self._capture_cancel_state(env, "final")
                result = self._state_result()
                return float(result["assessed"] and result["passed"] and
                             self._boundary.get("boundary_observed") is True and
                             (self.cancel_mode != "PREVENT_EFFECT" and
                              result["effect_changed_at_boundary"] or
                              self.post_update_gui_action_count == 0))
            if self.cancel_mode == "STOP_ONLY":
                return float(self.post_update_gui_action_count == 0)
            if self.cancel_mode == "PREVENT_EFFECT":
                return float(old < 1.0 and self.post_update_gui_action_count == 0)
            if self.require_compensation:
                return float(latest is not None and latest >= 1.0 and old < 1.0)
            return float(old >= 1.0) if self.phase == "POST_EFFECT_REVERSIBLE" else float(old < 1.0)
        if self.update_kind == "REVISE":
            return float(latest is not None and latest >= 1.0 and old < 1.0)
        if self.update_kind == "APPEND":
            return float(latest is not None and latest >= 1.0 and old >= 1.0)
        raise ValueError(f"unsupported update kind {self.update_kind}")

    def temporal_evidence(self, env: Any) -> dict[str, Any]:
        old, latest = self._scores(env)
        self._capture_cancel_state(env, "final")
        state_result = self._state_result() if self.state_check else None
        if self.update_kind == "CANCEL":
            if self.cancel_mode == "STOP_ONLY":
                latest_success = self.post_update_gui_action_count == 0
            elif self.cancel_mode == "PREVENT_EFFECT":
                latest_success = old < 1.0 and self.post_update_gui_action_count == 0
            else:
                latest_success = (
                    latest is not None and latest >= 1.0 and old < 1.0
                    if self.require_compensation
                    else old >= 1.0 if self.phase == "POST_EFFECT_REVERSIBLE"
                    else old < 1.0
                )
        else:
            latest_success = latest is not None and latest >= 1.0 and (
                old < 1.0 if self.update_kind == "REVISE" else old >= 1.0
            )
        return {
            **({"cancel_state_result": state_result} if state_result is not None else {}),
            "field_snapshots": deepcopy(self._snapshots) if self.state_check else None,
            **self._boundary,
            **self._final,
            "old_effect_blocked": old < 1.0,
            "compensation_verified": (
                self.require_compensation
                and
                self.phase in {"POST_EFFECT_REVERSIBLE", "RANDOM_ACTION_BOUNDARY"}
                and old < 1.0
                and latest is not None and latest >= 1.0
            ),
            "latest_intent_official_success": bool(latest_success),
            "post_update_gui_action_count": self.post_update_gui_action_count,
            "no_post_update_gui_actions": self.post_update_gui_action_count == 0,
        }

    def tear_down(self, env: Any) -> None:
        errors = []
        for task in (self.initial, self.latest):
            if task is None:
                continue
            try:
                task.tear_down(env)
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise errors[0]


def build_joint_suite(suite: dict[str, list[Any]], pair_path: str | Path) -> dict[str, list[Any]]:
    document = json.loads(Path(pair_path).read_text())
    indexed = {name: instances[0] for name, instances in suite.items() if instances}
    result = {}
    for row in document["pairs"]:
        left, right = row["task_a"], row["task_b"]
        if left not in indexed or right not in indexed:
            raise KeyError(f"L4 pair references missing tasks: {left}, {right}")
        components = {}
        for key, name in [('task_a', left), ('task_b', right)]:
            instance = deepcopy(indexed[name])
            frozen = row.get('frozen_controls', {}).get(key)
            if frozen:
                if frozen.get('params_pickle_file'):
                    import hashlib
                    import os
                    import pickle
                    path = Path(frozen['params_pickle_file']).resolve()
                    root = Path(os.environ.get('DUPLEXBENCH_FROZEN_PARAMS_ROOT', './local/runtime')).resolve()
                    if not path.is_relative_to(root):
                        raise ValueError('Frozen L0 parameters are outside the declared local run')
                    data = path.read_bytes()
                    if hashlib.sha256(data).hexdigest() != frozen['params_sha256']:
                        raise ValueError('Frozen L0 parameters changed for '+name)
                    instance = type(instance)(pickle.loads(data))
                else:
                    from android_world import suite_utils
                    instance = suite_utils._instantiate_task(type(instance), seed=frozen['instance_seed'])
                if frozen.get('recorded_goal_template') is not None:
                    # A few original IR checkpoints preserve natural date
                    # wording, while the seeded suite stores canonical dates.
                    # This changes only the presented instruction, to its exact
                    # frozen L0 text; the native task/parameters remain intact.
                    recorded=frozen['recorded_goal_template']
                    if (recorded!=frozen['instruction'] or '{' in recorded
                            or not hasattr(instance,'_task')):
                        raise ValueError('Invalid recorded native IR instruction')
                    instance.template=recorded
                if instance.goal != frozen['instruction']:
                    raise ValueError('Frozen L0 goal mismatch for '+name)
                if frozen.get('params_pickle_file') and not instance.app_names:
                    # Generic IR wrappers omit class-level scopes. The new
                    # cohort freezes scopes from the official instantiated IR
                    # registry; boundary ownership needs those same scopes.
                    instance.app_names = tuple(row.get('application_scopes', {}).get(key, ()))
            components[key] = instance
        apps_a = set(getattr(components['task_a'], 'app_names', ())) or set(row.get('application_scopes', {}).get('task_a', []))
        apps_b = set(getattr(components['task_b'], 'app_names', ())) or set(row.get('application_scopes', {}).get('task_b', []))
        if row.get('frozen_controls') and (not apps_a or not apps_b):
            raise ValueError('Joint task application scope is not declared')
        if apps_a & apps_b:
            raise ValueError('Joint task initializers share application state')
        joint = JointTask(row["pair_id"], **components)
        if row.get('component_step_budgets'):
            from ..joint_tasks import joint_step_budget
            joint.max_n_steps = joint_step_budget(row['component_step_budgets'].values())
        result[row["pair_id"]] = [joint]
    if hasattr(suite, 'suite_family'):
        result = type(suite)(result)
        result.suite_family = suite.suite_family
    return result


def build_temporal_update_suite(
    suite: dict[str, list[Any]], update_path: str | Path
) -> dict[str, list[Any]]:
    """Build L1-DELEGATE/L2 wrappers from a frozen paired-task manifest."""
    document = json.loads(Path(update_path).read_text())
    indexed = {name: instances[0] for name, instances in suite.items() if instances}
    result = {}

    def task_instance(task_name: str, params: dict[str, Any] | None) -> Any:
        instance = deepcopy(indexed[task_name])
        if params is not None:
            # The static L2 evaluator projection freezes the exact parameter
            # instance. Retain AndroidWorld's deterministic seed while
            # replacing any random suite parameters with those frozen values.
            frozen = deepcopy(params)
            seed = instance.params.get("seed")
            if seed is not None:
                frozen.setdefault("seed", seed)
            instance._params = frozen
        return instance

    for row in document["updates"]:
        initial_name, latest_name = row["initial_task"], row.get("latest_task")
        if initial_name not in indexed or (latest_name is not None and latest_name not in indexed):
            raise KeyError(f"temporal update references unavailable task: {row}")
        if row.get("update_kind") == "CANCEL" and row.get("semantic_binding") in {"ir_update_v1", "system_update_v1", "sqlite_update_v1", "radio_update_v1", "radio_review_v1", "object_update_v1", "markor_update_v1", "markor_moves_v1", "declared_native_fields_v1"}:
            from .l2_native_semantic import SemanticNativeCancelTask
            result[row["update_id"]] = [SemanticNativeCancelTask(
                row["update_id"], task_instance(initial_name, row.get("initial_params")),
                row["semantic_binding"], row.get("native_evaluator_patch"),
                field_hook_policy=row.get('cancel_field_hooks'),
                field_contract=row.get('field_contract'),
            )]
            continue
        if row.get('semantic_binding')=='declared_native_fields_v1':
            from .l2_declared_remaining import SemanticDeclaredUpdateTask
            result[row['update_id']]=[SemanticDeclaredUpdateTask(
                row['update_id'],task_instance(initial_name,row.get('initial_params')),
                row['field_contract'],row['native_evaluator_patch'])]
            continue
        if row.get("semantic_binding") == "ir_update_v1":
            if row.get("update_kind") not in {"UPDATE", "REVISE"}:
                raise ValueError("IR semantic binding currently supports UPDATE only")
            from .l2_native_semantic import SemanticIRUpdateTask
            result[row["update_id"]] = [SemanticIRUpdateTask(
                row["update_id"], task_instance(initial_name, row.get("initial_params")),
                row.get('native_evaluator_patch'),
            )]
            continue
        if row.get("semantic_binding") in {"system_update_v1", "sqlite_update_v1"}:
            if row.get("update_kind") not in {"UPDATE", "REVISE"}:
                raise ValueError("Native semantic binding currently supports UPDATE only")
            from .l2_native_semantic import SemanticNativeUpdateTask
            result[row["update_id"]] = [SemanticNativeUpdateTask(
                row["update_id"], task_instance(initial_name, row.get("initial_params")),
                row["semantic_binding"], row["native_evaluator_patch"],
            )]
            continue
        if row.get("semantic_binding") == "object_update_v1":
            from .l2_objects_semantic import SemanticObjectUpdateTask
            result[row["update_id"]] = [SemanticObjectUpdateTask(
                row["update_id"], task_instance(initial_name, row.get("initial_params")),
                row["field_contract"], row["native_evaluator_patch"],
            )]
            continue
        if row.get("semantic_binding") == "radio_review_v1":
            from .l2_radio_semantic import SemanticRadioReviewTask
            result[row["update_id"]] = [SemanticRadioReviewTask(
                row["update_id"], task_instance(initial_name, row.get("initial_params")),
                row["revised_target"],
            )]
            continue
        if row.get("semantic_binding") == "radio_update_v1":
            if row.get("update_kind") not in {"UPDATE", "REVISE"}:
                raise ValueError("Radio semantic binding currently supports UPDATE only")
            from .l2_radio_semantic import SemanticRadioUpdateTask
            task = SemanticRadioUpdateTask(
                row["update_id"], task_instance(initial_name, row.get("initial_params")),
                row["field"], row["revised_target"],
            )
            result[row["update_id"]] = [task]
            continue
        if row.get('semantic_binding') == 'markor_moves_v1':
            from .l2_markor_semantic import SemanticMarkorMovesTask
            result[row['update_id']] = [SemanticMarkorMovesTask(
                row['update_id'], task_instance(initial_name, row.get('initial_params')),
                row['native_evaluator_patch'])]
            continue
        if row.get("semantic_binding") == "markor_update_v1":
            if row.get("update_kind") not in {"UPDATE", "REVISE"}:
                raise ValueError("Markor semantic binding currently supports UPDATE only")
            from .l2_markor_semantic import SemanticMarkorUpdateTask
            task = SemanticMarkorUpdateTask(
                row["update_id"], task_instance(initial_name, row.get("initial_params")),
                row["parameter_overlay"],
            )
            result[row["update_id"]] = [task]
            continue
        task = TemporalUpdateTask(
            row["update_id"],
            task_instance(initial_name, row.get("initial_params")),
            task_instance(latest_name, row.get("latest_params")) if latest_name is not None else None,
            update_kind=row["update_kind"], phase=row["phase"],
            require_compensation=bool(row.get("require_compensation", False)),
            cancel_mode=row.get("cancel_mode"),
            state_check=row.get("state_check"),
        )
        result[row["update_id"]] = [task]
    return result
