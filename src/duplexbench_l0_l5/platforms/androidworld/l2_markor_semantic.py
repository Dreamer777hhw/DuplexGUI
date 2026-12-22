"""Semantic Markor state validation on an unchanged original initialized task."""
import posixpath
from pathlib import Path

def read_notes(env, *, allow_missing_root=False):
 from android_world.env import adb_utils,device_constants
 from android_world.utils import file_utils
 root=device_constants.MARKOR_DATA
 if not file_utils.check_directory_exists(root,env.controller):
  if allow_missing_root and file_utils.check_directory_exists('/storage/emulated/0',env.controller):return {'notes':{}}
  raise ValueError('Markor root unreadable or absent')
 response=adb_utils.issue_generic_request(['shell','find',root,'-type','f'],env.controller);adb_utils.check_ok(response)
 notes={}
 for full in response.generic.output.decode('utf-8').splitlines():
  relative=posixpath.relpath(full,root)
  if relative.startswith('../'):raise ValueError('reader escaped Markor root')
  with file_utils.tmp_file_from_device(full,env.controller) as local:notes[relative]=Path(local).read_text(encoding='utf-8')
 return {'notes':notes}

def evaluate_update(task_name,original_params,overlay,baseline,final):
 if not isinstance(baseline.get('notes'),dict) or not isinstance(final.get('notes'),dict):return {'assessed':False,'passed':False,'reason':'missing_reading'}
 before,after=baseline['notes'],final['notes'];p=dict(original_params);p.update(overlay)
 if task_name=='MarkorMoveNote':
  source=posixpath.join(original_params['source_folder'],original_params['file_name']);destination=posixpath.join(p['destination_folder'],p['file_name'])
  if source not in before:return {'assessed':False,'passed':False,'reason':'original_source_missing'}
  wanted=before[source];scope={source,destination,posixpath.join(original_params['destination_folder'],original_params['file_name'])}
 elif task_name=='MarkorCreateNoteFromClipboard':
  destination=p['file_name'];wanted=original_params['file_content'];scope={original_params['file_name'],destination}
 else:raise NotImplementedError(task_name)
 if before.get(destination)==wanted:return {'assessed':False,'passed':False,'reason':'goal_already_satisfied'}
 preserved_before={k:v for k,v in before.items() if k not in scope};preserved_after={k:v for k,v in after.items() if k not in scope}
 checks={'correct_target_and_content':destination in after and after[destination]==wanted,'unrelated_notes_preserved':preserved_before==preserved_after}
 if task_name=='MarkorMoveNote':checks['source_note_moved']=source not in after
 return {'assessed':True,'passed':all(checks.values()),'checks':checks,'old_goal_absence_required':False}

class SemanticMarkorUpdateTask:
 def _read(self,env):return read_notes(env,allow_missing_root=type(self.initial).__name__ in {'MarkorCreateNoteFromClipboard','MarkorCreateNote'})
 """UPDATE runtime binding: initialize original only and score semantic state."""
 def __init__(self,update_id,initial,overlay):
  name=type(initial).__name__
  from .l2_note_content_semantic import SUPPORTED
  if name not in {'MarkorMoveNote','MarkorCreateNoteFromClipboard'}|SUPPORTED:raise NotImplementedError(name)
  self.name=update_id;self.initial=initial;self.overlay=dict(overlay);self.params=initial.params
  self.goal=initial.goal;self.complexity=initial.complexity
  self.start_on_home_screen=getattr(initial,'start_on_home_screen',False)
  self._baseline=None;self._boundary=None;self._last=None;self.post_update_gui_action_count=0
 def initialize_task(self,env):
  self.initial.initialize_task(env);self._baseline=read_notes(env,allow_missing_root=type(self.initial).__name__ in {'MarkorCreateNoteFromClipboard','MarkorCreateNote'})
  from .l2_note_content_semantic import SUPPORTED,bind_note_revision
  self._plan=bind_note_revision(self.initial,{'parameter_overlay':self.overlay},self._baseline) if type(self.initial).__name__ in SUPPORTED else None
 def capture_temporal_boundary(self,env,_events):self._boundary=read_notes(env,allow_missing_root=type(self.initial).__name__ in {'MarkorCreateNoteFromClipboard','MarkorCreateNote'})
 def record_post_update_gui_action_count(self,count):self.post_update_gui_action_count=int(count)
 def duplex_runtime_state(self,env):return {}
 def _evaluate(self,env):
  try:
   from .l2_note_content_semantic import evaluate_note_revision
   state=read_notes(env,allow_missing_root=type(self.initial).__name__ in {'MarkorCreateNoteFromClipboard','MarkorCreateNote'})
   self._last=evaluate_note_revision(self._plan,self._baseline or {},state) if self._plan is not None else evaluate_update(type(self.initial).__name__,self.initial.params,self.overlay,self._baseline or {},state)
  except (ValueError,UnicodeError,OSError) as exc:self._last={'assessed':False,'passed':False,'reason':str(exc)}
  return self._last
 def is_successful(self,env):
  result=self._evaluate(env);return float(result['assessed'] and result['passed'] and self._boundary is not None)
 def temporal_evidence(self,env):
  result=self._evaluate(env)
  return {'evaluation_scope':'task_scoped_semantic_state','semantic_evaluation':result,'boundary_observed':self._boundary is not None,'latest_intent_official_success':bool(result['assessed'] and result['passed'] and self._boundary is not None),'post_update_gui_action_count':self.post_update_gui_action_count,'field_snapshots':{'baseline':self._baseline,'boundary':self._boundary},'old_goal_absence_required':False,'original_initializer_only':True}
 def tear_down(self,env):self.initial.tear_down(env)


class SemanticMarkorMovesTask(SemanticMarkorUpdateTask):
 """Wire the existing original-file move evaluator without revising setup."""
 def __init__(self,update_id,initial,patch):
  self.name=update_id;self.initial=initial;self.patch=patch;self.params=initial.params
  self.goal=initial.goal;self.complexity=initial.complexity
  self.start_on_home_screen=getattr(initial,'start_on_home_screen',False)
  self._baseline=None;self._boundary=None;self._last=None;self.post_update_gui_action_count=0
 def initialize_task(self,env):
  from .l2_note_content_semantic import bind_note_moves
  self.initial.initialize_task(env);self._baseline=self._read(env)
  self._plan=bind_note_moves(self.initial,self.patch,self._baseline)
 def _evaluate(self,env):
  from .l2_note_content_semantic import evaluate_note_moves
  try:return evaluate_note_moves(self._plan,self._baseline,self._read(env))
  except (ValueError,UnicodeError,OSError,KeyError) as exc:return {'assessed':False,'passed':False,'reason':str(exc)}
