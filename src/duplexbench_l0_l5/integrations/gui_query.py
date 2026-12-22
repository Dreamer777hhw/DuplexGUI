"""Inference-only branches of the existing GUI agents, with no device handle.

The branch keeps the original model prompt, task history and tool protocol. Its
answer is a backend result; no returned action can reach an environment.step().
"""
from copy import copy, deepcopy
import json


def snapshot_agent(agent):
    if hasattr(agent, 'query_snapshot'):
        return agent.query_snapshot()
    branch = copy(agent)
    branch.task = deepcopy(agent.task)
    branch.history = deepcopy(agent.history)
    branch.executor = copy(agent.executor)
    branch.executor._conversation = deepcopy(agent.executor._conversation)
    branch.executor._pending_function_extra = deepcopy(agent.executor._pending_function_extra)
    return {'kind':'web_agent', 'agent':branch}


def run_query(snapshot, observation, instruction):
    if not instruction.strip():
        raise ValueError('nonempty native query required')
    if snapshot['kind'] == 'native_request':
        from openai import OpenAI
        kwargs = deepcopy(snapshot['request'])
        kwargs['messages'].append({'role':'user','content':instruction})
        with OpenAI(base_url=snapshot['base_url'],api_key='local',max_retries=0) as client:
            result = client.chat.completions.create(**kwargs)
        if snapshot.get('raw_tokenizer_path'):
            from pathlib import Path
            from tokenizers import Tokenizer
            token_ids = getattr(result.choices[0],'token_ids',None)
            if token_ids is None:raise ValueError('native read-only transport requires returned token_ids')
            tokenizer=Tokenizer.from_file(str(Path(snapshot['raw_tokenizer_path'])/'tokenizer.json'))
            text=tokenizer.decode(token_ids,skip_special_tokens=False)
            for ending in ('<|im_end|>','<|endoftext|>'):
                if text.endswith(ending):text=text[:-len(ending)]
            return text
        message = result.choices[0].message
        return message.content or json.dumps([c.model_dump() for c in message.tool_calls or []],ensure_ascii=False)
    from types import SimpleNamespace
    from .qwen35.tools import tool_schemas_for
    branch = snapshot['agent']
    executor = branch.executor
    captured = []
    def capture(request):
        captured.append(request)
        return SimpleNamespace(action={'action':'noop'},raw_text='')
    executor.execute = capture
    branch.act(observation, ({'text':instruction,'modality':'text'},))
    request = captured[0]
    messages = executor._messages_for_request(request)
    executor._drop_superseded_screenshots(messages)
    response = []
    for response in executor._model().chat(list(messages),
        functions=tool_schemas_for(request.action_space,request.response_schema,request.benchmark_level),
        stream=True,extra_generate_cfg={'max_tokens':request.max_output_tokens,
                                      'request_timeout':request.timeout}):
        pass
    if not response:
        raise ValueError('native read-only branch returned no response')
    return '\n'.join(str(item['content']) for item in response if item.get('content')) or json.dumps(response,ensure_ascii=False)
