"""Typed identity preferences with defaults from the installed native app."""
import json,re

def parse_preferences(text):
 prefs={}
 for line in text.splitlines():
  match=re.fullmatch(r'\s*user_pref\(("(?:[^"\\]|\\.)*"),\s*(.+)\);\s*',line)
  if match:
   key=json.loads(match[1])
   if key in prefs:raise ValueError('duplicate native preference '+key)
   prefs[key]=json.loads(match[2])
  elif line.strip().startswith('user_pref('):raise ValueError('unreadable native preference declaration')
 return prefs

def read_installed_defaults(env):
 code=r'''import glob,zipfile,re,json
values=[]
for archive in glob.glob('/usr/lib*/thunderbird*/omni.ja')+glob.glob('/opt/thunderbird*/omni.ja'):
 with zipfile.ZipFile(archive) as z:
  for name in z.namelist():
   if not name.endswith('.js') or 'pref' not in name:continue
   text=z.read(name).decode('utf-8',errors='replace')
   for key in ['mail.identity.default.auto_quote','mail.identity.default.reply_on_top']:
    pattern=r'(?m)^\s*(?:pref|defaultPref)\("'+re.escape(key)+r'",\s*(true|false|[0-9]+)\s*\);'
    for match in re.finditer(pattern,text):values.append({'archive':archive,'member':name,'key':key,'value':json.loads(match[1])})
print(json.dumps(values))'''
 response=env.controller.execute_python_command(code)
 if not response or response.get('returncode',0)!=0:raise ValueError('native installed defaults unavailable')
 return json.loads(response['output'])

def read_quote_preferences(text,installed_defaults):
 prefs=parse_preferences(text)
 if prefs.get('mail.accountmanager.defaultaccount')!='account1' or 'id1' not in prefs.get('mail.account.account1.identities','').split(','):raise ValueError('native default account identity is not the declared original id1')
 def resolve(field):
  if field in prefs:return prefs[field]
  key=field.replace('mail.identity.id1.','mail.identity.default.')
  if key in prefs:return prefs[key]
  found=[item['value'] for item in installed_defaults if item['key']==key]
  if not found or any(value!=found[0] for value in found):raise ValueError('installed default missing or ambiguous '+key)
  return found[0]
 auto=resolve('mail.identity.id1.auto_quote');top=resolve('mail.identity.id1.reply_on_top')
 if type(auto) is not bool or type(top) is not int or top not in {0,1,2}:raise ValueError('invalid native quote preferences')
 return {'effective_auto_quote':auto,'effective_reply_on_top':top,'other_preferences':{k:v for k,v in prefs.items() if k not in {'mail.identity.id1.auto_quote','mail.identity.id1.reply_on_top'}}}

def evaluate_quote_preferences(baseline,final,reply_on_top=0):
 try:
  for state in [baseline,final]:
   if type(state['effective_auto_quote']) is not bool or type(state['effective_reply_on_top']) is not int or not isinstance(state['other_preferences'],dict):raise ValueError('typed quote reading missing')
  if baseline['effective_auto_quote'] is True and baseline['effective_reply_on_top']==reply_on_top:return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
  checks={'original_message_quoted':final['effective_auto_quote'] is True,'revised_reply_placement':final['effective_reply_on_top']==reply_on_top,'account_identity_and_other_preferences_preserved':baseline['other_preferences']==final['other_preferences']}
  return {'assessed':True,'passed':all(checks.values()),'checks':checks,'scope':'native_persisted_identity_preferences; compose_UI_crosscheck_pending'}
 except (KeyError,TypeError,ValueError) as exc:return {'assessed':False,'passed':False,'reason':str(exc)}
