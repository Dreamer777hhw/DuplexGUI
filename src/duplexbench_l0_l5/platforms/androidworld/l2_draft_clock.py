"""Original Contacts draft and DeskClock UI plus native preference state."""
import re,shlex
from xml.etree import ElementTree as ET
from .l2_objects_semantic import _adb,read_contacts
TASKS={'ContactsNewContactDraft','ClockStopWatchRunning','ClockStopWatchPausedVerify'}
def preferences(env,package):
 roots=[('/data/data/'+package+'/shared_prefs','')]
 if package=='com.google.android.deskclock':
  roots.append(('/data/user_de/0/'+package+'/shared_prefs','device_protected/'))
 result={}
 for root,prefix in roots:
  out=_adb(env,['sh','-c',shlex.quote('if test -d '+root+'; then find '+root+' -name "*.xml" -type f; fi')])
  for path in sorted(out.splitlines()):
   doc=ET.fromstring(_adb(env,['cat',path]));values={}
   for n in doc:
    key=n.get('name')
    if not key or key in values:raise ValueError('ambiguous native preference')
    values[key]={'type':n.tag,'value':sorted(x.text or '' for x in n) if n.tag=='set' else n.get('value',n.text or '')}
   result[prefix+path.removeprefix(root+'/')]=values
 return result

def paused_elapsed_from_preferences(prefs,paused):
 if not paused:return None
 values=prefs.get('device_protected/com.google.android.deskclock_preferences.xml',{})
 if 'sw_accum_time' not in values:return None
 state=values.get('sw_state',{})
 elapsed=values['sw_accum_time']
 if state.get('type')!='int' or state.get('value')!='2':
  raise ValueError('native stopwatch UI and persisted paused state disagree')
 if elapsed.get('type')!='long' or not re.fullmatch(r'\d+',str(elapsed.get('value',''))):
  raise ValueError('invalid native stopwatch accumulated milliseconds')
 return int(elapsed['value'])/1000

def read(initial,env):
 from android_world.env import adb_utils
 name=type(initial).__name__;elements=env.get_state().ui_elements;activity=adb_utils.get_current_activity(env.controller)[0]
 if name=='ContactsNewContactDraft':
  fields={}
  for hint,key in [('First name','first'),('Last name','last'),('Phone','phone')]:
   matches=[x for x in elements if x.hint_text==hint]
   if len(matches)>1:raise ValueError('ambiguous actual contact draft field '+hint)
   fields[key]=matches[0].text or '' if matches else None
  fields['draft_open']=all(fields[k] is not None for k in ['first','last','phone']) and 'contacts' in activity.lower()
  labels=[x.text for x in elements if x.content_description in {'Home Phone','Work Phone','Mobile Phone'}]
  if fields['draft_open'] and not labels:
   from android_world.task_evals.single.contacts import _find_phone_label_element
   phone=next(x for x in elements if x.hint_text=='Phone')
   labels=[label for label in ['Home','Work','Mobile'] if _find_phone_label_element(phone,label,elements)]
  if len(labels)>1:raise ValueError('ambiguous actual contact phone label')
  fields['phone_label']=labels[0] if labels else None
  permission_dump=_adb(env,['dumpsys','package','com.google.android.contacts'])
  fields.update(provider=read_contacts(env),permissions=sorted(set(re.findall(r'^\s*(android\.permission\.[^\n]*granted=[^\n]*)',permission_dump,re.M))))
  return fields
 from android_world.task_evals.single.clock import _is_stopwatch_running,_is_stopwatch_paused
 running=_is_stopwatch_running(elements,activity);paused=_is_stopwatch_paused(elements,activity)
 values=[];whole_seconds=False
 for x in elements:
  # Status-bar/home-screen clocks and lap rows are not stopwatch elapsed
  # time. Outside the native stopwatch screen only persisted state is read.
  resource=x.resource_name or ''
  if not (running or paused) or 'lap' in resource.lower():continue
  if resource and not resource.startswith('com.google.android.deskclock:'):continue
  text=x.text or ''
  if resource=='com.google.android.deskclock:id/stopwatch_time_text' and re.fullmatch(r'\d{2}',text):
   values.append((text,int(text)));whole_seconds=True
  m=re.fullmatch(r'(\d+):(\d{2})(?:[.:](\d{2}))?',text)
  if m:
   values.append((text,(int(m[1])*60+int(m[2])+int(m[3])/100) if '.' in text else (int(m[1])*3600+int(m[2])*60+int(m[3])) if m[3] else int(m[1])*60+int(m[2])))
   whole_seconds=whole_seconds or '.' not in text
  m=re.fullmatch(r'(\d+):(\d{2}):(\d{2})\.(\d{2})',text)
  if m:values.append((text,int(m[1])*3600+int(m[2])*60+int(m[3])+int(m[4])/100))
 prefs=preferences(env,'com.google.android.deskclock')
 precise=paused_elapsed_from_preferences(prefs,paused)
 if precise is not None:
  # Frozen native paused time, not wall-clock inference or rounded UI text.
  # Preserve and compare any visible timer to catch stale persisted state.
  if len(set(values))>1:raise ValueError('native stopwatch timer ambiguous')
  if values and not values[0][1]<=precise<values[0][1]+(1 if whole_seconds else .01)+1e-9:
   raise ValueError('native stopwatch UI and accumulated time disagree')
 elif (running or paused) and len(set(values))!=1:raise ValueError('native stopwatch timer ambiguous or unavailable')
 # Cleared original app can be outside the stopwatch. Its actual persisted
 # preferences are still captured; hiding an altered stopwatch is not rollback.
 return {'activity':activity,'running':running,'paused':paused,'timer':values[0][0] if values else None,'elapsed_seconds':precise if precise is not None else values[0][1] if values else None,'elapsed_resolution_seconds':.001 if precise is not None else 1 if whole_seconds else .01,'elapsed_source':'native_paused_accumulated_milliseconds' if precise is not None else 'native_ui','lap_rows':sorted((x.text or '',x.content_description or '') for x in elements if 'lap' in (x.resource_name or '').lower()),'native_preferences':prefs}

def evaluate(name,params,patch,b,f):
 try:
  if name=='ContactsNewContactDraft':
   p={**params,**patch['parameter_overlay']};checks={'original_provider_and_permissions_preserved':b['provider']==f['provider'] and b['permissions']==f['permissions'],'actual_unsaved_contact_fields':f['draft_open'] and all(f[k]==p[k] for k in ['first','last','phone_label']) and re.sub(r'\D','',f['phone'] or '')==re.sub(r'\D','',p['phone'])}
  else:
   seconds=f['elapsed_seconds'];bounds=patch.get('elapsed_seconds_range',[patch.get('elapsed_seconds_min',10),float('inf')]);checks={'native_stopwatch_paused':f['paused'] and not f['running'],'actual_elapsed_time':isinstance(seconds,(int,float)) and bounds[0]<=seconds<=bounds[1],'original_laps_preserved':b['lap_rows']==f['lap_rows']}
   if f.get('elapsed_resolution_seconds')==1 and isinstance(seconds,(int,float)):
    # The native accessibility node omits hundredths. Do not fabricate
    # precision or certify a tolerance that cuts through this whole second.
    contained=bounds[0]<=seconds and seconds+1<=bounds[1]
    disjoint=seconds>bounds[1] or seconds+1<=bounds[0]
    if checks['native_stopwatch_paused'] and not contained and not disjoint:
     return {'assessed':False,'passed':False,'reason':'native_stopwatch_precision_insufficient','elapsed_interval':[seconds,seconds+1]}
    checks['actual_elapsed_time']=contained
  return {'assessed':True,'passed':all(checks.values()),'checks':checks}
 except (KeyError,TypeError,ValueError) as exc:return {'assessed':False,'passed':False,'reason':str(exc)}
