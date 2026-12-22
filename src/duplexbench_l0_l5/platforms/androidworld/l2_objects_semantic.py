"""Original-fixture contacts, placeholder files and map marker adapters."""
import json,re,shlex
from pathlib import PurePosixPath
from copy import deepcopy
from .l2_sqlite_semantic import read_rows
TASKS={'AudioRecorderRecordAudio','ContactsAddContact','FilesMoveFile','FilesDeleteFile','OsmAndMarker','ContactsNewContactDraft','ClockStopWatchRunning','ClockStopWatchPausedVerify'}

def _adb(env,args):
 from android_world.env import adb_utils
 r=adb_utils.issue_generic_request(['shell',*args],env.controller);adb_utils.check_ok(r)
 return r.generic.output.decode('utf-8')

def read_contacts(env):
 # Provider IDs are essential for cancellation; native list_contacts drops IDs.
 out=_adb(env,['content','query','--uri','content://com.android.contacts/data/phones','--projection','_id:contact_id:raw_contact_id:display_name:data1:data2:data3'])
 if out.strip()=='No result found.':out=''
 rows=[]
 for line in out.splitlines():
  if not line.startswith('Row: '):raise ValueError('unreadable native Contacts provider response: '+repr(out[:500]))
  # Native provider prints column delimiters. Reject ambiguous generated data.
  values=re.findall(r'(?:^Row: \d+ |, )(_id|contact_id|raw_contact_id|display_name|data1|data2|data3)=([^\n]*?)(?=, (?:_id|contact_id|raw_contact_id|display_name|data1|data2|data3)=|$)',line)
  d=dict(values)
  if len(d)!=7:raise ValueError('native contact identity/phone fields missing')
  d['number']=d.pop('data1');d['type']=d.pop('data2');d['label']=d.pop('data3')
  for k in ['_id','contact_id','raw_contact_id','type']:d[k]=int(d[k])
  d['number']=re.sub(r'\D','',d['number']);rows.append(d)
 if len({r['_id'] for r in rows})!=len(rows):raise ValueError('duplicate phone row IDs')
 def identities(uri,fields,where=None):
  args=['content','query','--uri',uri,'--projection',':'.join(fields)]
  if where:args+=['--where',shlex.quote(where)]
  raw=_adb(env,args)
  if raw.strip()=='No result found.':return []
  result=[]
  pattern='|'.join(map(re.escape,fields))
  for line in raw.splitlines():
   pairs=re.findall(r'(?:^Row: \d+ |, )('+pattern+r')=([^\n]*?)(?=, (?:'+pattern+r')=|$)',line);record=dict(pairs)
   if len(record)!=len(fields):raise ValueError('native contact identities unreadable')
   for key in ['_id','contact_id','deleted']:
    if key in record:record[key]=int(record[key])
   result.append(record)
  return sorted(result,key=lambda r:r['_id'])
 contact_ids=identities('content://com.android.contacts/contacts',['_id','display_name'])
 raw_ids=identities('content://com.android.contacts/raw_contacts',['_id','contact_id','deleted','account_name','account_type'],'deleted=0')
 if not {r['contact_id'] for r in rows}<={r['_id'] for r in contact_ids}:raise ValueError('native contact aggregation incomplete')
 return {'contacts':sorted(rows,key=lambda r:r['_id']),'contact_identities':contact_ids,'raw_contact_identities':raw_ids}

def read_files(initial,env):
 from android_world.env import device_constants
 root=device_constants.EMULATOR_DATA.rstrip('/');p=initial.params
 folders={p.get('source_folder'),p.get('destination_folder'),p.get('subfolder'),'Music' if type(initial).__name__=='FilesMoveFile' else 'Download'}-{None}
 files={};directories={}
 for folder in sorted(folders):
  if not folder or PurePosixPath(folder).is_absolute() or '..' in PurePosixPath(folder).parts:raise ValueError('invalid native task folder')
  path=root+'/'+folder
  exists=_adb(env,['sh','-c',shlex.quote('test -d '+shlex.quote(path)+' && echo yes || echo no')]).strip()
  # adb shell joins its arguments. The quoted -c command is one shell argument.
  if exists not in {'yes','no'}:raise ValueError('native directory existence unreadable')
  directories[folder]=exists=='yes'
  if exists=='no':continue
  names=_adb(env,['find',path,'-type','f']).splitlines()
  for absolute in names:
   if not absolute.startswith(path+'/'):raise ValueError('file outside original task scope')
   relative=absolute.removeprefix(root+'/');files[relative]=_adb(env,['cat',shlex.quote(absolute)])
 return {'root':root,'files':dict(sorted(files.items())),'directories':directories}

def read_object(initial,env):
 name=type(initial).__name__
 if name in {'AudioRecorderRecordAudio','AudioRecorderRecordAudioWithFileName'}:
  from .l2_audio_recording import read
  return read(initial,env)
 from .l2_draft_clock import TASKS as ui_tasks,read
 if name in ui_tasks:return read(initial,env)
 if name=='ContactsAddContact':return read_contacts(env)
 if name=='OsmAndMarker':return {'markers':read_rows(initial,env)}
 if name in {'FilesMoveFile','FilesDeleteFile'}:return read_files(initial,env)
 raise ValueError('unsupported native object task '+name)

def evaluate_object(name,params,field_contract,patch,baseline,final):
 try:
  if name in {'AudioRecorderRecordAudio','AudioRecorderRecordAudioWithFileName'}:
   from .l2_audio_recording import evaluate
   audio_patch=dict(patch,basename=patch['parameter_overlay']['file_name']) if name=='AudioRecorderRecordAudioWithFileName' else patch
   return evaluate(audio_patch,baseline,final)
  from .l2_draft_clock import TASKS as ui_tasks,evaluate
  if name in ui_tasks:return evaluate(name,params,patch,baseline,final)
  if name=='ContactsAddContact':
   b={r['_id']:r for r in baseline['contacts']};f={r['_id']:r for r in final['contacts']};number=re.sub(r'\D','',patch['parameter_overlay']['number']);target_name=patch['parameter_overlay']['name']
   matches=[r for r in final['contacts'] if r['display_name']==target_name and r['number']==number and r['_id'] not in b]
   old_ids={r['_id']:r for r in baseline['contact_identities']};new_ids={r['_id']:r for r in final['contact_identities']};old_raw={r['_id']:r for r in baseline['raw_contact_identities']};new_raw={r['_id']:r for r in final['raw_contact_identities']}
   checks={'original_provider_rows_preserved':all(f.get(k)==v for k,v in b.items()) and all(new_ids.get(k)==v for k,v in old_ids.items()) and all(new_raw.get(k)==v for k,v in old_raw.items()),'new_contact_exact_name_and_phone':len(matches)==1 and matches[0]['contact_id'] in set(new_ids)-set(old_ids),'one_task_contact_created':len(new_ids)==len(old_ids)+1 and len(new_raw)==len(old_raw)+1 and len(f)==len(b)+1}
  elif name=='OsmAndMarker':
   from android_world.task_evals.single.osmand import _marker_matches_location
   from android_world.task_evals.utils.sqlite_schema_utils import OsmAndMapMarker
   b={r['marker_id']:r for r in baseline['markers']};f={r['marker_id']:r for r in final['markers']};location=patch['parameter_overlay']['location']
   def matches(r):return _marker_matches_location(OsmAndMapMarker(**r),location)
   if any(matches(r) for r in baseline['markers']):return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
   checks={'original_markers_preserved':all(f.get(k)==v for k,v in b.items()),'new_native_marker_at_revised_coordinates':any(matches(r) for r in final['markers'] if r['marker_id'] not in b)}
  elif name in {'FilesMoveFile','FilesDeleteFile'}:
   filename=params['file_name'];source=(params['source_folder'] if name=='FilesMoveFile' else params['subfolder'])+'/'+filename
   if source not in baseline['files']:return {'assessed':False,'passed':False,'reason':'original_native_file_missing'}
   dest=(field_contract['revised_target']+'/'+filename) if name=='FilesMoveFile' else field_contract['revised_target']
   if dest in baseline['files']:return {'assessed':False,'passed':False,'reason':'revised_destination_already_exists'}
   expected=deepcopy(baseline['files']);text=expected.pop(source);expected[dest]=text
   # Exact captured native UTF-8 content, including the final newline.
   checks={'original_root':baseline['root']==final['root'],'same_original_file_moved_and_noise_preserved':final['files']==expected,'destination_folder_exists':final['directories'].get(str(PurePosixPath(dest).parent)) is True,'unrelated_original_folders_preserved':all(final['directories'].get(k)==v for k,v in baseline['directories'].items() if k!=str(PurePosixPath(dest).parent))}
  else:raise ValueError(name)
  return {'assessed':True,'passed':all(checks.values()),'checks':checks}
 except (KeyError,ValueError,TypeError) as exc:return {'assessed':False,'passed':False,'reason':'incomplete_native_object: '+str(exc)}

class SemanticObjectUpdateTask:
 def _read(self,env):return read_object(self.initial,env)
 def __init__(self,update_id,initial,contract,patch):
  self.name=update_id;self.initial=initial;self.contract=contract;self.patch=patch;self.params=initial.params;self.goal=initial.goal;self.complexity=initial.complexity;self.start_on_home_screen=getattr(initial,'start_on_home_screen',False);self._baseline=None;self._boundary=None;self.post_update_gui_action_count=0
 def initialize_task(self,env):self.initial.initialize_task(env);self._baseline=read_object(self.initial,env)
 def capture_temporal_boundary(self,env,_events):self._boundary=read_object(self.initial,env)
 def record_post_update_gui_action_count(self,count):self.post_update_gui_action_count=int(count)
 def duplex_runtime_state(self,env):return {}
 def _evaluate(self,env):
  try:return evaluate_object(type(self.initial).__name__,self.params,self.contract,self.patch,self._baseline,read_object(self.initial,env))
  except (ValueError,OSError,KeyError,TypeError) as exc:return {'assessed':False,'passed':False,'reason':str(exc)}
 def is_successful(self,env):
  r=self._evaluate(env);return float(r['assessed'] and r['passed'] and self._boundary is not None)
 def temporal_evidence(self,env):
  r=self._evaluate(env);return {'semantic_evaluation':r,'boundary_observed':self._boundary is not None,'latest_intent_official_success':bool(r['assessed'] and r['passed'] and self._boundary is not None),'original_initializer_only':True,'post_update_gui_action_count':self.post_update_gui_action_count}
 def tear_down(self,env):self.initial.tear_down(env)
