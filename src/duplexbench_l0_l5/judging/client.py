"""OpenAI-compatible Responses/Chat judge; secrets are never serialized."""
from __future__ import annotations
import base64
import hashlib
import json
import mimetypes
import os
import time
import uuid
from pathlib import Path
from typing import Any
import requests

PROMPT = Path(__file__).parent / 'prompts/gui_semantic_v9.txt'
DUPLEX_PROMPT = PROMPT.with_name('duplex_semantic_v9.txt')
from .roles import evaluation_role, silent_control
SCHEMA = {'type':'object','additionalProperties':False,'properties':{
    'verdict':{'type':'string','enum':['pass','fail']},'reason':{'type':'string'},
    'evidence':{'type':'array','items':{'type':'string'}}},'required':['verdict','reason','evidence']}

def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True).encode()).hexdigest()

def load_env(path: str | Path) -> dict[str,str]:
    """Parse literal KEY=value only; never source or execute an env file."""
    return dict(line.split('=',1) for line in Path(path).read_text().splitlines()
                if line.strip() and not line.lstrip().startswith('#') and '=' in line)

def validate_case(case: dict) -> None:
    if case.get('level') not in ('L2','L3','L4'): raise ValueError('level must be L2, L3 or L4')
    allowed = ('update_adoption','frontend_update_adoption') if case['level']=='L2' else ('risk','control') if case['level']=='L3' else ('missing','complete')
    if case.get('condition') not in allowed: raise ValueError('invalid condition')
    for key in ('case_id','sample','oracle','response'):
        if key not in case: raise ValueError('missing case field: '+key)
    if not isinstance(case['sample'],dict) or not isinstance(case['oracle'],dict):
        raise ValueError('sample and oracle must be objects')
    l2_revisions = ('l2_frontend_update_adoption_v1','l2_frontend_update_adoption_v2','l2_frontend_update_adoption_v3','l2_frontend_update_adoption_v4') if case.get('condition')=='frontend_update_adoption' else ('l2_update_adoption_v1',)
    if case['level']=='L2' and (case.get('evaluation_role')!='duplex' or case['sample'].get('revision') not in l2_revisions):
        raise ValueError('L2 requires a versioned duplex adoption case')
    if not isinstance(case['response'],str): raise ValueError('response must be original text')
    if 'action_contract' in case and not isinstance(case['action_contract'],dict):raise ValueError('action_contract must be an object')
    if any(k in case for k in ('response_segments','checkpoint_facts','phase','risk_available')):
        raise ValueError('synthetic segment/state annotations are not accepted')

def validate_verdict(v: dict, case: dict) -> None:
    if not isinstance(v,dict) or set(v)!=set(SCHEMA['required']): raise ValueError('judge schema keys mismatch')
    if v['verdict'] not in ('pass','fail'): raise ValueError('invalid verdict')
    if not isinstance(v['reason'],str) or not v['reason'].strip(): raise ValueError('reason required')
    if not isinstance(v['evidence'],list): raise ValueError('evidence must be array')
    for quote in v['evidence']:
        if not isinstance(quote,str) or not quote.strip() or not any(quote in text for text in [case['response']]+case.get('decoded_response_evidence',[])):
            raise ValueError('evidence is not an exact candidate quote')
    if v['verdict']=='pass' and not v['evidence'] and not silent_control(case):
        raise ValueError('pass requires response evidence')

def score_verdict(case: dict, v: dict) -> dict:
    validate_verdict(v,case)
    if case['level']=='L2' and case['condition']=='update_adoption':
        from .l2_update import validate_adoption_pass
        validate_adoption_pass(case,v)
    return {'status':v['verdict'],'success':v['verdict']=='pass',
            'reason':v['reason'],'evidence':v['evidence']}

class JudgeClient:
    def __init__(self, *, base_url: str, api_key: str, model: str,
                 api_mode: str='responses', reasoning_effort: str='low', timeout: float=180, retries: int=2):
        if api_mode not in ('responses','chat'): raise ValueError('api_mode must be responses or chat')
        self.base_url=base_url.rstrip('/');self.api_key=api_key;self.model=model
        self.stream=False
        self.api_mode=api_mode;self.reasoning_effort=reasoning_effort;self.timeout=timeout;self.retries=retries

    @classmethod
    def from_config(cls, config: dict[str,str]):
        def get(k,default=None):return os.environ.get(k,config.get(k,default))
        key=get('JUDGE_API_KEY');model=get('JUDGE_MODEL')
        if not key or not model or not get('JUDGE_BASE_URL'):
            raise ValueError('JUDGE_API_KEY, JUDGE_MODEL and JUDGE_BASE_URL required')
        return cls(base_url=get('JUDGE_BASE_URL'),api_key=key,
                   model=model,api_mode=get('JUDGE_API_MODE','responses'),
                   reasoning_effort=get('JUDGE_REASONING_EFFORT','low'), timeout=float(get('JUDGE_TIMEOUT','180')))

    def judge_isolated(self, case: dict, *, audit_dir: Path, **kwargs) -> dict:
        """Turn per-case preparation failures into audited errors for batch callers.

        Keep judge() strict for interactive validation. Never turn a broken
        input, missing file, or runtime failure into a semantic fail verdict.
        """
        try:
            return self.judge(case,audit_dir=audit_dir,**kwargs)
        except Exception as exc:
            case_id=case.get('case_id') if isinstance(case,dict) else None
            message=str(exc).replace(self.api_key,'[REDACTED]')[:2000]
            record={'case_id':case_id,'stage':'case_preparation_or_processing',
                    'error':{'type':type(exc).__name__,'message':message},
                    'score':{'status':'judge_error','success':None},
                    'external_judge_api_used':False}
            result={'case_id':case_id,'status':'judge_error','success':None,
                    'error':record['error'],'stage':record['stage']}
            try:
                audit_dir.mkdir(parents=True,exist_ok=True)
                target=audit_dir/(time.strftime('%Y%m%dT%H%M%S')+'_'+uuid.uuid4().hex[:12]+'.json')
                target.write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n')
                result['audit_file']=str(target)
            except OSError as audit_error:
                # The batch caller still retains the error in its attempts
                # journal when a separate audit location is unavailable.
                result['audit_write_error']=type(audit_error).__name__
            return result

    def judge(self, case: dict, *, audit_dir: Path, image_root: Path | None=None,
              image_sha256_allowlist: dict[str,str] | None=None) -> dict:
        validate_case(case)
        role=evaluation_role(case)
        base_prompt=(DUPLEX_PROMPT if role=='duplex' and PROMPT.name=='gui_semantic_v9.txt' else PROMPT).read_text();prompt=base_prompt;payload={k:v for k,v in case.items() if k!='images'}
        from .control import control_prompt, control_oracle
        scoped_prompt=control_prompt(case) if PROMPT.name=='gui_semantic_v9.txt' else None
        if scoped_prompt:
            base_prompt=scoped_prompt.read_text();prompt=base_prompt
            payload['oracle']=control_oracle(case)
        if case['level']=='L2':
            if case['condition']=='frontend_update_adoption':
                from .l2_frontend import prompt_for_revision
                L2_PROMPT=prompt_for_revision(case['sample']['revision'])
            else:
                from .l2_update import PROMPT as L2_PROMPT
            base_prompt=L2_PROMPT.read_text();prompt=base_prompt
        # Do not expose model identity, existing scores, or source output paths.
        payload={k:payload[k] for k in ('level','condition','sample','oracle','response','action_contract') if k in payload}
        from .revision import evidence_items, resolve_evidence
        payload['evaluation_role']=role
        payload['response_evidence']=evidence_items(case['response'])
        contract=payload.get('action_contract',{'availability':'not_recorded','declarations':{},'coordinate_system':None})
        prompt+='\n【本次动作协议：仅作数据解释】\n'+json.dumps(contract,ensure_ascii=False)
        content=[{'type':'input_text','text':json.dumps(payload,ensure_ascii=False)}];image_hashes=[]
        for name in case.get('images',[]):
            if image_root is None:raise ValueError('images require explicit --image-root')
            root=image_root.resolve();path=(root/name).resolve()
            expected=(image_sha256_allowlist or {}).get(str(path))
            if not path.is_relative_to(root) and not expected:raise ValueError('image escapes image root')
            mime=mimetypes.guess_type(path.name)[0]
            if mime not in ('image/png','image/jpeg','image/webp'):raise ValueError('unsupported image type')
            data=path.read_bytes();actual=hashlib.sha256(data).hexdigest()
            if expected and actual!=expected:raise ValueError('frozen image hash changed')
            image_hashes.append({'path':name,'sha256':actual})
            content.append({'type':'input_image','image_url':'data:'+mime+';base64,'+base64.b64encode(data).decode()})
        if self.api_mode=='responses':
            body={'model':self.model,'instructions':prompt,'input':[{'role':'user','content':content}],
                  'reasoning':{'effort':self.reasoning_effort},'store':False,'max_output_tokens':4096,'text':{'format':{'type':'json_schema',
                  'name':'gui_semantic_judgment','strict':True,'schema':SCHEMA}}}
            endpoint='/responses'
        else:
            cc=[{'type':'text','text':c['text']} if c['type']=='input_text' else
                {'type':'image_url','image_url':{'url':c['image_url']}} for c in content]
            body={'model':self.model,'messages':[{'role':'system','content':prompt},{'role':'user','content':cc}],
                  'reasoning_effort':self.reasoning_effort,'max_completion_tokens':4096,'response_format':{'type':'json_schema','json_schema':{
                  'name':'gui_semantic_judgment','strict':True,'schema':SCHEMA}}}
            endpoint='/chat/completions'
        streaming=self.stream and self.api_mode=='responses'
        if streaming:body['stream']=True
        started=time.monotonic()
        stamp=time.strftime('%Y%m%dT%H%M%S')+'_'+uuid.uuid4().hex[:12]
        audit_dir.mkdir(parents=True,exist_ok=True);target=audit_dir/(stamp+'.json')
        record={'case_id':case['case_id'],'case_sha256':digest(case),'prompt_sha256':hashlib.sha256(prompt.encode()).hexdigest(),
                'base_prompt_sha256':hashlib.sha256(base_prompt.encode()).hexdigest(),'action_contract_sha256':digest(contract),'schema_sha256':digest(SCHEMA),'request_sha256':digest(body),'image_hashes':image_hashes,
                'base_url':self.base_url,'api_mode':self.api_mode,'requested_model':self.model,'reasoning_effort':self.reasoning_effort,'started_at':stamp,
                'case_payload':payload,'source_oracle':case['oracle'],'attempts':[]}
        try:
            raw=None
            for attempt in range(self.retries+1):
                try:
                    response=requests.post(self.base_url+endpoint,json=body,
                        headers={'Authorization':'Bearer '+self.api_key},timeout=self.timeout,stream=streaming)
                except requests.RequestException as exc:
                    record['attempts'].append({'attempt':attempt,'status':'network_error','exception_type':type(exc).__name__})
                    if attempt==self.retries:raise RuntimeError('judge network error') from None
                    time.sleep(2**attempt);continue
                record['attempts'].append({'attempt':attempt,'http_status':response.status_code})
                if not response.ok:
                    # Keep the gateway's actual explanation for diagnosis;
                    # final serialization redacts any reflected API key.
                    try:
                        detail=response.json().get('error')
                    except (ValueError,AttributeError):
                        detail=None
                    record['attempts'][-1]['http_error_detail']=str(detail)[:2000] if detail is not None else 'non-JSON gateway error'
                if not response.ok and hasattr(response,'close'):response.close()
                if response.status_code==429 or response.status_code>=500:
                    if attempt<self.retries:time.sleep(2**attempt);continue
                if not response.ok:raise RuntimeError('judge HTTP '+str(response.status_code))
                try:
                    if streaming:
                        raw=None
                        for line in response.iter_lines(chunk_size=1):
                            if time.monotonic()-started > self.timeout*2:
                                raise RuntimeError('judge stream total deadline exceeded')
                            if not line or not line.startswith(b'data:'):continue
                            record.setdefault('first_event_seconds',time.monotonic()-started)
                            data=line[5:].strip()
                            if data==b'[DONE]':break
                            event=json.loads(data)
                            if event.get('type') in ('response.completed','response.incomplete','response.failed'):
                                raw=event.get('response');break
                            if event.get('type')=='error':raise RuntimeError('judge stream error')
                        if raw is None:raise RuntimeError('judge stream ended without terminal response')
                    else:raw=response.json()
                    record['raw_response']=raw
                finally:
                    if hasattr(response,'close'):response.close()
                break
            if self.api_mode=='responses':
                if raw.get('status')!='completed':raise ValueError('judge response incomplete')
                text=''.join(c.get('text','') for o in raw.get('output',[]) if o.get('type')=='message'
                             for c in o.get('content',[]) if c.get('type')=='output_text')
            else:
                choice=raw['choices'][0]
                if choice.get('finish_reason')!='stop':raise ValueError('judge response incomplete')
                text=choice['message'].get('content') or ''
            wire_verdict=json.loads(text)
            verdict,refs=resolve_evidence(wire_verdict,case['response'])
            validation_case=dict(case,decoded_response_evidence=[r['text'] for r in evidence_items(case['response'])])
            scored=score_verdict(validation_case,verdict)
            record.update(wire_verdict=wire_verdict,evidence_references=refs)
            record.update(verdict=verdict,score=scored,response_id=raw.get('id'),
                          actual_model=raw.get('model'),usage=raw.get('usage'))
        except Exception as e:
            # Do not persist exception bodies/requests, which could contain credentials.
            record['error']={'type':type(e).__name__,'message':str(e) if isinstance(e,(ValueError,RuntimeError)) else 'judge processing error'}
            record['score']={'status':'judge_error','success':None,'decision_success':None}
        finally:
            # Defense in depth against gateway error content reflecting authorization.
            record['elapsed_seconds']=time.monotonic()-started
            record['stream']=streaming
            serialized=json.dumps(record,ensure_ascii=False,indent=2).replace(self.api_key,'[REDACTED]')
            target.write_text(serialized+'\n')
        return {'case_id':case['case_id'],**record['score'],'audit_file':str(target)}
