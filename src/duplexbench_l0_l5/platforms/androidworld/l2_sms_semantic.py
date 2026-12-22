"""Native SMS provider identities, original recipient, and post-boundary rows."""
import re

def read_sms(env):
 from android_world.env import adb_utils
 response=adb_utils.issue_generic_request(['shell','content','query','--uri','content://sms','--projection','_id:type:date:address:body'],env.controller);adb_utils.check_ok(response)
 text=response.generic.output.decode('utf-8')
 if text.startswith('No result found.'):return []
 parts=re.split(r'(?:^|\n)Row: \d+ ',text);rows=[]
 if parts[0].strip() or len(parts)<2:raise ValueError('native SMS provider output unreadable')
 for part in parts[1:]:
  match=re.fullmatch(r'_id=(\d+), type=(\d+), date=(\d+), address=([^\n]*?), body=(.*)',part.removesuffix('\n'),re.S)
  if not match:raise ValueError('native SMS row fields missing or ambiguous')
  rows.append({'id':int(match[1]),'type':int(match[2]),'date':int(match[3]),'address':match[4],'body':match[5]})
 if len({r['id'] for r in rows})!=len(rows):raise ValueError('duplicate native SMS IDs')
 return sorted(rows,key=lambda r:r['id'])

def bind_sms(task,patch,baseline):
 recipient=task.params['number'];body=patch['revised_target']
 if patch.get('suffix'):
  original=[r for r in baseline if r['type']==2 and r['address']==recipient and r['body']==task.params['message']]
  if len(original)!=1:raise ValueError('original resent SMS identity missing or ambiguous')
  body=original[0]['body']+patch['suffix']
 return {'recipient':recipient,'body':body}

def evaluate_sms(binding,baseline,boundary,final):
 try:
  if not binding or not all(isinstance(s,list) for s in [baseline,boundary,final]):raise ValueError('SMS binding or reading missing')
  for state in [baseline,boundary,final]:
   if len({r['id'] for r in state})!=len(state):raise ValueError('duplicate native SMS IDs')
  old_ids={r['id'] for r in boundary};after=[r for r in final if r['id'] not in old_ids]
  desired=[r for r in after if r['type']==2 and r['address']==binding['recipient'] and r['body']==binding['body']]
  final_map={r['id']:r for r in final}
  checks={'one_revised_sent_row_after_update':len(desired)==1,'no_extra_post_update_SMS_rows':len(after)==1,'original_thread_messages_preserved':all(final_map.get(r['id'])==r for r in baseline)}
  return {'assessed':True,'passed':all(checks.values()),'checks':checks,'scope':'native_SMS_provider_rows'}
 except (KeyError,TypeError,ValueError) as exc:return {'assessed':False,'passed':False,'reason':str(exc)}
