"""Text-event transport for stateful OpenAI-compatible native GUI policies.

Native policies rebuild or trim their own histories. Keep received user updates
in a separate ordered context and attach them to each subsequent request. This
does not reset the policy, replace its prompt, or interpret the event's intent.
"""
from copy import deepcopy
import json
from pathlib import Path
import time
import hashlib
import os


class NativeRequestEvents:
    def __init__(self, output, *, chronological=False, initial_task_before_events=False,
                 interaction_prompt=None):
        self.output = Path(output)
        self.events = []
        self.accepted = set()
        self.requests = 0
        self.last_response_received = False
        self._client = None
        self._original = None
        self.chronological = chronological
        self._anchors = {}
        self.initial_task_before_events = initial_task_before_events
        self._initial_task_split = False
        self.interaction_prompt = interaction_prompt

    @staticmethod
    def _text(message):
        content=message.get('content','')
        if isinstance(content,str):return content
        return '\n'.join(part.get('text','') for part in content or [] if isinstance(part,dict))

    def _event_messages(self, original):
        messages=deepcopy(original)
        self._initial_task_split = False
        # A controlled start reaches an event before the native agent's first
        # response. Owl puts its original task and current screenshot in one
        # message. Keep that task *before* the newly arrived event; splitting
        # the content preserves every native block, prompt and policy history.
        if (self.initial_task_before_events and self.events and messages
                and not any(m.get('role')=='assistant' for m in messages)
                and messages[-1].get('role')=='user'):
            content=messages[-1].get('content')
            if isinstance(content,list):
                split=next((i for i,p in enumerate(content) if p.get('type')=='image_url'),0)
                if split and all(p.get('type')=='text' for p in content[:split]):
                    message=messages[-1]
                    messages[-1:]=[{**message,'content':content[:split]},
                                   {**message,'content':content[split:]}]
                    self._initial_task_split = True
        groups={};placements=[]
        latest=len(messages)-1 if messages and messages[-1]['role']=='user' else len(messages)
        for event in self.events:
            key=event['event_id'];position=latest;mode='new_arrival';parts=[]
            if self.chronological and key in self.accepted:
                anchor=self._anchors.get(key)
                matches=[i for i,m in enumerate(messages) if m.get('role')=='assistant'
                         and anchor and self._text(m)==anchor['text']]
                if anchor and len(matches)>anchor['prior_occurrences']:
                    position=matches[anchor['prior_occurrences']];mode='anchored_history'
                else:
                    # The native agent may trim/reformat its history. Keep an
                    # explicitly dated historical event before retained actions,
                    # never reissue it as the newest user request.
                    position=next((i for i,m in enumerate(messages) if m.get('role')=='assistant'),latest)
                    mode='retained_history_context'
                parts.append(dict(role='user',content=(
                    'Historical user event '+key+', originally received after '
                    +str(event['completed_actions'])+' GUI actions. The following unchanged text '
                    'is prior context, not a newly arriving request.')))
            parts.append(dict(role='user',content=event['text']))
            groups.setdefault(position,[]).extend(parts)
            placements.append(dict(event_id=key,mode=mode,native_message_position=position))
        for position in sorted(groups,reverse=True):messages[position:position]=groups[position]
        return messages,placements

    def deliver(self, event, *, completed_actions):
        event_id = event.get('event_id')
        text = event.get('payload', {}).get('text', event.get('text'))
        if not event_id or not isinstance(text, str) or not text.strip():
            raise ValueError('event ID and unmodified user text are required')
        if event.get('modality', 'text') != 'text':
            raise ValueError('native text transport does not transcribe audio')
        if any(row['event_id'] == event_id for row in self.events):
            raise ValueError('event must not be delivered twice')
        if not isinstance(completed_actions, int) or isinstance(completed_actions, bool) or completed_actions < 0:
            raise ValueError('a nonnegative completed action count is required')
        self.events.append(dict(event_id=event_id, text=text, completed_actions=completed_actions))

    def bind(self, client):
        if self._client is not None:
            raise RuntimeError('event transport is already bound')
        self._client = client
        self._original = client.chat.completions.create
        client.chat.completions.create = self.create

    def create(self, **request):
        original_messages=request['messages']
        messages,placements=self._event_messages(original_messages)
        if self.interaction_prompt:
            system = next((m for m in messages if m.get('role') == 'system'), None)
            if system is None:
                messages.insert(0, dict(role='system', content=self.interaction_prompt))
            elif isinstance(system.get('content'), str):
                system['content'] += '\n\n' + self.interaction_prompt
            else:
                system['content'] = list(system.get('content') or []) + [
                    dict(type='text', text=self.interaction_prompt)]
        request = {**request, 'messages': messages}
        decode_mode = os.environ.get('DUPLEXBENCH_DECODE_MODE', 'greedy')
        if decode_mode not in {'greedy', 'sampling'}:
            raise ValueError('Invalid DUPLEXBENCH_DECODE_MODE')
        if decode_mode == 'greedy':
            request = {**request, 'temperature': 0.0, 'top_p': 1.0}
            extra = dict(request.get('extra_body') or {})
            extra.update(top_k=1)
            request['extra_body'] = extra
        index = self.requests
        self.requests += 1
        self.last_response_received = False
        receipt = dict(request_index=index, event_ids=[row['event_id'] for row in self.events],
                       decoding_mode=decode_mode,temperature=request.get('temperature'),
                       top_p=request.get('top_p'),top_k=(request.get('extra_body') or {}).get('top_k'),
                       user_updates=deepcopy(self.events), submitted_ns=time.monotonic_ns(),
                       response_received=False,event_context_mode='chronological' if self.chronological else 'latest_context',
                       initial_task_before_events=self.initial_task_before_events,
                       initial_task_split=self._initial_task_split,
                       event_placements=placements)
        if self.interaction_prompt:
            receipt['interaction_prompt'] = self.interaction_prompt
            receipt['interaction_prompt_sha256'] = hashlib.sha256(self.interaction_prompt.encode()).hexdigest()
        try:
            response = self._original(**request)
            self.last_response_received = True
            if callable(getattr(response, 'model_dump_json', None)):
                self.output.mkdir(parents=True, exist_ok=True)
                (self.output / f'native_response_{index:04d}.json').write_text(response.model_dump_json(indent=2))
            receipt['response_received'] = True
            receipt['newly_accepted_event_ids'] = [r['event_id'] for r in self.events if r['event_id'] not in self.accepted]
            if self.chronological:
                choices=getattr(response,'choices',[])
                text=self._text({'content':choices[0].message.content}) if choices else ''
                if text:
                    anchor=dict(text=text,prior_occurrences=sum(
                        m.get('role')=='assistant' and self._text(m)==text for m in original_messages))
                    for key in receipt['newly_accepted_event_ids']:self._anchors[key]=anchor
            self.accepted.update(receipt['newly_accepted_event_ids'])
            return response
        except Exception as exc:
            receipt['error'] = f'{type(exc).__name__}: {exc}'
            raise
        finally:
            self.output.mkdir(parents=True, exist_ok=True)
            with (self.output / 'model_input_receipts.jsonl').open('a') as log:
                log.write(json.dumps(receipt, ensure_ascii=False) + '\n')

    def close(self):
        if self._client is not None:
            self._client.chat.completions.create = self._original
            self._client = None
