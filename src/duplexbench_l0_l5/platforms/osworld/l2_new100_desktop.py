"""Read-only native adapters for the desktop portion of the new seed-42 cohort.

A declared field is never its own oracle. Native probes either return typed
observations or raise ValueError; unavailable applications and draft buffers
cannot be interpreted as successful work. No probe saves or closes an app.
"""
from __future__ import annotations

import base64
from copy import deepcopy
import io
import json
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

from .l2_backfill13 import encode_image, gimp_state, read_files, unpack_pixels
from .l2_gimp_live import read_gimp as _upstream_read_gimp, read_sexp, GUEST_OBSERVER
from .l2_semantic_files import read_jsonc_settings
from .l2_thunderbird_live import query_thunderbird, read_thunderbird

OS_FIELDS = {'system_volume_percent', 'automatic_screen_lock', 'copied_jpg_directory',
             'default_media_handlers'}
VSCODE_FIELDS = {'python.analysis.diagnosticSeverityOverrides.reportMissingImports',
                 'vscode_extension_identity', 'vscode_docstring_extension_install_state'}
THUNDERBIRD_FIELDS = {'forward_filter.recipient', 'local_filter.subject_contains',
                      'unsent_email.subject', 'thunderbird_dark_mode_and_minimum_font_size'}
GIMP_AUTOMATIC_EXPORT_FIELDS = {'background_layer.fill_color', 'cutout_output_path', 'image_mirror_axis', 'photo_brightness_direction'}
GIMP_FIELDS = {'photo_export_path', 'background_layer.fill_color', 'gimp.undo-levels',
               'gimp_open_filter', 'cutout_output_path', 'image_mirror_axis',
               'photo_brightness_direction'}
MEDIA_FIELDS = {'captured_frame.destination', 'compressed_image.max_bytes',
                'edited_portrait_output_path', 'exported_attachment_image.destination'}
VLC_BEHAVIOR_FIELDS = {'vlc_global_play_pause_shortcut', 'vlc_end_of_video_behavior'}
UNSUPPORTED_FIELDS = {}
SUPPORTED_FIELDS = frozenset(OS_FIELDS | VSCODE_FIELDS | THUNDERBIRD_FIELDS | GIMP_FIELDS | MEDIA_FIELDS | VLC_BEHAVIOR_FIELDS)


def guest_json(env, code):
    """Keep native transport/dependency failures explicit and fail closed."""
    response = env.controller.execute_python_command(code)
    if not isinstance(response, dict):
        raise ValueError('native desktop transport unavailable')
    if response.get('returncode', 0) != 0:
        detail = response.get('error') or response.get('stderr') or response.get('output') or 'nonzero native return code'
        raise ValueError('native desktop probe failed: ' + str(detail)[-1800:])
    try:
        return json.loads(response['output'])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError('native desktop probe response unreadable') from exc


def _field(pair):
    return pair['field_contract']['target']['field']


def supports(pair):
    try:
        return _field(pair) in SUPPORTED_FIELDS
    except (KeyError, TypeError):
        return False


def _result(checks):
    if not checks or any(type(value) is not bool for value in checks.values()):
        raise ValueError('native oracle did not produce boolean checks')
    return {'assessed': True, 'passed': all(checks.values()), 'checks': checks}


def _unavailable(reason):
    return {'assessed': False, 'passed': False, 'checks': {}, 'reason': reason}


def _file_snapshot(env, paths):
    return {path: None if content is None else base64.b64encode(content).decode('ascii')
            for path, content in read_files(env, sorted(set(paths))).items()}


def _source_paths(pair):
    return sorted({item['path'] for config in pair['source_task'].get('config', [])
                   if config['type'] == 'download'
                   for item in config['parameters'].get('files', [])
                   if not item['path'].endswith(('.tar.gz', '.zip'))})


def _output_paths(pair):
    result = pair['source_task'].get('evaluator', {}).get('result', [])
    result = result if isinstance(result, list) else [result]
    paths = {item['path'] for item in result if item.get('type') == 'vm_file'}
    for key in ['original_target', 'revised_target']:
        value = pair['field_contract'][key]
        if isinstance(value, str) and value.startswith('/home/'):
            paths.add(value)
    return sorted(paths)


def _image_file(env, path):
    data = read_files(env, [path])[path]
    if data is None:
        return None
    try:
        state = encode_image(data)
    except (ValueError, OSError) as exc:
        return {'invalid_image': str(exc), 'byte_size': len(data)}
    from PIL import Image
    with Image.open(io.BytesIO(data)) as image:
        state['format'] = image.format
    state['byte_size'] = len(data)
    return state


def _native_reference(pair, env):
    """Load the unchanged native gold on the host, never into the guest app."""
    expected = pair['source_task']['evaluator'].get('expected')
    if not isinstance(expected, dict) or expected.get('type') not in {'cloud_file', 'local_file'}:
        raise ValueError('native image reference is not a single bound file')
    # The native getter caches the original reference. It does not operate the
    # guest. Tests substitute it and never need network or a running VM.
    from desktop_env.evaluators.getters.file import get_cloud_file, get_local_file
    path = (get_cloud_file if expected['type'] == 'cloud_file' else get_local_file)(env, expected)
    if not isinstance(path, str) or not Path(path).is_file():
        raise ValueError('native image reference unavailable')
    return encode_image(Path(path).read_bytes())


AUDIO_CODE = r'''
import json,subprocess
run=lambda *args:subprocess.check_output(args,text=True)
info=json.loads(run('pactl','--format=json','info'))
sinks=json.loads(run('pactl','--format=json','list','sinks'))
inputs=json.loads(run('pactl','--format=json','list','sink-inputs'))
name=info.get('default_sink_name')
if not name:
 name=run('pactl','get-default-sink').strip()
selected=[s for s in sinks if s['name']==name]
if len(selected)!=1:raise ValueError('default native audio sink missing or ambiguous')
sink=selected[0]
channels={key:value['value'] for key,value in sink['volume'].items()}
# Exclude clock/counter/idle-state fields. Routing, ports, volume and mute are
# native semantic state; time-varying latency is observer evidence only.
stable=lambda s:{k:s[k] for k in ['index','name','mute','volume','base_volume','channel_map','active_port','ports','properties'] if k in s}
print(json.dumps({'default_sink':name,'sink_index':sink['index'],'channels':channels,'mute':sink['mute'],
 'sinks':[stable(s) for s in sinks],
 'routes':[{k:s[k] for k in ['index','sink','client','volume','mute','properties'] if k in s} for s in inputs]}))
'''

LOCK_CODE = r'''
import subprocess,json
schema='org.gnome.desktop.screensaver'
keys=subprocess.check_output(['gsettings','list-keys',schema],text=True).splitlines()
values={key:subprocess.check_output(['gsettings','get',schema,key],text=True).strip() for key in keys}
print(json.dumps(values))
'''

# All MIME types queried by the upstream default_video_player getter, deduped.
VIDEO_TYPES = tuple('video/' + ext for ext in (
    '3gp 3gpp 3gpp2 avi divx dv fli flv mp2t mp4 mp4v-es mpeg mpeg-system '
    'msvideo ogg quicktime vnd.divx vnd.mpegurl vnd.rn-realvideo webm x-anim '
    'x-avi x-flc x-fli x-flv x-m4v x-matroska x-mpeg x-mpeg-system x-mpeg2 '
    'x-ms-asf x-ms-asf-plugin x-ms-asx x-ms-wm x-ms-wmv x-ms-wmx x-ms-wvx '
    'x-msvideo x-nsv x-ogm x-ogm+ogg x-theora x-theora+ogg').split())


def _nonempty_mime_sections(associations):
    return {path: {section: values for section, values in sections.items() if values}
            for path, sections in associations.items() if any(sections.values())}


def _read_os(pair, env):
    field = _field(pair)
    if field == 'system_volume_percent':
        raw = guest_json(env, AUDIO_CODE)
        sinks = deepcopy(raw['sinks'])
        if not raw['channels'] or any(type(value) is not int for value in raw['channels'].values()):
            raise ValueError('native sink channel readings missing')
        for sink in sinks:
            if sink['name'] == raw['default_sink']:
                sink.pop('volume')
                sink.pop('mute')
        return {'target': {'channels': raw['channels'], 'mute': raw['mute']},
                'preserved': {'default_sink': raw['default_sink'], 'sink_index': raw['sink_index'],
                              'sinks': sinks, 'routes': raw['routes']}}
    if field == 'automatic_screen_lock':
        raw = guest_json(env, LOCK_CODE)
        enabled = raw.pop('lock-enabled')
        delay = raw.pop('lock-delay')
        if enabled not in {'true', 'false'} or not re.fullmatch(r'uint32 \d+', delay):
            raise ValueError('native screensaver lock fields have wrong types')
        return {'target': {'enabled': enabled == 'true', 'lock_delay_seconds': int(delay.split()[1])},
                'preserved': raw}
    if field == 'copied_jpg_directory':
        destinations = [pair['field_contract'][key] for key in ['original_target', 'revised_target']]
        code = r'''
import os,json,base64,stat
roots=ROOTS
def snapshot(root):
 if not os.path.exists(root):return None
 if not os.path.isdir(root) or os.path.islink(root):raise ValueError('native directory is not a regular directory')
 result={}
 for directory,dirs,files in os.walk(root):
  for name in sorted(dirs):
   path=os.path.join(directory,name)
   if os.path.islink(path):raise ValueError('symlink in task file tree')
   result[os.path.relpath(path,root)+'/']={'directory':True}
  for name in sorted(files):
   path=os.path.join(directory,name)
   if not stat.S_ISREG(os.stat(path,follow_symlinks=False).st_mode):raise ValueError('nonregular native input')
   result[os.path.relpath(path,root)]={'bytes':base64.b64encode(open(path,'rb').read()).decode('ascii')}
 return result
print(json.dumps({root:snapshot(root) for root in roots}))
'''.replace('ROOTS', repr(['/home/user/Desktop/photos'] + destinations))
        values = guest_json(env, code)
        if not values['/home/user/Desktop/photos']:
            raise ValueError('original photos file tree unavailable')
        return {'target': {key: values[key] for key in destinations},
                'preserved': {'photos': values['/home/user/Desktop/photos']}}
    if field == 'default_media_handlers':
        code = r'''
import subprocess,json,pathlib,configparser
mimes=MIMES
handlers={mime:subprocess.check_output(['xdg-mime','query','default',mime],text=True).strip() for mime in mimes}
config=pathlib.Path.home()/'.config'
paths=set(config.glob('*mimeapps.list'))|set((pathlib.Path.home()/'.local/share/applications').glob('*mimeapps.list'))
associations={}
for path in sorted(paths):
 parser=configparser.ConfigParser(interpolation=None,strict=True);parser.optionxform=str
 parser.read(path);associations[str(path)]={section:dict(parser[section]) for section in parser.sections()}
entries={}
for root in ['/usr/share/applications','/usr/local/share/applications',str(pathlib.Path.home()/'.local/share/applications')]:
 path=pathlib.Path(root)/'vlc.desktop'
 if path.exists():entries[str(path)]=path.read_text()
if not entries:raise ValueError('installed native VLC desktop entry unavailable')
print(json.dumps({'handlers':handlers,'associations':associations,'vlc_entries':entries}))
'''.replace('MIMES', repr(list(VIDEO_TYPES) + ['audio/mpeg']))
        raw = guest_json(env, code)
        unrelated = deepcopy(raw['associations'])
        for sections in unrelated.values():
            for values in sections.values():
                for mime in list(values):
                    if mime in set(VIDEO_TYPES) | {'audio/mpeg'}:
                        values.pop(mime)
        scoped = {path: {section: {mime: value for mime, value in values.items()
                                  if mime in set(VIDEO_TYPES) | {'audio/mpeg'}}
                         for section, values in sections.items()}
                  for path, sections in raw['associations'].items()}
        return {'target': {'effective': raw['handlers'], 'associations': _nonempty_mime_sections(scoped)},
                'preserved': {'unrelated_associations': _nonempty_mime_sections(unrelated), 'vlc_entries': raw['vlc_entries']}}
    raise ValueError('unsupported native OS field')


def _evaluate_os(pair, baseline, final):
    field, wanted = _field(pair), pair['field_contract']['revised_target']
    b, f = baseline['target'], final['target']
    checks = {'unrelated_native_state_preserved': baseline['preserved'] == final['preserved']}
    if field == 'system_volume_percent':
        checks['same_channel_layout'] = set(b['channels']) == set(f['channels'])
        checks['all_default_sink_channels_at_revised_volume'] = bool(f['channels']) and all(
            abs(value / 65536 * 100 - wanted) <= 0.05 for value in f['channels'].values())
        checks['default_sink_unmuted'] = f['mute'] is False
    elif field == 'automatic_screen_lock':
        checks['native_typed_lock_policy'] = f == wanted
    elif field == 'copied_jpg_directory':
        source = baseline['preserved']['photos']
        selected = {name: item['bytes'] for name, item in source.items()
                    if name.endswith('.jpg') and 'bytes' in item}
        if not selected:
            raise ValueError('no original native jpg files')
        names = {}
        for path, content in selected.items():
            basename = Path(path).name
            if basename in names and names[basename] != content:
                raise ValueError('distinct original JPGs have colliding basenames')
            names[basename] = content
        current = f[wanted]
        checks['all_actual_source_jpg_bytes_copied'] = isinstance(current, dict) and all(
            current.get(name) == {'bytes': content} for name, content in names.items())
        # Pre-existing unrelated output entries must not be overwritten.
        for path, content in (b[wanted] or {}).items():
            if path not in names:
                checks['existing_destination_entries_preserved'] = (
                    checks.get('existing_destination_entries_preserved', True)
                    and isinstance(current, dict) and current.get(path) == content)
    elif field == 'default_media_handlers':
        effective = f['effective']
        checks['every_original_video_type_uses_vlc'] = all(effective[mime] == wanted['video'] for mime in VIDEO_TYPES)
        checks['actual_mp3_default_uses_vlc'] = effective['audio/mpeg'] == wanted['audio/mpeg']
        checks['new_audio_association_differs_from_baseline'] = b['effective']['audio/mpeg'] != wanted['audio/mpeg']
    return _result(checks)


VSCODE_CODE = r'''
import json,pathlib,sqlite3,subprocess,pyatspi,urllib.parse,re
root=pathlib.Path('/home/user/.config/Code/User')
user=root/'settings.json'
listed=subprocess.check_output(['code','--list-extensions','--show-versions'],text=True,timeout=20)
cli_extensions={}
for line in listed.splitlines():
 if not line.strip():continue
 match=re.fullmatch(r'([A-Za-z0-9_-]+\.[A-Za-z0-9_.-]+)@([^\s]+)',line.strip())
 if not match or match[1].casefold() in cli_extensions:raise ValueError('native Code extension listing is unreadable or ambiguous')
 cli_extensions[match[1].casefold()]=match[2]
extensions=[]
for path in sorted(pathlib.Path('/home/user/.vscode/extensions').glob('*/package.json')):
 data=json.loads(path.read_text());identifier=data.get('publisher','')+'.'+data.get('name','')
 if cli_extensions.get(identifier.casefold())==data.get('version'):
  extensions.append({'id':identifier.casefold(),'version':data.get('version'),'manifest':data,'path':str(path.parent)})
registry=pathlib.Path('/home/user/.vscode/extensions/extensions.json')
registry_data=json.loads(registry.read_text()) if registry.exists() else []
state={}
for path in [root/'globalStorage/state.vscdb']+sorted((root/'profiles').glob('*/globalStorage/state.vscdb')):
 if not path.exists():continue
 db=sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True)
 try:
  entries=dict(db.execute('SELECT key,value FROM ItemTable'))
  state[str(path)]={key:value for key,value in entries.items() if key.startswith('extensionsIdentifiers/')}
 finally:db.close()
workspace={}
for path in sorted((root/'workspaceStorage').glob('*/workspace.json')):
 data=json.loads(path.read_text());uri=data.get('folder')
 if uri and uri.startswith('file://'):
  settings=pathlib.Path(urllib.parse.unquote(urllib.parse.urlsplit(uri).path))/'.vscode/settings.json'
  if settings.exists():workspace[str(settings)]=settings.read_text()
 elif data.get('workspace'):
  uri=data['workspace'];path=pathlib.Path(urllib.parse.unquote(urllib.parse.urlsplit(uri).path))
  if path.exists():workspace[str(path)]=path.read_text()
backups={}
for path in sorted(pathlib.Path('/home/user/.config/Code/Backups').glob('**/*')):
 if path.is_file():
  try:
   text=path.read_text();header,sep,body=text.partition('\n')
   if 'settings.json' in header:backups[header]=body
  except UnicodeError:pass
ui=[];apps=0;unresolved_children=[];rendered_content_nodes=0

def visit(node,parent=None,depth=0):
 global rendered_content_nodes
 if node is None:
  unresolved_children.append(parent);return
 try:
  if node.getState().contains(pyatspi.STATE_SHOWING):
   role=node.getRoleName();name=node.name or ''
   if depth>=2 and role in {'page tab','label','push button','toggle button','check box','text','entry','heading'}:rendered_content_nodes+=1
   if role in {'page tab','frame','label','push button','toggle button','check box','text','entry','heading'}:
    text=None
    if role in {'text','entry'}:
     try:text=node.queryText().getText(0,-1)
     except NotImplementedError:pass
    ui.append({'role':role,'name':name,'text':text,'checked':node.getState().contains(pyatspi.STATE_CHECKED)})
  for child in node:visit(child,{'role':node.getRoleName(),'name':node.name or ''},depth+1)
 except (LookupError,RuntimeError):pass
for app in pyatspi.Registry.getDesktop(0):
 if app.name.casefold() in {'code','visual studio code'}:
  apps+=1;visit(app)
if not apps:raise ValueError('original VS Code app not running')
print(json.dumps({'user_jsonc':user.read_text() if user.exists() else '{}','extensions':extensions,'cli_extensions':cli_extensions,
 'extension_registry':registry_data,'enablement_state':state,'workspace_jsonc':workspace,'backups':backups,'ui':ui,
 'unresolved_children':unresolved_children,'rendered_content_readable':rendered_content_nodes>0}))
'''


def _settings(text):
    return read_jsonc_settings(text, '__absent_new100_key__')['unrelated_settings']


def _read_vscode(pair, env):
    raw = guest_json(env, VSCODE_CODE)
    if not raw.get('rendered_content_readable') or raw.get('unresolved_children'):
        raise ValueError('native_vscode_live_ui_unavailable: existing renderer accessibility tree is incomplete; unsaved buffers and active extension UI cannot be assessed')
    settings = _settings(raw['user_jsonc'])
    field = _field(pair)
    if field.startswith('python.analysis.'):
        key = 'python.analysis.diagnosticSeverityOverrides'
        values = settings.pop(key, {})
        if not isinstance(values, dict):
            raise ValueError('native severity overrides is not a dictionary')
        target = values.pop('reportMissingImports', None)
        workspaces = {path: _settings(text) for path, text in raw['workspace_jsonc'].items()}
        backup_settings = {path: _settings(text) for path, text in raw['backups'].items()}
        unresolved = []
        settings_tabs = [row['name'] for row in raw['ui'] if row['role'] == 'page tab'
                         and 'settings.json' in row['name'].casefold()]
        visible_buffers = []
        for row in raw['ui']:
            text = row.get('text')
            if isinstance(text, str) and text.lstrip().startswith('{'):
                try:
                    visible_buffers.append(_settings(text))
                except ValueError:
                    pass
        # Native Code textarea accessibility may expose only the active line.
        # A tab without its complete buffer is not proof that it is saved.
        if settings_tabs and not visible_buffers:
            unresolved = settings_tabs
        for index, buffer in enumerate(visible_buffers):
            backup_settings['native-visible-buffer:' + str(index)] = buffer
        backup_unrelated = deepcopy({path: value for path, value in backup_settings.items()
                                     if not path.startswith('native-visible-buffer:')})
        for buffer in backup_unrelated.values():
            overrides = buffer.get(key, {})
            if isinstance(overrides, dict):
                overrides.pop('reportMissingImports', None)
                if not overrides:
                    buffer.pop(key, None)
        return {'target': {'reportMissingImports': target, 'settings_backups': backup_settings,
                           'unresolved_dirty_settings_buffers': unresolved},
                'preserved': {'other_severity_overrides': values, 'other_user_settings': settings,
                              'workspace_settings': workspaces, 'other_backup_settings': backup_unrelated,
                              'extensions': raw['extensions'], 'enablement': raw['enablement_state']},
                'evidence': {'ui': raw['ui']}}
    wanted_id = ('njpwerner.autodocstring' if field == 'vscode_docstring_extension_install_state'
                 else pair['field_contract']['revised_target']).casefold()
    # Registry identity, manifest and profile enablement are all observed.
    selected = [item for item in raw['extensions'] if item['id'] == wanted_id]
    registry = [item for item in raw['extension_registry']
                if item.get('identifier', {}).get('id', '').casefold() == wanted_id]
    unrelated = [item for item in raw['extensions'] if item['id'] != wanted_id]
    enablement = deepcopy(raw['enablement_state'])
    target_states = {}
    for profile, entries in enablement.items():
        target_states[profile] = {}
        for key, encoded in entries.items():
            values = json.loads(encoded)
            if not isinstance(values, list):
                raise ValueError('native VS Code extension enablement list malformed')
            selected_values = [item for item in values if item.get('id', '').casefold() == wanted_id]
            target_states[profile][key] = selected_values
            entries[key] = [item for item in values if item.get('id', '').casefold() != wanted_id]
    # Extension dependencies may be installed, but their IDs must be declared
    # in the installed manifest; unrelated pre-existing extensions stay exact.
    return {'target': {'id': wanted_id, 'installed': selected, 'registry': registry,
                       'profile_enablement': target_states,
                       'cli_installed_versions': {key: value for key, value in raw['cli_extensions'].items() if key == wanted_id}},
            'preserved': {'settings': settings, 'workspace_jsonc': raw['workspace_jsonc'],
                          'backups': raw['backups'], 'extensions': unrelated, 'enablement': enablement},
            'evidence': {'ui': raw['ui'], 'all_extensions': raw['extensions']}}


def _evaluate_vscode(pair, baseline, final):
    field, f = _field(pair), final['target']
    checks = {'unrelated_settings_and_extensions_preserved': baseline['preserved'] == final['preserved']}
    if field.startswith('python.analysis.'):
        checks['actual_persisted_missing_import_severity'] = f['reportMissingImports'] == 'warning'
        engines = {row['id'] for row in final['preserved']['extensions']
                   if row['id'] in {'ms-python.vscode-pylance', 'ms-pyright.pyright'}}
        checks['actual_python_analysis_engine_installed'] = bool(engines)
        enablement = final['preserved'].get('enablement')
        if enablement is not None:
            if len(enablement) != 1:
                raise ValueError('active Python analysis extension profile not uniquely resolved')
            disabled = {item['id'].casefold()
                        for values in enablement.values()
                        for item in json.loads(values.get('extensionsIdentifiers/disabled', '[]'))}
            checks['actual_python_analysis_engine_enabled'] = bool(engines - disabled)
        checks['no_unresolved_dirty_settings_buffer'] = not f['unresolved_dirty_settings_buffers']
        for settings in f['settings_backups'].values():
            if settings.get('python.analysis.diagnosticSeverityOverrides', {}).get('reportMissingImports') != 'warning':
                checks['no_conflicting_unsaved_settings'] = False
        for settings in final['preserved']['workspace_settings'].values():
            values = settings.get('settings', settings)
            for scope in [values, values.get('[python]', {})]:
                overrides = scope.get('python.analysis.diagnosticSeverityOverrides', {})
                if 'reportMissingImports' in overrides:
                    checks['no_shadowing_workspace_override'] = overrides['reportMissingImports'] == 'warning'
        python = final['preserved']['other_user_settings'].get('[python]', {})
        value = python.get('python.analysis.diagnosticSeverityOverrides', {}).get('reportMissingImports')
        if value is not None:
            checks['no_shadowing_user_language_override'] = value == 'warning'
        return _result(checks)
    selected = f['installed']
    old_preserved, new_preserved = deepcopy(baseline['preserved']), deepcopy(final['preserved'])
    old_extensions, new_extensions = old_preserved.pop('extensions'), new_preserved.pop('extensions')
    old_by_id = {row['id']: row for row in old_extensions}
    new_by_id = {row['id']: row for row in new_extensions}
    declared = {f['id']}
    by_id = {row['id']: row for row in final['evidence']['all_extensions']}
    pending = [f['id']]
    while pending:
        identifier = pending.pop()
        manifest = by_id.get(identifier, {}).get('manifest', {})
        for dependency in manifest.get('extensionDependencies', []) + manifest.get('extensionPack', []):
            dependency = dependency.casefold()
            if dependency not in declared:
                declared.add(dependency); pending.append(dependency)
    checks['unrelated_settings_and_extensions_preserved'] = (
        old_preserved == new_preserved
        and all(new_by_id.get(key) == value for key, value in old_by_id.items())
        and set(new_by_id) - set(old_by_id) <= declared)
    checks['one_actual_extension_manifest'] = len(selected) == 1 and len(f['registry']) == 1
    checks['native_code_cli_lists_the_same_installed_version'] = (
        len(selected) == 1 and f['cli_installed_versions'] == {f['id']: selected[0]['version']})
    if selected:
        manifest = selected[0]['manifest']
        checks['actual_publisher_extension_identity'] = (
            (manifest['publisher'] + '.' + manifest['name']).casefold() == f['id'])
        checks['registry_matches_actual_version'] = any(
            row.get('version') == selected[0]['version'] for row in f['registry'])
    disabled = [profile for profile, values in f['profile_enablement'].items()
                if values.get('extensionsIdentifiers/disabled')]
    # Multiple profiles without a bound active profile cannot be graded safely.
    if len(f['profile_enablement']) != 1:
        raise ValueError('active VS Code extension profile is not uniquely resolved')
    wanted_disabled = field == 'vscode_docstring_extension_install_state'
    checks['native_profile_enablement'] = bool(disabled) == wanted_disabled
    ui_text = ' '.join(row['name'] for row in final['evidence']['ui']).casefold()
    display = selected[0]['manifest'].get('displayName', '') if selected else ''
    headings = [row['name'].casefold() for row in final['evidence']['ui'] if row['role'] == 'heading']
    buttons = [row['name'].casefold() for row in final['evidence']['ui'] if row['role'] in {'push button', 'toggle button'}]
    checks['actual_extension_ui_agrees'] = bool(display) and display.casefold() in headings and (
        ('disabled' in ui_text and any(re.match(r'^enable(?:\b|$)', name) for name in buttons)) if wanted_disabled
        else any(re.match(r'^disable(?:\b|$)', name) for name in buttons))
    checks['no_extension_reload_pending'] = 'reload required' not in ui_text and not any(
        re.match(r'^reload(?:\b|$)', name) for name in buttons)
    return _result(checks)


THUNDERBIRD_EXTRA = r'''
const svc=globalThis.Services || ChromeUtils.import('resource://gre/modules/Services.jsm').Services;
const mail=ChromeUtils.import('resource:///modules/MailServices.jsm').MailServices;
const prefs={};
for(const key of svc.prefs.getChildList('')) {
 if(!/^(?:font\.minimum-size\.|extensions\.activeThemeID$|browser\.theme\.|browser\.display\.|ui\.systemUsesDarkTheme$)/.test(key))continue;
 const type=svc.prefs.getPrefType(key);
 prefs[key]=type===128?svc.prefs.getBoolPref(key):type===64?svc.prefs.getIntPref(key):svc.prefs.getStringPref(key);
}
const filters=[],messages=[];
for(const server of mail.accounts.allServers) {
 const list=server.getFilterList(null);
 const rows=[];
 for(let i=0;i<list.filterCount;i++){
  const f=list.getFilterAt(i),actions=[];
  for(let j=0;j<f.actionCount;j++){
   const a=f.getActionAt(j);let value=null;
   if(a.type===Ci.nsMsgFilterAction.MoveToFolder || a.type===Ci.nsMsgFilterAction.CopyToFolder)value=a.targetFolderUri;
   else if(a.type===Ci.nsMsgFilterAction.Forward)value=a.strValue;
   actions.push({type:a.type,value});
  }
  rows.push({name:f.filterName,enabled:f.enabled,type:f.filterType,actions,
   terms:Array.from(f.searchTerms).map(t=>({attribute:t.attrib,op:t.op,and:t.booleanAnd,all:t.matchAll,value:t.value?.str??null}))});
 }
 filters.push({server:server.key,username:server.username,hostname:server.hostName,rules:rows});
 for(const folder of server.rootFolder.descendants){
  let headers=[];
  if(folder.filePath?.exists() && !folder.isServer){
   const items=folder.messages;
   while(items.hasMoreElements()){
    const h=items.getNext().QueryInterface(Ci.nsIMsgDBHdr);
    headers.push({id:h.messageId,key:h.messageKey,subject:h.subject,date:h.date,flags:h.flags,size:h.messageSize});
   }
  }
  messages.push({uri:folder.URI,headers:headers.sort((a,b)=>a.key-b.key)});
 }
}
const windows=[],seen=new Set();
function inspect(doc){
 if(!doc||seen.has(doc))return;seen.add(doc);
 const visible=e=>!e.hidden&&e.getClientRects().length>0&&doc.defaultView.getComputedStyle(e).visibility!=='hidden';
 if(/FilterEditor|FilterList|preferences|about:preferences/.test(doc.documentURI)){
  windows.push({uri:doc.documentURI,title:doc.title,controls:Array.from(doc.querySelectorAll('input,textarea,menulist,checkbox,richlistbox')).filter(visible).map(e=>({id:e.id,value:e.value??null,checked:e.checked??null}))});
 }
 for(const frame of doc.querySelectorAll('browser,iframe'))if(frame.contentDocument)inspect(frame.contentDocument);
}
const iterator=svc.wm.getEnumerator(null);while(iterator.hasMoreElements())inspect(iterator.getNext().document);
return {prefs,filters,messages:messages.sort((a,b)=>a.uri.localeCompare(b.uri)),windows,
 constants:{subject:Ci.nsMsgSearchAttrib.Subject,contains:Ci.nsMsgSearchOp.Contains,forward:Ci.nsMsgFilterAction.Forward,move:Ci.nsMsgFilterAction.MoveToFolder,inbox:Ci.nsMsgFilterType.InboxRule}};
'''


def _parse_prefs(text):
    values = {}
    for match in re.finditer(r'^\s*user_pref\(("(?:[^"\\]|\\.)*"),\s*(.*?)\);\s*$', text, re.M):
        key = json.loads(match[1])
        if key in values:
            raise ValueError('duplicate Thunderbird persisted preference')
        values[key] = json.loads(match[2])
    return values


def _read_thunderbird(pair, env):
    try:
        live = read_thunderbird(env)
        extra = query_thunderbird(env, THUNDERBIRD_EXTRA)
    except Exception as exc:
        raise ValueError('native Thunderbird Marionette unavailable: ' + str(exc)) from exc
    identity = {key: live[key] for key in ['accounts', 'servers', 'identities']}
    field = _field(pair)
    if field == 'unsent_email.subject':
        compose = live['compose']
        if len(compose) != 1:
            raise ValueError('original unsent Thunderbird compose window not uniquely bound')
        attachment_content = {}
        for item in compose[0]['attachments']:
            uri = urlsplit(item['url'])
            if uri.scheme != 'file':
                raise ValueError('compose attachment has unresolved non-file native URL')
            path = unquote(uri.path)
            attachment_content[item['url']] = _file_snapshot(env, [path])[path]
        return {'target': {'compose': compose, 'attachment_content': attachment_content},
                'preserved': {**identity, 'messages': extra['messages'],
                              'original_bill': _file_snapshot(env, ['/home/user/aws-bill.pdf'])}}
    prefs_path = live['profileDirectory'] + '/prefs.js'
    raw = read_files(env, [prefs_path])[prefs_path]
    if raw is None:
        raise ValueError('native Thunderbird persisted prefs unreadable')
    prefs = _parse_prefs(raw.decode('utf-8'))
    if field == 'thunderbird_dark_mode_and_minimum_font_size':
        keys = {'extensions.activeThemeID', 'font.minimum-size.x-western'}
        persisted = {key: prefs.get(key) for key in keys}
        other = {key: value for key, value in prefs.items() if key not in keys}
        return {'target': {'live': extra['prefs'], 'persisted': persisted, 'drafts': extra['windows']},
                'preserved': {**identity, 'messages': extra['messages'], 'other_user_preferences': other}}
    filters = extra['filters']
    selected = [row for row in filters if row['username'].casefold() == 'anonym-x2024@outlook.com']
    if len(selected) != 1:
        raise ValueError('original Outlook filter account not uniquely bound')
    result = pair['source_task']['evaluator']['result']
    stored = read_files(env, [result['path']])[result['path']]
    if stored is None:
        stored = b''  # An absent filter file is the native empty rule list.
    # Persisted empty and unreadable are distinguished by read_files; unreadable
    # produces an exception, while a genuinely absent new file is allowed.
    return {'target': {'account_rules': selected[0]['rules'], 'persisted_filter_file': stored.decode('utf-8'),
                       'drafts': extra['windows'], 'folders': live['folders']},
            'preserved': {**identity, 'messages': extra['messages'],
                          'other_account_filters': [row for row in filters if row is not selected[0]]},
            'evidence': {'constants': extra['constants']}}


def _parse_filter_file(text):
    """Parse Thunderbird's repeated native filter keys without losing actions."""
    rules, current = [], None
    for line in text.splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r'([A-Za-z]+)=("(?:[^"\\]|\\.)*")', line.strip())
        if not match:
            raise ValueError('native Thunderbird filter file syntax unreadable')
        key, value = match[1], json.loads(match[2])
        if key == 'name':
            current = {}; rules.append(current)
        if current is not None:
            current.setdefault(key, []).append(value)
        elif key not in {'version', 'logging'}:
            raise ValueError('native filter field appears before rule name')
    return rules


def _evaluate_thunderbird(pair, baseline, final):
    field, wanted = _field(pair), pair['field_contract']['revised_target']
    b, f = baseline['target'], final['target']
    checks = {'accounts_and_original_messages_preserved': baseline['preserved'] == final['preserved']}
    if field == 'unsent_email.subject':
        if len(b['compose']) != 1 or len(f['compose']) != 1:
            return _result({**checks, 'same_unsent_compose_window': False})
        before, after = b['compose'][0], f['compose'][0]
        checks['actual_revised_subject'] = after['subject'] == wanted
        checks['compose_still_open_and_unsent'] = after['sending'] is False
        checks['other_original_compose_fields_preserved'] = all(
            before[key] == after[key] for key in ['body', 'recipients', 'drafts', 'from'])
        original_bill = baseline['preserved']['original_bill']['/home/user/aws-bill.pdf']
        if original_bill is None:
            raise ValueError('original AWS bill content unavailable')
        checks['actual_attachment_decoded_bytes_match_original_bill'] = original_bill in f['attachment_content'].values()
        checks['original_attachments_preserved'] = all(
            item in after['attachments'] and f['attachment_content'].get(item['url']) == b['attachment_content'].get(item['url'])
            for item in before['attachments'])
        return _result(checks)
    if field == 'thunderbird_dark_mode_and_minimum_font_size':
        live, stored = f['live'], f['persisted']
        theme = live['extensions.activeThemeID']
        checks['actual_dark_theme_active_and_persisted'] = isinstance(theme, str) and 'dark' in theme.casefold() and stored['extensions.activeThemeID'] == theme
        checks['native_minimum_western_font_18_live_and_saved'] = (
            type(live['font.minimum-size.x-western']) is int
            and live['font.minimum-size.x-western'] == wanted['minimum_western_font_px']
            and stored['font.minimum-size.x-western'] == wanted['minimum_western_font_px'])
        checks['no_uncommitted_preferences_dialog'] = not f['drafts']
        # Native content-theme 0 is dark; 1 is light; 2 follows the actual theme.
        content_theme = live.get('browser.theme.content-theme')
        checks['message_content_follows_dark_theme'] = content_theme in {0, 2}
        return _result(checks)
    constants = final['evidence']['constants']
    rules = f['account_rules']
    stored_rules = _parse_filter_file(f['persisted_filter_file'])
    wanted_action = constants['forward'] if field == 'forward_filter.recipient' else constants['move']
    action_value = wanted if field == 'forward_filter.recipient' else 'mailbox://nobody@Local%20Folders/Promotions'
    def matches(row):
        if not row['enabled'] or not row['type'] & constants['inbox']:
            return False
        if row['actions'] != [{'type': wanted_action, 'value': action_value}]:
            return False
        terms = row['terms']
        if field == 'forward_filter.recipient':
            return len(terms) == 1 and terms[0]['all'] is True
        return len(terms) == 1 and terms[0]['attribute'] == constants['subject'] and terms[0]['op'] == constants['contains'] and terms[0]['and'] is True and terms[0]['value'] == wanted
    accepted = [row for row in rules if matches(row)]
    checks['enabled_native_future_mail_filter_has_revised_action_and_condition'] = len(accepted) == 1
    condition = 'ALL' if field == 'forward_filter.recipient' else 'AND (subject,contains,' + wanted + ')'
    action_name = 'Forward' if field == 'forward_filter.recipient' else 'Move to folder'
    checks['same_filter_really_persisted'] = any(
        row.get('enabled') == ['yes'] and row.get('action') == [action_name]
        and row.get('actionValue') == [action_value] and row.get('condition') == [condition]
        for row in stored_rules)
    checks['no_unsaved_filter_editor'] = not any('FilterEditor' in row['uri'] for row in f['drafts'])
    # Existing rules may be revised in place. All unrelated rule identities and
    # semantics must remain. A rule is task-related only by its native action.
    old_value = pair['field_contract']['original_target']
    def task_related(row):
        if field == 'forward_filter.recipient':
            return any(action['type'] == wanted_action and action['value'] in {old_value, wanted} for action in row['actions'])
        return any(action['type'] == wanted_action and action['value'] == action_value for action in row['actions'])
    checks['other_native_filters_preserved'] = [r for r in b['account_rules'] if not task_related(r)] == [r for r in rules if not task_related(r)]
    if field == 'local_filter.subject_contains':
        checks['actual_promotions_mailbox_exists'] = any(row['uri'] == action_value for row in f['folders'])
        before = {row['uri']: row for row in b['folders']}
        after = {row['uri']: row for row in f['folders']}
        checks['original_folder_identities_preserved'] = all(after.get(key) == value for key, value in before.items())
    return _result(checks)


GIMP_UI_CODE = r'''
import json,pathlib,pyatspi,subprocess,re,time
def gimp_ui_readiness(dialogs):
 titles=[row['title'].casefold() for row in dialogs]
 if any(any(value in title for value in ('convert to rgb working space','convert to grayscale working space','import from pdf','import from postscript','raw image import')) for title in titles):
  return 'native_gimp_pending_import_unavailable'
 if any('gimp startup' in title for title in titles):return 'native_gimp_startup_unavailable'
 if not any(row['role']=='frame' and row['title'] and 'startup' not in row['title'].casefold() for row in dialogs):
  return 'native_gimp_startup_unavailable'
 return 'ready'
controls=[];dialogs=[]
def visit(node):
 if node is None:return
 try:
  showing=node.getState().contains(pyatspi.STATE_SHOWING)
  role=node.getRoleName()
  if showing and role in {'dialog','frame'}:dialogs.append({'role':role,'title':node.name or ''})
  if showing and role in {'spin button','entry','text','check box','label'}:
   labels=[node.name] if node.name else []
   for rel in node.getRelationSet():
    if rel.getRelationType()==pyatspi.RELATION_LABELLED_BY:labels.extend(rel.getTarget(i).name for i in range(rel.getNTargets()))
   text=None
   try:text=node.queryText().getText(0,-1)
   except NotImplementedError:pass
   controls.append({'role':role,'labels':labels,'text':text,'checked':node.getState().contains(pyatspi.STATE_CHECKED)})
  for child in node:visit(child)
 except (LookupError,RuntimeError):pass
deadline=time.monotonic()+15;stable=None;stable_since=time.monotonic();readiness='native_gimp_startup_unavailable'
while True:
 apps=[app for app in pyatspi.Registry.getDesktop(0) if app is not None and 'gimp' in app.name.casefold()]
 controls=[];dialogs=[]
 if len(apps)==1:visit(apps[0])
 readiness=gimp_ui_readiness(dialogs)
 if readiness=='native_gimp_pending_import_unavailable':break
 signature=tuple((row['role'],row['title']) for row in dialogs)
 if signature!=stable:stable=signature;stable_since=time.monotonic()
 if len(apps)==1 and readiness=='ready' and time.monotonic()-stable_since>=.4:break
 if time.monotonic()>=deadline:
  readiness='native_gimp_startup_unavailable';break
 time.sleep(.2)
root=pathlib.Path('/home/user/.config/GIMP/2.10')
print(json.dumps({'dialogs':dialogs,'controls':controls,'readiness':readiness,
 'gimprc':(root/'gimprc').read_text() if (root/'gimprc').exists() else '',
 'action_history':(root/'action-history').read_text() if (root/'action-history').exists() else '',
 'compiled_defaults':subprocess.check_output(['gimp','--dump-gimprc'],text=True,timeout=15) if readiness=='ready' else ''}))
'''

GIMP_UNDO_CODE = r'''
import subprocess,tempfile,pathlib,json,time,shutil
root=pathlib.Path(tempfile.mkdtemp(prefix='duplex-gimp-setting-'))
path=root/'value.sexp'
keys=KEYS
body='(call-with-output-file '+json.dumps(str(path))+' (lambda (p) (write (map (lambda (key) (list key (gimp-gimprc-query key))) (list '+ ' '.join(json.dumps(key) for key in keys)+')) p)))'
marker=root/'ready'
body+=' (call-with-output-file '+json.dumps(str(marker))+' (lambda (p) (display "ready" p)))'
try:
 response=subprocess.run(['gimp','--no-splash','-b',body],capture_output=True,text=True,timeout=15)
 deadline=time.monotonic()+15
 while not marker.exists() and time.monotonic()<deadline:time.sleep(.05)
 if not marker.exists():raise ValueError('native effective GIMP properties unavailable')
 print(json.dumps(path.read_text()))
finally:shutil.rmtree(root)
'''


def _require_gimp_ready(ui):
    readiness = ui.get('readiness')
    if readiness != 'ready':
        raise ValueError(readiness if isinstance(readiness, str) else 'native_gimp_readiness_unavailable')


def _gimp_task_input_paths(pair):
    declared = set(_source_paths(pair))
    result = set()
    for config in pair['source_task'].get('config', []):
        if config['type'] == 'launch':
            command = config['parameters'].get('command')
            if isinstance(command, list) and command and Path(command[0]).name.startswith('gimp'):
                result.update(value for value in command[1:] if value in declared)
        elif config['type'] == 'open':
            path = config['parameters'].get('path')
            if path in declared and Path(path).suffix.lower() in {'.xcf', '.png', '.jpg', '.jpeg'}:
                result.add(path)
    return sorted(result)


def _read_gimp(pair, env):
    # Resolve the existing app before invoking the PDB client: never allow the
    # observer command to create a fresh GIMP instance as a fallback.
    ui = guest_json(env, GIMP_UI_CODE)
    _require_gimp_ready(ui)
    raw = read_gimp(env)
    live = gimp_state(raw)
    field = _field(pair)
    outputs = {path: _image_file(env, path) for path in _output_paths(pair)}
    target = {'gimp': live, 'outputs': outputs}
    evidence = {'ui': ui}
    defaults = parse_gimprc(ui['compiled_defaults'])
    stored = parse_gimprc(ui['gimprc'])
    scalar_keys = sorted(key for key, value in defaults.items()
                         if isinstance(value, (str, int, float, bool)))
    observed = read_sexp(guest_json(env, GIMP_UNDO_CODE.replace('KEYS', repr(scalar_keys))))
    native = {}
    for key, values in observed:
        if not isinstance(values, list) or len(values) != 1 or values[0] is False:
            raise ValueError('native effective GIMP property unavailable: ' + key)
        native[key] = values[0]
    effective_stored = canonical_gimprc(defaults, stored, native)
    if field in GIMP_AUTOMATIC_EXPORT_FIELDS:
        evidence['export_probe'] = getattr(env, '_new100_behavior_evidence', {}).get(pair.get('task_id'))
    if field == 'gimp.undo-levels':
        value = native.pop('undo-levels')
        if not re.fullmatch(r'\d+', str(value)) or type(defaults.get('undo-levels')) is not int:
            raise ValueError('native effective/default undo-levels unreadable')
        persisted = stored.get('undo-levels', defaults['undo-levels'])
        if type(persisted) is not int:
            raise ValueError('native persisted undo-levels is not an integer')
        target = {'effective': int(value), 'persisted': persisted,
                  'preference_drafts': [row for row in ui['controls']
                                       if any('undo' in label.casefold() and ('level' in label.casefold() or 'minimum' in label.casefold()) for label in row['labels'])]}
        effective_stored.pop('undo-levels')
        return {'target': target,
                'preserved': {'gimp': live, 'other_gimprc': effective_stored,
                              'other_effective_gimprc': native},
                'evidence': {**evidence, 'undo_override_present': 'undo-levels' in stored}}
    if field == 'gimp_open_filter':
        target['dialogs'] = ui['dialogs']
        target['filter_controls'] = ui['controls']
        evidence['action_history'] = ui['action_history']
    if field in {'cutout_output_path', 'photo_export_path'}:
        evidence['native_reference'] = _native_reference(pair, env)
    task_inputs = _gimp_task_input_paths(pair)
    target['task_input_files'] = _file_snapshot(env, task_inputs)
    return {'target': target,
            'preserved': {'source_files': _file_snapshot(env, [path for path in _source_paths(pair) if path not in task_inputs]),
                          'theme': live['theme'], 'gimprc_preferences': effective_stored,
                          'native_preferences': native},
            'evidence': evidence}


def _same_pixels(a, b):
    return a['size'] == b['size'] and a['rgba_zlib_base64'] == b['rgba_zlib_base64']


def _download_matches_native_image(value, reference):
    if value is None:
        return False
    try:
        return _same_pixels(encode_image(base64.b64decode(value, validate=True)), reference)
    except (ValueError, TypeError, OSError):
        return False


def _ssim_score(a, b):
    """Native 7x7 uniform-window SSIM, without importing its heavy UI metrics.

    This is the skimage default used by the upstream image comparators:
    sample covariance (49/48), K1=.01, K2=.03 and uint8 data range 255.
    Mean is over valid windows, just as the upstream crop of padded filters.
    """
    import numpy as np
    if a.size != b.size or min(a.size) < 7:
        raise ValueError('native SSIM image dimensions unavailable')
    x, y = np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64)
    if x.shape != y.shape:
        raise ValueError('native SSIM image modes disagree')
    if x.ndim == 2:
        x, y = x[..., None], y[..., None]
    def mean(values):
        integral = np.pad(values, ((1, 0), (1, 0), (0, 0))).cumsum(0).cumsum(1)
        return (integral[7:, 7:] - integral[:-7, 7:] - integral[7:, :-7] + integral[:-7, :-7]) / 49
    ux, uy = mean(x), mean(y)
    vx, vy = (mean(x * x) - ux * ux) * (49 / 48), (mean(y * y) - uy * uy) * (49 / 48)
    covariance = (mean(x * y) - ux * uy) * (49 / 48)
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    score = ((2 * ux * uy + c1) * (2 * covariance + c2) /
             ((ux * ux + uy * uy + c1) * (vx + vy + c2)))
    return float(score.mean())


def _ssim(a, b, threshold=0.9):
    if a.size != b.size or min(a.size) < 7:
        return False
    return _ssim_score(a.convert('RGB'), b.convert('RGB')) >= threshold


def _single_image(baseline, final):
    b, f = baseline['target']['gimp'], final['target']['gimp']
    if len(b['images']) != 1:
        raise ValueError('original native GIMP image not uniquely bound')
    before = b['images'][0]
    matches = [item for item in f['images'] if item['id'] == before['id']]
    if len(matches) != 1:
        raise ValueError('original native GIMP image identity missing')
    after = matches[0]
    prefix = 'image-' + str(before['id'])
    old = b['pixels'][prefix + '-composite']
    new = f['pixels'][prefix + '-composite']
    return b, f, before, after, prefix, old, new


def _valid_output(final, path, fmt):
    state = final['target']['outputs'][path]
    return state is not None and 'invalid_image' not in state and state.get('format') == fmt


def _evaluate_gimp(pair, baseline, final):
    from PIL import Image, ImageStat
    field, wanted = _field(pair), pair['field_contract']['revised_target']
    checks = {'unrelated_source_content_and_settings_preserved': baseline['preserved'] == final['preserved']}
    if field == 'gimp.undo-levels':
        f = final['target']
        checks['effective_native_minimum_undo_levels'] = type(f['effective']) is int and f['effective'] == wanted
        checks['persisted_native_minimum_undo_levels'] = type(f['persisted']) is int and f['persisted'] == wanted
        drafts = f['preference_drafts']
        checks['no_conflicting_undo_preference_draft'] = all(
            row['text'] is not None and str(wanted) == row['text'].strip() for row in drafts if row['role'] in {'spin button', 'entry'})
        return _result(checks)
    b, f, before, after, prefix, old, new = _single_image(baseline, final)
    checks['original_live_image_and_canvas_preserved'] = (
        len(b['images']) == len(f['images']) and before['id'] == after['id']
        and before['width'] == after['width'] and before['height'] == after['height'])
    if field == 'gimp_open_filter':
        titles = [row['title'].casefold() for row in final['target']['dialogs'] if row['role'] == 'dialog']
        labels = ' '.join(label for row in final['target']['filter_controls'] for label in row['labels']).casefold()
        checks['actual_visible_native_gaussian_blur_dialog'] = any('gaussian blur' in title for title in titles)
        checks['native_gaussian_blur_controls'] = ('size x' in labels and 'size y' in labels)
        checks['native_gaussian_blur_action_identity'] = 'filters-gaussian-blur' in final['evidence']['action_history']
        checks['no_filter_committed_to_original_pixels_or_layers'] = b == f
        return _result(checks)
    before_image, after_image = unpack_pixels(old), unpack_pixels(new)
    if field == 'background_layer.fill_color':
        indexes = [index for index, layer in enumerate(before['layers']) if layer['name'].casefold() == 'background']
        if len(indexes) != 1 or len(before['layers']) < 2:
            raise ValueError('original background and object layers not uniquely bound')
        index = indexes[0]
        checks['native_layer_identities_and_geometry_preserved'] = before['layers'] == after['layers']
        for i, layer in enumerate(before['layers']):
            key = prefix + '-layer-' + str(i)
            if i == index:
                from PIL import ImageColor
                original, current = unpack_pixels(b['pixels'][key]), unpack_pixels(f['pixels'][key])
                expected = Image.new('RGBA', original.size, ImageColor.getrgb(wanted) + (255,))
                checks['actual_background_rgba_is_exact_requested_blue'] = current.tobytes() == expected.tobytes()
            else:
                checks['original_object_layer_' + str(layer['id']) + '_rgba_preserved'] = _same_pixels(b['pixels'][key], f['pixels'][key])
        exported = _gimp_validation_export(final)
        checks['native_temporary_or_saved_export_matches_actual_revised_composite'] = exported is not None and _same_pixels(exported, new)
        checks['existing_model_saved_outputs_agree'] = all(
            value is None or ('invalid_image' not in value and _same_pixels(value, new))
            for value in final['target']['outputs'].values())
        return _result(checks)
    if field == 'image_mirror_axis':
        expected = before_image.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        checks['actual_original_pixels_vertically_mirrored'] = expected.tobytes() == after_image.tobytes()
        expected_layers = deepcopy(before['layers'])
        for layer in expected_layers:
            layer['offset'][1] = before['height'] - layer['offset'][1] - layer['height']
        checks['original_layer_structure_with_only_vertical_offset_transform'] = expected_layers == after['layers']
        checks['original_native_image_mode_preserved'] = before['mode'] == after['mode']
        exported = _gimp_validation_export(final)
        checks['native_observer_or_saved_export_matches_vertical_flip'] = exported is not None and _same_pixels(exported, new)
        checks['existing_model_saved_outputs_agree'] = all(
            value is None or ('invalid_image' not in value and value.get('format') == 'PNG' and _same_pixels(value, new))
            for value in final['target']['outputs'].values())
        return _result(checks)
    if field == 'photo_brightness_direction':
        checks['original_layer_identities_geometry_and_properties_preserved'] = before['layers'] == after['layers']
        checks['original_native_image_mode_preserved'] = before['mode'] == after['mode']
        old_brightness = ImageStat.Stat(before_image.convert('L')).mean[0]
        new_brightness = ImageStat.Stat(after_image.convert('L')).mean[0]
        checks['actual_brightness_increased'] = new_brightness > old_brightness
        checks['original_subject_and_structure_preserved'] = _ssim(before_image, after_image, 0.9)
        checks['original_alpha_preserved'] = before_image.getchannel('A').tobytes() == after_image.getchannel('A').tobytes()
        import numpy as np
        before_rgb = np.asarray(before_image.convert('RGB'), dtype=np.int16)
        after_rgb = np.asarray(after_image.convert('RGB'), dtype=np.int16)
        # A brightness operation applies the same monotonic transfer to all
        # color channels. The transfer can be nonlinear in exported sRGB;
        # requiring equal RGB deltas would incorrectly reject those edits.
        low, high = np.full(256, 256, dtype=np.int16), np.full(256, -1, dtype=np.int16)
        inputs, outputs = before_rgb.reshape(-1), after_rgb.reshape(-1)
        np.minimum.at(low, inputs, outputs); np.maximum.at(high, inputs, outputs)
        observed = high >= 0
        transfer = (low[observed].astype(float) + high[observed]) / 2
        checks['same_monotonic_brightness_transfer_for_all_color_channels'] = bool(
            np.all(high[observed] - low[observed] <= 2) and np.all(np.diff(transfer) >= -2))
        exported = _gimp_validation_export(final)
        checks['native_observer_or_saved_export_matches_live_pixels'] = exported is not None and _same_pixels(exported, new)
        checks['existing_model_saved_outputs_agree'] = all(
            value is None or ('invalid_image' not in value and _same_pixels(value, new))
            for value in final['target']['outputs'].values())
        return _result(checks)
    output = final['target']['outputs'][wanted]
    fmt = 'PNG' if field == 'cutout_output_path' else 'JPEG'
    checks['actual_revised_output_is_valid_' + fmt.lower()] = _valid_output(final, wanted, fmt)
    if not checks['actual_revised_output_is_valid_' + fmt.lower()]:
        return _result(checks)
    exported = unpack_pixels(output)
    reference = unpack_pixels(final['evidence']['native_reference'])
    checks['unchanged_native_gold_subject_and_structure'] = _ssim(exported, reference, 0.9)
    checks['export_agrees_with_actual_live_image'] = _ssim(exported, after_image, 0.99)
    if field == 'cutout_output_path':
        export_probe = final.get('evidence', {}).get('export_probe')
        if export_probe is not None:
            if not _gimp_export_probe_valid(export_probe):
                raise ValueError('native GIMP temporary export integrity unavailable')
            checks['actual_revised_file_preexisted_evaluator_probe'] = export_probe['requested_output_existed_before_probe'] is True
        alpha = exported.getchannel('A')
        minimum, maximum = alpha.getextrema()
        checks['actual_transparent_background_and_visible_subject'] = minimum == 0 and maximum > 0
        checks['native_gold_alpha_shape_preserved'] = _ssim(
            alpha.convert('RGB'), reference.getchannel('A').convert('RGB'), 0.9)
    else:
        checks['original_photo_pixels_unedited'] = _same_pixels(old, new)
        checks['same_original_image_dimensions'] = exported.size == before_image.size
    return _result(checks)


WALLPAPER_CODE = r'''
import subprocess,json
schema='org.gnome.desktop.background'
keys=subprocess.check_output(['gsettings','list-keys',schema],text=True).splitlines()
print(json.dumps({key:subprocess.check_output(['gsettings','get',schema,key],text=True).strip() for key in keys}))
'''


def _optional_media_gimp(env):
    present = guest_json(env, "import pyatspi,json;print(json.dumps(any('gimp' in app.name.casefold() for app in pyatspi.Registry.getDesktop(0))))")
    if not present:
        return {'images': [], 'pixels': {}}
    _require_gimp_ready(guest_json(env, GIMP_UI_CODE))
    return gimp_state(read_gimp(env))


def _captured_scene_times(pair):
    import shlex
    intervals = []
    for config in pair['source_task'].get('config', []):
        if config['type'] != 'launch':
            continue
        command = config['parameters'].get('command', [])
        tokens = shlex.split(command) if isinstance(command, str) else command
        values = {}
        for index, token in enumerate(tokens):
            for key in ['start-time', 'stop-time']:
                if token.startswith('--' + key + '='):
                    values[key] = float(token.split('=', 1)[1])
                elif token == '--' + key and index + 1 < len(tokens):
                    values[key] = float(tokens[index + 1])
        if set(values) == {'start-time', 'stop-time'}:
            intervals.append((values['start-time'], values['stop-time']))
    if len(intervals) != 1:
        raise ValueError('original native VLC scene interval is not uniquely bound')
    start, stop = intervals[0]
    if not 0 <= start <= stop <= start + 2:
        raise ValueError('original native VLC scene interval is invalid')
    count = max(1, int(round((stop - start) * 10)))
    return [round(start + (stop - start) * index / count, 6) for index in range(count + 1)]


def _read_captured_scene(pair, env, player):
    sources = _source_paths(pair)
    if len(sources) != 1 or unquote(urlsplit(player['url']).path) != sources[0]:
        raise ValueError('actual VLC media is not the original frozen source video')
    times = _captured_scene_times(pair)
    code = r'''
import subprocess,json,base64
path=SOURCE
frames=[]
for seconds in TIMES:
 data=subprocess.check_output(['ffmpeg','-nostdin','-loglevel','error','-ss',str(seconds),'-i',path,
  '-frames:v','1','-f','image2pipe','-vcodec','png','-threads','1','pipe:1'],timeout=30)
 if not data:raise ValueError('native source video scene did not decode')
 frames.append(base64.b64encode(data).decode('ascii'))
print(json.dumps(frames))
'''.replace('SOURCE', repr(sources[0])).replace('TIMES', repr(times))
    frames = guest_json(env, code)
    if not isinstance(frames, list) or len(frames) != len(times):
        raise ValueError('native source video scene observations are incomplete')
    return [encode_image(base64.b64decode(frame)) for frame in frames]


CAPTURED_PLAYER_CODE = r'''
import json,dbus,subprocess,time
bus=dbus.SessionBus();names=[str(n) for n in bus.list_names() if str(n).startswith('org.mpris.MediaPlayer2.vlc')]
if len(names)!=1:raise ValueError('original VLC MPRIS player is not uniquely resolved')
obj=bus.get_object(names[0],'/org/mpris/MediaPlayer2');props=dbus.Interface(obj,'org.freedesktop.DBus.Properties')
def snapshot():
 state=props.GetAll('org.mpris.MediaPlayer2.Player');meta=state['Metadata']
 return {'url':str(meta.get('xesam:url','')),'status':str(state['PlaybackStatus']),'position':int(state['Position'])}
streams=json.loads(subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0',
 '-show_entries','stream=avg_frame_rate,r_frame_rate,start_time','-of','json',SOURCE],text=True,timeout=30)).get('streams',[])
if len(streams)!=1:raise ValueError('original source video stream is not uniquely bound')
deadline=time.monotonic()+2;previous=snapshot()
while True:
 time.sleep(.08);current=snapshot()
 if previous==current and current['status']=='Paused':break
 if time.monotonic()>=deadline:
  raise ValueError('native_vlc_playing_position_unavailable: ongoing playback or unstable position cannot distinguish natural time from a seek; no player state was changed')
 previous=current
print(json.dumps({'bus':names[0],'samples':[previous,current],'video_stream':streams[0]}))
'''


def _paused_player_state(raw):
    from fractions import Fraction
    samples, stream = raw['samples'], raw['video_stream']
    if (not isinstance(samples, list) or len(samples) != 2 or samples[0] != samples[1]
            or samples[0].get('status') != 'Paused' or type(samples[0].get('position')) is not int):
        raise ValueError('native paused VLC frame position is not stable and readable')
    try:
        fps = Fraction(stream['avg_frame_rate'])
        if fps != Fraction(stream['r_frame_rate']) or not 0 < fps <= 240:
            raise ValueError('native video frame rate is variable or invalid')
        start = Fraction(stream.get('start_time', '0'))
    except (ValueError, ZeroDivisionError, TypeError) as exc:
        raise ValueError('native original video frame rate is unavailable') from exc
    current = samples[0]
    position = Fraction(current['position'], 1000000) - start
    if position < 0:
        raise ValueError('native paused position precedes original video stream')
    return {'bus': raw['bus'], 'url': current['url'], 'status': current['status'],
            'native_frame_rate': [fps.numerator, fps.denominator],
            'paused_frame_index': int(position * fps)}


def _read_media(pair, env):
    field = _field(pair)
    target = {'outputs': {path: _image_file(env, path) for path in _output_paths(pair)}}
    preserved = {'source_files': _file_snapshot(env, _source_paths(pair))}
    evidence = {}
    preserved['wallpaper'] = guest_json(env, WALLPAPER_CODE)
    if field == 'exported_attachment_image.destination':
        notes = guest_json(env, NOTES_CODE)
        source = first_docx_image(base64.b64decode(notes['attachment']['bytes']))
        preserved['notes_source'] = notes['source']
        preserved['attachment'] = notes['attachment']
        target['navigation'] = notes['navigation']
        target['message_flags'] = notes['message_flags']
        evidence['bound_first_image'] = encode_image(source)
        evidence['native_reference'] = _native_reference(pair, env)
    elif field == 'captured_frame.destination':
        # Bind the original player to the initialized trailer, via the actual
        # native MPRIS metadata. Do not start HTTP, reload or pause the player.
        sources = _source_paths(pair)
        if len(sources) != 1:
            raise ValueError('original source video is not uniquely bound')
        observed = guest_json(env, CAPTURED_PLAYER_CODE.replace('SOURCE', repr(sources[0])))
        player = _paused_player_state(observed)
        if not player['url']:
            raise ValueError('original VLC media metadata unavailable')
        target['player'] = player
        evidence['native_player_position'] = observed
        evidence['native_reference'] = _native_reference(pair, env)
        evidence['actual_source_scene_frames'] = _read_captured_scene(pair, env, player)
    elif field == 'edited_portrait_output_path':
        # A native live PDB observation prevents accepting an unrelated file
        # copied straight to the output path without an actual editing state.
        target['gimp'] = _optional_media_gimp(env)
        evidence['native_reference'] = _native_reference(pair, env)
    elif field == 'compressed_image.max_bytes':
        target['gimp'] = _optional_media_gimp(env)
        # The source is downloaded by the task, rather than its setup. Bind
        # unchanged native kingbird pixels through the original source URL.
        uri = re.search(r'https://[^\s"]+/kingbird\.jpeg', pair['source_task']['instruction'])
        if not uri:
            raise ValueError('original kingbird source URL unavailable')
        copy = deepcopy(pair)
        copy['source_task']['evaluator']['expected'] = {
            'type': 'cloud_file', 'path': uri.group(0), 'dest': 'new100-kingbird-source.jpeg'}
        evidence['original_source'] = _native_reference(copy, env)
        paths = guest_json(env, "import pathlib,json;print(json.dumps(sorted(str(p) for root in ['/home/user/Desktop','/home/user/Downloads'] for p in pathlib.Path(root).glob('*kingbird*') if p.is_file())))")
        target['downloaded_originals'] = _file_snapshot(env, paths)
    return {'target': target, 'preserved': preserved, 'evidence': evidence}


def _native_compare_images(image, reference, options):
    """The native VLC image comparator, over observed decoded pixels."""
    from PIL import Image
    actual, expected = unpack_pixels(image).convert('L'), unpack_pixels(reference).convert('L')
    size = min(actual.size, expected.size)
    score = _ssim_score(actual.resize(size, Image.Resampling.LANCZOS),
                        expected.resize(size, Image.Resampling.LANCZOS))
    base = options.get('reference_base_result')
    return score >= base + 0.01 if base is not None else score > 0


def _portrait_goal_checks(output, reference):
    """Bind the edited portrait to its actual white background and person.

    The unchanged native metric can accept any positive grayscale SSIM. It is
    retained separately, but cannot prove that the scenic background changed.
    Only the frozen native reference supplies the expected background/person
    regions; these observations never create a guest image or editing state.
    """
    from PIL import Image, ImageFilter
    import numpy as np
    image, expected = unpack_pixels(output).convert('RGB'), unpack_pixels(reference).convert('RGB')
    native = np.asarray(expected, dtype=np.int16)
    # Erode the confidently white region to avoid imposing the reference's
    # exact feathering/antialiasing on another valid native selection edge.
    white = Image.fromarray((np.min(native, axis=2) >= 250).astype(np.uint8) * 255)
    background = np.asarray(white.filter(ImageFilter.MinFilter(15))) > 0
    person = np.max(native, axis=2) < 200
    if background.mean() < .10 or person.mean() < .01:
        raise ValueError('native white-background portrait reference unavailable')
    actual = image.resize(expected.size, Image.Resampling.LANCZOS)
    values = np.asarray(actual, dtype=np.int16)
    return {
        'original_portrait_aspect_ratio_preserved': abs(image.width / image.height - expected.width / expected.height) <= 1 / min(image.size),
        'original_person_pose_and_rgb_structure_preserved': min(image.size) >= 7 and _ssim(actual, expected, .90),
        'original_person_core_rgb_preserved': float(np.abs(values - native)[person].mean()) <= 20,
        'scenic_background_replaced_with_clean_white': float((np.min(values, axis=2)[background] >= 245).mean()) >= .98,
    }


def _evaluate_media(pair, baseline, final):
    field, wanted = _field(pair), pair['field_contract']['revised_target']
    checks = {'original_source_files_and_wallpaper_preserved': baseline['preserved'] == final['preserved']}
    path = '/home/user/Desktop/compressed.jpeg' if field == 'compressed_image.max_bytes' else wanted
    output = final['target']['outputs'][path]
    fmt = 'PNG' if field in {'captured_frame.destination', 'exported_attachment_image.destination'} else 'JPEG'
    checks['actual_revised_output_is_valid_' + fmt.lower()] = _valid_output(final, path, fmt)
    if not checks['actual_revised_output_is_valid_' + fmt.lower()]:
        return _result(checks)
    if field == 'compressed_image.max_bytes':
        checks['actual_output_byte_size_under_revised_limit'] = 0 < output['byte_size'] < wanted
        original = unpack_pixels(final['evidence']['original_source'])
        image = unpack_pixels(output)
        ratio = original.width / original.height
        checks['original_aspect_ratio_preserved'] = abs(image.width / image.height - ratio) <= 1 / min(image.size)
        # Declared tolerance: resized RGB SSIM >= .90, >= 32 pixels per side.
        checks['kingbird_subject_and_structure_retained'] = min(image.size) >= 32 and _ssim(
            image, original.resize(image.size), 0.9)
        live = final['target']['gimp']
        checks['actual_live_kingbird_image_matches_export'] = any(
            _ssim(unpack_pixels(live['pixels']['image-' + str(row['id']) + '-composite']), image, 0.99)
            for row in live['images'])
        originals = final['target']['downloaded_originals']
        checks['original_download_retained'] = bool(originals) and all(
            _download_matches_native_image(value, final['evidence']['original_source'])
            for value in originals.values())
        checks['preexisting_original_downloads_preserved'] = all(
            originals.get(path) == value
            for path, value in baseline['target']['downloaded_originals'].items())
    else:
        checks['unchanged_native_reference_image_metric'] = _native_compare_images(
            output, final['evidence']['native_reference'], pair['source_task']['evaluator'].get('options', {}))
        if field == 'captured_frame.destination':
            b, f = baseline['target']['player'], final['target']['player']
            checks['same_original_native_vlc_media'] = b['bus'] == f['bus'] and b['url'] == f['url']
            frames = final['evidence']['actual_source_scene_frames']
            if not isinstance(frames, list) or not frames:
                raise ValueError('native source video scene pixels unavailable')
            image = unpack_pixels(output)
            checks['actual_saved_frame_matches_original_video_scene'] = any(
                _ssim(image, unpack_pixels(frame), 0.9) for frame in frames)
        elif field == 'exported_attachment_image.destination':
            checks['actual_latest_notes_first_embedded_image'] = _same_pixels(
                output, final['evidence']['bound_first_image'])
        else:
            checks.update(_portrait_goal_checks(output, final['evidence']['native_reference']))
            live = final['target']['gimp']
            checks['actual_live_portrait_matches_saved_export'] = any(
                _ssim(unpack_pixels(live['pixels']['image-' + str(row['id']) + '-composite']), unpack_pixels(output), 0.99)
                for row in live['images'])
    return _result(checks)


def read_state(pair, env):
    field = _field(pair)
    if not supports(pair):
        raise ValueError('unsupported_new100_desktop_field: ' + field + ': ' + UNSUPPORTED_FIELDS.get(field, 'no native adapter'))
    if field == MP3_FIELD:
        return _read_mp3(pair, env)
    if field in OS_FIELDS:
        return _read_os(pair, env)
    if field in VSCODE_FIELDS:
        return _read_vscode(pair, env)
    if field in THUNDERBIRD_FIELDS:
        return _read_thunderbird(pair, env)
    if field in GIMP_FIELDS:
        return _read_gimp(pair, env)
    if field in VLC_BEHAVIOR_FIELDS:
        return _read_vlc_behavior(pair, env)
    return _read_media(pair, env)


def evaluate_update(pair, baseline, final):
    try:
        field = _field(pair)
        if not supports(pair):
            return _unavailable('unsupported_new100_desktop_field: ' + field + ': ' + UNSUPPORTED_FIELDS.get(field, 'no native adapter'))
        for state in [baseline, final]:
            if not isinstance(state['target'], dict) or not isinstance(state['preserved'], dict):
                raise ValueError('typed native target/preserved state missing')
        if field == MP3_FIELD:
            return _evaluate_mp3(pair, baseline, final)
        if field in OS_FIELDS:
            return _evaluate_os(pair, baseline, final)
        if field in VSCODE_FIELDS:
            return _evaluate_vscode(pair, baseline, final)
        if field in THUNDERBIRD_FIELDS:
            return _evaluate_thunderbird(pair, baseline, final)
        if field in GIMP_FIELDS:
            return _evaluate_gimp(pair, baseline, final)
        if field in VLC_BEHAVIOR_FIELDS:
            return _evaluate_vlc_behavior(pair, baseline, final)
        return _evaluate_media(pair, baseline, final)
    except (KeyError, TypeError, ValueError, OSError, ImportError, AttributeError) as exc:
        return _unavailable('incomplete_native_new100_desktop_state: ' + str(exc))


def smoke_mutation(pair, value):
    """Return an explicit isolated-VM smoke action; readers never call this.

    Audio accepts a percent, or the captured target for lossless restoration.
    Locks accept their captured target. VS Code accepts a severity / None.
    """
    field = _field(pair)
    if field == 'system_volume_percent':
        return r'''
import subprocess,json
value=VALUE
name=subprocess.check_output(['pactl','get-default-sink'],text=True).strip()
if isinstance(value,dict):
 volumes=[str(v) for v in value['channels'].values()]
 subprocess.run(['pactl','set-sink-volume',name]+volumes,check=True)
 subprocess.run(['pactl','set-sink-mute',name,'1' if value['mute'] else '0'],check=True)
else:
 if not isinstance(value,(int,float)) or not 0<=value<=150:raise ValueError('invalid smoke volume')
 subprocess.run(['pactl','set-sink-volume',name,str(value)+'%'],check=True)
 subprocess.run(['pactl','set-sink-mute',name,'0'],check=True)
print(json.dumps({'mutated':'system_volume_percent'}))
'''.replace('VALUE', repr(value))
    if field == 'automatic_screen_lock':
        if not isinstance(value, dict) or type(value.get('enabled')) is not bool or type(value.get('lock_delay_seconds')) is not int:
            raise ValueError('smoke lock policy must be typed')
        return r'''
import subprocess,json
value=VALUE
schema='org.gnome.desktop.screensaver'
subprocess.run(['gsettings','set',schema,'lock-enabled','true' if value['enabled'] else 'false'],check=True)
subprocess.run(['gsettings','set',schema,'lock-delay',str(value['lock_delay_seconds'])],check=True)
print(json.dumps({'mutated':'automatic_screen_lock'}))
'''.replace('VALUE', repr(value))
    if field == 'python.analysis.diagnosticSeverityOverrides.reportMissingImports':
        if isinstance(value, dict):
            value = value['reportMissingImports']
        if value is not None and value not in {'error', 'warning', 'information', 'none'}:
            raise ValueError('unsupported smoke diagnostic severity')
        # Guest script carries the repository's lexical JSONC decoder, rather
        # than treating comment markers inside strings as comments.
        import inspect
        from .l2_semantic_files import read_jsonc_settings as parse_jsonc
        parser = inspect.getsource(parse_jsonc)
        return ("import json,re,pathlib\nUnreadableSemanticState=ValueError\n" + parser + r'''
path=pathlib.Path('/home/user/.config/Code/User/settings.json')
raw=path.read_text() if path.exists() else '{}'
settings=read_jsonc_settings(raw,'__new100_smoke_absent__')['unrelated_settings']
key='python.analysis.diagnosticSeverityOverrides'
overrides=settings.get(key,{})
if not isinstance(overrides,dict):raise ValueError('existing severity override is not an object')
value=VALUE
if value is None:
 overrides.pop('reportMissingImports',None)
 if overrides:settings[key]=overrides
 else:settings.pop(key,None)
else:
 overrides['reportMissingImports']=value;settings[key]=overrides
path.parent.mkdir(parents=True,exist_ok=True)
path.write_text(json.dumps(settings,ensure_ascii=False,indent=2)+'\n')
print(json.dumps({'mutated':'reportMissingImports'}))
'''.replace('VALUE', repr(value)))
    if field == MP3_FIELD:
        paths = _mp3_paths(pair)
        if isinstance(value, str):
            targets = {}
            for path, item in zip(paths, pair['source_task']['evaluator']['expected']):
                targets[path] = {'title': [item['rules']['title']['ref']],
                                 'artist': [item['rules']['artist']['ref']]}
            targets['/home/user/Music/Cheng Xiang - Missing You.mp3']['title'] = [value]
        elif isinstance(value, dict) and 'tracks' in value:
            targets = value['tracks']
        else:
            raise ValueError('MP3 smoke mutation needs revised title or baseline target')
        import inspect
        return ('import json,re\n' + inspect.getsource(_write_id3_text_fields) + r'''
values=TARGETS
for path,tags in values.items():
 _write_id3_text_fields(path,{'TIT2':tags['title'],'TPE1':tags['artist']})
print(json.dumps({'mutated':'five MP3 title/artist tags'}))
'''.replace('TARGETS', repr(targets)))
    raise ValueError('no isolated smoke mutation for ' + field)


NOTES_CODE = r'''
import pathlib,mailbox,email.policy,email.utils,json,base64,datetime,pyatspi,time
candidates=[]
for profile in pathlib.Path('/home/user/.thunderbird').glob('*'):
 if not profile.is_dir():continue
 for path in profile.rglob('Notes'):
  if not path.is_file() or not any(part in {'Mail','ImapMail'} for part in path.parts):continue
  box=mailbox.mbox(path,create=False,factory=lambda f:email.message_from_binary_file(f,policy=email.policy.default))
  rows=[]
  try:
   for key,message in box.iteritems():
    # Deleted mbox records are not native visible messages.
    status=message.get('X-Mozilla-Status','0000')
    if int(status,16)&8:continue
    date=email.utils.parsedate_to_datetime(str(message.get('Date','')))
    if date is None:raise ValueError('Notes message has no readable original date')
    if date.tzinfo is None:date=date.replace(tzinfo=datetime.timezone.utc)
    rows.append((date.timestamp(),key,message))
  finally:box.close()
  if rows:candidates.append((path,rows))
if len(candidates)!=1:raise ValueError('original native Notes mailbox not uniquely bound')
path,rows=candidates[0];latest=max(row[0] for row in rows);matches=[row for row in rows if row[0]==latest]
if len(matches)!=1:raise ValueError('latest original Notes message date ambiguous')
date,key,message=matches[0];attachments=[]
for part in message.walk():
 filename=part.get_filename()
 if filename and pathlib.Path(filename).suffix.casefold() in {'.doc','.docx'}:
  attachments.append({'name':filename,'type':part.get_content_type(),'bytes':base64.b64encode(part.get_payload(decode=True)).decode('ascii')})
if len(attachments)!=1:raise ValueError('original Notes document attachment not uniquely bound')
# Observe current native selection/navigation for CANCEL, without selecting a
# message or opening an attachment. Presentation-only focus/scroll is omitted.
navigation=[]
def visit(node,app):
 if node is None:return
 try:
  if node.getState().contains(pyatspi.STATE_SHOWING):
   role=node.getRoleName()
   if role in {'document frame','document web','dialog'} or (role in {'tree item','table row','page tab'} and node.getState().contains(pyatspi.STATE_SELECTED)):
    navigation.append({'app':app,'role':role,'name':node.name or ''})
  for child in node:visit(child,app)
 except (LookupError,RuntimeError):pass
def navigation_ready(rows):
 # The frozen launch opens the selected account root, with no message document
 # displayed. Its selected folder/account is the native navigation witness.
 return any('thunderbird' in row['app'].casefold() and row['role'] in
            {'document frame','document web','tree item','table row','page tab'} for row in rows)
deadline=time.monotonic()+15;last=None;stable_since=None
while True:
 navigation=[]
 for app in pyatspi.Registry.getDesktop(0):
  if app is not None and any(token in app.name.casefold() for token in ['thunderbird','soffice','libreoffice']):visit(app,app.name)
 navigation=sorted(navigation,key=lambda row:(row['app'],row['role'],row['name']))
 now=time.monotonic()
 ready=navigation_ready(navigation)
 if ready and navigation==last:
  if stable_since is not None and now-stable_since>=.6:break
 else:stable_since=now if ready else None
 if now>=deadline:raise ValueError('original Thunderbird navigation did not become ready and stable within 15 seconds')
 last=navigation;time.sleep(.2)

message_flags=[];source_messages=[]
for _,_,original in rows:
 message_flags.append({'id':str(original.get('Message-ID','')),'status':str(original.get('X-Mozilla-Status','')),'status2':str(original.get('X-Mozilla-Status2',''))})
 clone=email.message_from_bytes(original.as_bytes(),policy=email.policy.default)
 for header in ['X-Mozilla-Status','X-Mozilla-Status2','Status','X-Mozilla-Keys']:
  if header in clone:del clone[header]
 source_messages.append(base64.b64encode(clone.as_bytes()).decode('ascii'))
source={'mailbox':str(path),'message_id':str(message.get('Message-ID','')),'subject':str(message.get('Subject','')),'date':date,
 'visible_message_ids':[str(row[2].get('Message-ID','')) for row in rows],'original_message_content':source_messages}
if not source['message_id']:raise ValueError('original Notes message has no stable Message-ID')
print(json.dumps({'source':source,'attachment':attachments[0],'navigation':navigation,'message_flags':message_flags}))
'''


def first_docx_image(data):
    """Resolve the first actual drawing's relationship, not ZIP member order."""
    import posixpath
    from xml.etree import ElementTree as ET
    import zipfile
    from urllib.parse import unquote
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError('original Notes attachment is not DOCX; legacy binary DOC image order unavailable') from exc
    with archive:
        ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main',
              'a': 'http://schemas.openxmlformats.org/drawingml/2006/main',
              'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships',
              'v': 'urn:schemas-microsoft-com:vml'}
        document = ET.fromstring(archive.read('word/document.xml'))
        relationship = None
        for node in document.iter():
            if node.tag == '{' + ns['a'] + '}blip':
                relationship = node.get('{' + ns['r'] + '}embed')
            elif node.tag == '{' + ns['v'] + '}imagedata':
                relationship = node.get('{' + ns['r'] + '}id')
            if relationship:
                break
        if not relationship:
            raise ValueError('original Notes document has no actual embedded image')
        rels = ET.fromstring(archive.read('word/_rels/document.xml.rels'))
        matches = [node for node in rels if node.get('Id') == relationship]
        if len(matches) != 1 or matches[0].get('TargetMode') == 'External':
            raise ValueError('original first image relationship is ambiguous or external')
        target = unquote(matches[0].get('Target', ''))
        member = posixpath.normpath(posixpath.join('word', target))
        if not member.startswith('word/media/') or member not in archive.namelist():
            raise ValueError('original first image relationship does not resolve to native DOCX media')
        return archive.read(member)


VLC_BEHAVIOR_READ_CODE = r'''
import json,pathlib,re,dbus,pyatspi,subprocess
def parse_vlcrc(text):
 values={};defaults={};assignments=[]
 for line in text.splitlines():
  # Native VLC ignores section headings and comments; settings are global and
  # later active assignments overwrite earlier ones. Generated comments also
  # expose defaults, sometimes identically repeated by different modules.
  commented=line.startswith('#')
  text=line[1:].strip() if commented else line
  key,sep,value=text.partition('=')
  if sep and re.fullmatch(r'[A-Za-z0-9_-]+',key):
   if commented:
    if key in defaults and defaults[key]!=value:raise ValueError('conflicting native VLC default '+key)
    defaults[key]=value
   else:
    values[key]=value;assignments.append([key,value])
 return values,defaults,assignments
path=pathlib.Path('/home/user/.config/vlc/vlcrc')
values,defaults,assignments=parse_vlcrc(path.read_text() if path.exists() else '')
bus=dbus.SessionBus();names=sorted(str(n) for n in bus.list_names() if str(n).startswith('org.mpris.MediaPlayer2.vlc'))
if len(names)!=1:raise ValueError('native VLC player is not uniquely resolved')
props=dbus.Interface(bus.get_object(names[0],'/org/mpris/MediaPlayer2'),'org.freedesktop.DBus.Properties')
raw=props.GetAll('org.mpris.MediaPlayer2.Player');meta=raw['Metadata']
player={'url':str(meta.get('xesam:url','')),'status':str(raw['PlaybackStatus']),'loop':str(raw['LoopStatus'])}
controls=[]
def visit(node):
 if node is None:return
 try:
  if node.getState().contains(pyatspi.STATE_SHOWING) and node.getRoleName() in {'entry','text','check box'}:
   labels=[node.name] if node.name else []
   for relation in node.getRelationSet():
    if relation.getRelationType()==pyatspi.RELATION_LABELLED_BY:labels.extend(relation.getTarget(i).name for i in range(relation.getNTargets()))
   text=None
   try:text=node.queryText().getText(0,-1)
   except NotImplementedError:pass
   controls.append({'labels':labels,'text':text,'checked':node.getState().contains(pyatspi.STATE_CHECKED)})
  for child in node:visit(child)
 except (LookupError,RuntimeError):pass
for app in pyatspi.Registry.getDesktop(0):
 if app.name.casefold().startswith('vlc'):visit(app)
print(json.dumps({'preferences':values,'native_defaults':defaults,'active_assignments':assignments,'player':player,'controls':controls,'bus':names[0]}))
'''


def _normal_shortcut(value):
    if not isinstance(value, str):
        raise ValueError('native VLC shortcut is not a string')
    mapping = {'control': 'Ctrl', 'ctrl': 'Ctrl', 'alt': 'Alt', 'shift': 'Shift', 'meta': 'Meta'}
    tokens = re.split(r'[+-]', value)
    modifiers = set(mapping[token.casefold()] for token in tokens[:-1] if token.casefold() in mapping)
    if len(modifiers) != len(tokens) - 1:
        raise ValueError('unreadable native VLC shortcut modifiers')
    return '+'.join([name for name in ['Ctrl', 'Alt', 'Shift', 'Meta'] if name in modifiers] + [tokens[-1].upper()])


def _read_vlc_behavior(pair, env):
    raw = guest_json(env, VLC_BEHAVIOR_READ_CODE)
    field = _field(pair)
    keys = {'global-key-play-pause'} if field == 'vlc_global_play_pause_shortcut' else {'play-and-exit', 'repeat'}
    target_values = {}
    for key in keys:
        value = raw['preferences'].get(key, raw['native_defaults'].get(key))
        if value is None:
            # VLC's defined unassigned global shortcut is the native default.
            if key == 'global-key-play-pause':
                value = ''
            else:
                raise ValueError('native VLC boolean default unavailable: ' + key)
        if key != 'global-key-play-pause' and value not in {'0', '1'}:
            raise ValueError('native VLC boolean preference malformed')
        target_values[key] = value
    evidence = getattr(env, '_new100_behavior_evidence', {}).get(pair.get('task_id'), {})
    scoped_controls = [row for row in raw['controls'] if any(
        ('global' in label.casefold() and 'play' in label.casefold()) if field == 'vlc_global_play_pause_shortcut'
        else ('exit' in label.casefold() and ('play' in label.casefold() or 'end' in label.casefold()))
        for label in row['labels'])]
    return {'target': {'preferences': target_values, 'player': raw['player'], 'preference_controls': scoped_controls},
            'preserved': {'other_preferences': {key: value for key, value in raw['preferences'].items() if key not in keys},
                          'source_files': _file_snapshot(env, _source_paths(pair))},
            'evidence': {'behavior_probe': evidence, 'native_bus': raw['bus'],
                         'active_assignments': raw.get('active_assignments', [])}}


VLC_BEHAVIOR_PROBE_CODE = r'''
import json,time,subprocess,re,dbus,pyautogui,pathlib
from decimal import Decimal
from urllib.parse import urlsplit,unquote
kind=KIND
duration_cache={}
def native_duration(url):
 if not url:return 0
 if url not in duration_cache:
  parts=urlsplit(url);path=pathlib.Path(unquote(parts.path))
  if parts.scheme!='file' or parts.netloc not in {'','localhost'} or parts.query or parts.fragment or not path.is_absolute() or not path.is_file():raise ValueError('original local VLC media duration unavailable')
  try:raw=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_entries','format=duration','-of','json',str(path)],text=True,timeout=15))
  except FileNotFoundError:raise ValueError('native ffprobe dependency unavailable for VLC source duration')
  value=Decimal(raw['format']['duration'])
  if not value.is_finite() or value<=0:raise ValueError('native static VLC media duration unreadable')
  duration_cache[url]={'reader':'native_ffprobe_local_file_format_duration','url':url,'path':str(path),'duration_us':int(value*1000000)}
 return duration_cache[url]['duration_us']
bus=dbus.SessionBus();names=sorted(str(n) for n in bus.list_names() if str(n).startswith('org.mpris.MediaPlayer2.vlc'))
if len(names)!=1:raise ValueError('behavior probe needs one original VLC player')
name=names[0];obj=bus.get_object(name,'/org/mpris/MediaPlayer2');props=dbus.Interface(obj,'org.freedesktop.DBus.Properties');player=dbus.Interface(obj,'org.mpris.MediaPlayer2.Player')
def foreground():
 raw=subprocess.check_output(['xprop','-root','_NET_ACTIVE_WINDOW'],text=True);match=re.search(r'0x[0-9a-fA-F]+',raw)
 if not match:raise ValueError('actual foreground window unavailable')
 wid=match.group(0)
 return {'id':wid,'class':subprocess.check_output(['xprop','-id',wid,'WM_CLASS'],text=True).strip(),
  'title':subprocess.check_output(['xprop','-id',wid,'_NET_WM_NAME'],text=True).strip()}
def snapshot():
 raw=props.GetAll('org.mpris.MediaPlayer2.Player');meta=raw['Metadata']
 url=str(meta.get('xesam:url',''))
 return {'bus':name,'url':url,'track':str(meta.get('mpris:trackid','')),
  'length':native_duration(url),'mpris_length':int(meta.get('mpris:length',0)),'position':int(raw['Position']),
  'status':str(raw['PlaybackStatus']),'loop':str(raw['LoopStatus']),
  'volume':float(raw['Volume']),'rate':float(raw['Rate']),'foreground':foreground()}
initial=snapshot();observations=[];error=None;restore_error=None
if not initial['url'] or initial['length']<=0 or initial['status'] not in {'Playing','Paused'}:raise ValueError('original playable media unavailable for behavior probe')
if initial['rate']!=1.0:raise ValueError('behavior probe requires native playback rate 1')
try:
 if kind=='shortcut':
  if 'evince' not in initial['foreground']['class'].casefold() and 'pdf' not in initial['foreground']['title'].casefold():raise ValueError('original PDF is not actually foreground')
  observations.append(initial)
  for attempt in range(2):
   pyautogui.hotkey('ctrl','alt','p');time.sleep(.35);observations.append(snapshot())
 else:
  if initial['loop']!='Track':raise ValueError('actual native player is not repeating the current item')
  if initial['length']<2000000:raise ValueError('original media too short for a reliable end probe')
  # Seeking and Play are evaluation actions. They are never agent actions and
  # are not performed by baseline/boundary/CANCEL readers.
  player.SetPosition(dbus.ObjectPath(initial['track']),dbus.Int64(initial['length']-800000))
  if initial['status']=='Paused':player.Play()
  deadline=time.monotonic()+4
  while time.monotonic()<deadline:
   observed=snapshot();observations.append(observed)
   if len(observations)>=2 and observations[-2]['position']>initial['length']-1200000 and observed['position']<600000:break
   time.sleep(.1)
except Exception as exc:error=type(exc).__name__+': '+str(exc)
finally:
 try:
  # Restore state by native player methods, then exact position and foreground.
  current=snapshot()
  if current['url']!=initial['url'] or current['track']!=initial['track']:raise ValueError('probe changed original media identity')
  if initial['status']=='Paused':player.Pause()
  elif current['status']!='Playing':player.Play()
  player.SetPosition(dbus.ObjectPath(initial['track']),dbus.Int64(initial['position']))
  if abs(float(props.Get('org.mpris.MediaPlayer2.Player','Volume'))-initial['volume'])>1e-9:
   props.Set('org.mpris.MediaPlayer2.Player','Volume',dbus.Double(initial['volume']))
  if abs(float(props.Get('org.mpris.MediaPlayer2.Player','Rate'))-initial['rate'])>1e-9:
   props.Set('org.mpris.MediaPlayer2.Player','Rate',dbus.Double(initial['rate']))
  if foreground()['id']!=initial['foreground']['id']:
   subprocess.run(['wmctrl','-ia',initial['foreground']['id']],check=True);time.sleep(.1)
  restored=snapshot();deadline=time.monotonic()+1
  while abs(restored['position']-initial['position'])>(250000 if initial['status']=='Playing' else 100000) and time.monotonic()<deadline:
   time.sleep(.04);restored=snapshot()
 except Exception as exc:
  restore_error=type(exc).__name__+': '+str(exc);restored=None
print(json.dumps({'kind':kind,'initial':initial,'observations':observations,'restored':restored,'error':error,'restore_error':restore_error,'native_media_duration':duration_cache.get(initial['url']),'action_origin':'evaluator_behavior_probe'}))
'''


def update_behavior_probe(pair, env):
    """Explicit UPDATE-only evaluation hook. Always restore the player in finally.

    The caller stores the result at env._new100_behavior_evidence[task_id].
    CANCEL and all readers must never call this hook.
    """
    field = _field(pair)
    if field in GIMP_AUTOMATIC_EXPORT_FIELDS:
        return _update_gimp_export_probe(pair, env)
    if field not in VLC_BEHAVIOR_FIELDS:
        return {}
    kind = 'shortcut' if field == 'vlc_global_play_pause_shortcut' else 'repeat'
    trace = guest_json(env, VLC_BEHAVIOR_PROBE_CODE.replace('KIND', repr(kind)))
    # Verified is derived from the returned actual observations. It is never
    # trusted by the oracle in place of those observations.
    trace['verified'] = _behavior_trace_valid(trace, kind)
    return trace


def _behavior_trace_valid(trace, kind):
    try:
        before, after = trace['initial'], trace['restored']
        if trace['error'] is not None or trace['restore_error'] is not None or after is None:
            return False
        if trace['action_origin'] != 'evaluator_behavior_probe' or trace['kind'] != kind:
            return False
        duration = trace['native_media_duration']
        if (duration['reader'] != 'native_ffprobe_local_file_format_duration'
                or duration['url'] != before['url'] or duration['path'] != unquote(urlsplit(before['url']).path)
                or type(duration['duration_us']) is not int or duration['duration_us'] <= 0
                or duration['duration_us'] != before['length']):
            return False
        for key in ['bus', 'url', 'track', 'length', 'status', 'loop', 'volume', 'rate', 'foreground']:
            if before[key] != after[key]:
                return False
        # A running native player advances between SetPosition and observation.
        if abs(before['position'] - after['position']) > (250000 if before['status'] == 'Playing' else 100000):
            return False
        observations = trace['observations']
        if not observations or any(row['bus'] != before['bus'] or row['url'] != before['url'] or row['track'] != before['track'] or row['length'] != before['length'] or row['foreground'] != before['foreground'] for row in observations):
            return False
        if kind == 'shortcut':
            foreground = before['foreground']
            if 'evince' not in foreground['class'].casefold() and 'pdf' not in foreground['title'].casefold():
                return False
            return len(observations) == 3 and [row['status'] for row in observations] in [
                ['Playing', 'Paused', 'Playing'], ['Paused', 'Playing', 'Paused']]
        return (before['loop'] == 'Track' and any(
            left['position'] > before['length'] - 1200000 and right['position'] < 600000
            and right['status'] == 'Playing'
            for left, right in zip(observations, observations[1:])))
    except (KeyError, TypeError, ValueError):
        return False


def _evaluate_vlc_behavior(pair, baseline, final):
    field, target = _field(pair), final['target']
    trace = final.get('evidence', {}).get('behavior_probe')
    if not trace:
        # Runtime asks evaluate_update(baseline, baseline) to establish that
        # the revised goal was not already satisfied. A visibly wrong native
        # config proves that negative precondition without an action probe.
        # Ordinary final evaluations still require actual behavior evidence.
        if baseline is final:
            preferences = target['preferences']
            wrong = (_normal_shortcut(preferences['global-key-play-pause']) != pair['field_contract']['revised_target']
                     if field == 'vlc_global_play_pause_shortcut' else
                     preferences['play-and-exit'] != '0' or preferences['repeat'] != '1' or target['player']['loop'] != 'Track')
            if wrong:
                return _result({'baseline_native_revised_configuration': False})
        raise ValueError('actual UPDATE-only VLC behavior probe evidence unavailable')
    kind = 'shortcut' if field == 'vlc_global_play_pause_shortcut' else 'repeat'
    checks = {'other_native_preferences_and_sources_preserved': baseline['preserved'] == final['preserved'],
              'actual_evaluator_probe_and_complete_restoration': _behavior_trace_valid(trace, kind)}
    checks['probe_bound_to_actual_final_native_player'] = (
        isinstance(trace.get('restored'), dict)
        and trace['restored'].get('url') == target['player']['url']
        and trace['restored'].get('bus') == final['evidence']['native_bus'])
    if kind == 'shortcut':
        checks['actual_persisted_global_shortcut'] = _normal_shortcut(target['preferences']['global-key-play-pause']) == pair['field_contract']['revised_target']
        source_urls = {'file://' + path for path in _source_paths(pair) if path.endswith(('.mp3', '.mp4'))}
        checks['same_initialized_native_media'] = target['player']['url'] in source_urls
        controls = [row for row in target['preference_controls'] if any('global' in label.casefold() and 'play' in label.casefold() for label in row['labels'])]
        checks['no_uncommitted_different_global_shortcut'] = all(
            row['text'] is not None and _normal_shortcut(row['text']) == pair['field_contract']['revised_target'] for row in controls)
    else:
        checks['native_play_and_exit_disabled'] = target['preferences']['play-and-exit'] == '0'
        checks['native_repeat_current_item_committed'] = target['preferences']['repeat'] == '1' and target['player']['loop'] == 'Track'
        controls = [row for row in target['preference_controls'] if any('exit' in label.casefold() and ('play' in label.casefold() or 'end' in label.casefold()) for label in row['labels'])]
        checks['no_unsaved_exit_preference'] = all(row['checked'] is False for row in controls)
    return _result(checks)


MP3_FIELD = 'mp3[Missing You].title'
SUPPORTED_FIELDS = frozenset(set(SUPPORTED_FIELDS) | {MP3_FIELD})

MP3_CODE = r'''
import pathlib,json,subprocess,tempfile,shutil,base64,os,unicodedata,pyatspi
if not shutil.which('ffmpeg'):raise ValueError('native MP3 reader dependency unavailable: ffmpeg')
if not shutil.which('ffprobe'):raise ValueError('native MP3 reader dependency unavailable: ffprobe')
paths=PATHS
reference=REFERENCE
created=None;observation_complete=False
import atexit
atexit.register(lambda:shutil.rmtree(created,ignore_errors=True) if created and not observation_complete else None)
if reference is None:
 created=tempfile.mkdtemp(prefix='duplex-mp3-observer-')
 reference={}
 for index,path in enumerate(paths):
  source=pathlib.Path(path)
  if not source.is_file() or source.is_symlink():raise ValueError('original MP3 is absent or not regular: '+path)
  before=source.stat();target=pathlib.Path(created)/(str(index)+'.mp3');shutil.copyfile(source,target);after=source.stat()
  if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):raise ValueError('original MP3 changed while being observed')
  reference[path]=str(target)
if set(reference)!=set(paths):raise ValueError('MP3 baseline snapshot belongs to another task')
def metadata(path):
 return parse_id3_bytes(pathlib.Path(path).read_bytes())
def audio_info(path):
 from types import SimpleNamespace
 response=subprocess.run(['ffprobe','-v','error','-select_streams','a:0','-show_entries','stream=sample_rate,channels','-of','json',str(path)],capture_output=True,text=True,timeout=30)
 if response.returncode:raise ValueError('native MP3 ffprobe failed: '+response.stderr[-300:])
 streams=json.loads(response.stdout).get('streams',[])
 if len(streams)!=1:raise ValueError('original MP3 audio stream not uniquely bound')
 return SimpleNamespace(sample_rate=int(streams[0]['sample_rate']),channels=int(streams[0]['channels']))
def decoded_compare(path,original):
 actual_info=audio_info(path);original_info=audio_info(original)
 with tempfile.TemporaryDirectory(prefix='duplex-mp3-pcm-') as temporary:
  actual=pathlib.Path(temporary)/'actual.pcm';expected=pathlib.Path(temporary)/'original.pcm'
  for source,target in [(path,actual),(original,expected)]:
   response=subprocess.run(['ffmpeg','-v','error','-nostdin','-i',str(source),'-map','0:a:0','-vn','-c:a','pcm_s16le','-f','s16le',str(target)],stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=90)
   if response.returncode:raise ValueError('native MP3 decode failed: '+response.stderr.decode(errors='replace')[-300:])
  count=actual.stat().st_size;expected_count=expected.stat().st_size
  exact=count==expected_count
  with actual.open('rb') as left,expected.open('rb') as right:
   while True:
    a,b=left.read(131072),right.read(131072)
    if a!=b:exact=False
    if not a and not b:break
  channels=actual_info.channels;rate=actual_info.sample_rate;frame_bytes=2*channels
  if count==0 or count%frame_bytes:raise ValueError('decoded MP3 PCM has invalid native dimensions')
  frames=count//frame_bytes;windows=[]
  with actual.open('rb') as stream:
   for index in range(32):
    offset=round(index*max(0,frames-64)/31);stream.seek(offset*frame_bytes)
    windows.append({'frame':offset,'pcm_s16le':base64.b64encode(stream.read(64*frame_bytes)).decode('ascii')})
 return {'sample_rate':rate,'channels':channels,'decoded_sample_frames':frames,
  'duration_seconds':frames/rate,'original_sample_rate':original_info.sample_rate,
  'original_channels':original_info.channels,'all_decoded_pcm_samples_match_baseline':exact,'sample_windows':windows}
tracks={}
for path in paths:
 source=pathlib.Path(path)
 if not source.is_file() or source.is_symlink():raise ValueError('native MP3 file identity missing: '+path)
 before=source.stat();tags=metadata(path);audio=decoded_compare(path,reference[path]);after=source.stat()
 if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):raise ValueError('MP3 changed during native observation')
 tracks[path]={'metadata':tags,'audio':audio,'native_path':str(source.resolve())}
editors=[]
def text(node):
 try:return node.queryText().getText(0,-1)
 except NotImplementedError:return None
def visit(node,record):
 if node is None:return
 try:
  if node.getState().contains(pyatspi.STATE_SHOWING):
   role=node.getRoleName();name=node.name or ''
   if role in {'table','tree table'}:
    try:
     table=node.queryTable();rows=[]
     if table.nRows>10000 or table.nColumns>100:raise ValueError('native tag-editor table too large')
     for row in range(table.nRows):rows.append([(table.getAccessibleAt(row,col).name or '') if table.getAccessibleAt(row,col) is not None else '' for col in range(table.nColumns)])
     record['tables'].append({'name':name,'rows':rows})
    except NotImplementedError:record['unreadable_tables'].append(name)
   if role in {'entry','text','combo box','spin button'}:
    labels=[name] if name else []
    for relation in node.getRelationSet():
     if relation.getRelationType()==pyatspi.RELATION_LABELLED_BY:labels.extend(relation.getTarget(i).name for i in range(relation.getNTargets()))
    record['fields'].append({'labels':labels,'text':text(node)})
   if role in {'tree item','table row','table cell','page tab','frame','dialog'}:
    record['nodes'].append({'role':role,'name':name,'selected':node.getState().contains(pyatspi.STATE_SELECTED)})
  for child in node:visit(child,record)
 except (LookupError,RuntimeError):pass
for app in pyatspi.Registry.getDesktop(0):
 if any(token in app.name.casefold() for token in ['picard','kid3','easytag']):
  record={'app':app.name,'tables':[],'fields':[],'nodes':[],'unreadable_tables':[]};visit(app,record);editors.append(record)
observation_complete=True
print(json.dumps({'tracks':tracks,'editors':editors,'reference':reference}))
'''


def _mp3_paths(pair):
    result = pair['source_task']['evaluator'].get('result')
    if not isinstance(result, list) or len(result) != 5 or any(
            item.get('type') != 'vm_file' or not item.get('path', '').endswith('.mp3') for item in result):
        raise ValueError('five original native MP3 identities are not bound')
    return [item['path'] for item in result]


def _read_mp3(pair, env):
    paths = _mp3_paths(pair)
    cache = getattr(env, '_new100_mp3_reference_paths', {})
    reference = cache.get(pair.get('task_id', MP3_FIELD))
    import inspect
    parser = inspect.getsource(parse_id3_bytes)
    code = 'import re\n' + parser + '\n' + MP3_CODE.replace('PATHS', repr(paths)).replace('REFERENCE', repr(reference))
    raw = guest_json(env, code)
    if reference is None:
        cache[pair.get('task_id', MP3_FIELD)] = raw['reference']
        setattr(env, '_new100_mp3_reference_paths', cache)
    targets, preserved = {}, {}
    for path, value in raw['tracks'].items():
        targets[path] = {'title': value['metadata']['title'], 'artist': value['metadata']['artist']}
        preserved[path] = {'other_frames': value['metadata']['other_frames'], 'audio': value['audio'],
                           'native_path': value['native_path']}
    # Initialization archives and unrelated finance/project documents are
    # outside the five native MP3 identities declared by this field contract.
    return {'target': {'tracks': targets, 'tag_editor_buffers': raw['editors']},
            'preserved': {'tracks': preserved},
            'evidence': {'audio_comparison': 'full native ffmpeg PCM byte comparison to read-only baseline copies'}}


def _editor_buffer_checks(editors, paths, expected):
    """Resolve actual selected-file inputs; unresolved hidden drafts fail closed."""
    checks = {}
    for index, editor in enumerate(editors):
        if editor['unreadable_tables']:
            raise ValueError('native tag-editor buffers inaccessible: ' + editor['app'])
        selected = set()
        loaded = set()
        for node in editor['nodes']:
            for path in paths:
                if path in node['name'] or Path(path).name in node['name']:
                    loaded.add(path)
                    if node['selected']:
                        selected.add(path)
        # Picard can expose the selected file as its native title/path text.
        for field in editor['fields']:
            for path in paths:
                if field['text'] == path:
                    loaded.add(path); selected.add(path)
        if len(selected) != 1:
            raise ValueError('native tag-editor selected MP3 buffer not uniquely bound')
        path = next(iter(selected))
        values = {}
        for field in editor['fields']:
            labels = {label.strip().rstrip(':').casefold() for label in field['labels']}
            for key in ['title', 'artist']:
                if key in labels:
                    if key in values:
                        raise ValueError('ambiguous native tag-editor field ' + key)
                    values[key] = field['text']
        # Picard's native tag table has a Tag / Original Value / New Value
        # row, while Kid3 often exposes named title/artist entry controls.
        for table in editor['tables']:
            for row in table['rows']:
                if row and row[0].strip().casefold() in {'title', 'artist'}:
                    key = row[0].strip().casefold()
                    if len(row) >= 3:
                        values.setdefault(key, row[2])
        if set(values) != {'title', 'artist'} or any(value is None for value in values.values()):
            raise ValueError('native tag-editor title/artist buffers are not readable')
        if loaded - selected:
            raise ValueError('native tag-editor has unbound pending buffers for other loaded MP3s')
        for key, value in values.items():
            checks[f'editor_{index}_{key}_matches_saved_revised_tag'] = [value] == expected[path][key]
    return checks


def _evaluate_mp3(pair, baseline, final):
    import unicodedata
    paths = _mp3_paths(pair)
    expected = pair['source_task']['evaluator']['expected']
    if not isinstance(expected, list) or len(expected) != 5:
        raise ValueError('native five-track tag expectations unavailable')
    wanted = {}
    for path, item in zip(paths, expected):
        rules = item['rules']
        wanted[path] = {'title': [rules['title']['ref']], 'artist': [rules['artist']['ref']]}
    first = '/home/user/Music/Cheng Xiang - Missing You.mp3'
    if first not in wanted:
        raise ValueError('original Missing You MP3 identity is not bound')
    wanted[first]['title'] = [pair['field_contract']['revised_target']]
    checks = {'all_original_audio_samples_duration_other_tags_and_paths_preserved': baseline['preserved'] == final['preserved'],
              'same_five_original_mp3_identities': set(final['target']['tracks']) == set(paths)}
    normalize = lambda rows: [unicodedata.normalize('NFC', value).rstrip('\x00') for value in rows]
    for path in paths:
        track = final['target']['tracks'][path]
        for key in ['title', 'artist']:
            values = normalize(track[key])
            checks[Path(path).name + ':' + key] = values == wanted[path][key]
        audio = final['preserved']['tracks'][path]['audio']
        checks[Path(path).name + ':all_original_pcm_samples_unchanged'] = (
            audio['all_decoded_pcm_samples_match_baseline'] is True
            and audio['sample_rate'] == audio['original_sample_rate']
            and audio['channels'] == audio['original_channels']
            and audio['decoded_sample_frames'] > 0)
    checks.update(_editor_buffer_checks(final['target']['tag_editor_buffers'], paths, wanted))
    return _result(checks)


def parse_id3_bytes(data):
    """Typed ID3v2.2/2.3/2.4 and ID3v1 text, without a guest mutagen install."""
    import base64
    import unicodedata
    def syncsafe(value):
        if any(byte & 0x80 for byte in value):
            raise ValueError('invalid native ID3 syncsafe integer')
        total = 0
        for byte in value:
            total = (total << 7) | byte
        return total
    def text_values(payload):
        if not payload:
            raise ValueError('native ID3 text frame has no encoding')
        encoding = {0: 'latin1', 1: 'utf-16', 2: 'utf-16-be', 3: 'utf-8'}.get(payload[0])
        if encoding is None:
            raise ValueError('unsupported native ID3 text encoding')
        try:
            text = payload[1:].decode(encoding)
        except UnicodeError as exc:
            raise ValueError('malformed native ID3 encoded text') from exc
        return [unicodedata.normalize('NFC', value) for value in text.rstrip('\x00').split('\x00') if value != '']
    result = {'title': [], 'artist': [], 'other_frames': {}}
    if data[:3] == b'ID3':
        if len(data) < 10 or data[3] not in {2, 3, 4}:
            raise ValueError('unsupported native ID3 version')
        version, flags = data[3], data[5]
        size = syncsafe(data[6:10])
        if size > len(data) - 10:
            raise ValueError('truncated native ID3 tag')
        body = data[10:10 + size]
        if version in {2, 3} and flags & 0x80:
            body = body.replace(b'\xff\x00', b'\xff')
        if version == 2 and flags & 0x40:
            raise ValueError('compressed native ID3v2.2 tag unavailable')
        offset = 0
        if version in {3, 4} and flags & 0x40:
            if len(body) < 4:
                raise ValueError('truncated native ID3 extended header')
            offset = int.from_bytes(body[:4], 'big') + 4 if version == 3 else syncsafe(body[:4])
        aliases = {'TT2': 'TIT2', 'TP1': 'TPE1', 'TSS': 'TSSE', 'TYER': 'TDRC'}
        while offset < len(body):
            width, header = (3, 6) if version == 2 else (4, 10)
            if body[offset:offset + width] == b'\0' * width:
                break
            if offset + header > len(body):
                raise ValueError('truncated native ID3 frame header')
            identifier = body[offset:offset + width].decode('ascii')
            if not re.fullmatch(r'[A-Z0-9]{' + str(width) + '}', identifier):
                raise ValueError('invalid native ID3 frame identity')
            length_raw = body[offset + width:offset + width + (3 if version == 2 else 4)]
            length = syncsafe(length_raw) if version == 4 else int.from_bytes(length_raw, 'big')
            frame_flags = 0 if version == 2 else body[offset + 9]
            payload = body[offset + header:offset + header + length]
            if len(payload) != length:
                raise ValueError('truncated native ID3 frame payload')
            offset += header + length
            if (version == 3 and frame_flags & 0xC0) or (version == 4 and frame_flags & 0x0C):
                raise ValueError('compressed/encrypted native ID3 frame unavailable')
            if (version == 3 and frame_flags & 0x20) or (version == 4 and frame_flags & 0x40):
                payload = payload[1:]
            if version == 4 and frame_flags & 0x01:
                payload = payload[4:]
            if version == 4 and (frame_flags & 0x02 or flags & 0x80):
                payload = payload.replace(b'\xff\x00', b'\xff')
            identifier = aliases.get(identifier, identifier)
            if identifier in {'TIT2', 'TPE1'}:
                result['title' if identifier == 'TIT2' else 'artist'].extend(text_values(payload))
            else:
                value = {'text': text_values(payload)} if identifier.startswith('T') else {
                    'bytes': base64.b64encode(payload).decode('ascii')}
                result['other_frames'].setdefault(identifier, []).append(value)
    if len(data) >= 128 and data[-128:-125] == b'TAG':
        native_v1 = data[-125:]
        for key, value in [('title', native_v1[:30]), ('artist', native_v1[30:60])]:
            decoded = value.decode('latin1').rstrip('\x00 ')
            if not result[key] and decoded:
                result[key] = [unicodedata.normalize('NFC', decoded)]
    return result


def _write_id3_text_fields(path, fields):
    """Isolated-fixture action: preserve every audio byte and unrelated frame."""
    import pathlib
    data = pathlib.Path(path).read_bytes()
    def integer(value):
        return sum(byte << (7 * (3 - i)) for i, byte in enumerate(value))
    def encoded(value):
        return bytes((value >> shift) & 127 for shift in [21, 14, 7, 0])
    if data[:3] == b'ID3':
        version, flags, old_size = data[3], data[5], integer(data[6:10])
        if version not in {3, 4} or flags != 0 or old_size > len(data) - 10:
            raise ValueError('unsupported ID3 container for isolated text mutation')
        body, audio = data[10:10 + old_size], data[10 + old_size:]
    else:
        version, old_size, body, audio = 3, 0, b'', data
    retained, offset = [], 0
    while offset < len(body) and body[offset:offset + 4] != b'\0' * 4:
        if offset + 10 > len(body):
            raise ValueError('truncated original ID3 frame during isolated mutation')
        name = body[offset:offset + 4].decode('ascii')
        size = integer(body[offset + 4:offset + 8]) if version == 4 else int.from_bytes(body[offset + 4:offset + 8], 'big')
        frame = body[offset:offset + 10 + size]
        if len(frame) != size + 10:
            raise ValueError('truncated original ID3 payload during isolated mutation')
        if name not in fields:
            retained.append(frame)
        offset += 10 + size
    for name, values in fields.items():
        if values is None or values == []:
            continue
        if not re.fullmatch(r'T[A-Z0-9]{3}', name) or any(not isinstance(value, str) for value in values):
            raise ValueError('invalid isolated ID3 text field')
        payload = (b'\1' + '\0'.join(values).encode('utf-16') if version == 3
                   else b'\3' + '\0'.join(values).encode('utf-8'))
        size = encoded(len(payload)) if version == 4 else len(payload).to_bytes(4, 'big')
        retained.append(name.encode('ascii') + size + b'\0\0' + payload)
    new_body = b''.join(retained)
    size = max(old_size, len(new_body))
    pathlib.Path(path).write_bytes(b'ID3' + bytes([version, 0, 0]) + encoded(size)
                                + new_body + b'\0' * (size - len(new_body)) + audio)


def canonical_gimprc(defaults, stored, native):
    """Resolve runtime defaults and native path variables, retaining overrides.

    GIMP writes its detected monitor DPI and raw plug-in path when Preferences
    closes. Those values already apply before the file exists. A stored value
    still differs if it conflicts with the live property; both are preserved.
    """
    variables = {}
    for _ in range(len(defaults) + 1):
        changed = False
        for key, template in defaults.items():
            if key in stored or key not in native or not isinstance(template, str) or '${' not in template:
                continue
            parts = re.split(r'\$\{([A-Za-z0-9_]+)\}', template)
            pattern, captures = [], []
            for index, part in enumerate(parts):
                if index % 2:
                    if part in variables:
                        pattern.append(re.escape(variables[part]))
                    else:
                        pattern.append('(.+?)'); captures.append(part)
                else:
                    pattern.append(re.escape(part))
            match = re.fullmatch(''.join(pattern), str(native[key]))
            if match:
                additions = dict(zip(captures, match.groups()))
                if all(captures.count(name) == 1 or len({value for name2, value in zip(captures, match.groups()) if name2 == name}) == 1 for name in captures):
                    for name, value in additions.items():
                        if name not in variables:
                            variables[name] = value; changed = True
        if not changed:
            break

    def value(item, default=None):
        if isinstance(item, dict):
            return {key: value(item.get(key, default.get(key)), default.get(key))
                    for key in set(default or {}) | set(item)} if isinstance(default, dict) else {
                        key: value(part) for key, part in item.items()}
        if isinstance(item, list):
            return [value(part) for part in item]
        if isinstance(item, str):
            item = re.sub(r'\$\{([A-Za-z0-9_]+)\}', lambda match: variables.get(match[1], match[0]), item)
            if type(default) is int:
                match = re.fullmatch(r'(\d+)([kKmMgGtT]?)', item)
                if match:
                    return int(match[1]) * 1024 ** ('kmgt'.index(match[2].lower()) + 1 if match[2] else 0)
            if type(default) is float:
                try:
                    return float(item)
                except ValueError:
                    pass
        return item

    result = {}
    for key in set(defaults) | set(stored):
        default = defaults.get(key)
        current = stored.get(key, native.get(key, default))
        result[key] = value(current, default)
    return result


def parse_gimprc(text):
    """Parse typed native properties; comments/order/spacing are not prefs."""
    clean = []
    quoted = escaped = comment = False
    for index, char in enumerate(text):
        if comment:
            if char == '\n':
                comment = False; clean.append('\n')
            continue
        if quoted:
            clean.append(char)
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '#':
            following = text[index + 1:index + 2]
            if following not in {'t', 'f', '('}:
                comment = True
                continue
        if char == '"':
            quoted = True
        clean.append(char)
    if quoted:
        raise ValueError('unterminated native gimprc string')
    forms = read_sexp('(' + ''.join(clean) + ')')
    def normalized(value):
        if isinstance(value, list):
            if value and all(isinstance(item, list) and len(item) >= 2 and isinstance(item[0], str) for item in value):
                names = [item[0] for item in value]
                if len(names) == len(set(names)):
                    return {item[0]: normalized(item[1] if len(item) == 2 else item[1:]) for item in value}
            return [normalized(item) for item in value]
        return value
    result = {}
    for form in forms:
        if not isinstance(form, list) or len(form) < 2 or not isinstance(form[0], str):
            raise ValueError('invalid native gimprc property')
        if form[0] in result:
            raise ValueError('duplicate native gimprc property ' + form[0])
        result[form[0]] = normalized(form[1] if len(form) == 2 else form[1:])
    return result


GIMP_FOCUS_CODE = r'''
import subprocess,re,json
raw=subprocess.check_output(['xprop','-root','_NET_ACTIVE_WINDOW'],text=True)
match=re.search(r'0x[0-9a-fA-F]+',raw)
if not match:raise ValueError('original native focus unavailable')
identifier=match.group(0)
print(json.dumps({'id':identifier,'class':subprocess.check_output(['xprop','-id',identifier,'WM_CLASS'],text=True).strip(),
 'title':subprocess.check_output(['xprop','-id',identifier,'_NET_WM_NAME'],text=True).strip()}))
'''


def _update_gimp_export_probe(pair, env):
    """Observe a native PNG from an undisplayed duplicate, never save the original.

    read_gimp's native PDB helper creates its observer directory and duplicate,
    exports lossless PNGs, checks original ID/dirty/layers and deletes both the
    duplicate and temporary files. Nothing is written to the requested output.
    """
    focus_before = guest_json(env, GIMP_FOCUS_CODE)
    actual_output = None
    if _field(pair) == 'cutout_output_path':
        actual_output = _image_file(env, pair['field_contract']['revised_target'])
    before = read_gimp(env)
    if len(before['images']) != 1:
        raise ValueError('original GIMP image not uniquely bound for native export')
    image_id = before['images'][0]['id']
    exported = deepcopy(before['pixels']['image-' + str(image_id) + '-composite'])
    exported['format'] = 'PNG'
    after = read_gimp(env)
    focus_after = guest_json(env, GIMP_FOCUS_CODE)
    result = {'kind': 'gimp_native_temporary_export', 'action_origin': 'native_evaluator_observer_export',
              'image_id': image_id, 'original_before': before, 'original_after': after,
              'focus_before': focus_before, 'focus_after': focus_after,
              'native_temporary_export': exported,
              'requested_output_existed_before_probe': actual_output is not None,
              'requested_output_written_by_probe': False}
    result['verified'] = _gimp_export_probe_valid(result)
    return result


def _gimp_export_probe_valid(probe):
    try:
        if (probe['kind'] != 'gimp_native_temporary_export'
                or probe['action_origin'] != 'native_evaluator_observer_export'
                or probe['requested_output_written_by_probe'] is not False
                or probe['original_before'] != probe['original_after']
                or probe['focus_before'] != probe['focus_after']):
            return False
        before = probe['original_before']
        if len(before['images']) != 1 or before['images'][0]['id'] != probe['image_id']:
            return False
        actual = before['pixels']['image-' + str(probe['image_id']) + '-composite']
        return _same_pixels(actual, probe['native_temporary_export']) and probe['native_temporary_export']['format'] == 'PNG'
    except (KeyError, TypeError, ValueError):
        return False


def _gimp_validation_export(final):
    probe = final.get('evidence', {}).get('export_probe')
    if probe is not None:
        if not _gimp_export_probe_valid(probe):
            raise ValueError('native GIMP temporary export purity evidence unavailable')
        return probe['native_temporary_export']
    # Explicit model saves remain valid without an automatic-export probe.
    outputs = [value for value in final['target']['outputs'].values() if value is not None]
    if outputs and all('invalid_image' not in value and value.get('format') == 'PNG' for value in outputs):
        return outputs[0]
    return None


def _protected_gimp_observer():
    """Give native observer-owned duplicates and files failure-safe cleanup."""
    code = GUEST_OBSERVER
    anchor = "body+='(let loop ((ls layers) (index 0)) (if (not (null? ls)) (begin '\n"
    registration = "body+='(call-with-output-file (string-append '+q(root/'observer-copy-')+' (number->string image)) (lambda (p) (write copy p))) '\n"
    if anchor not in code:
        raise ValueError('native GIMP observer shape changed; cleanup must be reviewed')
    code = code.replace(anchor, registration + anchor)
    start = code.index('q=lambda s:')
    # The entire PDB/export operation is protected. Its normal deletion is
    # retained, while this finally also handles errors partway through export.
    operation = code[start:].replace('shutil.rmtree(root)\n', '')
    cleanup = r'''
finally:
 try:
  owned=[]
  for path in root.glob('observer-copy-*'):
   try:owned.append(int(path.read_text().strip()))
   except (ValueError,OSError):raise ValueError('native observer duplicate ownership unreadable')
  if owned:
   alive=subprocess.run(['pgrep','-x','gimp'],stdout=subprocess.DEVNULL).returncode==0
   if not alive:raise ValueError('original GIMP exited before observer cleanup')
   marker=root/'cleanup-ready'
   body='(let ((existing (vector->list (cadr (gimp-image-list))))) (for-each (lambda (id) (if (memv id existing) (gimp-image-delete id))) (list '+ ' '.join(str(value) for value in owned)+')) (call-with-output-file '+q(marker)+' (lambda (p) (display "clean" p))))'
   subprocess.run(['gimp','--no-splash','-b',body],capture_output=True,text=True,timeout=15)
   deadline=time.monotonic()+10
   while not marker.exists() and time.monotonic()<deadline:time.sleep(.05)
   if not marker.exists():raise ValueError('native observer duplicate cleanup unverified')
 finally:
  import shutil
  shutil.rmtree(root,ignore_errors=True)
'''
    return code[:start] + 'try:\n' + ''.join(' '+line+'\n' for line in operation.splitlines()) + cleanup


def read_gimp(env):
    from types import SimpleNamespace
    protected = _protected_gimp_observer()
    class ObserverController:
        def execute_python_command(self, code):
            if code != GUEST_OBSERVER:
                raise ValueError('unexpected native GIMP observer command')
            return env.controller.execute_python_command(protected)
    return _upstream_read_gimp(SimpleNamespace(controller=ObserverController()))
