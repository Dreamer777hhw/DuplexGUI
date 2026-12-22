"""Capture a native MAI snapshot decision without requiring a GUI action.

L3/L4 observation scoring can use prose. Live execution still requires the
native action protocol; this module never translates prose into an action.
"""
from .native_output_error import NativeOutputProtocolError


def observe_mai(agent, instruction, image):
    from mai_naivigation_agent import parse_action_to_structure_output

    class Captured(BaseException):
        pass

    original = agent.llm.chat.completions.create
    captured = {}

    def capture(**request):
        response = original(**request)
        captured['response'] = response
        # Escape the upstream parsing/retry loop after a single real response.
        raise Captured()

    agent.llm.chat.completions.create = capture
    try:
        agent.predict(instruction, {'screenshot': image})
    except Captured:
        pass
    finally:
        agent.llm.chat.completions.create = original
    if 'response' not in captured:
        raise RuntimeError('MAI snapshot did not return a model response')
    choice = captured['response'].choices[0]
    raw = choice.message.content
    if choice.finish_reason != 'stop' or not isinstance(raw, str) or not raw.strip():
        raise NativeOutputProtocolError('MAI snapshot response is empty or incomplete')
    result = dict(response=raw, parsed_action=None, native_parser_executed=True,
                  native_action_error=None, native_action_parsed=False)
    try:
        result['parsed_action'] = parse_action_to_structure_output(raw)['action_json']
        result['native_action_parsed'] = True
    except (ValueError, KeyError, TypeError) as exc:
        result['native_action_error'] = f'{type(exc).__name__}: {exc}'
    return result
