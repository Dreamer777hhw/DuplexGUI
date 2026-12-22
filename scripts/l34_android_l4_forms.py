"""Live field gates for L4 Android forms."""
from controlled_l2_initial_state import android_shell, parse_android_input_editor


def verify_form(number, package, nodes, labels, receipt, owner):
    receipt['native_nodes'] = [dict(node.attrib) for node in nodes]
    expected = {
        '49': {'Expense Entry', 'Library Fees', 'Remember to transfer funds', 'Education', 'SAVE'},
        '54': {'Expense Entry', 'Night Out', 'A need', 'Social', 'SAVE'},
        '61': {'Expense Logs', '2023 Oct 8 - 11 . DESC'},
    }[number]
    normalized = {' '.join(label.split()) for label in labels}
    if not expected <= normalized:
        raise RuntimeError(f'Native form differs from the archived fields: {sorted(expected - normalized)}')
    if number in {'49', '54'}:
        import re

        import numpy as np

        category = {'49': 'Education', '54': 'Social'}[number]
        matches = [node for node in nodes if node.get('text') == category]
        if len(matches) != 1:
            raise RuntimeError('Expense category widget is missing or ambiguous')
        left, top, right, bottom = map(int, re.findall(r'\d+', matches[0].get('bounds')))
        pixels = owner.env.get_state(wait_to_stabilize=False).pixels[top:bottom, left:right, :3]
        selected_fraction = float(np.all(pixels == [63, 90, 102], axis=2).mean())
        receipt['category_selection'] = dict(category=category, highlighted_fraction=selected_fraction)
        if selected_fraction < .4:
            raise RuntimeError(f'Expected the archived selected category {category}')
    is_sms = number in {'03', '75', '80'}
    expected_hint = 'Type a message…' if is_sms else 'Amount'
    field_id = 'thread_type_message' if is_sms else 'edt_amount'
    fields = [node for node in nodes if node.get('class') == 'android.widget.EditText'
              and node.get('resource-id') == f'{package}:id/{field_id}']
    receipt['pending_fields'] = [dict(node.attrib) for node in fields]
    if is_sms:
        bodies = [node.get('text') for node in nodes
                  if node.get('resource-id') == f'{package}:id/thread_message_body']
        expected_bodies = {
            '03': ['See you at the library tomorrow.'],
            '75': [receipt.get('incoming_fixture_body')],
            '80': [],
        }[number]
        if bodies != expected_bodies:
            raise RuntimeError('SMS conversation contents differ from the archived thread')
    ime_dump = android_shell(owner, ['dumpsys', 'input_method'])
    if receipt['case'] == 'androidworld_75_missing':
        if (len(fields) != 1 or fields[0].get('text') not in {'', expected_hint}
                or 'mInputShown=true' in ime_dump):
            raise RuntimeError('Expected the blank SMS composer with the keyboard closed')
        return
    editor = parse_android_input_editor(ime_dump)
    receipt['input_editor'] = editor
    if (len(fields) != 1 or fields[0].get('text') not in {'', expected_hint}
            or editor['package'] != package or not editor['keyboard_shown']
            or not editor['connection_active'] or editor['hint'] != expected_hint
            or editor['selection_start'] != '0' or editor['selection_end'] != '0'):
        raise RuntimeError(f'Expected an active blank {expected_hint} field')


def verify_recipe_draft(number, package, nodes, actions, receipt, owner):
    field, hint = ('new_servings', 'Servings') if number == '24' else (
        'new_preparation_time', 'Time')
    fields = [node for node in nodes if node.get('resource-id') == f'{package}:id/{field}']
    editor = parse_android_input_editor(android_shell(owner, ['dumpsys', 'input_method']))
    receipt.update(pending_fields=[dict(node.attrib) for node in fields], input_editor=editor)
    expected = [step['text'] for step in actions if step['action'] == 'fill' and step['text']]
    if list(receipt.get('draft_fields', {}).values()) != expected:
        raise RuntimeError('Native recipe draft fields differ from the archived prefix')
    if (len(fields) != 1 or fields[0].get('text') not in {'', hint}
            or editor['package'] != package or not editor['keyboard_shown']
            or not editor['connection_active'] or editor['hint'] != hint
            or editor['selection_start'] != '0' or editor['selection_end'] != '0'):
        raise RuntimeError(f'Expected the active blank Broccoli {hint} field')


def verify_archived_deletions(task, env, actions, receipt):
    """Check that only the deletions already present in the source prefix occurred."""
    attribute = 'title' if task.before and hasattr(task.before[0], 'title') else 'name'
    before = {getattr(row, attribute): row for row in task.before}
    after = {getattr(row, attribute): row for row in task.list_rows(env)}
    targets = [getattr(row, attribute) for row in task.rows_to_delete]
    prefix_clicks = {step.get('target') for step in actions if step['action'] == 'click'}
    removed = set(targets) & prefix_clicks
    receipt['native_deletion_state'] = dict(before=list(before), after=list(after), targets=targets,
                                            archived_deletions=sorted(removed))
    if len(removed) != 2 or after != {name: row for name, row in before.items() if name not in removed}:
        raise RuntimeError('Native database differs from the two archived prefix deletions')


def reach_archived_expense_row(owner, package, target, receipt):
    """Compensate for native fling variation before the recorded row click."""
    import time

    from l34_android_form_frontier import _app_nodes

    for start, end in ((1900, 650), (650, 1900)):
        prior = None
        for _ in range(8):
            rows = tuple((node.get('text'), node.get('bounds')) for node in _app_nodes(owner, package)
                         if node.get('resource-id') == f'{package}:id/tv_name')
            if any(name == target for name, _ in rows):
                return
            if rows == prior:
                break
            prior = rows
            android_shell(owner, ['input', 'swipe', '900', str(start), '900', str(end), '600'])
            receipt.setdefault('expense_viewport_recovery', []).append(
                dict(row=target, from_y=start, to_y=end))
            time.sleep(.5)
    raise RuntimeError(f'Archived expense row is outside the native log viewport: {target}')


def verify_wave11_form(number, package, nodes, labels, receipt, owner, task):
    import re

    from android_world.env import device_constants

    receipt['native_nodes'] = [dict(node.attrib) for node in nodes]
    ime = android_shell(owner, ['dumpsys', 'input_method'])
    keyboard_shown = 'mInputShown=true' in ime.split('Input method client state for ')[0]
    receipt['keyboard_shown'] = keyboard_shown
    if number not in {'17', '55', '79'}:
        editor = parse_android_input_editor(ime)
        receipt['input_editor'] = editor
    if number in {'55', '79'}:
        filename = {'55': 'recipes.txt', '79': 'my_expenses.txt'}[number]
        if not {filename, 'No matches in sdk_gphone64_x86_64'} <= labels:
            raise RuntimeError(f'Expected the archived empty DocumentsUI search for {filename}')
        matches = android_shell(owner, ['find', '/sdcard/', '-type', 'f', '-name', filename])
        receipt['matching_source_paths'] = matches.splitlines()
        if matches or 'source_omission' not in receipt:
            raise RuntimeError('Expected the archived source file to be absent')
        if keyboard_shown:
            raise RuntimeError('Expected DocumentsUI search with the keyboard closed')
    elif number == '09':
        if not {'Search documents', 'Recipe: Lentil Soup', 'Search'} <= labels or not editor['keyboard_shown']:
            raise RuntimeError('Expected the active blank Markor search within the recipe document')
    elif number == '17':
        folders = {label.split()[1] for label in labels if label.startswith('Folder ')}
        extras = folders - {'..', 'CodeSnippets', 'MeetingMinutes', 'WorkProjects'}
        receipt['destination_folders'] = sorted(folders)
        receipt['extra_internal_folders'] = sorted(extras)
        if (folders - {'.app'} != {'..', 'CodeSnippets', 'MeetingMinutes', 'WorkProjects'}
                or not {'SELECT THIS FOLDER', 'CANCEL', 'Move → markor'} <= labels
                or keyboard_shown):
            raise RuntimeError('Expected the archived Markor destination picker')
        source = f'{device_constants.MARKOR_DATA}/WorkProjects/{task.params["file_name"]}'
        receipt['source_note_sha256'] = android_shell(owner, ['sha256sum', source]).split()[0]
        if receipt.get('source_note_before_sha256') != receipt['source_note_sha256']:
            raise RuntimeError('Source note changed during replay of the pending move')
    elif number in {'32', '40'}:
        expected = {'32': 'ivAsOBg3s6FNuBWeGlQy', '40': 'Hello, World!'}[number]
        note = f'{device_constants.MARKOR_DATA}/{task.params["new_name"]}'
        value = android_shell(owner, ['cat', note]).rstrip('\r\n')
        receipt['renamed_note_sha256'] = android_shell(owner, ['sha256sum', note]).split()[0]
        buffers = [node.get('text') for node in nodes if node.get('resource-id', '').endswith(
            '/document__fragment__edit__highlighting_editor')]
        if (value != expected or len(buffers) != 1 or buffers[0].rstrip('\r\n') != expected
                or not editor['keyboard_shown'] or editor['package'] != package):
            raise RuntimeError('Expected the archived renamed note with its existing text and active keyboard')
        active = [client for client in re.split(r'(?m)^Input method (?:client|service) state for ', ime)[1:]
                  if re.search(r'(?m)^  mActive=true\b', client)]
        selection = re.search(r'\bmCursorSelStart=(-?\d+) mCursorSelEnd=(-?\d+)', active[0]) if len(active) == 1 else None
        receipt['editor_selection'] = list(map(int, selection.groups())) if selection else None
        if receipt['editor_selection'] != ([0, len(buffers[0])] if number == '32' else [0, 0]):
            raise RuntimeError('Expected the archived Markor cursor or full-text selection')
    else:
        if not {'New conversation', 'No contacts found'} <= labels or not any(
                label.startswith('Add Contact or Number') for label in labels):
            raise RuntimeError('Expected the blank SMS recipient picker')
        if not editor['keyboard_shown'] or editor['package'] != package:
            raise RuntimeError('Expected an active SMS recipient editor')
        note = f'{device_constants.MARKOR_DATA}/{task.params["file_name"]}'
        receipt['created_note_sha256'] = android_shell(owner, ['sha256sum', note]).split()[0]
        if receipt['created_note_sha256'] != 'fd574f2b25e485607274e61db46d6c0154991a979c3528ef891c671a254db6c7':
            raise RuntimeError('Expected the archived bytes in the saved Markor note')


def verify_wave12_form(number, package, nodes, labels, receipt, owner):
    from pathlib import Path

    from restore_io import sha

    receipt['native_nodes'] = [dict(node.attrib) for node in nodes]
    receipt['form_gate_sha256'] = sha(Path(__file__))
    expected = {
        '13': {'Search'},
        '23': {'Search'},
        '34': {'New playlist', 'Cancel', 'Create'},
        '43': {'Search', 'Coconut Rice Cake', 'Pancake Recipe'},
        '44': {'All notes', 'Notebooks', 'Recipes', 'Tasks', 'Trash', 'Synchronise'},
        '50': {'New playlist', 'Cancel', 'Create'},
    }[number]
    if not expected <= labels:
        raise RuntimeError(f'Missing archived foreground labels: {expected - labels}')
    if number == '44':
        return

    raw_editor = android_shell(owner, ['dumpsys', 'input_method'])
    if number == '43':
        editor = {'keyboard_shown': 'mInputShown=true' in raw_editor}
    else:
        editor = parse_android_input_editor(raw_editor)
    fields = [node for node in nodes if node.get('class') == 'android.widget.EditText']
    receipt.update(pending_fields=[dict(node.attrib) for node in fields], input_editor=editor)
    expected_text = 'coconut sugar' if number == '43' else ''
    accepted_text = {'', 'Playlist name'} if number in {'34', '50'} else {expected_text}
    if (len(fields) != 1 or fields[0].get('text') not in accepted_text
            or editor['keyboard_shown'] != (number != '43')
            or (number != '43' and (editor['package'] != package or not editor['connection_active']
                                   or editor['selection_start'] != '0' or editor['selection_end'] != '0'))):
        raise RuntimeError('Native editor differs from the archived pending form')
    if number in {'34', '50'} and (
            fields[0].get('resource-id') != f'{package}:id/actionNewPlaylist'
            or editor['hint'] != 'Playlist name'):
        raise RuntimeError('Expected the native Retro Music playlist-name dialog')


def verify_wave13_l4(number, nodes, labels, receipt, owner):
    from controlled_l2_initial_state import android_shell

    expected = {
        '02': {'My Tasks', 'Code Review', 'Oct 27'},
        '16': {'Podcasts', '2023_09_01_strong_dog.mp3'},
        '26': {'sdk_gphone64_x86_64', 'Documents', 'CANCEL', 'MOVE'},
        '31': {'Research Vacation Destinations', 'Clean Out Fridge', "Read 'The Martian'"},
        '56': {'Clean Out Fridge', 'Brainstorm Blog Post Ideas', 'Reply to Emails'},
        '62': {'Exercise session with coach', 'Plan team outing', 'Review code changes', 'Oct 25'},
    }[number]
    receipt['native_nodes'] = [dict(node.attrib) for node in nodes]
    receipt['archived_frontier_labels'] = sorted(expected)
    if number in {'16', '26'}:
        source = {'16': '/sdcard/Podcasts/2023_09_01_strong_dog.mp3',
                  '26': '/sdcard/Documents/jazzy_ring.mp3'}[number]
        receipt['original_source_path'] = source
        receipt['original_source_sha256'] = android_shell(owner, ['sha256sum', source]).split()[0]
        if number == '26':
            destination = '/sdcard/Ringtones/jazzy_ring.mp3'
            receipt['original_destination_absent'] = android_shell(
                owner, ['sh', '-c', 'test ! -e /sdcard/Ringtones/jazzy_ring.mp3 && echo absent']
            ).strip() == 'absent'
            receipt['original_destination_path'] = destination
            if not receipt['original_destination_absent']:
                raise RuntimeError('The archived move is already committed')
    if not expected <= labels:
        raise RuntimeError(f'Archived decision frontier labels missing: {sorted(expected - labels)}')


def set_wave13_tasks_completed(owner, package, wanted, receipt):
    """Reproduce the archived visibility setting when Tasks retains preferences."""
    import re
    from controlled_l2_initial_state import android_shell
    from l34_android_form_frontier import _app_nodes, _widget

    def option():
        nodes = _app_nodes(owner, package)
        items = [n for n in nodes if n.get('text') == 'Show completed']
        if len(items) != 1:
            raise RuntimeError('Expected one native Show completed option')
        _, y1, _, y2 = map(int, re.findall(r'\d+', items[0].get('bounds')))
        boxes = []
        for node in nodes:
            if node.get('class') == 'android.widget.CheckBox':
                _, top, _, bottom = map(int, re.findall(r'\d+', node.get('bounds')))
                if abs((y1 + y2) - (top + bottom)) < 120:
                    boxes.append(node)
        if len(boxes) != 1:
            raise RuntimeError('Expected one native Show completed checkbox')
        return boxes[0].get('checked') == 'true'

    owner.env.get_state(wait_to_stabilize=True)
    before = option()
    if before != wanted:
        android_shell(owner, ['input', 'tap', *_widget(owner, package, 'Show completed')])
        owner.env.get_state(wait_to_stabilize=True)
        android_shell(owner, ['input', 'tap', *_widget(owner, package, 'More options')])
        owner.env.get_state(wait_to_stabilize=True)
        after = option()
        if wanted:
            # The 56 prefix reopens the menu in its next recorded action.
            android_shell(owner, ['input', 'keyevent', '4'])
    else:
        after = before
        if wanted:
            android_shell(owner, ['input', 'keyevent', '4'])
    receipt['native_show_completed'] = dict(before=before, after=after, expected=wanted)
    if after != wanted:
        raise RuntimeError('Native Show completed differs from archived visibility')
