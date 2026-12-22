"""Native GNOME global notification and per-application sound fields."""
import ast,json,re
ROOT='org.gnome.desktop.notifications';APP='org.gnome.desktop.notifications.application'
def decode_variant(raw):
 raw=raw.strip()
 if raw in {'true','false'}:return raw=='true'
 raw=re.sub(r'^@[a-z]+\s+','',raw)
 try:return ast.literal_eval(raw)
 except (ValueError,SyntaxError):raise ValueError('unsupported native GVariant '+raw)
def read_notifications(env):
 code="""import subprocess,json,ast
root='org.gnome.desktop.notifications';app='org.gnome.desktop.notifications.application'
def read(schema):
 return {key:subprocess.check_output(['gsettings','get',schema,key],text=True).strip() for key in subprocess.check_output(['gsettings','list-keys',schema],text=True).splitlines()}
global_values=read(root);raw=global_values['application-children'];children=ast.literal_eval(raw.removeprefix('@as '));applications={}
for child in children:
 if not child or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789-' for c in child):raise ValueError('invalid native application path')
 applications[child]=read(app+':/org/gnome/desktop/notifications/application/'+child+'/')
print(json.dumps({'global':global_values,'applications':applications}))
"""
 response=env.controller.execute_python_command(code)
 if not response or response.get('returncode',0)!=0:raise ValueError('native notification reader failed')
 raw=json.loads(response['output']);return {'global':{k:decode_variant(v) for k,v in raw['global'].items()},'applications':{app:{k:decode_variant(v) for k,v in values.items()} for app,values in raw['applications'].items()}}
def evaluate_notifications(baseline,final):
 from copy import deepcopy
 try:
  for state in [baseline,final]:
   if type(state['global']['show-banners']) is not bool or not isinstance(state['applications'],dict):raise ValueError('native global notifications missing')
   if set(state['global']['application-children'])!=set(state['applications']):raise ValueError('native application registry and readings disagree')
   if not all(type(v['enable-sound-alerts']) is bool for v in state['applications'].values()):raise ValueError('native per-application sound field missing')
  if not baseline['global']['show-banners'] and all(not v['enable-sound-alerts'] for v in baseline['applications'].values()):return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
  checks={'global_do_not_disturb':final['global']['show-banners'] is False,'registered_application_sounds_disabled':all(v['enable-sound-alerts'] is False for v in final['applications'].values())}
  b,f=deepcopy(baseline),deepcopy(final)
  for state in [b,f]:
   state['global'].pop('show-banners')
   for values in state['applications'].values():values.pop('enable-sound-alerts')
  checks['other_notification_fields_and_registry_preserved']=b==f
  return {'assessed':True,'passed':all(checks.values()),'checks':checks,'registered_application_count':len(baseline['applications'])}
 except (KeyError,TypeError,ValueError) as exc:return {'assessed':False,'passed':False,'reason':str(exc)}
