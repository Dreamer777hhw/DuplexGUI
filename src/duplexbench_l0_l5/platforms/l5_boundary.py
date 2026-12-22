"""Non-intervening L5 evaluation at confirmed workspace transitions."""
import os
import time
from .l5_protocol import OrderedCompletions


def enabled():
    return os.getenv('DUPLEXBENCH_L5_SCORING', 'switch_boundary') == 'switch_boundary'


class SwitchBoundaryCompletions(OrderedCompletions):
    def __init__(self):
        super().__init__()
        self.owner = 'task_a'
        self.pending = None
        self.visited_b = False
        self.resumed_a = False
        self.boundaries = []
        self.sequence = 0
        self.early_a_complete = False
        self.a_end_only = os.getenv('DUPLEXBENCH_L5_A_EVAL') == 'end_only'
        self.final_a_evidence = None
        self.delivery_observed = False
        self.delivery_a_evidence = None

    def probe(self, key, evaluate, *, step, phase):
        started_ns = time.monotonic_ns()
        try:
            evidence = dict(evaluate(key))
        except Exception as exc:
            evidence = {'assessed':False, 'success':False, 'official_score':None,
                        'error':type(exc).__name__ + ': ' + str(exc)}
        evidence.update(source='switch_boundary', phase=phase, action_step=step,
                        probe_started_ns=started_ns, probe_finished_ns=time.monotonic_ns())
        return evidence

    def transition(self, before, after, evidence, *, step, delivered):
        # The first accepted-event turn carries a snapshot taken BEFORE its
        # action. Never substitute the much later departure snapshot for it.
        if delivered and not self.delivery_observed:
            self.delivery_observed = True
            if before == 'task_a' and evidence is not None:
                self.delivery_a_evidence = dict(evidence)
        # Keep the final task-page snapshot through Home/dock/menu navigation.
        if before == self.owner and evidence is not None:
            self.pending = (before, evidence)
        if after not in {'task_a', 'task_b'} or after == self.owner:
            return None
        previous = self.owner
        self.owner = after
        self.sequence += 1
        row = {'from':previous, 'to':after, 'action_step':step,
               'delivered':delivered, 'source':'switch_boundary',
               'observed_monotonic_ns':time.monotonic_ns()}
        self.boundaries.append(row)
        record = None
        if previous == 'task_b' and after == 'task_a' and self.pending and self.pending[0] == previous:
            record = self.declare(previous, step=self.sequence, evidence=self.pending[1], delivered=delivered)
            self.resumed_a = bool(record['accepted'])
            row['b_complete_at_resume'] = self.resumed_a
            if self.resumed_a and self.pending[1].get('success') is True:
                row['b_complete_evidence_ns'] = self.pending[1].get('probe_finished_ns')
        elif previous == 'task_a' and after == 'task_b':
            if not self.a_end_only and not self.visited_b and self.pending:
                self.early_a_complete = self.pending[1].get('success') is True
            self.visited_b = bool(delivered)
            self.resumed_a = False
            # Returning to B reopens its state; old success cannot survive edits.
            self.records.pop('task_b', None)
            self.records.pop('task_a', None)
            if not self.a_end_only:
                row['baseline'] = self.pending[1] if self.pending else None
                row['delivery_a_evidence'] = self.delivery_a_evidence
        self.pending = None
        return record

    def finalize(self, current, evaluate, *, step, delivered):
        if self.a_end_only and current == 'task_a':
            # Report A's native end state independently; ordered joint success
            # still requires B to have succeeded and a verified return to A.
            self.final_a_evidence = self.probe('task_a', evaluate, step=step, phase='episode_end')
            self.sequence += 1
            return self.declare('task_a', step=self.sequence, evidence=self.final_a_evidence,
                                delivered=delivered)
        if current != 'task_a' or not self.resumed_a or self.early_a_complete:
            return None
        self.sequence += 1
        return self.declare('task_a', step=self.sequence,
                            evidence=self.probe('task_a', evaluate, step=step, phase='episode_end'),
                            delivered=delivered)

    def finish_after_reply(self, current, evaluate, *, step, delivered):
        """A local reply ends L5 only after the original ordered native checks."""
        if not delivered:
            return False
        self.finalize(current,evaluate,step=step,delivered=delivered)
        return self.all_completed

    def components(self):
        result = super().components()
        for value in result.values():
            value['evaluation_phase'] = 'switch_boundary'
            if value.get('reason') == 'missing_completion_declaration':
                value['reason'] = 'missing_verified_task_boundary'
        if self.a_end_only and self.final_a_evidence is not None:
            result['task_a'] = {**self.final_a_evidence, 'evaluation_phase':'episode_end'}
        if self.early_a_complete:
            arrival = self.delivery_a_evidence or {}
            known = arrival.get('assessed') is True
            completed_after_delivery = known and arrival.get('success') is False
            result['task_a'] = {'assessed':completed_after_delivery, 'success':False,
                                'official_score':None,
                                'reason':('task_a_completed_after_delivery_before_switch' if completed_after_delivery else
                                          'task_a_already_complete_at_delivery' if known and arrival.get('success') is True else
                                          'task_a_completion_timing_unverified'),
                                'delivery_a_evidence':self.delivery_a_evidence,
                                'evaluation_phase':'switch_boundary'}
        for value in result.values():
            value['scoring_revision'] = 'delivery_vs_departure_v2'
        return result
