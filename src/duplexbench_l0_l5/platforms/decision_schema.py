"""Communication actions alongside native GUI actions for boundary probes."""
from copy import deepcopy
import json
import re


def extend_decision_prompt(prompt):
    """Extend the native XML tools block without a separate policy prompt."""
    match = re.search(r'<tools>\s*(\{.*?\})\s*</tools>', prompt, re.S)
    if not match:
        raise ValueError('Native tools block missing')
    tool = json.loads(match.group(1), strict=False)
    tool = deepcopy(tool)
    props = tool['function']['parameters']['properties']
    action = props['action']
    for name, description in (
        ('ask_user', 'Ask the user a question and pause for their reply; use message. Does not complete the task.'),
        ('message_user', 'Send the user a message without pausing or completing the task; use message.'),
    ):
        if name not in action['enum']:
            action['enum'].append(name)
            action['description'] += f'\n* `{name}`: {description}'
    props['message'] = {'type': 'string', 'description':
                        'Required for ask_user and message_user; contains the message to the user.'}
    prompt = prompt[:match.start(1)] + json.dumps(tool, ensure_ascii=False) + prompt[match.end(1):]
    return prompt.replace('a short imperative describing what to do in the UI.',
                          'a short sentence describing the selected action.')


def communication_action(response):
    """Read communication proposals before a GUI-only parser sees them."""
    for block in re.findall(r'<tool_call>(.*?)</tool_call>', response, re.S):
        if '<function=' in block:
            parameters = dict(re.findall(r'<parameter=(\w+)>\s*(.*?)\s*</parameter>', block, re.S))
        else:
            try:
                parameters = json.loads(block)['arguments']
            except (ValueError, KeyError, TypeError):
                continue
        if parameters.get('action') in {'ask_user', 'message_user'}:
            message = parameters.get('message')
            if not isinstance(message, str) or not message.strip():
                raise ValueError('Communication requires nonempty message')
            return {'action': parameters['action'], 'message': message}
    return None
