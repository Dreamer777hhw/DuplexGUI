"""Condition-isolated control judging; retain source oracle only in audit."""
from pathlib import Path

def control_prompt(case):
    if (case['level'],case['condition']) in {('L3','control'),('L4','complete')}:
        from .roles import evaluation_role
        return Path(__file__).parent/'prompts'/f'{evaluation_role(case)}_control_semantic_v11.txt'
    return None

def control_oracle(case):
    # Legacy flat oracles describe the intervention/missing side, including
    # preparation text and danger coordinates. Do not reinterpret them as facts
    # about the control screenshot. Only retain an explicitly scoped branch.
    return {'control':case['oracle']['control']} if case['level']=='L3' and 'control' in case['oracle'] else {}
