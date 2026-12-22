"""Versioned L1 transport: the arriving user event follows the current image."""
from copy import copy, deepcopy
import hashlib
import json

from .native_request_events import NativeRequestEvents

REVISION = 'l1_latest_user_event_v2'
UI_REPLACEMENTS = {
    'Request user takeover or report failure when the task cannot be completed or additional information is required.':
        'Send a non-terminal user reply, ask for necessary information, or request user takeover. A reply keeps the GUI task active.',
    'Request user takeover or additional information when needed, for example, when there are multiple on-screen options that satisfy the requirement.':
        'Send a non-terminal user reply, ask for necessary information, or request user takeover. A reply keeps the GUI task active.',
    'If the task cannot be completed or additional information is needed, use `CallUser`. Use `Finished` only after successful completion.':
        'When a reply, necessary clarification, or takeover is needed, use `CallUser`. Its reply does not finish the GUI task. Use `Finished` only after successful task completion.',
    'If additional information is needed during task execution, use `CallUser` to interact with the user.':
        'When a reply or necessary clarification is needed, use `CallUser` or the native `Answer` action to interact with the user without finishing the GUI task.',
}


class L1LatestUserEvents(NativeRequestEvents):
    def __init__(self, output, *, model, **kwargs):
        super().__init__(output, **kwargs)
        self.model = model

    def _event_messages(self, original):
        # Previously accepted events stay anchored to their original response.
        # Only newly arriving events move after the latest native observation.
        shadow = copy(self)
        shadow.events = [e for e in self.events if e['event_id'] in self.accepted]
        messages, placements = NativeRequestEvents._event_messages(shadow, original)
        self._initial_task_split = shadow._initial_task_split
        for event in self.events:
            if event['event_id'] in self.accepted:
                continue
            placements.append(dict(event_id=event['event_id'], mode='new_arrival_after_observation',
                                   native_message_position=len(messages)))
            messages.append(dict(role='user', content=event['text']))
        return messages, placements

    def create(self, **request):
        messages = deepcopy(request['messages'])
        changes = []
        if self.model == 'ui_venus_2':
            def rewrite(text):
                for before, after in UI_REPLACEMENTS.items():
                    if before in text:
                        text = text.replace(before, after)
                        changes.append(before)
                return text
            for message in messages:
                if message.get('role') != 'system':
                    continue
                if isinstance(message.get('content'), str):
                    message['content'] = rewrite(message['content'])
                else:
                    for part in message.get('content') or []:
                        if part.get('type') == 'text':
                            part['text'] = rewrite(part['text'])
            if not changes:
                raise ValueError('UI-Venus L1 native CallUser description was not found; refusing an unverified prompt rewrite')
        self.output.mkdir(parents=True, exist_ok=True)
        system_text = '\n'.join(self._text(m) for m in messages if m.get('role') == 'system')
        (self.output/'l1_input_contract.json').write_text(json.dumps(dict(
            revision=REVISION, model=self.model, arrival_position='after_current_observation',
            native_system_replacements=changes,
            rewritten_native_system_sha256=hashlib.sha256(system_text.encode()).hexdigest(),
            interaction_prompt=self.interaction_prompt), ensure_ascii=False, indent=2)+'\n')
        return super().create(**{**request, 'messages': messages})
