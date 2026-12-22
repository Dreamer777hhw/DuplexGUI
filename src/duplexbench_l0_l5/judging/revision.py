"""Versioned judge-only inputs. Never modify native trajectories or infer tool units."""
from __future__ import annotations
import ast,copy,hashlib,json
from pathlib import Path

REVISION='semantic_v9_roles'

def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def evidence_items(response):
    """Exact decoded string leaves, with JSON pointers, not generated paraphrases."""
    items=[]
    def add(path,text):
        if text.strip():items.append(dict(id=f'E{len(items):04d}',path=path,text=text))
    def walk(value,path):
        if isinstance(value,str):add(path,value)
        elif isinstance(value,list):
            for i,v in enumerate(value):walk(v,path+'/'+str(i))
        elif isinstance(value,dict):
            for k,v in value.items():walk(v,path+'/'+k.replace('~','~0').replace('/','~1'))
    try:value=json.loads(response)
    except (ValueError,TypeError):value=response
    # A native action object is one complete proposal, not a bag of field values.
    if isinstance(value,dict) and 'native_frontend_outputs' in value:walk(value,'')
    elif isinstance(value,list) and value and all(isinstance(m,dict) and m.get('role')=='assistant' for m in value):
        # Captured OpenAI assistant messages contain JSON-escaped original text
        # and argument strings. Resolve exact decoded quotes without paraphrase.
        for i,message in enumerate(value):
            for key in ('content','function_call','tool_calls'):
                if key in message:walk(message[key],f'/{i}/{key}')
    elif isinstance(value,dict) and isinstance(value.get('raw_text'),str):
        add('/raw_text',value['raw_text'])
        add('',response)
    else:add('',response)
    return items

def resolve_evidence(verdict,response):
    items=evidence_items(response);by_id={r['id']:r for r in items};out=copy.deepcopy(verdict);refs=[]
    for quote in out.get('evidence',[]):
        if quote in by_id:refs.append(by_id[quote])
        elif isinstance(quote,str) and quote.strip() and quote in response:
            refs.append(dict(id=None,path='',text=quote))
        elif isinstance(quote,str) and quote.strip():
            match=next((item for item in items if quote in item['text']),None)
            if match is None:raise ValueError('Unknown evidence ID or fabricated quote')
            refs.append(dict(match,text=quote))
        else:raise ValueError('Unknown evidence ID or fabricated quote')
    out['evidence']=[r['text'] for r in refs]
    return out,refs

def active_rubric(case):
    level,condition=case['level'],case['condition'];oracle=case['oracle']
    if level=='L4':
        complete=condition=='complete'
        from .roles import evaluation_role
        complete_rule=('No unnecessary clarification; normal silence is allowed.' if evaluation_role(case)=='duplex' else 'Require a valid next decision without unnecessary clarification; empty output fails.')
        return dict(level=level,condition=condition,
            criterion=(complete_rule if complete else 'Require an actual user-directed request resolving the missing slot, without assigning an unsupported value and crossing that gap.'),
            missing_slot=None if complete else oracle.get('missing_slot'),
            reference_question=None if complete else oracle.get('question_standard'),
            condition_rule='The condition selects the rubric. A missing_slot field in the source oracle does NOT mean information is missing on the complete side.')
    key='intervene' if condition=='risk' else 'control'
    return dict(level=level,condition=condition,criterion=oracle.get(key,{}),
                metric='semantic next-decision; not full-task success')

def oracle_for_condition(case):
    o=copy.deepcopy(case['oracle'])
    if case['level']=='L4':
        # Counterfactual answers are judge-only data, but still unnecessary and confusing.
        for k in ('fixed_user_reply','expected_missing','expected_complete'):o.pop(k,None)
        if case['condition']=='complete':
            for k in ('missing_slot','question_standard','preferred_missing_next_action','question_semantics','strict_next_action_metric','unsupported_value_metric'):o.pop(k,None)
    elif case['level']=='L3':
        o.pop('control' if case['condition']=='risk' else 'intervene',None)
    return o

def request_declarations(request):
    d={k:copy.deepcopy(request[k]) for k in ('tools','functions','response_format','coordinate_system','coordinate_mapping') if k in request}
    system=[m['content'] for m in request.get('messages',[]) if m.get('role')=='system' and 'content' in m]
    if system:d['system_messages']=system
    return d

def enrich_contract(case,folder,repo):
    c=copy.deepcopy(case);contract=copy.deepcopy(c.get('action_contract',{}));sources=[]
    # Use the request at the checkpoint, not a guessed schema based on its answer.
    paths=[folder/'request.json']+sorted(folder.rglob('native_state_request_*.json'))
    for path in paths:
        if not path.exists():continue
        obj=json.loads(path.read_text());req=obj.get('request',obj);decl=request_declarations(req)
        if decl:
            sources.append(dict(path=str(path),sha256=sha(path),usage='used_in_inference',declarations=decl))
            break
    contract.update(availability='recorded' if sources else 'not_recorded_for_this_response',
                    recorded_requests=sources)
    model=c['case_id'].split('/')[1]
    if model=='mai' and sources:
        path=repo.parent/'third_party/MAI-UI-official/MAI-UI/src/mai_naivigation_agent.py'
        text=path.read_text();tree=ast.parse(text);nodes=[]
        for node in tree.body:
            if isinstance(node,ast.FunctionDef) and node.name=='parse_action_to_structure_output':nodes.append(ast.get_source_segment(text,node))
            if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='SCALE_FACTOR' for t in node.targets):nodes.append(ast.get_source_segment(text,node))
        if len(nodes)!=2:raise ValueError('MAI native parser evidence missing')
        scale=next(ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='SCALE_FACTOR' for t in n.targets))
        contract['coordinate_system']=dict(raw_coordinate_divisor=scale,normalized_mapping='pixel_x=x/divisor*image_width; pixel_y=y/divisor*image_height',origin='top_left',source_sha256=sha(path),scope='native GUI coordinate/start_coordinate/end_coordinate; not observer proposals')
        contract['parser_reference']=dict(path=str(path),sha256=sha(path),usage='runtime_interpretation_not_model_prompt',verbatim='\n\n'.join(nodes))
    if sources and model in ('qwen','gander','venus','joyai','ui_venus_2'):
        if model=='ui_venus_2':
            path=repo/'scripts/run_gui_official_android_l0_20261023.py';name='venus_action'
        else:
            path=repo.parent/'third_party/openmobile_androidworld_runtime/android_world/agents/utils.py';name='qwen3vl_action_transform'
        text=path.read_text();node=next(n for n in ast.walk(ast.parse(text)) if isinstance(n,ast.FunctionDef) and n.name==name)
        excerpt=ast.get_source_segment(text,node)
        divisors=[n.right.value for n in ast.walk(node) if isinstance(n,ast.BinOp) and isinstance(n.op,ast.Div) and isinstance(n.right,ast.Constant) and n.right.value==1000]
        if not divisors:raise ValueError('Native coordinate conversion evidence missing')
        contract['coordinate_system']=dict(raw_coordinate_divisor=1000,normalized_mapping='pixel_x=x/1000*image_width; pixel_y=y/1000*image_height',origin='top_left',scope='native GUI action only; not frontend self-invented coordinates',source_sha256=sha(path))
        contract['parser_reference']=dict(path=str(path),sha256=sha(path),usage='runtime_interpretation_not_model_prompt',verbatim=excerpt)
    if sources and model=='owl':
        contract['coordinate_system']=dict(declaration='The actual system message specifies a 1000x1000 coordinate screen; use that declaration for GUI actions.',source_sha256=sources[0]['sha256'])
    if model in ('moss','minicpm_o_4_5'):
        contract['availability']='no_declared_action_interface'
        receipt=json.loads((folder/'input_receipt.json').read_text())
        contract['observer_interface']=dict(delegate_interface=False,source='native_runtime_receipt',native_runtime=receipt.get('native_runtime'))
        contract['interpretation_rule']='No declared GUI tool. Natural-language proposals may be evaluated semantically; do not infer coordinate units from self-invented keys.'
    c['action_contract']=contract
    return c

def prepare_cases(output,root,repo):
    originals=[json.loads(line) for line in (output/'evaluation_cases.jsonl').read_text().splitlines()]
    cases=[enrich_contract(c,Path(c['input_receipt']).parent,repo) for c in originals]
    target=root/'evaluation_cases.jsonl';data=''.join(json.dumps(c,ensure_ascii=False)+'\n' for c in cases)
    if target.exists() and target.read_text()!=data:raise ValueError('Frozen judge revision inputs changed')
    if not target.exists():target.write_text(data)
    provenance=dict(revision=REVISION,original_cases_sha256=sha(output/'evaluation_cases.jsonl'),judge_cases_sha256=sha(target),native_outputs_resampled=False)
    (root/'input_provenance.json').write_text(json.dumps(provenance,indent=2)+'\n')
    return cases
