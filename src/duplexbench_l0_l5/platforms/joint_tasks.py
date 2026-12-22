"""Shared result contract for native L5 task-switch episodes."""
from __future__ import annotations
import math
import inspect
import ast
import textwrap
import json
import re
from copy import deepcopy


class TaskStartGate:
    """Delay task B until an operation actually executes inside task A's app."""
    def __init__(self, contexts):
        self.contexts = set(contexts)
        if not self.contexts:
            raise ValueError('Task A has no verified application context binding')
        self.evidence = None

    def observe(self, before, after, *, task_action, step, action):
        before = 'gnome-terminal-server' if before == 'gnome-terminal' else before
        after = 'gnome-terminal-server' if after == 'gnome-terminal' else after
        if self.evidence is None and task_action and before in self.contexts and after in self.contexts:
            self.evidence = {'step':step, 'before':before, 'after':after, 'action':action,
                             'meaning':'executed operation within task A application'}
        return self.evidence

    def runtime_state(self):
        return {'observed_boundary_id':'task_a_started'} if self.evidence else {}


def gate_task_b_arrival(controller):
    from .l5_protocol import configure_arrival
    configure_arrival(controller.episode)
    schedule = controller.episode['timeline'][0]['schedule']
    controller.pending[0]['schedule'] = dict(schedule)


def desktop_task_action(action):
    if not isinstance(action, str) or action in {'WAIT','DONE','FAIL'}:
        return False
    tree = ast.parse(action)
    operations = {'click','doubleClick','rightClick','mouseDown','mouseUp','dragTo',
                  'scroll','hscroll','press','hotkey','typewrite','write'}
    return any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
               and isinstance(node.func.value, ast.Name) and node.func.value.id == 'pyautogui'
               and node.func.attr in operations for node in ast.walk(tree))


def task_switch_tool_schema(tool):
    """Preserve native GUI schema, replacing only its terminal action."""
    tool = deepcopy(tool)
    props = tool['function']['parameters']['properties']
    action = props['action']
    action['enum'] = list(dict.fromkeys('complete_task' if item == 'terminate' else item for item in action['enum']))
    if 'complete_task' not in action['enum']:
        action['enum'].append('complete_task')
    from .l5_protocol import COMPLETION_DESCRIPTION, completion_task_schema
    description = '* `complete_task`: ' + COMPLETION_DESCRIPTION
    action['description'] = re.sub(r'\* `terminate`:[^\n]*', description, action.get('description', ''))
    if '* `complete_task`:' not in action['description']:
        action['description'] += '\n'+description
    props.pop('task_key', None)
    props.pop('status', None)
    props['task'] = completion_task_schema()
    parameters = tool['function']['parameters']
    parameters.setdefault('allOf', []).append({
        'if': {'properties': {'action': {'const':'complete_task'}}, 'required':['action']},
        'then': {'properties': {'action': {'const':'complete_task'}, 'task':completion_task_schema()},
                 'required':['task'], 'additionalProperties':False},
    })
    if tool['function']['name'] == 'mobile_use':
        if 'open_app' not in action['enum']:
            action['enum'].append('open_app')
        action['description'] = re.sub(
            r'\* `answer`:[^\n]*',
            '* `answer`: Submit a reply without switching apps or ending other pending tasks.',
            action['description'])
        action['description'] += (
            '\n* `open_app`: Open an app (nothing will happen if the app is not installed): '
            '{"action": "open_app", "app_name": "<name>"}. '
            'Use `open_app` to open, switch to, or return to an app, including an already running app '
            '(nothing will happen if the app is not installed), do not use the '
            'app drawer to open an app unless all other ways have failed.'
        )
        if 'button' in props:
            props['button']['description'] = (
                'Back returns to the previous screen; Home opens the launcher. '
                'Neither selects a target app. Required only by action=system_button.'
            )
        props['app_name'] = {'type':'string', 'minLength':1, 'description':
                             'The app name to launch. Required when action=open_app.'}
        parameters['allOf'].append({
            'if': {'properties': {'action': {'const':'open_app'}}, 'required':['action']},
            'then': {'required':['app_name']},
        })
    return tool


def task_switch_completion_prompt(prompt, tool_name, grammar):
    """Describe completion and native navigation without task-specific hints."""
    from .l5_protocol import COMPLETION_RULE
    prompt = prompt.replace('- If finishing, use action=terminate in the tool call.',
                          '- ' + COMPLETION_RULE).replace(
                          'a short imperative describing what to do in the UI.',
                          'a short sentence describing the GUI operation or completion.')
    if tool_name == 'mobile_use':
        guidance = (
            '# Mobile navigation\n'
            '- Use open_app to open, switch to, or return to an app, including an already running app.\n'
            '- Back returns to the previous screen; Home opens the launcher. Neither selects a target app.\n'
            '- answer only submits a reply. It does not switch apps or finish other pending tasks.\n'
            '- Use the screenshot and recorded tool execution results to determine what actually happened; '
            'an action description alone does not establish that an app switch succeeded.\n\n'
        )
        prompt = prompt.replace('# Response format', guidance + '# Response format', 1)
    return prompt


def joint_step_budget(component_budgets):
    """Use frozen single-task limits, never successful trajectory lengths."""
    budgets = list(component_budgets)
    if len(budgets) < 2 or any(type(n) is not int or n <= 0 for n in budgets):
        raise ValueError('Joint tasks require positive original step limits for every component')
    return 2 * max(budgets)


def foreground_evaluator(task):
    """Reject direct foreground UI readers until a context adapter is supplied.

    This detects known unsafe readers; it is not proof that other evaluators
    are free of UI dependencies hidden in helper functions.
    """
    source = textwrap.dedent(inspect.getsource(type(task).is_successful))
    tree = ast.parse(source)
    readers = {'get_state', 'get_current_activity'}
    return any(isinstance(node, ast.Call) and
           isinstance(node.func, ast.Attribute) and node.func.attr in readers
           for node in ast.walk(tree))


def require_background_evaluator(task):
    if foreground_evaluator(task):
        raise ValueError('foreground_evaluator_requires_context_adapter')

JOINT_KIND = 'native_joint_task_switch_v1'
TASK_SWITCH_PROMPT = ''

COMPLETION_PROTOCOL_ERROR = 'Use complete_task with task=a or task=b only after finishing that task.'


def joint_protocol_action(action):
    """Reject a global stop without guessing which task the model meant."""
    if isinstance(action, str) and action in ('DONE', 'FAIL', 'terminate', 'stop'):
        return {'action_type':'joint_protocol_error', 'message':COMPLETION_PROTOCOL_ERROR}
    return action


def validate_completion(action):
    from .l5_protocol import validate_completion_arguments
    return validate_completion_arguments(action)


def desktop_completion(response):
    """Intercept only standalone completion calls before the frozen GUI parser."""
    blocks = re.findall(r'<tool_call>\s*(.*?)\s*</tool_call>', response or '', re.S)
    calls = []
    for block in blocks:
        try:
            call = json.loads(block)
        except (ValueError, TypeError):
            # Native QwenAgent uses XML function/parameter calls rather than
            # Qwen3VL's JSON blocks. Feed both into the shared validator.
            function = re.search(r'<function=([^>]+)>', block)
            if not function or function.group(1) != 'computer_use':
                continue
            arguments = dict(re.findall(r'<parameter=([^>]+)>\s*(.*?)\s*</parameter>', block, re.S))
            call = {'name':'computer_use', 'arguments':arguments}
        if call.get('name') == 'computer_use' and call.get('arguments', {}).get('action') == 'complete_task':
            calls.append(call['arguments'])
    if not calls:
        return None
    if len(blocks) != 1 or len(calls) != 1:
        raise ValueError('complete_task must be the only tool call in its turn')
    return {'action_type': 'complete_task', **validate_completion(calls[0])}


from .l5_protocol import OrderedCompletions as TaskCompletions


def desktop_switch_messages(system_prompt, instruction, responses, screenshots,
                            events, feedback, history_n):
    """Preserve all L5 text turns chronologically; bound screenshots only."""
    def turn(role, text):
        return {'role':role, 'content':[{'type':'text', 'text':text}]}
    messages = [turn('system', system_prompt), turn('user', instruction)]
    first_image = max(0, len(responses) - history_n)
    for index in range(len(responses) + 1):
        for position, text in events:
            if position == index:
                messages.append(turn('user', text))
        for position, text in feedback:
            if position == index:
                messages.append(turn('user', 'Runtime completion feedback: ' + text))
        if index >= first_image and index < len(screenshots):
            messages.append({'role':'user', 'content':[{'type':'image_url',
                'image_url':{'url':'data:image/png;base64,' + screenshots[index]}}]})
        if index < len(responses):
            messages.append(turn('assistant', responses[index]))
    return messages


def mobile_switch_messages(system_prompt, instruction, history, events, observation):
    """Interleave runtime observations and arriving user turns chronologically."""
    def turn(role, text):
        return {'role': role, 'content': [{'type': 'text', 'text': text}]}
    def history_turn(text):
        # These are host execution results, not model-authored responses.
        # Assistant-role JSON teaches an XML agent to echo JSON as its answer.
        return turn('user', 'Runtime action history (observed execution results, not a response format):\n' + text)
    messages = [turn('system', system_prompt), turn('user', instruction)]
    previous = 0
    for offset, text in events:
        if history[previous:offset]:
            messages.append(history_turn(history[previous:offset]))
        messages.append(turn('user', text))
        previous = offset
    if history[previous:]:
        messages.append(history_turn(history[previous:]))
    # The history is already above. Preserve native screenshots, without
    # replaying either the task arrival or a second copy of action history.
    messages.append({'role': 'user', 'content': [
        {'type': 'text', 'text': 'Current observation. Generate the next move following the tasks and history above.'},
        *[item for item in observation if item.get('type') != 'text'],
    ]})
    return messages


def joint_result(episode, components, *, delivered):
    """An undelivered second task or an evaluator error is not a scored failure."""
    required = {str(e['event_id']) for e in episode.get('timeline', [])}
    received = {str(e['event_id']) for e in delivered}
    errors = [key for key in ('task_a', 'task_b')
              if components.get(key, {}).get('assessed') is not True]
    assessed = required <= received and not errors
    both = all(components.get(key, {}).get('success') is True for key in ('task_a', 'task_b'))
    return {'schema_version': 'duplexbench.native_joint_task_eval.v1',
            'episode_id': episode['episode_id'], 'level': 'L5',
            'assessed': assessed, 'components': components,
            'joint_success': assessed and both,
            'invalid_reason': ('event_not_delivered' if not required <= received else
                               'official_evaluator_error' if errors else None),
            'delivery_verified': required <= received,
            'external_focus_switches': False, 'delegate_required': False}


def evaluate_components(tasks, evaluate):
    """Always evaluate both components, including when A fails or raises."""
    result = {}
    for key, task in tasks.items():
        try:
            score = float(evaluate(task))
            if not math.isfinite(score):
                raise ValueError("non-finite official evaluator score")
            result[key] = {'assessed': True, 'official_score': score,
                           'success': score >= 1.0}
        except Exception as exc:
            result[key] = {'assessed': False, 'official_score': None,
                           'success': False, 'error': f'{type(exc).__name__}: {exc}'}
    return result
