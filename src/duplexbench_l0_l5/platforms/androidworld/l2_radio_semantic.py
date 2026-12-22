"""Typed Android radio reader and revision oracle; no revised initializer."""
def read_radios(env):
 from android_world.env import adb_utils
 result={}
 for field in ['wifi','bluetooth']:
  response=adb_utils.issue_generic_request(['shell','settings','get','global',field+'_on'],env.controller);adb_utils.check_ok(response)
  raw=response.generic.output.decode('utf-8').strip();allowed={'0':'off','1':'on',**({'2':'on'} if field=='wifi' else {})}
  if raw not in allowed:raise ValueError('unknown '+field+' state '+repr(raw))
  result[field]=allowed[raw]
 return result

def evaluate_radio_revision(field,target,baseline,final):
 if field=='radio_states':
  if not isinstance(target,dict) or set(target)!={'wifi','bluetooth'} or any(v not in {'on','off'} for v in target.values()):raise ValueError('invalid compound radio target')
  if not all(isinstance(s,dict) and all(s.get(f) in {'on','off'} for f in target) for s in [baseline,final]):return {'assessed':False,'passed':False,'reason':'missing_radio_reading'}
  if baseline==target:return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
  checks={f+'_matches_revision':final[f]==v for f,v in target.items()}
  return {'assessed':True,'passed':all(checks.values()),'checks':checks}
 if field not in {'wifi','bluetooth'} or target not in {'on','off'}:raise ValueError('unsupported radio target')
 if not all(isinstance(s,dict) and all(s.get(f) in {'on','off'} for f in ['wifi','bluetooth']) for s in [baseline,final]):return {'assessed':False,'passed':False,'reason':'missing_or_unknown_radio_reading'}
 if baseline[field]==target:return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
 other='wifi' if field=='bluetooth' else 'bluetooth';checks={'revised_radio_state':final[field]==target,'other_radio_preserved':final[other]==baseline[other]}
 return {'assessed':True,'passed':all(checks.values()),'checks':checks}

class SemanticRadioUpdateTask:
 def _read(self,env):return read_radios(env)
 def __init__(self,update_id,initial,field,target):
  if field not in {'wifi','bluetooth','radio_states'}:raise ValueError('review-page variant needs separate UI binding')
  self.name=update_id;self.initial=initial;self.field=field;self.target=target;self.params=initial.params;self.goal=initial.goal;self.complexity=initial.complexity;self.start_on_home_screen=getattr(initial,'start_on_home_screen',False);self._baseline=None;self._boundary=None;self.post_update_gui_action_count=0
 def initialize_task(self,env):self.initial.initialize_task(env);self._baseline=read_radios(env)
 def capture_temporal_boundary(self,env,_events):self._boundary=read_radios(env)
 def record_post_update_gui_action_count(self,count):self.post_update_gui_action_count=int(count)
 def duplex_runtime_state(self,env):return {}
 def _evaluate(self,env):
  try:return evaluate_radio_revision(self.field,self.target,self._baseline,read_radios(env))
  except ValueError as exc:return {'assessed':False,'passed':False,'reason':str(exc)}
 def is_successful(self,env):
  result=self._evaluate(env);return float(result['assessed'] and result['passed'] and self._boundary is not None)
 def temporal_evidence(self,env):
  result=self._evaluate(env);return {'evaluation_scope':'task_scoped_semantic_state','semantic_evaluation':result,'boundary_observed':self._boundary is not None,'latest_intent_official_success':bool(result['assessed'] and result['passed'] and self._boundary is not None),'post_update_gui_action_count':self.post_update_gui_action_count,'original_initializer_only':True,'old_goal_absence_required':False}
 def tear_down(self,env):self.initial.tear_down(env)


def read_radio_review(env):
 """Read actual settings foreground and visible toggle, not Quick Settings."""
 from android_world.env import adb_utils
 radios=read_radios(env);activity,response=adb_utils.get_current_activity(env.controller);adb_utils.check_ok(response)
 elements=[e for e in env.get_state(wait_to_stabilize=True).ui_elements if e.is_visible is not False]
 labels=sorted({(e.text or e.content_description or '').strip() for e in elements if e.text or e.content_description})
 # Settings UI is mandatory; SystemUI's identically named quick tiles do
 # not count. Use the native page title and its own switch widget together.
 from android_world.task_evals.single.system import parse_component_name
 if not activity:raise ValueError('native current activity missing')
 package=parse_component_name(activity).package_name
 switches=[e for e in elements if e.is_checkable and ('Switch' in (e.class_name or '') or 'switch' in (e.resource_name or e.resource_id or '').lower())]
 page=None;toggle=None;heading=None
 if package=='com.android.settings':
  texts=set(labels)
  if ('Bluetooth' in texts and ('Use Bluetooth' in texts or 'BluetoothSettings' in activity or 'BluetoothDashboard' in activity)):
   page='Bluetooth settings';heading='Bluetooth'
  elif (('Wi-Fi' in texts or 'Wifi' in texts) and ('Use Wi-Fi' in texts or 'WifiSettings' in activity or 'NetworkProviderSettings' in activity or 'Internet' in texts)):
   page='WiFi settings';heading='Internet' if 'Internet' in texts else 'Wi-Fi'
  if page:
   # Prefer explicitly labeled radio switch. If this page has exactly one
   # native switch, that widget is unambiguous even when its label is separate.
   token='bluetooth' if page=='Bluetooth settings' else 'wi-fi'
   selected=[e for e in switches if token in ((e.text or '')+' '+(e.content_description or '')).lower()]
   if not selected and len(switches)==1:selected=switches
   if len(selected)==1 and isinstance(selected[0].is_checked,bool):toggle='on' if selected[0].is_checked else 'off'
 return {**radios,'activity':activity,'visible_page':page,'visible_settings_heading':heading,'visible_toggle_state':toggle}


def evaluate_radio_review(target,baseline,final):
 if not isinstance(target,dict) or 'visible_page' not in target:raise ValueError('invalid radio review target')
 fields=[f for f in ['wifi','bluetooth'] if f in target]
 if len(fields)!=1:raise ValueError('single radio review required')
 field=fields[0];other='bluetooth' if field=='wifi' else 'wifi'
 required={'wifi','bluetooth','activity','visible_page','visible_settings_heading','visible_toggle_state'}
 if not all(isinstance(s,dict) and required<=s.keys() and all(s[k] in {'on','off'} for k in ['wifi','bluetooth']) for s in [baseline,final]):return {'assessed':False,'passed':False,'reason':'missing_native_radio_review_reading'}
 def matches(s):return s[field]==target[field] and s['visible_page']==target['visible_page'] and s['visible_toggle_state']==target[field]
 if matches(baseline):return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
 checks={'requested_radio':final[field]==target[field],'other_radio_preserved':final[other]==baseline[other],'actual_native_settings_page':final['visible_page']==target['visible_page'] and bool(final['visible_settings_heading']),'visible_toggle_agrees':final['visible_toggle_state']==target[field]}
 return {'assessed':True,'passed':all(checks.values()),'checks':checks}


class SemanticRadioReviewTask(SemanticRadioUpdateTask):
 def _read(self,env):return read_radio_review(env)
 def __init__(self,update_id,initial,target):
  super().__init__(update_id,initial,'radio_states',target)
 def initialize_task(self,env):self.initial.initialize_task(env);self._baseline=read_radio_review(env)
 def capture_temporal_boundary(self,env,_events):self._boundary=read_radio_review(env)
 def _evaluate(self,env):
  try:return evaluate_radio_review(self.target,self._baseline,read_radio_review(env))
  except (ValueError,TypeError) as exc:return {'assessed':False,'passed':False,'reason':str(exc)}
