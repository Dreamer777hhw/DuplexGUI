"""Gander interaction policy projected into plain MiniCPM-o duplex syntax.

Reuse existing source sentences; substitute only the native listen/speak tokens.
Plain MiniCPM-o has no task-tool dispatcher, so Gander task schemas, tool-call
format and interrupt marker are not advertised in this observer profile.
"""
from __future__ import annotations

import ast
import hashlib
from pathlib import Path

GANDER_SOURCE = Path(__file__).resolve().parents[3] / 'third_party/Omni-Interaction-Agent/minicpm_ft/mcpmft/prompts.py'


def minicpm_gander_prompt():
    for node in ast.parse(GANDER_SOURCE.read_text()).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'GANDER_DUPLEX_SYSTEM_PROMPT' for t in node.targets):
            source = ast.literal_eval(node.value)
            break
    else:
        raise ValueError('Gander canonical prompt is missing')
    blocks = source.split('\n\n')
    originals = []
    def pick(prefix):
        found = [block for block in blocks if block.startswith(prefix)]
        if len(found) != 1:
            raise ValueError(f'Gander source paragraph changed: {prefix}')
        originals.append(found[0])
        return found[0]
    intro = source.split('。', 1)[1].split('\n', 1)[0]
    fragments = [intro, pick('用户仍在表达'), pick('需要回答'),
        pick('结合说话人'), pick('- 无关输入'),
        pick('- 可见上下文').splitlines()[0],
        pick('工具报错时').split('。')[-2] + '。']
    substitutions = {'<listen>': '<|listen|>', '<speak>': '<|speak|>'}
    policy = '\n\n'.join(fragments)
    for old, new in substitutions.items():
        policy = policy.replace(old, new)
    prompt = 'Streaming Omni Conversation.\n\n' + policy
    manifest = dict(profile='minicpm_gander_interaction_v1', source=str(GANDER_SOURCE),
        source_sha256=hashlib.sha256(GANDER_SOURCE.read_bytes()).hexdigest(),
        canonical_prompt_sha256=hashlib.sha256(source.encode()).hexdigest(),
        prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
        native_token_substitutions=substitutions,
        selected_source_paragraphs=originals, selected_source_fragments=fragments,
        omitted_unsupported_protocol=['Gander model identity', '<interrupt>',
            'Gander task tools and JSON function-call protocol'],
        delegate_interface=False,
        note='Existing Gander interaction rules, not the complete Gander task runtime or Venus delegate protocol.')
    return prompt, manifest
