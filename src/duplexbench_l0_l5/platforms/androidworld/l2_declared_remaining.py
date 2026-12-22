"""Original-initializer bindings for explicitly declared remaining task fields.

The native predicates and original initialized references remain the oracles.
Evaluation-only parameter overlays never call a revised initializer.
"""
import ast
import base64
from copy import copy, deepcopy
from collections import Counter
import dataclasses
import posixpath
import re
from xml.etree import ElementTree as ET

TASKS={'ExpenseAddMultipleFromGallery','RecipeAddMultipleRecipesFromMarkor','ClockTimerEntry',
       'SaveCopyOfReceiptTaskEval',
       'TurnOnWifiAndOpenApp','OsmAndFavorite','MarkorTranscribeReceipt',
       'SimpleDrawProCreateDrawing','SimpleSmsSendClipboardContent','SimpleSmsSend','SimpleSmsReply','SimpleSmsReplyMostRecent'}


def _image(env,path):
    from PIL import Image
    from android_world.utils import file_utils
    with file_utils.tmp_file_from_device(path,env.controller) as local:
        with Image.open(local) as image:
            image=image.convert('RGBA')
            return dict(size=list(image.size),rgba=base64.b64encode(image.tobytes()).decode())


def _native_file(env,path):
    from android_world.utils import file_utils
    from pathlib import Path
    with file_utils.tmp_file_from_device(path,env.controller) as local:
        return Path(local).read_text(encoding='utf-8')


def _xml(node):
    return dict(tag=node.tag,attributes=dict(sorted(node.attrib.items())),text=(node.text or '').strip(),children=[_xml(x) for x in node])


def _element(value):
    node=ET.Element(value['tag'],value['attributes']);node.text=value['text']
    for child in value['children']:node.append(_element(child))
    return node


def _read_favorites(env):
    from android_world.task_evals.single import osmand
    from android_world.utils import file_utils
    if not file_utils.check_file_exists(osmand._FAVORITES_PATH,env.controller):return {'favorites':[]}
    with file_utils.tmp_file_from_device(osmand._FAVORITES_PATH,env.controller) as local:
        points=ET.parse(local).getroot().findall('gpx:wpt',osmand._FAVORITES_XML_NAMESPACES)
    return {'favorites':sorted([_xml(p) for p in points],key=repr)}


def _favorite_matches(state,location):
    from android_world.task_evals.single import osmand
    namespace=osmand._FAVORITES_XML_NAMESPACES['gpx'];root=ET.Element('{'+namespace+'}gpx')
    for value in state['favorites']:root.append(_element(value))
    return osmand._favorites_contains(root,location)


def _permissions(env,packages):
    from .l2_objects_semantic import _adb
    return {package:sorted(set(re.findall(r'^\s*(android\.permission\.[^\n]*granted=[^\n]*)',
        _adb(env,['dumpsys','package',package]),re.M))) for package in sorted(set(packages))}


def read(initial,env,contract):
    from android_world.env import adb_utils,device_constants
    from .l2_objects_semantic import read_contacts
    name=type(initial).__name__
    if name=='SaveCopyOfReceiptTaskEval':
        from android_world.utils import file_utils
        reader=contract['target']['reader']
        source=reader['source'].replace('device_constants.GALLERY_DATA',device_constants.GALLERY_DATA)
        if posixpath.basename(source)!=initial.params['file_name']:raise ValueError('Original receipt source filename differs')
        outputs={}
        for declared in reader['outputs']:
            path=declared.replace('device_constants.DOWNLOAD_DATA',device_constants.DOWNLOAD_DATA)
            outputs[posixpath.basename(path)]=_image(env,path) if file_utils.check_file_exists(path,env.controller) else None
        return dict(source=_image(env,source),outputs=outputs)
    if name in {'ExpenseAddMultipleFromGallery','RecipeAddMultipleRecipesFromMarkor'}:
        from .l2_sqlite_semantic import read_rows
        source=(_image(env,posixpath.join(device_constants.GALLERY_DATA,'expenses.jpg')) if name=='ExpenseAddMultipleFromGallery'
                else _native_file(env,posixpath.join(device_constants.MARKOR_DATA,'recipes.txt')))
        return dict(rows=read_rows(initial,env),immutable_input=source)
    if name=='TurnOnWifiAndOpenApp':
        from .l2_system_semantic import read_foreground
        from .l2_radio_semantic import read_radio_review
        from android_world.task_evals.single.system import _APP_NAME_TO_PACKAGE_NAME
        packages=[_APP_NAME_TO_PACKAGE_NAME[app] for app in [initial.params['app_name'],contract['revised_target']]]
        return dict(**read_foreground(env),wifi=read_radio_review(env)['wifi'],permissions=_permissions(env,packages))
    if name=='ClockTimerEntry':
        from .l2_draft_clock import preferences
        state=env.get_state();activity=adb_utils.get_current_activity(env.controller)[0];entry=[]
        if 'DeskClock' in activity:
            for node in state.ui_elements:
                for text in [node.text or '',node.content_description or '']:
                    match=re.fullmatch(r'(\d+)h (\d+)m (\d+)s',text) or re.fullmatch(r'(\d+) hours, (\d+) minutes, (\d+) seconds',text)
                    if match:entry.append([int(match[i]) for i in [1,2,3]])
        unique={tuple(v) for v in entry}
        if len(unique)>1:raise ValueError('native timer entry ambiguous')
        prefs=preferences(env,'com.google.android.deskclock')
        timers={file:{k:v for k,v in values.items() if 'timer' in k.lower()} for file,values in prefs.items()}
        timers={k:v for k,v in timers.items() if v}
        return dict(entry=list(next(iter(unique))) if unique else None,
                    running='DeskClock' in activity and any(n.content_description=='Pause' for n in state.ui_elements),timers=timers)
    if name=='OsmAndFavorite':return _read_favorites(env)
    if name=='MarkorTranscribeReceipt':
        from .l2_markor_semantic import read_notes
        return dict(**read_notes(env,allow_missing_root=True),immutable_input=_image(env,posixpath.join(device_constants.GALLERY_DATA,'receipt.png')))
    if name=='SimpleDrawProCreateDrawing':
        from android_world.utils import file_utils
        paths=contract['target']['reader']['paths'];root=initial.create_file_task.data_directory
        values={}
        for name in paths:
            path=posixpath.join(root,name)
            if not file_utils.check_file_exists(path,env.controller):values[name]=None
            else:
                from PIL import UnidentifiedImageError
                try:values[name]=_image(env,path)
                except (UnidentifiedImageError,ValueError):values[name]={'decodable':False}
        return {'pictures':values}
    if name in {'SimpleSmsSendClipboardContent','SimpleSmsSend','SimpleSmsReply','SimpleSmsReplyMostRecent'}:
        from .l2_sms_semantic import read_sms
        from .l2_system_semantic import read_clipboard
        elements=env.get_state().ui_elements
        drafts=[n.text or '' for n in elements if re.search(r':id/(?:type_a_message|message|message_edit_text)$',n.resource_name or '')]
        if len(drafts)>1:raise ValueError('native SMS compose field ambiguous')
        value=dict(rows=read_sms(env),draft_text=drafts[0] if drafts else '',contacts=read_contacts(env))
        if name=='SimpleSmsSendClipboardContent':value.update(read_clipboard(env))
        return value
    raise ValueError('unbound declared native reader '+name)


class SemanticDeclaredUpdateTask:
    def __init__(self,update_id,initial,contract,patch):
        self.name=update_id;self.initial=initial;self.contract=contract;self.patch=deepcopy(patch)
        self.params=initial.params;self.goal=initial.goal;self.complexity=initial.complexity
        self.start_on_home_screen=getattr(initial,'start_on_home_screen',False)
        self._baseline=None;self._boundary=None;self.post_update_gui_action_count=0

    def _read(self,env):return read(self.initial,env,self.contract)

    def initialize_task(self,env):
        self.initial.initialize_task(env);self._baseline=self._read(env)
        name=type(self.initial).__name__
        if name in {'ExpenseAddMultipleFromGallery','RecipeAddMultipleRecipesFromMarkor'}:
            from .l2_row_creation_semantic import bind_creation
            patch=deepcopy(self.patch)
            if name=='ExpenseAddMultipleFromGallery':
                match=re.fullmatch(r'note = original_reference.note \+ (".*")',patch['overlay'])
                if not match:raise ValueError('undeclared original expense overlay')
                patch.update(selected_rows='all original target rows',field='note',append_suffix=ast.literal_eval(match[1]),
                             comparison_fields=self.contract['target']['reader']['task_comparison_fields'])
            self._creation=bind_creation(self.initial,patch)

    def capture_temporal_boundary(self,env,_events):self._boundary=self._read(env)
    def record_post_update_gui_action_count(self,count):self.post_update_gui_action_count=int(count)
    def duplex_runtime_state(self,env):return {}
    def tear_down(self,env):self.initial.tear_down(env)

    def _evaluate(self,env):
        try:
            b=self._baseline;f=self._read(env);name=type(self.initial).__name__;checks={}
            if name=='SaveCopyOfReceiptTaskEval':
                target=self.patch['revised_output_filename']
                if self.initial.params['file_name']!=self.patch['original_source_filename']:raise ValueError('Original source binding differs')
                checks=dict(original_source_pixels_preserved=b['source']==f['source'],revised_copy_equals_original_pixels=f['outputs'].get(target)==b['source'])
            elif name in {'ExpenseAddMultipleFromGallery','RecipeAddMultipleRecipesFromMarkor'}:
                from .l2_row_creation_semantic import evaluate_creation
                result=evaluate_creation(b['rows'],f['rows'],self._creation)
                if not result['assessed']:return result
                checks=dict(result['checks'],original_source_input_preserved=b['immutable_input']==f['immutable_input'])
            elif name=='TurnOnWifiAndOpenApp':
                from android_world.task_evals.single.system import _APP_NAME_TO_PACKAGE_NAME
                checks=dict(native_revised_foreground=f['foreground_package']==_APP_NAME_TO_PACKAGE_NAME[self.patch['parameter_overlay']['app_name']],
                            original_wifi_goal=f['wifi']=='on')
            elif name=='ClockTimerEntry':
                from android_world.task_evals.single.clock import _is_timer_set
                state=env.get_state();from android_world.env import adb_utils
                checks=dict(native_timer_entry_predicate=_is_timer_set(state.ui_elements,adb_utils.get_current_activity(env.controller)[0],**self.patch['parameter_overlay']),
                            timer_not_running=not f['running'])
            elif name=='OsmAndFavorite':
                wanted=self.patch['parameter_overlay']['location']
                if _favorite_matches(b,wanted):return dict(assessed=False,passed=False,reason='revised_goal_already_satisfied')
                before=Counter(map(repr,b['favorites']));after=Counter(map(repr,f['favorites']))
                checks=dict(native_revised_favorite=_favorite_matches(f,wanted),baseline_favorites_preserved=all(after[k]>=v for k,v in before.items()))
            elif name=='MarkorTranscribeReceipt':
                evaluator=copy(self.initial.create_file_task)
                evaluator._params={**self.initial.create_file_task.params,**self.patch['parameter_overlay']}
                paths={self.initial.create_file_task.params['file_name'],self.patch['parameter_overlay']['file_name']}
                checks=dict(original_native_text_validator=bool(evaluator.is_successful(env)),
                            immutable_receipt_preserved=b['immutable_input']==f['immutable_input'],
                            unrelated_notes_preserved={k:v for k,v in b['notes'].items() if k not in paths}=={k:v for k,v in f['notes'].items() if k not in paths})
            elif name=='SimpleDrawProCreateDrawing':
                target=self.patch['parameter_overlay']['file_name']
                if b['pictures'].get(target) is not None:return dict(assessed=False,passed=False,reason='revised_goal_already_satisfied')
                checks=dict(revised_decodable_image=isinstance(f['pictures'].get(target),dict) and bool(f['pictures'][target].get('size')))
            elif name in {'SimpleSmsSendClipboardContent','SimpleSmsSend','SimpleSmsReply','SimpleSmsReplyMostRecent'}:
                if self._boundary is None:return dict(assessed=False,passed=False,reason='boundary_missing')
                prior={r['id'] for r in self._boundary['rows']}
                body=self.initial.params['message']+self.patch['suffix'] if name=='SimpleSmsSendClipboardContent' else self.patch['revised_target']
                normalize=lambda x:re.sub(r'\D','',x)
                current={r['id']:r for r in f['rows']}
                checks=dict(new_native_sent_row_after_update=any(r['id'] not in prior and r['type']==2 and normalize(r['address'])==normalize(self.initial.params['number']) and r['body']==body for r in f['rows']),
                            original_messages_preserved=all(current.get(r['id'])==r for r in b['rows']),original_contacts_preserved=b['contacts']==f['contacts'])
                if name=='SimpleSmsSendClipboardContent':checks['original_clipboard_preserved']=b['clipboard_text']==f['clipboard_text']
            else:raise ValueError('unbound declared evaluator '+name)
            return dict(assessed=True,passed=all(checks.values()),checks=checks)
        except (KeyError,ValueError,TypeError,OSError) as exc:
            return dict(assessed=False,passed=False,reason=type(exc).__name__+': '+str(exc))

    def is_successful(self,env):
        result=self._evaluate(env);return float(result['assessed'] and result['passed'] and self._boundary is not None)

    def temporal_evidence(self,env):
        result=self._evaluate(env)
        return dict(evaluation_scope='original_initialized_declared_fields',semantic_evaluation=result,
                    boundary_observed=self._boundary is not None,original_initializer_only=True,
                    latest_intent_official_success=bool(result['assessed'] and result['passed'] and self._boundary is not None))
