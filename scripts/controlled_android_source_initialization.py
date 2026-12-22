"""Preserve source fixture semantics across the two AndroidWorld forks."""
import ast
from calendar import month_name
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import time
from types import SimpleNamespace
from urllib.request import urlopen


SOURCE = (Path(__file__).resolve().parents[2] /
          'third_party/MobileAgent-official/Mobile-Agent-v3.5/android_world_v3.5/'
          'android_world/task_evals/utils/user_data_generation.py')

FORWARDER_NAME = '2024.05.13-accessibility_forwarder.apk'
FORWARDER_URL = 'https://storage.googleapis.com/android_env-tasks/' + FORWARDER_NAME
FORWARDER_SHA256 = '97a56a544e44d79f9b3181fc7dbdd72cffa908efd3d53c82afad1773061a350a'

# Only the reviewed prefixes below rely on these saved app views. Packet
# identity pins the source frames rather than applying a default to the app.
CALENDAR_MONTH_PACKETS = {
    '277f695a0408c4d8ff5c5ab320045c37ccec012021728fb4e2f807b5a4c7229e',
    '99f5dcb3f3d63d3546dcf50697c803f6315b97ebefad56c98488aca87f5c8172',
    '458d4b3d3cb8a71f9c41a6bad3f63eec170804e431368d2873f4bf1cddb5b594',
}
TASKS_ALL_ITEMS_PACKET = '42bf1e57b6e72a828cbd1e395c4524383160a2fab8854d908bc9478d5e4d90ce'
MARKOR_RECEIPT_PACKET = '264c2f439ab0972104b46727761ecb8a2380b8c67196cbdd0ffc807a896d9c4d'


def accessibility_forwarder_apk(cache: Path) -> bytes:
    """Reuse the official AndroidEnv forwarder across isolated workers."""
    if cache.is_file():
        apk = cache.read_bytes()
        if hashlib.sha256(apk).hexdigest() == FORWARDER_SHA256:
            return apk
    with urlopen(FORWARDER_URL, timeout=15) as response:
        apk = response.read()
    if hashlib.sha256(apk).hexdigest() != FORWARDER_SHA256:
        raise ValueError('Official Android accessibility forwarder checksum changed')
    cache.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with NamedTemporaryFile(dir=cache.parent, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(apk)
        temp.replace(cache)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return apk


@contextmanager
def cached_accessibility_forwarder():
    from android_world.env.android_world_controller import a11y_grpc_wrapper

    data_root = Path(os.environ.get('DUPLEXBENCH_DATA_ROOT', './local'))
    cache = data_root/'runtime'/'tools'/'androidworld'/FORWARDER_NAME
    original = a11y_grpc_wrapper._get_accessibility_forwarder_apk
    a11y_grpc_wrapper._get_accessibility_forwarder_apk = lambda: accessibility_forwarder_apk(cache)
    try:
        yield
    finally:
        a11y_grpc_wrapper._get_accessibility_forwarder_apk = original


def _tap_visible_widget(owner, selector):
    from controlled_l2_initial_state import android_shell, wait_android_node

    node = wait_android_node(owner, selector)
    left, top, right, bottom = map(int, re.findall(r'\d+', node.attrib['bounds']))
    android_shell(owner, ['input', 'tap', str((left + right)//2), str((top + bottom)//2)])


def restore_calendar_month_view(owner):
    """Restore the source month-grid mode before a recorded day tap."""
    from controlled_l2_initial_state import android_nodes, wait_android_node

    package = 'com.simplemobiletools.calendar.pro'
    date_title = {'resource-id': package + ':id/top_value'}
    title = wait_android_node(owner, date_title)
    if title.get('text') in month_name[1:]:
        return False
    _tap_visible_widget(owner, {'resource-id': package + ':id/change_view', 'content-desc': 'Change view'})
    _tap_visible_widget(owner, {'package': package, 'text': 'Monthly view'})
    deadline = time.monotonic() + 10
    while True:
        if sum(node.get('resource-id') == package + ':id/month_view_background'
               for node in android_nodes(owner)) == 42:
            return True
        if time.monotonic() >= deadline:
            raise RuntimeError('Source calendar month grid did not open')
        time.sleep(.25)


def restore_tasks_view(owner):
    """Open the reviewed My Tasks filter rather than a residual local list."""
    from controlled_l2_initial_state import android_nodes, wait_android_node

    title = {'package': 'org.tasks', 'resource-id': '', 'text': 'My Tasks'}
    navigation = {'package': 'org.tasks', 'class': 'android.widget.ImageButton',
                  'resource-id': '', 'content-desc': '', 'clickable': 'true',
                  'bounds': '[0,2190][147,2337]'}
    if any(all(node.get(key) == value for key, value in title.items()) for node in android_nodes(owner)):
        return False
    _tap_visible_widget(owner, navigation)
    _tap_visible_widget(owner, {'resource-id': 'org.tasks:id/text', 'text': 'My Tasks'})
    wait_android_node(owner, title)
    return True


def restore_gallery_files_view(owner):
    """Display individual files for the recorded receipt selection."""
    from controlled_l2_initial_state import wait_android_node

    package = 'com.simplemobiletools.gallery.pro'
    search = {'resource-id': package + ':id/top_toolbar_search'}
    if wait_android_node(owner, search).get('text') == 'Search files':
        return False
    _tap_visible_widget(owner, {'resource-id': package + ':id/show_all',
                                'content-desc': 'Show all folders content'})
    wait_android_node(owner, {**search, 'text': 'Search files'})
    return True


def restore_markor_file_dialog(owner):
    """Restore the reviewed empty Markdown dialog and keyboard without typing."""
    from controlled_l2_initial_state import android_shell, wait_android_node

    package = 'net.gsantner.markor'
    element = package + ':id/new_file_dialog__'
    extension = {'resource-id': element + 'ext'}
    changed = wait_android_node(owner, extension).get('text') != '.md'
    if changed:
        _tap_visible_widget(owner, {'resource-id': element + 'type'})
        _tap_visible_widget(owner, {'package': package, 'text': 'Markdown'})
        wait_android_node(owner, {**extension, 'text': '.md'})
    if not re.search(r'\bmInputShown=true\b', android_shell(owner, ['dumpsys', 'input_method'])):
        _tap_visible_widget(owner, {'resource-id': element + 'name', 'text': 'my_note'})
        changed = True
    return changed


def restore_source_view(owner, packet_hash, frame_index):
    """Repair only the app-view preferences observed in a pinned prefix."""
    if frame_index == 0:
        if packet_hash in CALENDAR_MONTH_PACKETS:
            return {'view': 'calendar_month', 'changed': restore_calendar_month_view(owner)}
        if packet_hash == TASKS_ALL_ITEMS_PACKET:
            return {'view': 'tasks_my_tasks', 'changed': restore_tasks_view(owner)}
        if packet_hash == MARKOR_RECEIPT_PACKET:
            return {'view': 'gallery_files', 'changed': restore_gallery_files_view(owner)}
    if frame_index == 5 and packet_hash == MARKOR_RECEIPT_PACKET:
        return {'view': 'markor_markdown_dialog', 'changed': restore_markor_file_dialog(owner)}
    return None


def source_storage_cleanup(adb_utils, device_constants):
    # Compile precisely the source cleanup body, without importing its policy
    # dependencies or replacing the executing model's android_world package.
    node = next(n for n in ast.parse(SOURCE.read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == 'clear_internal_storage')
    node.returns = None
    for argument in node.args.args:
        argument.annotation = None
    namespace = dict(adb_utils=adb_utils, device_constants=device_constants)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), 'exec'), namespace)
    return namespace['clear_internal_storage']


def install_source_storage_cleanup(owner, source_model):
    if source_model not in {'mai', 'ui_venus_2', 'owl'}:
        return
    from android_world.env import adb_utils, device_constants
    from android_world.task_evals.utils import user_data_generation
    previous = Path(user_data_generation.__file__).resolve()
    if previous == SOURCE.resolve():
        return
    # Keep this fork's existing public-storage cleanup scope. In particular,
    # do not newly delete other apps' offline maps/caches under Android/data.
    # Inside those same task storage folders, retain the source directory tree.
    scopes=[str(Path(device_constants.EMULATOR_DATA)/name)
            for name in user_data_generation.EMULATOR_DIRECTORIES]
    cleanups=[source_storage_cleanup(adb_utils,SimpleNamespace(EMULATOR_DATA=path))
              for path in scopes]
    def cleanup(env):
        for function in cleanups:
            function(env)
    user_data_generation.clear_internal_storage = cleanup
    (owner.output/'source_initializer_compat.json').write_text(json.dumps(dict(
        source=str(SOURCE), source_sha256=hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
        previous_module=str(previous), source_model=source_model,
        function='clear_internal_storage', revision='source_preserve_directories_v2',
        execution_scopes=scopes,scope_policy='unchanged target-runtime public-storage directories',
        task_parameters_changed=False), indent=2))


def restore_source_directory_skeleton(owner, entries):
    """Restore only the source-observed empty Markor application directory.

    The source initializer deletes every regular file but retains directories.
    This directory is not a task file, evaluator target, or generated answer.
    """
    from android_world.env import adb_utils, device_constants
    records=[]
    for entry in entries:
        if entry.get('relative_path')!='Documents/Markor/.app':
            raise ValueError('Unsupported ancillary source directory')
        evidence=Path(entry['source_image'])
        if hashlib.sha256(evidence.read_bytes()).hexdigest()!=entry['source_image_sha256']:
            raise ValueError('Ancillary source directory evidence changed')
        timestamp=entry['source_mtime_touch']
        if not __import__('re').fullmatch(r'\d{12}\.\d{2}',timestamp):
            raise ValueError('Invalid source directory timestamp')
        target=device_constants.EMULATOR_DATA+'/'+entry['relative_path']
        for command in [['shell','mkdir','-p',target],['shell','touch','-t',timestamp,target]]:
            adb_utils.check_ok(adb_utils.issue_generic_request(command,owner.env.controller))
        records.append({**entry,'path':target,'phase':'before_original_initializer'})
    if records:
        (owner.output/'source_directory_restoration.json').write_text(json.dumps(records,indent=2))


def strip_empty_favorite_groups(tree):
    import xml.etree.ElementTree as ET
    if any(n.tag.rsplit('}',1)[-1]=='wpt' for n in tree.iter()):
        raise ValueError('Native empty-favorites initializer left waypoints')
    removed=[]
    for parent in tree.iter():
        for child in list(parent):
            if child.tag.rsplit('}',1)[-1]=='points_groups':
                removed.append(ET.tostring(child,encoding='unicode'))
                parent.remove(child)
    return removed


def install_empty_favorite_groups(owner):
    """Complete the declared empty-favorites initializer, including UI groups."""
    import xml.etree.ElementTree as ET
    from android_world.task_evals.single import osmand
    from android_world.utils import file_utils
    original=osmand._clear_favorites
    def clear(controller):
        original(controller)
        evidence=[]
        for path in [osmand._FAVORITES_PATH,osmand._LEGACY_FAVORITES_PATH]:
            if not file_utils.check_file_exists(path,controller):
                continue
            with file_utils.tmp_file_from_device(path,controller) as local:
                tree=ET.parse(local)
                removed=strip_empty_favorite_groups(tree)
                if removed:
                    tree.write(local)
                    file_utils.copy_data_to_device(local,path,controller)
                evidence.append(dict(path=path,removed_empty_group_metadata=removed,waypoints=0))
        (owner.output/'source_empty_favorite_groups.json').write_text(json.dumps(evidence,indent=2))
    osmand._clear_favorites=clear
