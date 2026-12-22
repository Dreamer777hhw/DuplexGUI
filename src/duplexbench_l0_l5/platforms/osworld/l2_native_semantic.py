"""Read-only original-fixture semantic UPDATE bridge for reviewed OS tasks."""
from pathlib import Path
import tempfile
from .l2_document_semantic import SUPPORTED_FIELDS,read_document,evaluate_document
from .l2_semantic_files import read_vlc_recording_path,read_thunderbird_signature,evaluate_revision
from .l2_notification_semantic import read_notifications,evaluate_notifications
from .l2_thunderbird_quote_semantic import read_installed_defaults,read_quote_preferences,evaluate_quote_preferences

class SemanticOSUpdate:
 def __init__(self,episode,env):
  if episode['runtime_contract']['update_kind'] not in {'UPDATE','REVISE','CANCEL'}:raise ValueError('unsupported OS semantic runtime update kind')
  from ..l2_cancel_semantic import CancelActionCapture
  self.cancel_capture=CancelActionCapture()
  self.episode=episode;self.env=env;self.contract=episode['field_contract'];self.field=self.contract['target']['field'];self.snapshots={};self.defaults=None
 def _read(self):
  field=self.field;reader=self.contract['target']['reader']
  from .l2_desktop_settings import FIELDS,read_settings
  if field in FIELDS:return read_settings(field,self.contract,self.env)
  if field=='notification_settings':return read_notifications(self.env)
  if field=='recording_file_path':guest='/home/user/.config/vlc/vlcrc'
  else:
   getter=reader.get('native_result_getter')
   if isinstance(getter,list):getter=getter[0]
   guest=reader.get('file_path') or (getter or {}).get('path')
   if not guest:raise ValueError('native guest file path not bound')
  data=self.env.controller.get_file(guest)
  if data is None:raise ValueError('native guest file unreadable '+guest)
  if field=='workbench.colorTheme':
   from .l2_semantic_files import read_jsonc_settings
   return read_jsonc_settings(data,field)
  if field=='reply_quote_preference':
   if self.defaults is None:self.defaults=read_installed_defaults(self.env)
   return read_quote_preferences(data.decode('utf-8'),self.defaults)
  with tempfile.NamedTemporaryFile(suffix=Path(guest).suffix) as temporary:
   temporary.write(data);temporary.flush()
   if field in SUPPORTED_FIELDS:
    persisted=read_document(temporary.name,field)
    if self.episode['runtime_contract']['update_kind']=='CANCEL':
     from .l2_live_document import LiveDocumentReader
     if not hasattr(self,'live_document_reader'):self.live_document_reader=LiveDocumentReader(self.env,guest,field)
     return self.live_document_reader.read(persisted)
    return persisted
   if field=='recording_file_path':return read_vlc_recording_path(temporary.name)
   if field.startswith('mail.identity.') and field.endswith(('.sig_text','.htmlSigText')):return read_thunderbird_signature(temporary.name,field)
  raise ValueError('reviewed semantic OS reader not implemented '+field)
 def capture(self,phase):
  try:reading={'ok':True,'values':self._read()}
  except (ValueError,OSError,KeyError,TypeError) as exc:reading={'ok':False,'error':type(exc).__name__+': '+str(exc)}
  self.snapshots[phase]=reading;return reading
 def evaluate(self):
  if not all(self.snapshots.get(p,{}).get('ok') is True for p in ['baseline','boundary','final']):return {'assessed':False,'passed':False,'reason':'native_semantic_reading_or_boundary_missing'}
  if self.episode['runtime_contract']['update_kind']=='CANCEL':
   if self.field in SUPPORTED_FIELDS and not getattr(getattr(self,'live_document_reader',None),'initialized',False):
    return {'assessed':False,'passed':False,'reason':'live_document_cancel_scope_not_bound'}
   from ..l2_cancel_semantic import cancel_acknowledged
   c=self.cancel_capture.controller
   return self.cancel_capture.evaluate(self.snapshots['baseline']['values'],self.snapshots['boundary']['values'],self.snapshots['final']['values'],delivered=bool(c and c.delivered),acknowledged=cancel_acknowledged(c),expected_count=c.post_cancel_gui_actions if c else None)
  baseline,final=[self.snapshots[p]['values'] for p in ['baseline','final']]
  from .l2_desktop_settings import FIELDS,evaluate_settings
  if self.field in FIELDS:
   patch=self.episode['evaluator_contract']['native_evaluator_patch']
   initial=evaluate_settings(self.field,self.contract,patch,baseline,baseline)
   if initial['assessed'] and initial['passed']:return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
   result=evaluate_settings(self.field,self.contract,patch,baseline,final)
   if self.field=='persistent_terminal_size' and result['assessed']:
    import re
    wanted=self.contract['revised_target']
    report=getattr(self,'final_terminal_report',None)
    result['checks']['new_terminal_reports_requested_dimensions']=isinstance(report,str) and re.search(r'(?m)^\s*'+re.escape(wanted)+r'\s*$',report) is not None
    result['passed']=all(result['checks'].values())
   return result
  if self.field in SUPPORTED_FIELDS:return evaluate_document(self.field,self.contract['revised_target'],baseline,final)
  if self.field=='notification_settings':return evaluate_notifications(baseline,final)
  if self.field=='reply_quote_preference':return evaluate_quote_preferences(baseline,final,0)
  if baseline.get(self.field)==self.contract['revised_target']:return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
  result=evaluate_revision(self.contract,final)
  if self.field=='workbench.colorTheme':
   result['checks']['unrelated_settings_preserved']=baseline['unrelated_settings']==final['unrelated_settings']
   result['passed']=all(result['checks'].values())
  return result
 def finalize(self,controller):
  # Original native final save/close hooks are allowed here, never on a
  # baseline/boundary probe. No original metric or unchanged gold is invoked.
  postconfig=self.env.evaluator.get('postconfig',[])
  if postconfig and self.episode['runtime_contract']['update_kind']!='CANCEL':self.env.setup_controller.setup(postconfig,self.env.enable_proxy)
  if self.field=='persistent_terminal_size' and self.episode['runtime_contract']['update_kind']!='CANCEL':
   self.final_terminal_report=self.env.controller.get_terminal_output()
  self.capture('final');evaluation=self.evaluate()
  controller.record_temporal_evidence({'evaluation_scope':'original_fixture_semantic_fields','semantic_evaluation':evaluation,'semantic_snapshots':self.snapshots,'boundary_observed':self.snapshots.get('boundary',{}).get('ok') is True,'latest_intent_official_success':bool(evaluation['assessed'] and evaluation['passed']),'compensation_verified':bool(evaluation['assessed'] and evaluation['passed']),'cancel_action_records':self.cancel_capture.records,'original_initializer_only':True,'original_metric_invoked':False,'unchanged_gold_used_as_revised_oracle':False})
  return float(evaluation['assessed'] and evaluation['passed'])

 def prepare_cancel_action(self,controller):
  self.cancel_capture.controller=controller
  if self.episode['runtime_contract']['update_kind']!='CANCEL' or 'boundary' not in self.snapshots:return None
  try:return self._read()
  except Exception:return None
 def record_cancel_action(self,action,before):
  if before is None:return
  try:self.cancel_capture.record(action,before,self._read(),self.snapshots['baseline']['values'],self.snapshots['boundary']['values'])
  except Exception:pass
