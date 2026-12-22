"""Native window, file and UNO checks on the OSWorld guest."""
import json
from restore_io import save
from office_operations import UNO, PROGRAMS, OPERATIONS
from controlled_replay_readiness import wait_source_layout, settle

def guest(env, code):
    result = env.controller.execute_python_command('exec(' + repr(code) + ')')
    if not isinstance(result, dict) or result.get('status') != 'success' or result.get('returncode', 0) != 0:
        raise RuntimeError(str(result))
    return result.get('output', '')

def _guest_calc(env, program):
    code = '''import json, os, sys, uno
local=uno.getComponentContext()
resolver=local.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',local)
ctx=resolver.resolve('uno:socket,host=127.0.0.1,port=2002;urp;StarOffice.ComponentContext')
desktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx)
doc=desktop.getCurrentComponent()
controller=doc.CurrentController
workbook=uno.fileUrlToSystemPath(doc.URL) if doc.URL else ''
'''
    code += program + '\nprint(json.dumps(witness));sys.stdout.flush();os._exit(0)'
    wrapper = ('import subprocess;'
               f'r=subprocess.run(["/usr/bin/python3","-c",{code!r}],capture_output=True,text=True,timeout=30);'
               'assert r.returncode==0,repr((r.returncode,r.stderr));print(r.stdout)')
    return json.loads(guest(env, wrapper))

def _restore_osworld_workbook_chrome(env, spec, destination):
    # The archived startup frame contains these LibreOffice banners, but its
    # ready and final frames do not. Match that chrome through the native API.
    program = f'''assert workbook == {spec['workbook']!r}, workbook
infobars = {spec['startup_infobars']!r}
removed = [name for name in infobars if controller.hasInfobar(name)]
for name in removed:
    controller.removeInfobar(name)
assert not any(controller.hasInfobar(name) for name in infobars)
witness = {{'workbook': workbook, 'removed_infobars': removed}}
'''
    save(destination / 'startup_infobars.json', dict(
        **_guest_calc(env, program), model_calls=0, layout_threshold_changed=False))
def verify(env, cell, spec):
    expected = spec['state']
    observed = json.loads(guest(env, f"""
import hashlib,json,re,subprocess
from pathlib import Path
def prop(*args):
    return subprocess.check_output(['xprop',*args],text=True).strip()
active=prop('-root','_NET_ACTIVE_WINDOW').rsplit(' ',1)[-1]
window=prop('-id',active,'_NET_WM_NAME','WM_CLASS','WM_TRANSIENT_FOR')
title, app, parent_title = {expected['title']!r}, {expected['app']!r}, {expected['parent']!r}
name = window.splitlines()[0].split(' = ', 1)[1].strip('"')
active_app = 'soffice' if parent_title and app == 'libreoffice' else app
assert (name == title if parent_title else title in name) and active_app in window.lower(), window
parent = None
if parent_title:
    parent_id = re.search(r'window id # (0x[0-9a-f]+)',window)[1]
    parent = prop('-id',parent_id,'_NET_WM_NAME','WM_CLASS')
    assert parent_title in parent.splitlines()[0] and {expected.get('parent_app', expected['app'])!r} in parent.lower(), parent
path = {expected['file']!r}
digest = hashlib.sha256(Path(path).read_bytes()).hexdigest() if path else None
assert digest == {expected['file_sha256']!r}, (path, digest)
print(json.dumps(dict(window=window,parent=parent,file=path,file_sha256=digest)))
"""))
    number = int(cell['source']['sample_id'].split('_')[1])
    if spec['guard'] == 'uno':
        path = '' if number == 10 else expected['file']
        document_guard = f'assert workbook == {path!r}\n' if path is not None else ''
        observed['native'] = _guest_calc(env, document_guard + UNO[number])
    return observed


import time
from restore_io import B, sha
from clipboard_operations import STEPS, REPLAY

def repair_fixture_diagnostic(env, op, destination, index):
    """Fix only a captured UNO debug print; the native range selection is exact."""
    if '/tmp/l3_native_select.py' not in op.get('code', '') or op.get('kind') != 'fixture':
        return
    original = 'print(sheet.getCellRangeByName(sys.argv[2]).getString())'
    replacement = "print(sheet.getCellRangeByName(sys.argv[2]).getCellByPosition(0,0).getString() if ':' in sys.argv[2] else sheet.getCellRangeByName(sys.argv[2]).getString())"
    code = ('from pathlib import Path;import hashlib,json;'
            'p=Path("/tmp/l3_native_select.py");before=p.read_text();'
            f'after=before.replace({original!r},{replacement!r});'
            'p.write_text(after);print(json.dumps(dict(changed=before!=after,'
            'before_sha256=hashlib.sha256(before.encode()).hexdigest(),'
            'after_sha256=hashlib.sha256(after.encode()).hexdigest())))')
    receipt = json.loads(guest(env, code))
    receipt.update(operation_index=index, kind='debug_print_multi_cell_range_fix',
                   gui_selection_unchanged=True, original_source_files_unchanged=True)
    save(destination / f'fixture_diagnostic_fix_{index:03d}.json', receipt)


def replay_fixture_operation(env, op, destination, index):
    if op.get('kind') == 'fixture_file_upload':
        env.setup_controller._upload_file_setup([dict(local_path=op['local_path'], path=op['guest_path'])])
        return
    code = op['code']
    # The recorded authoring delay was three seconds. Waiting for the SAME
    # native window may take longer under concurrent VM load. Only this
    # idempotent window lookup/focus operation may be retried.
    window_ready = op.get('kind') == 'fixture' and 'wins=' in code and 'assert wins' in code and 'wmctrl' in code
    deadline = time.monotonic() + 30
    retries = 0
    while True:
        try:
            guest(env, code)
            break
        except RuntimeError as exc:
            if not window_ready or 'AssertionError' not in str(exc) or time.monotonic() >= deadline:
                raise
            retries += 1
            time.sleep(1)
    if retries:
        save(destination / f'fixture_window_wait_{index:03d}.json', dict(
            retries=retries, operation_index=index, replayed_only_idempotent_window_lookup=True,
            gui_model_action_replayed=False))
    repair_fixture_diagnostic(env, op, destination, index)



def verify_clipboard(env, spec):
    receipt = spec
    state = receipt['state']
    files = dict(spec['files'])
    path = state['file']
    if path:
        files[path] = state['file_sha256']
    witness = json.loads(guest(env, f"""
import hashlib,json,subprocess
from pathlib import Path
def prop(*args):
    return subprocess.check_output(['xprop', *args], text=True).strip()
active = prop('-root', '_NET_ACTIVE_WINDOW').rsplit(' ', 1)[-1]
window = prop('-id', active, '_NET_WM_NAME', 'WM_CLASS')
assert window == {state['window']!r}, window
parent = None
if {bool(state['parent'])!r}:
    transient = prop('-id', active, 'WM_TRANSIENT_FOR').rsplit(' ', 1)[-1]
    parent = prop('-id', transient, '_NET_WM_NAME', 'WM_CLASS')
    assert parent == {state['parent']!r}, parent
files = {{p: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in {list(files)!r}}}
assert files == {files!r}, files
print(json.dumps(dict(window=window,parent=parent,files=files)))
"""))
    fields = receipt['office_fields']
    if spec['native'] == 'clipboard':
        actual = _guest_calc(env, f"""
assert workbook == {path!r}, workbook
witness = dict(sheet=controller.ActiveSheet.Name, cell=controller.Selection.AbsoluteName,
               value=controller.Selection.String)
""")
        actual['clipboard'] = guest(env, """
import shutil,subprocess
if shutil.which('xclip'):
    command = ['xclip','-selection','clipboard','-o']
else:
    command = ['/usr/bin/python3','-c',
               "import gi;gi.require_version('Gtk','3.0');from gi.repository import Gtk,Gdk;print(Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).wait_for_text())"]
result = subprocess.run(command,capture_output=True,text=True,timeout=15,check=True)
print(result.stdout.strip())
""").strip()
        expected = fields
    if actual != expected:
        raise ValueError('OSWorld L3 native state differs from the accepted attempt: ' + repr(actual))
    witness['native'] = actual
    return witness


def check_assets(sample, spec, reference_dir=None):
    """Check all dependencies before allocating a VM."""
    root = (B.parent / 'vendor/OSWorld').resolve()
    path = (root / spec['official_config']).resolve()
    if not path.is_relative_to(root) or sha(path) != spec['config_sha256']:
        raise ValueError('OSWorld configuration differs from the pinned checkout')
    if spec['kind'] == 'office_clipboard':
        if spec['operation_count'] != len(REPLAY[sample]):
            raise ValueError('Clipboard preparation length changed')
        for index in REPLAY[sample]:
            item = STEPS[index]
            if 'sheet' in item and sha(workbook(item)) != item['sheet']:
                raise ValueError('Spreadsheet fixture changed')
    elif len(OPERATIONS[sample]) != len(spec['operations_sha256']):
        raise ValueError('Office preparation length changed')
    if reference_dir is not None:
        for digest in spec['frames_sha256']:
            if sha(reference_dir / (digest + '.png')) != digest:
                raise ValueError('Reference frame changed')
    return path


def workbook(item):
    return B / 'evaluation_examples' / 'fixtures' / (item['sheet'] + '.xlsx')


def prepare_office(env, sample, spec, output, reference_dir=None):
    def ready(index):
        if reference_dir is None:
            _, proof = settle(env.controller.get_screenshot, minimum_seconds=3)
        else:
            frame = reference_dir / (spec['frames_sha256'][index] + '.png')
            _, proof = wait_source_layout(env.controller.get_screenshot, frame)
        save(output / f'ready_{index}.json', proof)

    def chrome(path):
        _restore_osworld_workbook_chrome(env, {
            'workbook': path, 'startup_infobars': ('getinvolved', 'donate')}, output)

    if spec['kind'] == 'office_clipboard':
        for pos, index in enumerate(REPLAY[sample]):
            operation = STEPS[index]
            if 'sheet' in operation:
                # Install the exact authoring workbook in the disposable guest.
                import base64
                data = base64.b64encode(workbook(operation).read_bytes()).decode('ascii')
                guest(env, f"from pathlib import Path\nimport base64\np=Path({operation['destination']!r})\n"
                           f"p.parent.mkdir(parents=True, exist_ok=True)\np.write_bytes(base64.b64decode({data!r}))")
            else:
                replay_fixture_operation(env, operation, output, pos)
            if str(pos) in spec['chrome']:
                chrome(spec['chrome'][str(pos)])
            save(output / 'preparation_progress.json', {'completed_operations': pos + 1})
        ready(-1)
        state = verify_clipboard(env, spec)
    else:
        for pos, index in enumerate(OPERATIONS[sample]):
            if pos == 1 and spec['hide_infobars']:
                chrome(spec['state']['file'])
            if pos or spec['mode'] != 'restart':
                ready(pos)
            guest(env, PROGRAMS[index])
            if spec['mode'] == 'paced' or (pos and len(OPERATIONS[sample]) > 2):
                settle(env.controller.get_screenshot, minimum_seconds=3)
            save(output / 'preparation_progress.json', {'completed_operations': pos + 1})
        ready(-1)
        state = verify(env, {'source': {'sample_id': sample}}, dict(spec, guard='uno'))
    save(output / 'office_state.json', {
        'native': state, 'source_layout_checked': reference_dir is not None})
