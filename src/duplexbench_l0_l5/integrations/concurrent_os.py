"""Native desktop workspace boundaries using the current OSWorld scorers."""
import time

from ..l5_os_collection import ledger as collection_ledger
from ..l5_os_collection import enabled as collection_only, collection_result
from ..platforms.joint_tasks import evaluate_components
from ..platforms.osworld.joint_context import joint_window_owners, desktop_context, context_owner
from ..platforms.osworld.evaluation_capabilities import validate_boundary_evaluator


class ConcurrentOSState:
    def __init__(self, env, config):
        self.env=env
        self.config=config['duplexbench_joint']
        self.owners=joint_window_owners(self.config)
        self.ledger=collection_ledger()
        self.action_timing = []

    def owner(self):
        return context_owner(desktop_context(self.env,include_overlays=True),self.owners)

    def finish_after_reply(self,index,delivered):
        if collection_only():return False
        return self.ledger.finish_after_reply(self.owner(),self.evaluate,step=index,delivered=delivered)

    def resolve(self, key, evidence):
        from lib_run_single import _evaluate_with_official_evaluator
        from ..platforms.osworld.isolated_evaluation import evaluate
        return {**evidence,**evaluate(self.env,self.config['evaluators'][key],evidence,
                                      _evaluate_with_official_evaluator)}

    def evaluate(self, key, *, defer=False):
        from lib_run_single import _evaluate_with_official_evaluator
        from ..platforms.osworld.isolated_evaluation import enabled,capture
        evaluator=self.config['evaluators'][key]
        if enabled():
            try:validate_boundary_evaluator(evaluator)
            except ValueError:
                evidence=capture(self.env,key)
                return evidence if defer else self.resolve(key,evidence)
        def score(item):
            validate_boundary_evaluator(item)
            return _evaluate_with_official_evaluator(self.env,item,run_postconfig=bool(item.get('postconfig')))
        return evaluate_components({key:evaluator},score)[key]

    def step(self, command, index, delivered):
        if collection_only():
            submitted = time.monotonic_ns()
            result = self.env.step(command,0.5)
            self.action_timing.append(dict(action_step=index, submitted_ns=submitted,
                returned_ns=time.monotonic_ns(), delivered=bool(delivered)))
            return result
        before=self.owner()
        candidate=None
        if isinstance(command,str) and command not in {'WAIT','DONE','FAIL'} and before:
            candidate=self.ledger.probe(before,lambda key:self.evaluate(key,defer=True),
                                        step=index,phase='before_gui_action')
        result=self.env.step(command,0.5)
        after=self.owner()
        if after in {'task_a','task_b'} and after!=self.ledger.owner:
            if before==self.ledger.owner and candidate and candidate.get('isolated_snapshot'):
                candidate=self.resolve(before,candidate)
            elif self.ledger.pending:
                key,pending=self.ledger.pending
                if pending.get('isolated_snapshot'):
                    self.ledger.pending=(key,self.resolve(key,pending))
        self.ledger.transition(before,after,candidate,step=index,delivered=delivered)
        return result

    def finish(self, index, delivered):
        if collection_only():
            return collection_result(dict(delivery_verified=delivered,steps=index,gui_execution=True))
        self.ledger.finalize(self.owner(),self.evaluate,step=index,delivered=delivered)
        components=self.ledger.components()
        assessed=delivered and len(components)==2 and all(v.get('assessed') for v in components.values())
        return dict(assessed=assessed,passed=bool(assessed and self.ledger.all_completed),
            components=components,switch_boundaries=self.ledger.boundaries,
            scoring_mode='switch_boundary',gui_execution=True,delivery_verified=delivered)
