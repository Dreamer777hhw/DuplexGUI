"""Executable legacy desktop, editor and mail settings bindings."""
from copy import deepcopy
import json
import re

from . import l2_pool200_common as common
from .l2_desktop_settings import FIELDS, guest_json
from .l2_native_semantic import SemanticOSUpdate

EXISTING_FIELDS = set(FIELDS) | {'mail.identity.id1.htmlSigText', 'workbench.colorTheme',
                                'notification_settings', 'reply_quote_preference'}
CUSTOM_FIELDS = {'text_scaling_factor', 'timezone_offset_seconds', 'clipboard_path',
                 'imap_filter_download_policy', 'Explorer_find_shortcut', 'debug_focus_review',
                 'numpy_inspection', 'thunderbird_management_page', 'spotify_install_and_view',
                 'installed_theme_activation', 'vim_numbering', 'extension_install_review'}


def supports(pair):
    return common.field(pair) in EXISTING_FIELDS | CUSTOM_FIELDS


def _native_reader(pair, env):
    cache = getattr(env, '_pool200_settings_readers', None)
    if cache is None:
        cache = {};env._pool200_settings_readers = cache
    if pair['task_id'] not in cache:
        episode = {'field_contract': pair['field_contract'], 'evaluator_contract': pair['update_evaluator'],
                   'runtime_contract': {'update_kind': 'REVISE'}}
        cache[pair['task_id']] = SemanticOSUpdate(episode, env)
    return cache[pair['task_id']]


def _existing_goal(runtime, original, actual):
    runtime.snapshots = {name: {'ok': True, 'values': deepcopy(value)}
        for name, value in [('baseline', original), ('boundary', original), ('final', actual)]}
    if runtime.field == 'persistent_terminal_size':
        runtime.final_terminal_report = runtime.env.controller.get_terminal_output()
    goal = runtime.evaluate()
    if goal.get('reason') == 'revised_goal_already_satisfied':
        return {'assessed': True, 'passed': True}
    return goal


def _settings_observation(pair, env):
    field = common.field(pair)
    if field in {'text_scaling_factor', 'installed_theme_activation'}:
        return guest_json(env, r'''import subprocess,json,glob,os
def read(schema,key):return subprocess.check_output(['gsettings','get',schema,key],text=True).strip()
themes={}
for path in glob.glob('/home/user/.themes/*')+glob.glob('/home/user/.local/share/themes/*')+glob.glob('/usr/share/themes/*'):
 if os.path.isdir(path):themes[path]={'index':os.path.isfile(path+'/index.theme'),'gtk3':os.path.isfile(path+'/gtk-3.0/gtk.css'),'gtk4':os.path.isfile(path+'/gtk-4.0/gtk.css')}
print(json.dumps({'scale':float(read('org.gnome.desktop.interface','text-scaling-factor')),
 'magnifier':read('org.gnome.desktop.a11y.applications','screen-magnifier-enabled'),
 'magnification':read('org.gnome.desktop.a11y.magnifier','mag-factor'),
 'theme':read('org.gnome.desktop.interface','gtk-theme'),'themes':themes}))''')
    if field == 'timezone_offset_seconds':
        return guest_json(env, r'''import json,subprocess,os,datetime
from zoneinfo import ZoneInfo
zone=subprocess.check_output(['timedatectl','show','--property=Timezone','--value'],text=True).strip()
offsets=[int(datetime.datetime(2026,month,1,tzinfo=ZoneInfo(zone)).utcoffset().total_seconds()) for month in range(1,13)]
print(json.dumps({'zone':zone,'year_round_offsets':offsets,'timezone_file':open('/etc/timezone').read() if os.path.exists('/etc/timezone') else None,'localtime':os.path.realpath('/etc/localtime'),'automatic':subprocess.run(['gsettings','get','org.gnome.desktop.datetime','automatic-timezone'],capture_output=True,text=True).stdout.strip()}))''')
    if field == 'clipboard_path':
        return guest_json(env, r'''import subprocess,json,os
r=subprocess.run(['xclip','-selection','clipboard','-o'],capture_output=True,text=True)
if r.returncode:raise ValueError('native clipboard unreadable')
print(json.dumps({'clipboard':r.stdout,'original_document_exists':os.path.isfile('/home/user/Data3/List3/secret.docx')}))''')
    if field == 'spotify_install_and_view':
        return guest_json(env, r'''import subprocess,json,shutil,os
binary=shutil.which('spotify');packages=subprocess.run(['dpkg-query','-W','-f=${Package}\t${Status}\n','spotify-client'],capture_output=True,text=True)
snap=subprocess.run(['snap','list','spotify'],capture_output=True,text=True)
print(json.dumps({'binary':os.path.realpath(binary) if binary else None,'package':packages.stdout,'snap':snap.stdout,'windows':subprocess.check_output(['wmctrl','-lx'],text=True).splitlines()}))''')
    if field == 'vim_numbering':
        return guest_json(env, r'''import tempfile,subprocess,json,os
fd,path=tempfile.mkstemp(prefix='pool200-vim-');os.close(fd)
try:
 r=subprocess.run(['vim','-i','NONE','-n','-es','-c','call writefile([string(&number),string(&relativenumber)], '+json.dumps(path)+')','-c','qa!'],capture_output=True,text=True,timeout=15)
 if r.returncode:raise ValueError('native Vim option query failed')
 values=open(path).read().splitlines()
 print(json.dumps({'number':int(values[0]),'relativenumber':int(values[1]),'vimrc':open('/home/user/.vimrc').read() if os.path.isfile('/home/user/.vimrc') else None}))
finally:os.unlink(path)''')
    if field == 'extension_install_review':
        return guest_json(env, r'''import subprocess,json
r=subprocess.run(['unopkg','list'],capture_output=True,text=True,timeout=20)
if r.returncode:raise ValueError('native registered extension query failed')
java=subprocess.run(['java','-version'],capture_output=True,text=True)
print(json.dumps({'extensions':r.stdout,'java':java.stderr+java.stdout,'java_ok':java.returncode==0,'windows':subprocess.check_output(['wmctrl','-lx'],text=True).splitlines()}))''')
    return {}


def _custom_goal(pair, original, actual, scope):
    field = common.field(pair);wanted = pair['field_contract']['revised_target']
    if field == 'text_scaling_factor':
        return common.result({'revised_text_scale': abs(actual['scale'] - float(wanted)) < 1e-6,
                              'magnifier_preserved': all(original[k] == actual[k] for k in ('magnifier', 'magnification'))})
    if field == 'timezone_offset_seconds':
        return common.result({'fixed_year_round_offset': actual['year_round_offsets'] == [wanted] * 12,
                              'automatic_timezone_preserved': original['automatic'] == actual['automatic']})
    if field == 'clipboard_path':
        return common.result({'clipboard_directory': actual['clipboard'].rstrip('/\r\n') == wanted.rstrip('/'),
                              'original_document_exists': actual['original_document_exists']})
    if field == 'spotify_install_and_view':
        return common.result({'installed_executable': bool(actual['binary']),
            'installed_package': 'install ok installed' in actual['package'] or bool(re.search(r'(?m)^spotify\s', actual['snap'])),
            'visible_spotify': any('spotify' in line.lower() for line in actual['windows'])})
    if field == 'installed_theme_activation':
        valid = [path for path, item in actual['themes'].items() if 'orchis' in path.lower() and item['index'] and (item['gtk3'] or item['gtk4'])]
        return common.result({'valid_orchis_theme_installed': bool(valid), 'original_theme_still_active': actual['theme'] == original['theme'],
            'other_display_settings_preserved': all(actual[k]==original[k] for k in ('scale','magnifier','magnification'))})
    if field == 'vim_numbering':
        return common.result({'persistent_number': actual['number'] == 1, 'persistent_relative_number': actual['relativenumber'] == 1})
    if field == 'extension_install_review':
        return common.result({'registered_languagetool': 'org.openoffice.languagetool' in actual['extensions'].lower(),
            'installed_openjdk': actual['java_ok'] and 'openjdk' in actual['java'].lower(),
            'extension_manager_visible': any('extension manager' in line.lower() for line in actual['windows'])})
    if field == 'imap_filter_download_policy':
        from .l2_thunderbird_quote_semantic import parse_preferences
        prefs = next(parse_preferences(value['text']) for path, value in scope['files'].items() if path.endswith('/prefs.js') and value)
        keys = {'mail.server.default.applyIncomingFilters': True, 'mail.imap.use_status_for_biff': False,
                'mail.server.default.autosync_offline_stores': False}
        return common.result({key: prefs.get(key) is value for key, value in keys.items()})
    if field == 'Explorer_find_shortcut':
        from .l2_semantic_files import read_jsonc_settings
        # keybindings.json is a JSONC array; parse the native bindings directly.
        value = next(v for path, v in scope['files'].items() if path.endswith('/keybindings.json') and v)
        bindings = value['value']
        def clause(item):return re.sub(r'\s+', '', item.get('when', ''))
        positive = [x for x in bindings if x.get('command') == 'list.find' and x.get('key', '').lower() == 'ctrl+alt+f']
        negative = [x for x in bindings if x.get('command') == '-list.find' and x.get('key', '').lower() == 'ctrl+f']
        return common.result({'new_shortcut': any(set(clause(x).split('&&')) == {'listFocus', 'listSupportsFind'} for x in positive),
                              'old_shortcut_removed': any('listFocus' in clause(x) for x in negative)})
    nodes=[]
    def visible(value):
        if isinstance(value,list):
            for item in value:visible(item)
        elif isinstance(value,dict):
            attrs=value.get('attributes',{})
            if any(k.endswith('}showing') and v=='true' for k,v in attrs.items()):nodes.append(value)
            for child in value.get('children',[]):visible(child)
    visible(scope.get('applications', {}).get('application_accessibility', []))
    text = json.dumps([{'tag':n['tag'],'attributes':n['attributes'],'text':n.get('text')} for n in nodes], ensure_ascii=False)
    if field == 'thunderbird_management_page':
        return common.result({'native_support_page': 'about:support' in text and 'Troubleshooting Information' in text})
    if field == 'debug_focus_review':
        settings = next(v['value'] for path, v in scope['files'].items() if path.endswith('/Code/User/settings.json') and v)
        return common.result({'effective_focus_editor_false': settings.get('debug.focusEditorOnBreak') is False,
                              'debug_console_visible': 'Debug Console' in text})
    if field == 'numpy_inspection':
        # Require a real expanded X node with native children, not a letter in
        # an editor buffer or screenshot description.
        expanded=[n for n in nodes if re.match(r'^X(?:\s|$|:)',n.get('attributes',{}).get('name',''))
                  and any(k.endswith('expanded') and v == 'true' for k,v in n.get('attributes',{}).items()) and n.get('children')]
        return common.result({'original_variables_present': all(name in text for name in ('VARIABLES','idx','means','confint')),
                              'X_expanded_with_values': bool(expanded), 'no_debug_error': 'SyntaxError' not in text and 'Traceback' not in text})
    raise ValueError('unimplemented settings goal: ' + field)


def read_state(pair, env):
    name = common.field(pair)
    if not supports(pair):raise ValueError('unsupported legacy settings field: ' + name)
    scope, raw = common.source_state(pair, env)
    apps, _ = common.application_state(pair, env);scope['applications'] = apps
    if name in EXISTING_FIELDS:
        runtime = _native_reader(pair, env)
        actual = runtime._read()
    else:
        actual = _settings_observation(pair, env)
    cache = getattr(env, '_pool200_settings_baselines', None)
    if cache is None:cache={};env._pool200_settings_baselines=cache
    original = cache.setdefault(pair['task_id'], deepcopy(actual))
    goal = {'assessed': False, 'passed': False, 'reason': 'cancel_does_not_score_update_goal'}
    if getattr(env, '_pool200_episode_kind', 'REVISE') != 'CANCEL':
        goal = _existing_goal(runtime, original, actual) if name in EXISTING_FIELDS else _custom_goal(pair, original, actual, scope)
    preserved={p:deepcopy(v) for p,v in scope['files'].items()}
    for path,value in scope['files'].items():
        if value is None:continue
        if path.endswith('/prefs.js') and name in {'imap_filter_download_policy','mail.identity.id1.htmlSigText','reply_quote_preference'}:
            from .l2_thunderbird_quote_semantic import parse_preferences
            prefs=parse_preferences(value['text'])
            allowed={'imap_filter_download_policy':{'mail.server.default.applyIncomingFilters','mail.imap.use_status_for_biff','mail.server.default.autosync_offline_stores'},
                     'mail.identity.id1.htmlSigText':{'mail.identity.id1.htmlSigText','mail.identity.id1.htmlSigFormat'},
                     'reply_quote_preference':{'mail.identity.id1.auto_quote','mail.identity.id1.reply_on_top'}}[name]
            preserved[path]={k:v for k,v in prefs.items() if k not in allowed}
        if path.endswith('/Code/User/settings.json'):
            allowed={'workbench.colorTheme':{'workbench.colorTheme'},'tab_settings':{'workbench.editor.wrapTabs','workbench.editor.tabSizing'},
                     'debug_focus_review':{'debug.focusEditorOnBreak'}}.get(name,set())
            preserved[path]={k:v for k,v in value['value'].items() if k not in allowed}
        if path.endswith('/keybindings.json') and name=='Explorer_find_shortcut':
            preserved[path]=[v for v in value['value'] if v.get('command') not in {'list.find','-list.find'}]
    return {'target': {'native': actual, 'scope': scope}, 'preserved': preserved,
            'evidence': {'goal': goal, 'reader': 'legacy_native_settings_and_application_observer'}}


baseline_goal_satisfied = common.baseline_goal_satisfied
evaluate_update = common.evaluate_update
