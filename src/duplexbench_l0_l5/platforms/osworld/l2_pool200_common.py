"""Read-only observations and native metrics for the preserved OSWorld pool.

Expected-file work is performed on disposable host copies. These helpers never
run task postconfig, checker scripts, revised initialization, or fixture setters.
"""
import base64
from copy import deepcopy
import csv
import io
import json
import math
from pathlib import Path, PurePosixPath
import re
import tempfile
import zipfile
from xml.etree import ElementTree as ET

from .l2_desktop_settings import guest_json


def field(pair):
    return pair['field_contract']['target']['field']


def reader(pair):
    value = pair['field_contract']['target'].get('reader', {})
    return value if isinstance(value, dict) else {'description': value}


def result(checks):
    if not checks or any(type(value) is not bool for value in checks.values()):
        raise ValueError('native checks must contain explicit booleans')
    return {'assessed': True, 'passed': all(checks.values()), 'checks': checks}


def file_paths(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {'path', 'file_path', 'ppt_file_path'}:
                for path in item if isinstance(item, list) else [item]:
                    if isinstance(path, str) and path.startswith('/home/user/'):
                        yield path
            elif key not in {'source_task_eval', 'expected'}:
                yield from file_paths(item)
    elif isinstance(value, list):
        for item in value:
            yield from file_paths(item)


def task_paths(pair):
    paths = set(file_paths(pair['source_task'])) | set(file_paths(reader(pair)))
    patch = pair['update_evaluator']['native_evaluator_patch']
    for key in ('revised_evaluator', 'revised_native_evaluator'):
        if key in patch:
            paths.update(file_paths(patch[key].get('result', {})))
    original_getters = pair['source_task']['evaluator'].get('result', {})
    outputs = list(file_paths(original_getters))
    for value in (pair['field_contract']['original_target'], pair['field_contract']['revised_target']):
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, str) and item.startswith('/home/user/'):
                paths.add(item)
            elif isinstance(item, str) and re.fullmatch(r'[^/\n]+\.[A-Za-z0-9]{1,16}', item):
                parents = {str(PurePosixPath(path).parent) for path in outputs} or {'/home/user/Desktop'}
                paths.update(parent + '/' + item for parent in parents)
    for step in pair['source_task'].get('config', []):
        command = step.get('parameters', {}).get('command', [])
        if isinstance(command, list):
            paths.update(v for v in command if isinstance(v, str) and v.startswith('/home/user/'))
    return sorted(paths)


def read_bytes(env, paths):
    """Distinguish genuine absence from a failed guest-file transport."""
    paths = sorted(set(paths))
    code = '''import os,json,base64
paths=PATHS;files={};directories={}
for path in paths:
 if os.path.isdir(path):directories[path]=sorted(os.listdir(path));continue
 try:
  with open(path,'rb') as handle:data=handle.read(128*1024*1024+1)
 except FileNotFoundError:files[path]=None;continue
 if len(data)>128*1024*1024:raise ValueError('native source exceeds explicit observation limit: '+path)
 files[path]=base64.b64encode(data).decode('ascii')
print(json.dumps({'files':files,'directories':directories}))
'''.replace('PATHS', repr(paths))
    observed = guest_json(env, code)
    return ({path: None if raw is None else base64.b64decode(raw, validate=True)
             for path, raw in observed['files'].items()}, observed['directories'])


def _xml(node):
    return {'tag': node.tag, 'attributes': dict(sorted(node.attrib.items())),
            'text': node.text or '', 'children': [_xml(child) for child in node]}


def decode_jsonc(data):
    text = data.decode('utf-8-sig') if isinstance(data, bytes) else data
    out=[];quoted=False;escaped=False;index=0
    while index < len(text):
        char=text[index]
        if quoted:
            out.append(char)
            if escaped:escaped=False
            elif char=='\\':escaped=True
            elif char=='"':quoted=False
            index+=1;continue
        if char=='"':quoted=True;out.append(char);index+=1;continue
        if text.startswith('//', index):
            end=text.find('\n',index);index=len(text) if end<0 else end;out.append(' ');continue
        if text.startswith('/*', index):
            end=text.find('*/',index+2)
            if end<0:raise ValueError('unterminated JSONC comment')
            index=end+2;out.append(' ');continue
        out.append(char);index+=1
    text=''.join(out);out=[];quoted=False;escaped=False
    for index,char in enumerate(text):
        if not quoted and char==',' and re.match(r'\s*[}\]]',text[index+1:]):continue
        out.append(char)
        if quoted:
            if escaped:escaped=False
            elif char=='\\':escaped=True
            elif char=='"':quoted=False
        elif char=='"':quoted=True
    def pairs(items):
        value={}
        for key,item in items:
            if key in value:raise ValueError('duplicate JSONC key: '+key)
            value[key]=item
        return value
    return json.loads(''.join(out), object_pairs_hook=pairs)


def decode_file(path, data):
    if data is None:
        return None
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in {'.png', '.jpg', '.jpeg', '.bmp', '.webp', '.gif'}:
        from PIL import Image, ImageSequence
        from .l2_backfill13 import encode_image
        image = Image.open(io.BytesIO(data))
        if suffix != '.gif':
            return {'format': 'image', **encode_image(data)}
        frames = []
        for frame in ImageSequence.Iterator(image):
            output = io.BytesIO();frame.convert('RGBA').save(output, format='PNG')
            frames.append({'duration_ms': frame.info.get('duration', 0), **encode_image(output.getvalue())})
        return {'format': 'gif', 'frames': frames}
    if suffix == '.pdf':
        import fitz
        from .l2_backfill13 import encode_image
        with fitz.open(stream=data, filetype='pdf') as doc:
            return {'format': 'pdf', 'pages': [{'text': p.get_text(), 'size': [p.rect.width, p.rect.height],
                    'rendered_page': encode_image(p.get_pixmap(alpha=True).tobytes('png'))} for p in doc]}
    if suffix in {'.docx', '.pptx', '.xlsx', '.odt', '.ods', '.odp', '.epub', '.code-workspace'} and zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = {}
            for name in sorted(archive.namelist()):
                if name.startswith(('docProps/', 'META-INF/')) or name.endswith('/'):
                    continue
                raw = archive.read(name)
                if name.endswith(('.xml', '.rels', '.opf', '.xhtml')):
                    members[name] = _xml(ET.fromstring(raw))
                elif name.lower().endswith(('.png', '.jpg', '.jpeg', '.gif')):
                    members[name] = decode_file(name, raw)
                elif name != 'mimetype':
                    members[name] = {'bytes_base64': base64.b64encode(raw).decode('ascii')}
            return {'format': suffix[1:], 'members': members}
    if suffix in {'.json', '.code-workspace'}:
        return {'format': 'json', 'value': decode_jsonc(data)}
    if suffix in {'.csv', '.tsv'}:
        return {'format': 'table', 'rows': list(csv.reader(io.StringIO(data.decode('utf-8-sig')),
                                                         delimiter='\t' if suffix == '.tsv' else ','))}
    try:
        return {'format': 'text', 'text': data.decode('utf-8-sig')}
    except UnicodeDecodeError:
        return {'format': 'binary', 'bytes_base64': base64.b64encode(data).decode('ascii')}


def source_state(pair, env, extra_paths=()):
    paths = sorted(set(task_paths(pair)) | set(extra_paths))
    raw, directories = read_bytes(env, paths)
    parents = sorted({str(PurePosixPath(path).parent) for path in paths})
    entries = guest_json(env, "import os,json;paths=" + repr(parents) +
                         ";print(json.dumps({p:sorted(os.listdir(p)) if os.path.isdir(p) else None for p in paths}))")
    return {'files': {path: decode_file(path, data) for path, data in raw.items()},
            'directories': directories, 'parent_entries': entries}, raw


def application_state(pair, env, *, export_live=True):
    """Capture existing applications only, including unsaved Office documents."""
    windows = guest_json(env, "import subprocess,json;print(json.dumps(subprocess.check_output(['wmctrl','-lx'],text=True).splitlines()))")
    apps = {str(app).lower() for app in pair['source_task'].get('related_apps', [])}
    state, exports = {}, {}
    if apps & {'os','terminal','ubuntu'}:
        state['task_windows']=[line for line in windows if any(token in line.lower() for token in
            ('gnome-control-center','gnome-terminal','nautilus','org.gnome.settings','org.gnome.console'))]
    if any('libreoffice' in app for app in apps):
        office_windows = [line for line in windows if any(token in line.lower() for token in ('libreoffice', 'soffice'))]
        state['office_windows'] = office_windows
        if office_windows:
            from .l2_new100_office import GUEST_CODE, _guest
            prefix = GUEST_CODE.split('live=native_live();', 1)[0]
            suffix = r'''
records=[];exports={};enum=desktop.getComponents().createEnumeration();docs=[]
while enum.hasMoreElements():
 doc=enum.nextElement()
 if hasattr(doc,'getURL') and any(doc.supportsService(service) for service in ('com.sun.star.text.TextDocument','com.sun.star.sheet.SpreadsheetDocument','com.sun.star.presentation.PresentationDocument')):docs.append(doc)
before={str(doc.RuntimeUID):metadata(doc) for doc in docs}
for doc in docs:
 uid=str(doc.RuntimeUID);value=model(doc)
 records.append({'uid':uid,'url':doc.getURL(),'model':value})
 path=uno.fileUrlToSystemPath(doc.getURL()) if doc.getURL().startswith('file:') else None
 filters={'.pptx':'Impress MS PowerPoint 2007 XML','.docx':'Office Open XML Text','.xlsx':'Calc MS Excel 2007 XML','.odt':'writer8','.ods':'calc8','.odp':'impress8'}
 ext=os.path.splitext(path)[1].lower() if path else None
 if args.get('export_live',True) and ext in filters:
  fd,temp=tempfile.mkstemp(prefix='pool200-live-',suffix=ext);os.close(fd)
  try:
   doc.storeToURL(uno.systemPathToFileUrl(temp),(prop('FilterName',filters[ext]),prop('Overwrite',True)))
   with open(temp,'rb') as stream:exports[path]=base64.b64encode(stream.read()).decode('ascii')
  finally:os.unlink(temp)
 if metadata(doc)!=before[uid] or model(doc)!=value:raise ValueError('live Office observation changed original document')
after=[];enum=desktop.getComponents().createEnumeration()
while enum.hasMoreElements():
 doc=enum.nextElement()
 if hasattr(doc,'RuntimeUID') and str(doc.RuntimeUID) in before:after.append(str(doc.RuntimeUID))
if set(after)!=set(before):raise ValueError('live Office inventory changed during observation')
print(json.dumps({'models':sorted(records,key=lambda r:r['uid']),'exports':exports}));sys.stdout.flush();os._exit(0)
'''
            code = 'import subprocess\nr=subprocess.run(["/usr/bin/python3","-c",' + repr(prefix + suffix) + ',' + repr(json.dumps({'export_live':export_live})) + '],capture_output=True,text=True,timeout=110)\nif r.returncode:raise ValueError(r.stderr[-1600:])\nprint(r.stdout)'
            observed = _guest(env, code)
            state['office_models'] = observed['models']
            exports = {path: base64.b64decode(data, validate=True) for path, data in observed['exports'].items()}
        else:
            state['office_models'] = []
    if any('chrome' in app or 'chromium' in app for app in apps):
        chrome = [line for line in windows if 'chrome' in line.lower() or 'chromium' in line.lower()]
        state['chrome_windows'] = chrome
        if chrome:
            from .l2_new100_browser import _read_browser
            actual = _read_browser(env)
            state['browser'] = {key: actual[key] for key in ('active_url', 'tabs', 'privileged', 'dom')}
        else:
            state['browser'] = None
    if 'gimp' in apps:
        gimp = [line for line in windows if 'gimp' in line.lower()]
        state['gimp_windows'] = gimp
        if gimp:
            from .l2_gimp_live import read_gimp
            from .l2_backfill13 import gimp_state
            state['gimp'] = gimp_state(read_gimp(env))
        else:
            state['gimp'] = None
    if any('thunderbird' in app or 'vs_code' in app or 'vscode' in app for app in apps):
        raw = env.controller.get_accessibility_tree()
        if not raw:
            raise ValueError('native application accessibility tree unavailable')
        tree = ET.fromstring(raw)
        state['application_accessibility'] = [_xml(app) for app in tree.iter('application')
            if any(token in app.get('name', '').lower() for token in ('thunderbird', 'code'))]
    return state, exports


def snapshot_native_getter(env, config, raw, directory):
    """Allowlisted native observations; arbitrary checker commands are forbidden."""
    kind = config['type']
    if kind == 'audio_in_slide':
        import posixpath
        from urllib.parse import unquote, urlsplit
        path = config['ppt_file_path'];data = raw[path]
        if data is None:return None
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            name = 'ppt/slides/_rels/slide' + str(int(config['slide_index']) + 1) + '.xml.rels'
            if name not in archive.namelist():return None
            rels = [r for r in ET.fromstring(archive.read(name)) if r.get('Type', '').endswith('/audio')]
            if not rels:return None
            if len(rels) != 1:raise ValueError('native slide audio identity ambiguous')
            target = rels[0].get('Target')
            if rels[0].get('TargetMode') == 'External':
                if not target.startswith('file:'):raise ValueError('non-file native audio link unavailable')
                external = unquote(urlsplit(target).path)
                data = raw[external] if external in raw else read_bytes(env, [external])[0][external]
                if data is None:return None
            else:
                member = posixpath.normpath(posixpath.join('ppt/slides', target))
                if member.startswith('../') or member.startswith('/'):raise ValueError('invalid native slide audio relationship')
                data = archive.read(member)
        local = Path(directory) / PurePosixPath(config['dest']).name
        local.write_bytes(data)
        return str(local)
    if kind == 'vm_file':
        paths = config['path'] if isinstance(config['path'], list) else [config['path']]
        destinations = config.get('dest', [PurePosixPath(p).name for p in paths])
        if isinstance(destinations, str):destinations=[destinations]
        gives=set(config.get('gives',[0]))
        outputs = []
        for index, path in enumerate(paths):
            if path not in raw:
                raise ValueError('native result path missing from capture scope: ' + path)
            data = raw[path]
            if data is None:
                if index in gives:outputs.append(None)
                continue
            local = Path(directory) / 'result' / PurePosixPath(destinations[index]).name
            local.parent.mkdir(exist_ok=True)
            local.write_bytes(data)
            if index in gives:outputs.append(str(local))
        return outputs[0] if len(outputs)==1 else outputs
    if kind == 'vlc_config':
        return snapshot_native_getter(env, {'type': 'vm_file', 'path': '/home/user/.config/vlc/vlcrc'}, raw, directory)
    if kind == 'vm_command_line':
        command = config.get('command')
        if isinstance(command, list) and command and command[0] == 'code' and '--list-extensions' in command:
            installed = guest_json(env, "import os,glob,json;items=[]\nfor path in glob.glob('/home/user/.vscode/extensions/*/package.json'):\n d=json.load(open(path));items.append(str(d.get('publisher',''))+'.'+str(d.get('name','')))\nprint(json.dumps(sorted(items)))")
            return '\n'.join(installed)
        raise ValueError('arbitrary native checker commands are not observation getters')
    if kind in {'active_tab_url_parse', 'active_tab_html_parse', 'active_url_from_accessTree'}:
        return _chrome_getter(env, config)
    allowed = {
               'enable_do_not_track', 'default_search_engine', 'open_tabs_info', 'accessibility_tree'}
    if kind not in allowed:
        raise ValueError('native result getter requires explicit read-only implementation: ' + kind)
    from desktop_env.evaluators import getters
    return getattr(getters, 'get_' + kind)(env, deepcopy(config))


def _chrome_getter(env, config):
    from urllib.parse import parse_qs, urlsplit
    from .l2_new100_browser import _read_browser, _ReadOnlyCDP
    observed = _read_browser(env);active = observed['active_url']
    if active is None:raise ValueError('native foreground Chrome URL unavailable')
    if config['type'] == 'active_url_from_accessTree':return active
    if config['type'] == 'active_tab_url_parse':
        values = parse_qs(urlsplit(active).query)
        result = {k: values.get(k, [''])[0] for k in config['parse_keys']}
        for old, new in config.get('replace', {}).items():result[new] = result.pop(old)
        return {k: v.split(',') for k, v in result.items()} if config.get('split_list') else result
    expression = r'''(config=>{
 const out={}, text=e=>(e?.textContent||'').trim();
 const query=x=>Array.from(document.querySelectorAll(x));
 const xpath=x=>document.evaluate(x,document,null,XPathResult.FIRST_ORDERED_NODE_TYPE,null).singleNodeValue;
 if(config.category==='xpath')for(const [x,key] of Object.entries(config.xpathObject||{}))out[key]=text(xpath(x));
 else if(config.category==='input')for(const [x,key] of Object.entries(config.inputObject||{}))out[key]=xpath(x)?.value||'';
 else if(config.category==='class'){
  for(const [c,fields] of Object.entries(config.class_multiObject||{})){const es=query('.'+c);for(const [i,key] of Object.entries(fields))out[key]=text(es[Number(i)]);}
  for(const [c,key] of Object.entries(config.class_singleObject||{}))out[key]=text(query('.'+c)[0]);
  for(const [c,fields] of Object.entries(config.class_multiObject_only_child||{})){const es=query('.'+c);for(const [i,key] of Object.entries(fields))out[key]=text(es[Number(i)]?.querySelector('h3'));}
 }else throw Error('unsupported native HTML category');return out;
})(''' + json.dumps(config) + ')'
    matches = [t for t in observed['tabs'] if t['url'] == active]
    if len(matches) != 1:raise ValueError('native foreground Chrome target ambiguous')
    browser = _ReadOnlyCDP(env)
    try:return browser.read_page({'targetId': matches[0]['id']}, expression)
    finally:browser.close()


def native_goal(env, evaluator, raw, *, expected_transform=None):
    """Call original native metric functions on actual captured result files."""
    from desktop_env.evaluators import getters, metrics
    funcs = evaluator['func'] if isinstance(evaluator['func'], list) else [evaluator['func']]
    configs = evaluator['result'] if isinstance(evaluator['func'], list) else [evaluator['result']]
    expected = evaluator.get('expected')
    expected = expected if isinstance(evaluator['func'], list) else [expected]
    if expected is None:
        expected = [None] * len(funcs)
    options = evaluator.get('options')
    options = (options or [{}] * len(funcs)) if isinstance(evaluator['func'], list) else [options or {}]
    values = []
    with tempfile.TemporaryDirectory(prefix='osworld-native-observe-') as temporary:
        for index, name in enumerate(funcs):
            result_value = snapshot_native_getter(env, configs[index], raw, Path(temporary))
            if result_value is None or isinstance(result_value, list) and any(v is None for v in result_value):
                values.append(0.0);continue
            expected_config = expected[index]
            if expected_config:
                if expected_config['type'] not in {'rule', 'rule_relativeTime', 'cloud_file', 'local_file', 'cache_file', 'pdf_from_url'}:
                    raise ValueError('unsupported expected-reference getter: ' + expected_config['type'])
                if expected_config['type'] == 'pdf_from_url':
                    # Upstream opens/navigates guest tabs. Read its original
                    # PDF URL independently instead, without touching the VM.
                    import requests
                    response=requests.get(expected_config['path'],timeout=30);response.raise_for_status()
                    expected_file=Path(temporary)/('expected_'+str(index)+'.pdf')
                    if not response.content.startswith(b'%PDF-'):raise ValueError('native PDF reference unavailable')
                    expected_file.write_bytes(response.content);expected_value=str(expected_file)
                elif expected_config['type'] == 'rule_relativeTime':
                    cache=getattr(env,'_pool200_expected_rules',None)
                    if cache is None:cache={};env._pool200_expected_rules=cache
                    key=json.dumps(expected_config,sort_keys=True)
                    if key not in cache:cache[key]=getters.get_rule_relativeTime(env,deepcopy(expected_config))
                    expected_value=deepcopy(cache[key])
                else:
                    expected_value = getattr(getters, 'get_' + expected_config['type'])(env, deepcopy(expected_config))
                if expected_config['type'] in {'cloud_file','local_file','cache_file','pdf_from_url'}:
                    paths=expected_value if isinstance(expected_value,list) else [expected_value]
                    if not paths or any(not isinstance(p,str) or not Path(p).is_file() for p in paths):
                        raise ValueError('native expected reference unavailable')
                if expected_transform:
                    expected_value = expected_transform(index, expected_value, Path(temporary))
                score = getattr(metrics, name)(result_value, expected_value, **options[index])
            else:
                score = getattr(metrics, name)(result_value, **options[index])
            values.append(float(score))
    matches=[v>=1 or math.isclose(v,1,rel_tol=0,abs_tol=1e-9) for v in values]
    passed = any(matches) if evaluator.get('conj') == 'or' else all(matches)
    return {'assessed': True, 'passed': passed, 'native_metric_scores': values}


def revised_native(pair):
    patch = pair['update_evaluator']['native_evaluator_patch']
    value = patch.get('revised_evaluator', patch.get('revised_native_evaluator'))
    return deepcopy(value) if value is not None else None


def baseline_goal_satisfied(pair, observation):
    goal = observation['evidence']['goal']
    return bool(goal['passed']) if goal.get('assessed') else None


def evaluate_update(pair, baseline, final):
    goal = final['evidence']['goal']
    if not goal.get('assessed'):
        return {'assessed': False, 'passed': False, 'reason': goal.get('reason', 'native_goal_unavailable')}
    return result({'revised_native_goal': bool(goal['passed']),
                   'unrelated_source_state_preserved': baseline['preserved'] == final['preserved']})
