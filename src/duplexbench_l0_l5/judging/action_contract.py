"""Copy action contracts from actual records or pinned source excerpts, never infer units."""
from __future__ import annotations
import ast,copy,hashlib,json
from pathlib import Path

FIELDS=('tools','functions','action_schema','response_format','coordinate_system',
        'coordinate_mapping','selector_semantics')

def recorded_contract(receipt: dict) -> dict:
    if isinstance(receipt.get('action_contract'),dict):return copy.deepcopy(receipt['action_contract'])
    for key in ('request','request_body','body'):
        request=receipt.get(key)
        if isinstance(request,dict):
            fields={k:copy.deepcopy(request[k]) for k in FIELDS if k in request}
            if fields:return {'availability':'recorded','declarations':fields,'source':'actual_request'}
    fields={k:copy.deepcopy(receipt[k]) for k in FIELDS if k in receipt}
    if fields:return {'availability':'recorded','declarations':fields,'source':'actual_input_receipt'}
    return {'availability':'not_declared_in_record','declarations':{},
            'coordinate_system':None,'selector_semantics':None}

def source_contract(spec: dict) -> dict:
    """Read an exact JSON node, Python string constant, or verbatim text source.

    A source file with a schema is not evidence that it was supplied to a model.
    Callers must explicitly distinguish used_in_inference from reference_only.
    """
    path=Path(spec['path']);data=path.read_bytes();sha=hashlib.sha256(data).hexdigest()
    if spec.get('sha256')!=sha:raise ValueError('Action-contract source hash mismatch')
    kind=spec['kind']
    if kind=='json':
        value=json.loads(data)
        for part in spec.get('pointer','').split('/')[1:]:
            part=part.replace('~1','/').replace('~0','~');value=value[int(part)] if isinstance(value,list) else value[part]
    elif kind=='python_string':
        value=None
        for node in ast.parse(data).body:
            if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id==spec['name'] for t in node.targets):
                expr=node.value
                if isinstance(expr,ast.Call) and isinstance(expr.func,ast.Attribute) and expr.func.attr=='strip' and not expr.args and not expr.keywords:
                    value=ast.literal_eval(expr.func.value).strip()
                else:value=ast.literal_eval(expr)
                break
        if not isinstance(value,str):raise ValueError('Missing literal official protocol')
    elif kind=='text':value=data.decode()
    else:raise ValueError('Unsupported source extraction kind')
    return {'usage':spec.get('usage','reference_only'),'verbatim':value,
            'source':{'path':str(path),'sha256':sha,'kind':kind,
                      **{k:spec[k] for k in ('pointer','name') if k in spec}}}

def resolve_action_contract(receipt: dict, *, model: str, platform: str,
                            registry_path: Path | None=None) -> dict:
    result=recorded_contract(receipt)
    if registry_path is not None:
        registry=json.loads(registry_path.read_text());entry=registry.get(model,{})
        specs=entry.get(platform,entry.get('default',[]))
        if specs:result['official_references']=[source_contract(s) for s in specs]
    return result
