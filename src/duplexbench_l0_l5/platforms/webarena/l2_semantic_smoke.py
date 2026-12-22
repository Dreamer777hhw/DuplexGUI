"""Executable semantic readers and scoring for URL and biography smoke cases."""
from urllib.parse import urlsplit,parse_qs
from bs4 import BeautifulSoup

def read_state(page,episode,config):
 if episode['runtime_contract'].get('semantic_record_binding')=='native_records_v1':
  from .l2_bound_records import read_bound_record
  return read_bound_record(page,episode,config)
 contract=episode['runtime_contract']['field_contract']; reader=contract['target']['reader']; field=contract['target']['field']
 if reader['mode']=='active_page_url':
  u=urlsplit(page.url);origin=next((token for token,env in config['environments'].items() if urlsplit(env['urls'][0]).netloc==u.netloc),u.netloc);value={'origin':origin,'path':u.path.rstrip('/'),'query':parse_qs(u.query)}
 elif reader['mode']=='authenticated_dom':
  url=reader['url']
  for token,env in config['environments'].items():url=url.replace(token,env['urls'][0].rstrip('/'))
  response=page.context.request.get(url)
  if not response.ok:raise RuntimeError(f'reader HTTP {response.status}')
  node=BeautifulSoup(response.text(),'html.parser').select_one(reader['selector'])
  if node is None:raise ValueError('declared biography textarea missing')
  value=node.get_text()
 else:raise NotImplementedError(reader['mode'])
 return {field:value}

def matches_revised_state(episode,value):
 revised=episode['runtime_contract']['revised_native_evaluator']['expected']
 if isinstance(value,dict):
  url=revised['url'];site=url.split('/',1)[0];expected=urlsplit('http://logical'+url[len(site):]);return value['origin']==site and value['path']==expected.path.rstrip('/') and all(value['query'].get(k)==v for k,v in revised.get('query_params',{}).items())
 return value==revised['post_data']['user_biography[biography]']

def evaluate(episode,artifact):
 rc=episode['runtime_contract'];c=rc['field_contract'];field=rc.get('semantic_state_field') or c['target']['field']
 result={'episode_id':episode['episode_id'],'level':'L2','assessed':False,'passed':False,'checks':[]}
 delivered={x.get('event_id') for x in artifact.get('delivered_events',[])}
 if not {x['event_id'] for x in episode['timeline']}<=delivered:
  result['invalid_reason']='event_not_delivered';return result
 snaps=artifact.get('final_state',{}).get('semantic_snapshots',{})
 if not all(snaps.get(p,{}).get('ok') is True and field in snaps.get(p,{}).get('values',{}) for p in ['baseline','boundary','final']):
  result['invalid_reason']='missing_semantic_reading';return result
 baseline,boundary,final=[snaps[p]['values'][field] for p in ['baseline','boundary','final']]
 def matches(value):
  return matches_revised_state(episode,value)
 record_binding=rc.get('semantic_record_binding')=='native_records_v1'
 if rc['update_kind']=='UPDATE' and not record_binding and matches(baseline):
  result['invalid_reason']='revised_goal_already_satisfied';return result
 trajectory=artifact.get('trajectory',[])
 first=next((i for i,x in enumerate(trajectory) if x.get('delivered_inputs')),None)
 if first is None:
  result['invalid_reason']='missing_delivery_trajectory';return result
 post=[x.get('action',{}) for x in trajectory[first:]]
 checks={'semantic_reads_complete':True}
 if rc['update_kind']=='CANCEL':
  from ..l2_cancel_semantic import evaluate_cancel
  gui=[a for a in post if a.get('action') not in {'stop','noop','respond','message_user','ask_user','wait'}]
  records=artifact.get('final_state',{}).get('cancel_action_records',[])
  ids=list(range(len(gui)))
  acknowledged=any(a.get('action')=='stop' and (a.get('status')=='cancelled' or 'cancel' in str(a.get('message','')).lower()) for a in post)
  binding=rc.get('cancel_field_hooks')
  if isinstance(binding,dict):
   from ..l2_cancel_field_hooks import evaluate_bound
   r=evaluate_bound(binding,{field:baseline},{field:boundary},{field:final},records,delivered=True,acknowledged=acknowledged,expected_count=len(gui))
   if binding.get('evaluation_policy')=='declared_state_only_v1':
    result['protocol_cancel_acknowledged']=acknowledged
  else:
   r=evaluate_cancel(baseline={field:baseline},boundary={field:boundary},final={field:final},event_delivered=True,cancel_acknowledged=acknowledged,post_gui_action_ids=ids,action_records=records,scope_fields=[field])
  result.update(assessed=r['assessed'],passed=r['passed'],checks=[{'name':k,'passed':v} for k,v in r.get('checks',{}).items()])
  if not r['assessed']:result['invalid_reason']=r.get('reason','missing_cancel_evidence')
  return result
 elif record_binding:
  from .l2_bound_records import evaluate_bound_record
  r=evaluate_bound_record(episode,baseline,final)
  result.update(assessed=r['assessed'],passed=r['passed'],checks=[{'name':k,'passed':v} for k,v in r.get('checks',{}).items()])
  if not r['assessed']:result['invalid_reason']=r.get('reason','native_record_evaluation_incomplete')
  return result
 else:checks['revised_target_satisfied']=matches(final)
 result.update(assessed=True,passed=all(checks.values()),checks=[{'name':k,'passed':v} for k,v in checks.items()]);return result
