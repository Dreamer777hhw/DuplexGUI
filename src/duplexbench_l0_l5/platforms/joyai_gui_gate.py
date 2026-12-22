"""JoyAI-native interaction decisions in front of unchanged GUI agents.

Only native delegation sends new user instructions to the GUI agent. Responses
remain user-facing and silence never becomes a GUI operation. The background
agent continues after its first delegation without requiring delegation per click.
"""
from __future__ import annotations

import io
import json
import os
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1] / 'vendor' / 'p3_runtime'
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
from interaction_paradigms.architecture_adapters import _TimeSliceSession, TimeSlicePolicy
from interaction_paradigms.common.contracts import DecisionKind, InteractionEvent
from interaction_paradigms.joyai_controller.controller import JoyAIController
from .shared_harness import SharedGuiHarness, StaleAction


@dataclass(frozen=True)
class GateTurn:
    execute_backend: bool
    instruction: str
    user_messages: tuple[str, ...] = ()
    response: str = ''
    decision: str = 'wait'


class JoyAIGuiGate:
    def __init__(self, platform, *, session=None, controller=None):
        self.platform = platform
        self.session = session
        self.controller = controller
        self.delegated = False
        self.accepted_instruction = None
        self.pending_messages = []
        self.event_seq = 0
        self.turn_seq = 0
        self.turns = []
        self.harness = None
        self.action_lease = None

    def _task_runtime(self):
        if self.harness is None:
            self.harness = SharedGuiHarness()
        return self.harness

    def run_backend(self, callback):
        """Execute unchanged agent inference on the shared task lane."""
        lease = self.action_lease
        try:
            return self._task_runtime().run_model(lease, callback)
        except StaleAction:
            raise
        except Exception as exc:
            self.backend_completed(str(exc), failed=True, lease=lease)
            raise

    def dispatch(self, callback, *, lease=None):
        return self._task_runtime().dispatch(lease or self.action_lease, callback)

    def backend_completed(self, raw_output, *, failed=False, lease=None):
        lease = lease or self.action_lease
        if self.harness and lease:
            completed = self.harness.complete(lease, raw_output,
                status='failed' if failed else 'completed')
            if completed and self.action_lease == lease:
                self.delegated = False
                self.action_lease = None
            return completed
        return False

    def _ensure(self, instruction):
        if self.accepted_instruction is None:
            self.accepted_instruction = instruction
        if self.session is None:
            controller = self.controller or JoyAIController(
                base_url=os.getenv('DUPLEXBENCH_JOYAI_BASE_URL', 'http://127.0.0.1:8075/v1'),
                model=os.getenv('DUPLEXBENCH_JOYAI_MODEL', 'JoyAI-VL-Interaction-Preview'),
                timeout=float(os.getenv('DUPLEXBENCH_JOYAI_TIMEOUT', '60')))
            self.session = _TimeSliceSession(
                controller, paradigm='joyai_controller', task=instruction,
                session_id='joyai-gui-' + uuid.uuid4().hex,
                policy=TimeSlicePolicy.joyai_from_env(),
                frame_source=f'{self.platform}_latest_published_screenshot')

    def before_backend(self, instruction, screenshot, user_messages=()):
        self._ensure(instruction)
        if not isinstance(screenshot, (bytes, str, Path)):
            from PIL import Image
            out = io.BytesIO()
            Image.fromarray(screenshot).convert('RGB').save(out, format='JPEG')
            screenshot = out.getvalue()
        events = []
        for text in user_messages:
            if not text.strip():
                continue
            events.append(InteractionEvent(time.monotonic(), 'runtime_user_message', text,
                                          'user', f'user-{self.event_seq}'))
            self.event_seq += 1
            self.pending_messages.append(text)
        if events and self.harness:
            self.harness.pause()
        frame_id = f'gui-turn-{self.turn_seq}'
        self.turn_seq += 1
        cutoff = time.monotonic()
        self.session.publish_frame_with_events(screenshot, tuple(events), frame_id=frame_id)
        needs_decision = not self.delegated or bool(self.pending_messages)
        rows = (self.session.wait_for(lambda r: r.timestamp >= cutoff,
                    float(os.getenv('DUPLEXBENCH_JOYAI_DELEGATE_TIMEOUT', '60')))
                if needs_decision else self.session.decisions())
        current = [r for r in rows if r.timestamp >= cutoff]
        responses = [r.text for r in rows if r.kind in {DecisionKind.RESPOND, DecisionKind.DELEGATE}
                     and r.text]
        decision = current[-1] if current else None
        authorized = self.delegated and not self.pending_messages
        forwarded = ()
        kind = 'continue' if authorized else 'wait'
        if decision is not None:
            kind = decision.kind.value
            if decision.kind == DecisionKind.ERROR:
                raise RuntimeError(f'JoyAI provider error: {decision.raw_output!r}')
            if decision.kind == DecisionKind.DELEGATE:
                previous_delegation = self.delegated
                self.delegated = True
                self.accepted_instruction = instruction
                forwarded = tuple(self.pending_messages)
                self.pending_messages.clear()
                authorized = True
                if not previous_delegation or forwarded:
                    self.action_lease = self._task_runtime().start(instruction,
                        native_query=decision.delegate_task, user_messages=forwarded)
            elif decision.kind == DecisionKind.RESPOND:
                # Speech alone does not authorize the GUI backend to resume.
                # Keep new instructions until a native delegation accepts them:
                # a spoken cancellation acknowledgement must not lose the cancel.
                authorized = False
            elif decision.kind == DecisionKind.CANCEL:
                raise RuntimeError('Unexpected CANCEL: JoyAI native protocol has no cancel action')
        result = GateTurn(authorized, self.accepted_instruction, forwarded,
                          '\n'.join(responses), kind)
        self.turns.append({'turn': self.turn_seq - 1, 'decision': kind,
            'delegated_task': decision.delegate_task if decision else '',
            'execute_backend': authorized, 'forwarded_user_messages': list(forwarded),
            'response': result.response, 'pending_user_messages': list(self.pending_messages)})
        return result

    def save(self, directory):
        if directory:
            p = Path(directory)
            p.mkdir(parents=True, exist_ok=True)
            (p / 'joyai_session_trace.json').write_text(json.dumps({
                'platform': self.platform, 'turns': self.turns,
                'session': self.session.trace.to_dict() if self.session else None,
                'frame_limitation': 'latest published screenshot; no independent environment capture',
                'shared_harness': self.harness.snapshot() if self.harness else None,
                'feedback_limitation': 'JoyAI has no verified native backend injection; results retained in harness, not sent as user instructions',
            }, ensure_ascii=False, indent=2))

    def close(self):
        if self.harness:
            self.harness.close()
        if self.session:
            self.session.close()


def enabled():
    return os.getenv('DUPLEXBENCH_JOYAI_GUI') == '1'
