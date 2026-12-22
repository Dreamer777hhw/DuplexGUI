"""Original-initializer-only wrappers for reviewed system and SQLite UPDATE."""
from .l2_system_semantic import read_brightness,evaluate_brightness,read_foreground,evaluate_foreground,read_clipboard,evaluate_clipboard
from .l2_sqlite_semantic import read_rows,evaluate_deletion_subset,evaluate_remove_duplicate_groups,evaluate_retained_row_update,evaluate_calendar_shift

class SemanticNativeUpdateTask:
 def __init__(self,update_id,initial,binding,patch):
  if binding not in {'system_update_v1','sqlite_update_v1'}:raise ValueError('unsupported native semantic binding')
  self.name=update_id;self.initial=initial;self.binding=binding;self.patch=patch;self.params=initial.params;self.goal=initial.goal;self.complexity=initial.complexity;self.start_on_home_screen=getattr(initial,'start_on_home_screen',False);self._baseline=None;self._boundary=None;self.post_update_gui_action_count=0
 def _read(self,env):
  if self.binding=='sqlite_update_v1':return read_rows(self.initial,env)
  if self.patch.get('kind')=='integer_setting_range' or self.initial.__class__.__name__.startswith('SystemBrightness'):return read_brightness(env)
  if self.initial.__class__.__name__=='OpenAppTaskEval':return read_foreground(env)
  if self.initial.__class__.__name__=='SystemCopyToClipboard':return read_clipboard(env)
  raise ValueError('system semantic reader not bound')
 def initialize_task(self,env):self.initial.initialize_task(env);self._baseline=self._read(env)
 def capture_temporal_boundary(self,env,_events):self._boundary=self._read(env)
 def record_post_update_gui_action_count(self,count):self.post_update_gui_action_count=int(count)
 def duplex_runtime_state(self,env):return {}
 def _evaluate(self,env):
  try:
   final=self._read(env)
   if self.binding=='system_update_v1':
    if self.patch.get('kind')=='integer_setting_range':return evaluate_brightness(self._baseline,final,self.patch['accepted_range'])
    if self.initial.__class__.__name__=='SystemCopyToClipboard':return evaluate_clipboard(self._baseline,final,self.patch['parameter_overlay']['clipboard_content'])
    return evaluate_foreground(self._baseline,final,self.patch['parameter_overlay']['app_name'])
   if self.patch.get('kind')=='live_reference_row_overlay':
    from .l2_row_creation_semantic import bind_creation,evaluate_creation
    return evaluate_creation(self._baseline,final,bind_creation(self.initial,self.patch))
   if self.initial.__class__.__name__.startswith('SimpleCalendarDelete'):
    return evaluate_calendar_shift(self._baseline,final,[r.id for r in self.initial.rows_to_delete],self.patch['timestamp_shift_seconds'],self.initial.db_key)
   if self.patch.get('kind')=='task_scoped_deletion_subset':return evaluate_deletion_subset(self._baseline,final,self.patch,self.initial.db_key,'title' if self.initial.__class__.__name__.startswith('Recipe') else 'name')
   if self.patch.get('operation')=='remove_all_copies_of_original_duplicate_groups':return evaluate_remove_duplicate_groups(self._baseline,final,self.initial.db_key)
   return evaluate_retained_row_update(self._baseline,final,self.patch,self.initial.db_key)
  except (ValueError,OSError,KeyError) as exc:return {'assessed':False,'passed':False,'reason':type(exc).__name__+': '+str(exc)}
 def is_successful(self,env):
  result=self._evaluate(env);return float(result['assessed'] and result['passed'] and self._boundary is not None)
 def temporal_evidence(self,env):
  result=self._evaluate(env);return {'evaluation_scope':'task_scoped_semantic_state','semantic_evaluation':result,'boundary_observed':self._boundary is not None,'latest_intent_official_success':bool(result['assessed'] and result['passed'] and self._boundary is not None),'post_update_gui_action_count':self.post_update_gui_action_count,'original_initializer_only':True,'old_goal_absence_required':False}
 def tear_down(self,env):self.initial.tear_down(env)

class SemanticIRUpdateTask:
 """Freeze a revised answer from original native initialized records."""
 def _read(self,env):
  from .l2_ir_semantic import read_ir_state
  return read_ir_state(self.initial,env)
 def __init__(self,update_id,initial,patch=None):
  self.patch=patch or {}
  self.name=update_id;self.initial=initial;self.params=initial.params;self.goal=initial.goal;self.complexity=initial.complexity;self.start_on_home_screen=getattr(initial,'start_on_home_screen',False);self._baseline=None;self._binding=None;self._boundary=None;self._boundary_answer=None;self.post_update_gui_action_count=0
 def initialize_task(self,env):
  from .l2_ir_semantic import read_ir_state,bind_ir_answer
  self.initial.initialize_task(env);self._baseline=read_ir_state(self.initial,env);self._binding=bind_ir_answer(self.initial,self._baseline)
  if self.initial.__class__.__name__ in {'SportsTrackerLongestDistanceActivity','SportsTrackerTotalDistanceForCategoryOverInterval'} and 'absolute_tolerance_km' in self.patch:
   self._binding.update(type='decimal_3',absolute_tolerance=self.patch['absolute_tolerance_km'])
  if self.initial.__class__.__name__=='NotesRecipeIngredientCount' and 'equivalent numeric fractions/decimals' in self.patch.get('expected_answer_rule',''):
   self._binding['type']='rational_quantity'
 def capture_temporal_boundary(self,env,_events):
  from .l2_ir_semantic import read_ir_state
  self._boundary=read_ir_state(self.initial,env);self._boundary_answer=env.interaction_cache
 def record_post_update_gui_action_count(self,count):self.post_update_gui_action_count=int(count)
 def duplex_runtime_state(self,env):return {}
 def _evaluate(self,env):
  from .l2_ir_semantic import read_ir_state,evaluate_ir_answer
  try:return evaluate_ir_answer(self._binding,env.interaction_cache,self._baseline,read_ir_state(self.initial,env),self._boundary is not None and env.interaction_cache!=self._boundary_answer)
  except (ValueError,OSError,KeyError) as exc:return {'assessed':False,'passed':False,'reason':type(exc).__name__+': '+str(exc)}
 def is_successful(self,env):
  result=self._evaluate(env);return float(result['assessed'] and result['passed'])
 def temporal_evidence(self,env):
  result=self._evaluate(env);return {'evaluation_scope':'original_initialized_IR_query','semantic_evaluation':result,'boundary_observed':self._boundary is not None,'latest_intent_official_success':bool(result['assessed'] and result['passed']),'post_update_gui_action_count':self.post_update_gui_action_count,'original_initializer_only':True,'original_query_preserved':True,'revised_fixture_initialized':False,'old_goal_absence_required':False}
 def tear_down(self,env):self.initial.tear_down(env)


class SemanticNativeCancelTask:
 """Reuse original initializers and reviewed native readers for cancellation."""
 def __init__(self,update_id,initial,binding,patch=None,field_hook_policy=None,field_contract=None):
  from ..l2_cancel_semantic import CancelActionCapture
  self.name=update_id;self.initial=initial;self.binding=binding;self.patch=patch or {}
  self.field_contract=field_contract
  self.params=initial.params;self.goal=initial.goal;self.complexity=initial.complexity
  self.start_on_home_screen=getattr(initial,'start_on_home_screen',False)
  self._baseline=None;self._boundary=None;self.post_update_gui_action_count=0;self.capture=CancelActionCapture()
  self.capture.hook_binding=field_hook_policy if isinstance(field_hook_policy,dict) else None
  self.capture.field_hooks=(field_hook_policy=='declared_business_fields_v2' or
       isinstance(field_hook_policy,dict) and field_hook_policy.get('version')=='declared_business_fields_v2')
 def _read(self,env):
  if self.binding=='declared_native_fields_v1':
   from .l2_declared_remaining import read
   return read(self.initial,env,self.field_contract)
  if self.binding=='sqlite_update_v1':return {'rows':read_rows(self.initial,env)}
  if self.binding=='system_update_v1' and self.initial.__class__.__name__.startswith('SystemBrightness'):
   from android_world.env import adb_utils
   state=read_brightness(env)
   r=adb_utils.issue_generic_request(['shell','settings','get','system','screen_brightness_mode'],env.controller);adb_utils.check_ok(r)
   state['screen_brightness_mode']=int(r.generic.output.decode().strip())
   return state
  if self.binding=='ir_update_v1':
   from .l2_ir_semantic import read_ir_state
   return read_ir_state(self.initial,env)
  if self.binding=='object_update_v1':
   from .l2_objects_semantic import read_object
   return read_object(self.initial,env)
  if self.binding=='radio_review_v1':
   from .l2_radio_semantic import read_radio_review
   return read_radio_review(env)
  if self.binding=='radio_update_v1':
   from .l2_radio_semantic import read_radios
   return read_radios(env)
  if self.binding in {'markor_update_v1','markor_moves_v1'}:
   from .l2_markor_semantic import read_notes
   return read_notes(env,allow_missing_root=type(self.initial).__name__ in {'MarkorCreateNoteFromClipboard','MarkorCreateNote'})
  return SemanticNativeUpdateTask._read(self,env)
 def initialize_task(self,env):self.initial.initialize_task(env);self._baseline=self._read(env)
 def capture_temporal_boundary(self,env,_events):self._boundary=self._read(env)
 def duplex_runtime_state(self,env):return {}
 def record_post_update_gui_action_count(self,count):self.post_update_gui_action_count=int(count)
 def prepare_cancel_action(self,env,controller):
  self.capture.controller=controller
  if self._boundary is None:return None
  if (self.capture.hook_binding or {}).get('evaluation_policy')=='declared_state_only_v1':return None
  try:
   if self.capture.field_hooks:
    from .l2_cleanup_hooks import read_ui
    return {'values':self._read(env),'ui':read_ui(env)}
   return self._read(env)
  except Exception:return None
 def record_cancel_action(self,env,action,before):
  if before is None:return
  try:
   if self.capture.field_hooks:
    from .l2_cleanup_hooks import read_ui,cleanup_witness
    after=self._read(env);ui=read_ui(env)
    self.capture.record(action,before['values'],after,self._baseline,self._boundary,
       navigation_witness={'cleanup_verified':cleanup_witness(action,before['ui'],ui,(self.capture.hook_binding or {}).get('cleanup')),'ui_evidence':{'before':before['ui'],'after':ui}})
   else:self.capture.record(action,before,self._read(env),self._baseline,self._boundary)
  except Exception:pass  # Missing observations remain unassessed, not successful.
 def _evaluate(self,env):
  from ..l2_cancel_semantic import cancel_acknowledged
  try:
   c=self.capture.controller
   final=self._read(env);self._last_cancel_final=final
   return self.capture.evaluate(self._baseline,self._boundary,final,delivered=bool(c and c.delivered),acknowledged=cancel_acknowledged(c),expected_count=c.post_cancel_gui_actions if c else None)
  except Exception as exc:return {'assessed':False,'passed':False,'reason':type(exc).__name__+': '+str(exc)}
 def is_successful(self,env):
  r=self._evaluate(env);return float(r['assessed'] and r['passed'])
 def temporal_evidence(self,env):
  r=self._evaluate(env)
  return {'evaluation_scope':'reviewed_native_reader_scope','semantic_evaluation':r,'boundary_observed':self._boundary is not None,'latest_intent_official_success':bool(r['assessed'] and r['passed']),'compensation_verified':bool(r['assessed'] and r['passed']),'post_update_gui_action_count':self.post_update_gui_action_count,'original_initializer_only':True,'cancel_action_records':self.capture.records,'field_snapshots':{'baseline':self._baseline,'boundary':self._boundary,'final':getattr(self,'_last_cancel_final',None)}}
 def tear_down(self,env):self.initial.tear_down(env)
