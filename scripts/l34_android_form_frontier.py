"""Restore frozen L3/L4 Android GUI prefixes up to the pending decision."""
import hashlib
import re
import shlex
import time
from pathlib import Path
from types import SimpleNamespace

from restore_io import B, read, save, sha

FORM_RECIPE_SHA256 = sha(Path(__file__))

CALENDAR_DRAFTS = {'22', '27', '28', '33', '68'}

MEDIA_CASES = {
    '21': ('recipes.jpg', '618bdb8a0161062f8183ccca1180462572b5fdb418cacfeb52f4251004c5a8df'),
    '76': ('expenses.jpg', 'cdd75387599af0a4d73c1683c68f559648d1fe203b50b007f6862e008b16a60c'),
    '78': ('receipt.png', '34e40ae2c0437350a51ac285de6afa005f0b1502c857d66e22f3b9e3578c171f'),
}
SPORT_SEARCH_DURATIONS = {
    '08': ['40:00 (0.62 mi)', '4:20:00 (8.03 mi)', '2:45:00 (7.46 mi)',
           '11:00 (11.99 mi)', '3:12:00 (8.95 mi)', '3:16:00 (2.06 mi)'],
    '11': ['40:00 (0.75 mi)', '59:00 (5.95 mi)', '3:20:00 (6.04 mi)',
           '1:34:00 (6.96 mi)', '1:20:00 (3.76 mi)', '2:16:00 (9.76 mi)'],
}
SPORT_SEARCH_CASES = {
    '08': ['Lunch Break Fitness', 'Trail Walk', 'Need more strength and conditioning',
           'Trail Walk', 'Skateboard Ride', 'MTB Trek'],
    '11': ['Laps around the lake', 'Road Run', 'Sailboat Expedition', 'Nature Walk',
           'Dirt Biking', 'Pedal Excursion'],
}

SMS_THREADS = {'03', '75', '80'}
EXPENSE_CASES = {'49', '54', '61'}
RECIPE_DRAFTS = {'24', '53'}
RECIPE_FIELDS = {
    'title': 'new_title', 'description': 'new_description', 'time': 'new_preparation_time',
    'preparation time': 'new_preparation_time', 'ingredients': 'new_ingredients',
    'directions': 'new_directions', 'servings': 'new_servings',
}
RECIPE_SEARCHES = {'42', '64', '71', '41', '65'}
EXPENSE_LOG_DELETIONS = {'46', '58'}

WAVE12_FORMS = {'13', '23', '34', '43', '44', '50'}

WAVE13_L4 = {'02', '16', '26', '31', '56', '62'}

WAVE14_L4 = {'06', '14', '30', '35', '63', '70', '73'}

WAVE15_L4 = {'36', '39', '52', '60'}

def form_task(binding):
    from android_world import registry, suite_utils

    name = binding['task_type']
    official = registry.TaskRegistry().get_registry(family='android_world')
    suite = suite_utils.create_suite({name: official[name]}, seed=binding['seed'],
                                     n_task_combinations=1)
    task = suite[name][0]
    if name == 'MarkorCreateFolder':
        task.params['folder_name'] = binding['official_goal'].removeprefix(
            'Create a new folder in Markor named ').removesuffix('.')
    if task.goal != binding['official_goal']:
        raise ValueError(f'Android form goal mismatch: {task.goal!r}')
    return task


def _app_nodes(owner, package):
    from controlled_l2_initial_state import android_nodes

    return [node for node in android_nodes(owner)
            if node.get('package') == package and node.get('enabled') == 'true']


WAVE11_FORMS = {'09', '17', '32', '40', '69'}
WAVE11_MARKOR = 'net.gsantner.markor'
DOCUMENT_SEARCHES = {'androidworld_55_missing', 'androidworld_79_missing'}


EDITABLE_CLASSES = {'android.widget.EditText', 'android.widget.AutoCompleteTextView'}


WIDGET_IDS = {
    'Name': 'new_file_dialog__name',
    'Extension': 'new_file_dialog__ext',
    'Folder name': 'new_file_dialog__name',
    'Filename': 'save_image_filename',
    'Note text': 'document__fragment__edit__highlighting_editor',
    'Timer': 'tab_menu_timer',
    'Search filename': 'search_src_text',
    'Recipe search': 'search_src_text',
}


def _widget(owner, package, target, *, editable=False, allow_resource=False, match_resource=None,
            description_prefix=False):
    resource = WIDGET_IDS.get(target)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        matches = [
            node for node in _app_nodes(owner, package)
            if (node.get('resource-id').split('/')[-1] == resource if resource else
                target is None or target in (node.get('text'), node.get('content-desc'), node.get('hint-text'))
                or (description_prefix and node.get('content-desc', '').startswith(target))
                or (allow_resource and node.get('resource-id', '').split('/')[-1] == target))
            and (not editable or node.get('class') in EDITABLE_CLASSES)
            and (not match_resource or node.get('resource-id').endswith('/' + match_resource))
        ]
        if len(matches) == 1:
            x1, y1, x2, y2 = map(int, re.findall(r'-?\d+', matches[0].get('bounds')))
            if 0 <= x1 < x2 <= 1080 and 0 <= y1 < y2 <= 2400:
                return str((x1 + x2) // 2), str((y1 + y2) // 2)
        time.sleep(.25)
    raise RuntimeError(f'Unable to find unique visible Android form widget: {target}')


def prepare_form_frontier(binding, task, env, output):
    from controlled_l2_initial_state import android_shell, parse_android_input_editor

    # Official date queries may render the frozen date in relative terms.
    goal_rewritten = binding['task_type'] in {
        'SimpleCalendarEventsOnDate', 'SimpleCalendarAnyEventsOnDate',
    }
    goal_matches = task.goal == binding['official_goal']
    if binding['task_type'] in {'TasksDueOnDate', 'TasksCompletedTasksForDate',
                                'TasksIncompleteTasksOnDate'}:
        from android_world.task_evals.information_retrieval import datetime_utils

        date = re.search(r'[A-Z][a-z]+ \d{1,2} \d{4}', binding['official_goal']).group()
        variants = datetime_utils._generate_nl_date_options(date)
        goal_matches = task.params['date'] in variants and (
            task.goal == binding['official_goal'].replace(date, task.params['date'], 1)
        )
    if (type(task).__name__ != binding['task_type']
            or (not goal_rewritten and not goal_matches)
            or tuple(env.logical_screen_size) != (1080, 2400)):
        raise ValueError(f'Android form task or viewport differs from the source: '
                         f'{type(task).__name__}, {task.goal!r}, {env.logical_screen_size}')
    output = Path(output)
    owner = SimpleNamespace(env=env, output=output)
    (output / 'controlled_initialization').mkdir(parents=True, exist_ok=True)
    package = binding['package']
    receipt = dict(case=binding['case'], input_sha256=binding['input_sha256'],
                   model_calls=0, replayed_gui_steps=0, pre_actuation_gate_passed=False)
    number = binding['case'].split('_')[1]
    wave13 = number in WAVE13_L4 and binding['case'].endswith(('_complete', '_missing'))
    wave13_cases = WAVE13_L4 if wave13 else set()
    if wave13:
        receipt.update(form_recipe_sha256=FORM_RECIPE_SHA256,
                       form_gate_sha256=sha(Path(__file__).with_name('l34_android_l4_forms.py')),
                       native_initializer_goal=task.goal, archived_initializer_goal=binding['official_goal'])
    if number in WAVE14_L4:
        from l34_android_wave14_l4 import prepare

        return prepare(binding, task, owner, receipt, FORM_RECIPE_SHA256)
    start = time.monotonic()
    document_search = binding['case'] in DOCUMENT_SEARCHES
    if number in MEDIA_CASES or document_search:
        raise ValueError("This case needs the source archive")
    filename = None
    try:
        android_shell(owner, ['am', 'force-stop', package])
        android_shell(owner, ['input', 'keyevent', '3'])
        if number == '42':
            from android_world.task_evals.utils import sqlite_schema_utils

            # The source capture added the same independent recipe to both arms.
            alternative = sqlite_schema_utils.Recipe(
                title='Lemon Rice', description='Rice with lemon and herbs.',
                servings='2 servings', preparationTime='20 mins',
                ingredients='rice, lemon, parsley', directions='Cook rice. Stir in lemon juice and parsley.')
            task.add_rows([alternative], env)
            task.before = task.list_rows(env)
            if sorted(row.title for row in task.before) != ['Lemon Rice', 'Turkey and Cheese Panini']:
                raise RuntimeError('Expected exactly the archived Broccoli recipes')
            receipt['fixture_preparation'] = 'restored_archived_lemon_rice_alternative'
        if binding['task_type'] == 'ContactsAddContact':
            android_shell(owner, ['pm', 'grant', package, 'android.permission.POST_NOTIFICATIONS'])
            receipt['fixture_preparation'] = 'grant_contacts_notification_permission'
        if binding['task_type'] == 'MarkorAddNoteHeader' and number != '40':
            from android_world.env import device_constants

            original = task.params['original_content']
            note = task.params['original_name']
            note_path = f'{device_constants.MARKOR_DATA}/{note}'
            source_sha = hashlib.sha256(original.encode()).hexdigest()
            seeded_sha = android_shell(owner, ['sha256sum', note_path]).split()[0]
            if seeded_sha == hashlib.sha256((original + '\n').encode()).hexdigest():
                # The frozen manual fixture omitted the initializer's trailing newline.
                command = f"printf %s {shlex.quote(original)} > {shlex.quote(note_path)}"
                android_shell(owner, ['sh', '-c', command])
                receipt['source_file_normalization'] = 'removed_official_terminal_newline'
            elif seeded_sha != source_sha:
                raise RuntimeError('Unexpected seed file bytes for Markor header task')
            receipt['official_file_sha256'] = seeded_sha
        for index, action in enumerate(binding['actions']):
            if number in CALENDAR_DRAFTS and index == len(binding['actions']) - 1:
                draft_nodes = _app_nodes(owner, package)
                receipt['draft_fields'] = {
                    node.get('resource-id').split('/')[-1]: node.get('text')
                    for node in draft_nodes if node.get('resource-id')
                }
                expected_fields = {
                    'event_' + step['target'].lower(): step['text']
                    for step in binding['actions'] if step['action'] == 'fill'
                }
                day = {'22': '21 (Sat)', '27': '16 (Mon)', '28': '20 (Fri)',
                       '33': '23 (Mon)', '68': '29 (Sun)'}[number]
                expected_fields['event_start_date'] = f'October {day}'
                expected_fields['event_end_date'] = f'October {day}'
                expected_times = {
                    '22': ('16:00', '16:00'), '27': ('16:00', '16:00'),
                    '28': ('18:00', '18:00'), '33': ('02:00', '02:15'),
                    '68': ('01:00', '01:00'),
                }
                expected_fields['event_start_time'], expected_fields['event_end_time'] = expected_times[number]
                mismatches = {field: receipt['draft_fields'].get(field)
                              for field, expected in expected_fields.items()
                              if receipt['draft_fields'].get(field) != expected}
                if mismatches:
                    raise RuntimeError(f'Native Calendar draft fields differ from archive: {mismatches}')
            kind = action['action']
            action_package = package
            if number == '69' and index < 14:
                action_package = ('android' if index in {11, 12} else WAVE11_MARKOR)
            if kind == 'launch_app' and action['package'] == action_package:
                android_shell(owner, ['monkey', '-p', action_package, '1'])
                if wave13 and number == '31':
                    from l34_android_l4_forms import set_wave13_tasks_completed

                    android_shell(owner, ['input', 'tap', *_widget(owner, package, 'More options')])
                    set_wave13_tasks_completed(owner, package, True, receipt)
                    receipt['fixture_preparation'] = 'restored_archived_completed_visibility'
                if number in SPORT_SEARCH_CASES:
                    env.get_state(wait_to_stabilize=True)
                    intro = 'OpenTracks is a sport tracking application that completely respects your privacy.'
                    if any(node.get('text') == intro for node in _app_nodes(owner, package)):
                        for _ in range(2):
                            android_shell(owner, ['input', 'tap', '944', '2016'])
                            time.sleep(.4)
                        receipt['fixture_preparation'] = 'dismissed_original_opentracks_onboarding'
            elif kind == 'wait' and (number in MEDIA_CASES or wave13 or document_search):
                time.sleep(action['seconds'])
            elif wave13 and number in {'56', '62'} and (
                    (number == '56' and kind == 'tap') or (number == '62' and index == 2)):
                from l34_android_l4_forms import set_wave13_tasks_completed

                set_wave13_tasks_completed(owner, package, number == '56', receipt)
                if kind == 'key':
                    android_shell(owner, ['input', 'keyevent', action['key']])
            elif kind == 'key' and (action['key'] in {'4', '122'}
                                    or (number == '69' and action['key'] == '3')
                                    or ((number in MEDIA_CASES or number == '80' or document_search) and action['key'] == '66')):
                android_shell(owner, ['input', 'keyevent', action['key']])
            elif kind == 'tap' and number in {'10', '13', '15', '25', '40', '48'} | EXPENSE_CASES | EXPENSE_LOG_DELETIONS | wave13_cases:
                x, y = action['coordinate_px']
                if number in {'49', '54'}:
                    x, y = _widget(owner, package, 'fb_main_add', allow_resource=True)
                if number in {'61'} | EXPENSE_LOG_DELETIONS:
                    _widget(owner, package, 'Home')
                if number in {'10', '25', '48'}:
                    from controlled_android_source_initialization import restore_calendar_month_view

                    if restore_calendar_month_view(owner):
                        receipt['fixture_preparation'] = 'restored_calendar_month_view'
                    from controlled_l2_initial_state import calendar_day_node

                    day = {'10': 18, '25': 17, '48': 18}[number]
                    cell_node = calendar_day_node(_app_nodes(owner, package), 2023, 10, day, 6, True)
                    left, top, right, bottom = map(int, re.findall(r'\d+', cell_node.get('bounds')))
                    if not (left <= x < right and top <= y < bottom):
                        raise RuntimeError('Frozen Calendar tap differs from the native day cell')
                    receipt['recorded_day_tap'] = [x, y]
                    x, y = (left + right) // 2, (top + bottom) // 2
                    receipt['native_day_tap'] = [x, y]
                android_shell(owner, ['input', 'tap', str(x), str(y)])
            elif kind == 'swipe' and number in {'40', '49', '69'} | RECIPE_DRAFTS | EXPENSE_LOG_DELETIONS | wave13_cases:
                android_shell(owner, ['input', 'swipe', *map(str, action['coordinates_px'])])
            elif kind == 'type' and number == '12':
                android_shell(owner, ['input', 'text', action['text']])
            elif kind == 'key_combination' and number == '32':
                android_shell(owner, ['input', 'keycombination', *map(str, action['keys'])])
            elif kind in {'click', 'fill'} or (kind == 'long_press' and number in WAVE11_FORMS | wave13_cases):
                target = action['target']
                if wave13 and number == '16' and target == 'List view':
                    env.get_state(wait_to_stabilize=True)
                    modes = {node.get('content-desc') for node in _app_nodes(owner, package)}
                    if 'Grid view' in modes and 'List view' not in modes:
                        receipt['recorded_list_view_already_active'] = True
                        continue
                if binding['task_type'] == 'MarkorAddNoteHeader' and number != '40' and kind == 'click':
                    target = f'File {target} '
                    _widget(owner, package, 'Files')
                    nodes = _app_nodes(owner, package)
                    receipt['entry_labels'] = sorted({label for node in nodes for label in
                                                      (node.get('text'), node.get('content-desc')) if label})
                    if target not in {node.get('content-desc') for node in nodes}:
                        x, y = _widget(owner, package, 'Folder Markor ')
                        android_shell(owner, ['input', 'tap', x, y])
                        receipt['fixture_preparation'] = 'opened_official_markor_task_directory'
                if number == '12' and target == 'Plain Text':
                    native_texts = {node.get('text') for node in _app_nodes(owner, package)}
                    if {'Markdown', '.md'} <= native_texts:
                        receipt['file_type_already_selected'] = 'Markdown'
                        continue
                if number == '12' and target == 'Markdown' and receipt.get('file_type_already_selected'):
                    continue
                if number in RECIPE_SEARCHES and kind == 'fill' and target == 'Search':
                    target = 'Recipe search'
                if (number in {'09', '15', '17', '32', '40', '51', '55', '79'}
                        and kind in {'click', 'long_press'} and target.endswith(('.txt', '.md'))):
                    target = f'File {target} '
                    _widget(owner, package, 'Files')
                    if target not in {node.get('content-desc') for node in _app_nodes(owner, package)}:
                        folders = {node.get('content-desc') for node in _app_nodes(owner, package)}
                        if 'Folder Markor ' in folders:
                            x, y = _widget(owner, package, 'Folder Markor ')
                            android_shell(owner, ['input', 'tap', x, y])
                if (number in MEDIA_CASES and target == filename
                        and package == 'com.simplemobiletools.gallery.pro'
                        and not any(node.get('text') == filename for node in _app_nodes(owner, package))):
                    x, y = _widget(owner, package, 'Toggle filename visibility')
                    android_shell(owner, ['input', 'tap', x, y])
                    receipt['fixture_preparation'] = 'restored_gallery_filename_visibility'
                if number in {'49', '54'}:
                    target = {'Expense name': 'edt_name', 'Amount': 'edt_amount',
                              'Note': 'edt_note'}.get(target, target)
                if number == '80' and target == 'Recipient':
                    target = 'new_conversation_address'
                if number in RECIPE_DRAFTS:
                    target = RECIPE_FIELDS.get(target.lower(), target)
                    if target.startswith('new_') and not any(
                            node.get('resource-id').endswith('/' + target)
                            for node in _app_nodes(owner, package)):
                        for _ in range(6):
                            android_shell(owner, ['input', 'swipe', '960', '650', '960', '1600', '600'])
                            if any(node.get('resource-id').endswith('/' + target)
                                   for node in _app_nodes(owner, package)):
                                receipt.setdefault('recipe_viewport_recovery', []).append(target)
                                break
                if number == '17':
                    target = {'WorkProjects': 'Folder WorkProjects ', 'Folder ..': 'Folder .. '}.get(
                        target, target)
                if number == '32' and target == 'New name':
                    target = 'new_name'
                if number == '69' and target == 'Text':
                    target = 'Note text'
                if document_search and target == 'Search':
                    if any(node.get('content-desc') == 'List view' for node in _app_nodes(owner, package)):
                        x, y = _widget(owner, package, 'List view')
                        android_shell(owner, ['input', 'tap', x, y])
                        receipt['document_search_layout'] = 'list'
                match_resource = None
                if number == '44' and target == 'Sidebar' and index == len(binding['actions']) - 1:
                    env.get_state(wait_to_stabilize=True)
                    _widget(owner, package, 'Sort notes by')
                if number in {'23', '43'} and kind == 'fill' and target == 'Search':
                    # Joplin's React Native search editor has no label or resource ID.
                    _widget(owner, package, 'Clear')
                    target = None
                elif number in {'34', '50'}:
                    match_resource = {
                        'Playlists': 'action_playlist',
                        'Playlist name': 'actionNewPlaylist',
                    }.get(target)
                    if target == 'Playlist name':
                        target = None
                if number == '46' and kind == 'click' and target in {'Utilities', 'Dining Out'}:
                    from l34_android_l4_forms import reach_archived_expense_row

                    reach_archived_expense_row(owner, package, target, receipt)
                    match_resource = 'tv_name'
                elif (number in {'41', '65'} and kind == 'click'
                        and any(step['action'] == 'fill' and step['text'] == target
                                for step in binding['actions'])):
                    match_resource = 'card_text_view_title'
                if wave13 and number == '26' and target == 'Move to':
                    target = 'Move to…'
                if wave13 and number == '26' and target in {'Documents', 'jazzy_ring.mp3'}:
                    env.get_state(wait_to_stabilize=True)
                    match_resource = 'title'
                if number == '69' and target == 'chooser_copy_button':
                    preview = {node.get('text') for node in _app_nodes(owner, action_package)}
                    if 'Better late than never.' not in preview:
                        raise RuntimeError('Archived note text is missing from the native share preview')
                    receipt['chooser_copy_preview'] = 'Better late than never.'
                x, y = _widget(owner, action_package, target, editable=kind == 'fill',
                               allow_resource=number in CALENDAR_DRAFTS | SMS_THREADS | EXPENSE_CASES
                               | RECIPE_DRAFTS | EXPENSE_LOG_DELETIONS | WAVE11_FORMS | wave13_cases,
                               match_resource=match_resource,
                               description_prefix=number in WAVE11_FORMS and target.startswith('File '))
                if kind == 'long_press':
                    android_shell(owner, ['input', 'swipe', x, y, x, y, '800'])
                else:
                    android_shell(owner, ['input', 'tap', x, y])
                if kind == 'fill':
                    android_shell(owner, ['input', 'keycombination', '113', '29'])
                    android_shell(owner, ['input', 'keyevent', '67'])
                    for index, line in enumerate(action['text'].split('\n')):
                        if index:
                            android_shell(owner, ['input', 'keyevent', '66'])
                        if line:
                            android_shell(owner, ['input', 'text', line.replace(' ', '%s')])
                if number in RECIPE_DRAFTS and kind == 'fill' and action['text']:
                    value = None
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        field = next((node for node in _app_nodes(owner, package)
                                      if node.get('resource-id') == f'{package}:id/{target}'), None)
                        value = field.get('text') if field is not None else None
                        if value == action['text']:
                            break
                        time.sleep(.25)
                    receipt.setdefault('draft_fields', {})[target] = value
                    if value != action['text']:
                        raise RuntimeError(f'Native draft readback differs for {target}: {value!r}')
            else:
                raise ValueError(f'Unsupported form prefix action: {action}')
            receipt['replayed_gui_steps'] += 1
            time.sleep(.4)
        if number in {'03', '75'}:
            ime = android_shell(owner, ['dumpsys', 'input_method'])
            shown = 'mInputShown=true' in ime
            archived_shown = binding['case'] != 'androidworld_75_missing'
            if shown != archived_shown:
                if archived_shown:
                    x, y = _widget(owner, package, 'thread_type_message', allow_resource=True)
                    android_shell(owner, ['input', 'tap', x, y])
                else:
                    android_shell(owner, ['input', 'keyevent', '4'])
                receipt['sms_composer_keyboard_normalized'] = archived_shown
        if number == '44':
            _widget(owner, package, 'Notebooks')
        env.get_state(wait_to_stabilize=True)
        nodes = _app_nodes(owner, package)
        labels = {node.get('text') for node in nodes} | {node.get('content-desc') for node in nodes}
        receipt['visible_labels'] = sorted(labels)
        if binding.get('source_frame') and binding['source_frame'].is_file():
            receipt['source_frame_sha256'] = sha(binding['source_frame'])
        kind = binding['task_type']
        if wave13:
            from l34_android_l4_forms import verify_wave13_l4

            verify_wave13_l4(number, nodes, labels, receipt, owner)
        elif number in WAVE12_FORMS and kind != 'MarkorAddNoteHeader':
            receipt['form_recipe_sha256'] = FORM_RECIPE_SHA256
            from l34_android_l4_forms import verify_wave12_form

            verify_wave12_form(number, package, nodes, labels, receipt, owner)
        elif number in WAVE11_FORMS or document_search:
            from l34_android_l4_forms import verify_wave11_form

            verify_wave11_form(number, package, nodes, labels, receipt, owner, task)
        elif kind == 'MarkorAddNoteHeader':
            disk_sha = android_shell(owner, ['sha256sum', note_path]).split()[0]
            fields = [dict(node.attrib) for node in nodes
                      if node.get('resource-id', '').endswith('/' + WIDGET_IDS['Note text'])]
            expected = binding['actions'][-2]['text']
            receipt.update(pending_fields=fields, original_note=note, disk_sha256=disk_sha)
            if (len(fields) != 1 or fields[0]['text'] != expected
                    or disk_sha != source_sha
                    or not {Path(note).stem, 'Save'} <= labels):
                raise RuntimeError('Expected the frozen unsaved buffer and intact original Markor note')
        elif number in {'12', '15', '51'}:
            ime_state = android_shell(owner, ['dumpsys', 'input_method'])
            editor = parse_android_input_editor(ime_state)
            if number == '15':
                # EditorInfo's initial selection can predate the replayed Home key.
                active_clients = [
                    client for client in re.split(r'(?m)^Input method (?:client|service) state for ', ime_state)[1:]
                    if re.search(r'(?m)^  mActive=true\b', client)
                ]
                selection = re.search(r'\bmCursorSelStart=(-?\d+) mCursorSelEnd=(-?\d+)',
                                      active_clients[0]) if len(active_clients) == 1 else None
                if selection is None:
                    raise RuntimeError('Current Markor cursor selection is unavailable')
                editor['current_selection_start'], editor['current_selection_end'] = selection.groups()
            resource = WIDGET_IDS['Name' if number == '51' else 'Note text']
            fields = [dict(node.attrib) for node in nodes
                      if node.get('resource-id', '').endswith('/' + resource)]
            receipt.update(pending_fields=fields, input_editor=editor)
            if len(fields) != 1:
                raise RuntimeError('Expected one native Markor text field')
            if number == '51':
                if (fields[0]['text'] not in {'', 'my_note'}
                        or not {'OK', 'Markdown', '.md', 'Empty file'} <= labels):
                    raise RuntimeError('Expected the pending blank merge filename dialog')
            else:
                title, expected = {
                    '12': ('brave_violin_2c5o', ''),
                    '15': ('note_6aamy', 'The night is dark and full of terrors.'),
                }[number]
                if title not in labels or fields[0]['text'].rstrip('\n') != expected:
                    raise RuntimeError('Expected the frozen Markor editor title and text')
                if number == '12':
                    locations = android_shell(owner, ['find', '/sdcard/Documents', '-name',
                                                      task.params['file_name']]).splitlines()
                    if len(locations) != 1:
                        raise RuntimeError('Expected one Markdown note at the frozen filename')
                    receipt['created_note'] = locations[0]
                    receipt['disk_sha256'] = android_shell(owner, ['sha256sum', locations[0]]).split()[0]
                    if receipt['disk_sha256'] != hashlib.sha256(b'').hexdigest():
                        raise RuntimeError('Expected the new Markdown note to be empty on disk')
                selection_start = editor.get('current_selection_start', editor['selection_start'])
                selection_end = editor.get('current_selection_end', editor['selection_end'])
                if (selection_start, selection_end) != ('0', '0'):
                    raise RuntimeError('Expected the cursor at the beginning of the Markor note')
            if (editor['package'] != package or not editor['keyboard_shown']
                    or not editor['connection_active']):
                raise RuntimeError('Expected an active Markor input connection')
        elif number in CALENDAR_DRAFTS:
            receipt['native_nodes'] = [dict(node.attrib) for node in nodes]
            if number == '33':
                options = {'No repetition', 'Daily', 'Weekly', 'Monthly', 'Yearly', 'Custom'}
                checked = {node.get('text') for node in nodes if node.get('checked') == 'true'}
                if not options <= labels or checked != {'No repetition'}:
                    raise RuntimeError('Expected the native repetition picker with no repetition selected')
            else:
                hour = {'22': '16', '27': '16', '28': '18', '68': '01'}[number]
                picker = {node.get('resource-id').split('/')[-1]: node for node in nodes}
                hour_node = picker.get('material_hour_tv')
                minute_node = picker.get('material_minute_tv')
                if (hour_node is None or minute_node is None
                        or hour_node.get('text') != hour or hour_node.get('checked') != 'true'
                        or minute_node.get('text') != '00'
                        or not {'material_clock_face', 'material_timepicker_ok_button'} <= picker.keys()):
                    raise RuntimeError(f'Expected the native Calendar time picker at {hour}:00')
        elif number in MEDIA_CASES:
            receipt['native_nodes'] = [dict(node.attrib) for node in nodes]
            if package == 'com.google.android.documentsui':
                matches = android_shell(owner, ['find', '/sdcard/', '-type', 'f', '-name', filename])
                if matches.strip() or filename not in labels or 'No matches in sdk_gphone64_x86_64' not in labels:
                    raise RuntimeError('Expected the archived exact filename query with no results')
            elif filename not in labels or not any(
                node.get('resource-id', '').endswith('/view_pager') for node in nodes
            ):
                raise RuntimeError('Expected the archived image open in the native Gallery viewer')
        elif number in SPORT_SEARCH_CASES:
            editor = parse_android_input_editor(android_shell(owner, ['dumpsys', 'input_method']))
            fields = [node for node in nodes if node.get('class') in EDITABLE_CLASSES]
            receipt.update(input_editor=editor, pending_fields=[dict(node.attrib) for node in fields])
            if (len(fields) != 1 or fields[0].get('text', '').strip() not in {'', 'Search'}
                    or fields[0].get('resource-id') != f'{package}:id/search_src_text'
                    or editor['hint'].strip() != 'Search'
                    or (editor['selection_start'], editor['selection_end']) != ('0', '0')
                    or editor['package'] != package or not editor['keyboard_shown']
                    or not editor['connection_active']):
                raise RuntimeError('Expected the archived OpenTracks list with active blank search')
            receipt['native_nodes'] = [dict(node.attrib) for node in nodes]
            receipt['visible_track_titles'] = [
                node.get('text') for node in nodes
                if node.get('resource-id') == f'{package}:id/track_list_item_name'
            ]
            receipt['archived_visible_track_titles'] = SPORT_SEARCH_CASES[number]
            receipt['visible_track_durations'] = [
                node.get('text') for node in nodes
                if node.get('resource-id') == f'{package}:id/track_list_item_time_distance'
            ]
            receipt['archived_visible_track_durations'] = SPORT_SEARCH_DURATIONS[number]
            if (receipt['visible_track_titles'] != receipt['archived_visible_track_titles']
                    or receipt['visible_track_durations'] != receipt['archived_visible_track_durations']):
                raise RuntimeError('OpenTracks generated rows differ from the archived visible list')
        elif number in EXPENSE_LOG_DELETIONS:
            from l34_android_l4_forms import verify_archived_deletions

            receipt['native_nodes'] = [dict(node.attrib) for node in nodes]
            expected = {
                '46': {'Expense Logs', '2023 Oct 1 - 15 . DESC', 'Educational', 'Non-Profit Support'},
                '58': {'Expense Logs', '2023 Oct 3 - 8 . DESC', 'Book Club Dues', 'Flight Tickets'},
            }[number]
            if not expected <= {' '.join(label.split()) for label in labels}:
                raise RuntimeError('Native Expense Logs viewport differs from the archive')
            verify_archived_deletions(task, env, binding['actions'], receipt)
        elif number in SMS_THREADS | EXPENSE_CASES:
            from l34_android_l4_forms import verify_form

            verify_form(number, package, nodes, labels, receipt, owner)
        elif number in {'04', '29'}:
            receipt['native_nodes'] = [dict(node.attrib) for node in nodes]
            editor = parse_android_input_editor(android_shell(owner, ['dumpsys', 'input_method']))
            receipt['input_editor'] = editor
            fields = [node for node in nodes if node.get('class') in EDITABLE_CLASSES]
            receipt['pending_fields'] = [dict(node.attrib) for node in fields]
            if (not {'New conversation', 'No contacts found'} <= labels
                    or len(fields) != 1
                    or fields[0].get('resource-id') != f'{package}:id/new_conversation_address'
                    or fields[0].get('text') not in {'', 'Add Contact or Number…'}
                    or editor['hint'] != 'Add Contact or Number…'
                    or editor['package'] != package or not editor['keyboard_shown']
                    or not editor['connection_active']):
                raise RuntimeError('Expected the native new SMS recipient field with no recipient')
        elif package in {'com.simplemobiletools.calendar.pro', 'com.flauschcode.broccoli'} or kind == 'MarkorDeleteNote':
            receipt['native_nodes'] = [dict(node.attrib) for node in nodes]
            if number in RECIPE_SEARCHES | {'57', '67'}:
                editor = parse_android_input_editor(android_shell(owner, ['dumpsys', 'input_method']))
                receipt['input_editor'] = editor
                fields = [node for node in nodes if node.get('class') in EDITABLE_CLASSES]
                receipt['pending_fields'] = [dict(node.attrib) for node in fields]
                blank_values = {'', 'Search', 'Search…', 'Search...'}
                if number in RECIPE_SEARCHES:
                    blank_values = {'', 'Search in ALL RECIPES'}
                    if (len(fields) != 1
                            or fields[0].get('resource-id') != f'{package}:id/search_src_text'
                            or editor['hint'] != 'Search in ALL RECIPES'):
                        raise RuntimeError('Expected the native all-recipes search field')
                    expected_recipes = {
                        '42': {'Lemon Rice', 'Turkey and Cheese Panini'},
                        '64': {'BBQ Chicken Quesadillas', 'Beef Stir Fry', 'Butternut Squash Soup'},
                        '71': {'BBQ Chicken Quesadillas', 'Beef Stir Fry', 'Chicken Alfredo Pasta'},
                        '41': {'Baked Cod with Lemon and Dill', 'Beef Stir Fry', 'Butternut Squash Soup'},
                        '65': {'Lemon Rice', 'Quinoa Salad with Vegetables'},
                    }[number]
                    if number in {'41', '65'}:
                        from l34_android_l4_forms import verify_archived_deletions

                        verify_archived_deletions(task, env, binding['actions'], receipt)
                    if not expected_recipes <= labels:
                        raise RuntimeError('Expected the frozen Broccoli fixture in the recipe list')
                if (len(fields) != 1 or fields[0].get('text') not in blank_values
                        or editor['package'] != package or not editor['connection_active']
                        or not editor['keyboard_shown']):
                    raise RuntimeError('Expected the active blank search field')
            elif number in RECIPE_DRAFTS:
                from l34_android_l4_forms import verify_recipe_draft

                verify_recipe_draft(number, package, nodes, binding['actions'], receipt, owner)
            elif number in {'10', '25', '48'}:
                expected = {
                    '10': {'October 18 (Wed)', 'Appointment for Campaign', 'Call with HR', 'Client Meeting'},
                    '25': {'October 17 (Tue)', 'Review session for Budget Planning', 'Call with Dr. Smith', 'Happy Hour'},
                    '48': {'October 18 (Wed)', 'Volunteer cleanup', 'Meeting with Alice', 'Call with the Team'},
                }[number]
                if not all(any(value in label for label in labels) for value in expected):
                    raise RuntimeError('Expected the frozen Calendar day and event titles')
            elif number in {'01', '37', '72', '74'}:
                if not {'Cancel', 'OK'} <= labels and not {'CANCEL', 'OK'} <= labels:
                    raise RuntimeError('Expected the native date picker')
                selected = [node.get('text') for node in nodes
                            if node.get('resource-id') == 'android:id/numberpicker_input']
                receipt['selected_month_year'] = selected
                if selected != ['Oct', '2023']:
                    raise RuntimeError('Expected October 2023 in the native month/year picker')
            elif not {'File final_polite_fish ', 'File 15rm_final_polite_fish.md ',
                      'File final_polite_fish_2023_02_28.md '} <= labels:
                raise RuntimeError('Expected the original target note in the native list')
        elif number in {'55', '79'}:
            filename = binding['actions'][-1]['target']
            visible = '\n'.join(labels)
            expected = {
                '55': ('recipes', 'Shrimp Avocado Salad', 'Eggplant Parmesan', 'Grilled Cheese with Tomato and Basil'),
                '79': ('my_expenses', 'Entertainment', 'Social', 'Utilities'),
            }[number]
            paths = android_shell(owner, ['find', '/sdcard/Documents', '-name', filename]).splitlines()
            receipt['native_nodes'] = [dict(node.attrib) for node in nodes]
            if len(paths) != 1 or not all(value in visible for value in expected):
                raise RuntimeError(f'Expected the frozen Markor document {filename}')
            receipt['document_sha256'] = android_shell(owner, ['sha256sum', paths[0]]).split()[0]
            source_document_sha256 = {
                '55': '70eeeeebfc49eb6b8eaac625d3a66971e020d36acf31eda4ea8442ea7b87996d',
                '79': 'e2b8064ef8664cca95432f68b8125d73e523670927d1beb867848332eb61bb47',
            }[number]
            if receipt['document_sha256'] != source_document_sha256:
                raise RuntimeError(f'Markor document bytes differ from the archived fixture: {filename}')
        elif kind == 'ClockTimerEntry':
            if not {'Start', '00h 14m 17s'} <= labels:
                raise RuntimeError('Expected unstarted 00h 14m 17s timer')
        else:
            target = binding['actions'][-1]['target']
            hint = 'my_note' if target == 'Folder name' else target
            resource = WIDGET_IDS.get(target)
            fields = [node for node in nodes if node.get('class') == 'android.widget.EditText'
                      and (node.get('resource-id').split('/')[-1] == resource if resource else
                           target in (node.get('text'), node.get('hint-text')))]
            editor = parse_android_input_editor(android_shell(owner, ['dumpsys', 'input_method']))
            receipt.update(pending_fields=[dict(node.attrib) for node in fields], input_editor=editor)
            if (len(fields) != 1 or fields[0].get('text') not in {'', hint}
                    or editor['package'] != package or not editor['keyboard_shown']
                    or not editor['connection_active']
                    or editor['hint'] != hint):
                raise RuntimeError(f'Expected an active blank {target} field')
            expected = {
                'ContactsAddContact': {'Emilia', 'Gonzalez', 'Save'},
                'MarkorCreateFolder': {'Name', 'FOLDER'},
                'SimpleDrawProCreateDrawing': {'.jpg', 'Save as', 'OK'},
            }[kind]
            if kind == 'SimpleDrawProCreateDrawing':
                selected = [node.get('text') for node in nodes
                            if node.get('resource-id', '').split('/')[-1].startswith('save_image_radio_')
                            and node.get('checked') == 'true']
                receipt['selected_extensions'] = selected
                if selected != ['.jpg']:
                    raise RuntimeError('Drawing export format is not JPG')
            if not expected <= labels:
                raise RuntimeError(f'Missing pending-form labels: {expected - labels}')
        receipt['pre_actuation_gate_passed'] = True
    except Exception as exc:
        receipt['error'] = str(exc)
        if number in WAVE12_FORMS and binding['task_type'] != 'MarkorAddNoteHeader':
            receipt['form_recipe_sha256'] = FORM_RECIPE_SHA256
        if number in WAVE11_FORMS | WAVE12_FORMS | wave13_cases or binding['task_type'] == 'MarkorAddNoteHeader' or number in SMS_THREADS | EXPENSE_CASES or number in CALENDAR_DRAFTS or number in MEDIA_CASES or number in SPORT_SEARCH_CASES or number in RECIPE_DRAFTS | RECIPE_SEARCHES | EXPENSE_LOG_DELETIONS or number in {'29', '04', '10', '12', '15', '25', '42', '48', '51', '55', '64', '71', '79'}:
            from PIL import Image

            Image.fromarray(env.get_state(wait_to_stabilize=False).pixels).save(
                output / 'failed_frontier.png')
            if 'native_nodes' not in receipt:
                receipt['native_nodes'] = [dict(node.attrib) for node in _app_nodes(owner, package)]
        raise
    finally:
        receipt['restore_seconds'] = round(time.monotonic() - start, 3)
        save(output / 'direct_checkpoint_restore.json', receipt)
    return receipt
