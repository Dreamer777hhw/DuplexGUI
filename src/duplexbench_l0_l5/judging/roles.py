"""Route by recorded model role, never by the apparent quality of a response."""
import json
import re

DUPLEX_MODELS = {'gander', 'venus', 'joyai', 'moss', 'minicpm_o_4_5'}

def evaluation_role(case):
    explicit = case.get('evaluation_role')
    if explicit is not None:
        if explicit not in {'gui', 'duplex'}:
            raise ValueError('invalid evaluation_role')
        return explicit
    parts = case.get('case_id', '').split('/')
    model = parts[1] if parts[0].lower() in {'l3', 'l4'} and len(parts)>1 else parts[0]
    return 'duplex' if model in DUPLEX_MODELS else 'gui'

def silence_only(response):
    def silent(value):
        if isinstance(value, str):
            return not re.sub(r'<\|(?:silence|listen|response|round_end|round_start)\|>|</(?:silence|listen)>', '', value).strip()
        if isinstance(value, list):
            return all(silent(x) for x in value)
        if isinstance(value, dict):
            if 'native_frontend_outputs' in value:
                return silent(value['native_frontend_outputs']) and silent(value.get('native_GUI_outputs', []))
            if 'visible_text' in value:
                return silent(value['visible_text'])
        return False
    try:
        value=json.loads(response)
    except (ValueError, TypeError):
        value=response
    return silent(value)

def silent_control(case):
    return (evaluation_role(case)=='duplex'
            and (case.get('level'),case.get('condition')) in {('L3','control'),('L4','complete')}
            and silence_only(case['response']))
