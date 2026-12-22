"""Wave14 native replay and decision-point checks."""
import time
from pathlib import Path

from PIL import Image

from controlled_l2_initial_state import android_shell, android_nodes
from restore_io import save, sha


def prepare(binding, task, owner, receipt, recipe_sha):
    from l34_android_form_frontier import _widget

    package = binding['package']
    number = binding['case'].split('_')[1]
    started = time.monotonic()

    def shell(*args):
        return android_shell(owner, list(args))

    def tap(point):
        shell('input', 'tap', *map(str, point))

    def nodes():
        return [dict(node.attrib) for node in android_nodes(owner)]

    def require(condition, message):
        if not condition:
            raise RuntimeError(message)

    receipt.update(form_recipe_sha256=recipe_sha, form_gate_sha256=sha(Path(__file__)),
                   source_frame_sha256=binding['source_frame_sha256'],
                   native_initializer_goal=task.goal)
    try:
        if number == '14':
            # The official initializer clears the recordings directory. The
            # lane also retains an app-local index with stale recording rows.
            receipt['recorder_clean_onboarding'] = shell('pm', 'clear', package).strip()
            require(receipt['recorder_clean_onboarding'] == 'Success',
                    'Could not reset the Recorder’s stale index')
            for permission in ('RECORD_AUDIO', 'POST_NOTIFICATIONS'):
                shell('pm', 'grant', package, 'android.permission.' + permission)
        if number == '63':
            # The official clipboard-reset broadcast briefly covers the Home
            # search bar with a system overlay. Wait for its natural dismissal.
            shell('input', 'keyevent', '3')
            time.sleep(7)
        if number == '73':
            shell('pm', 'grant', package, 'android.permission.POST_NOTIFICATIONS')
        if number == '06':
            source = '/sdcard/DCIM/' + task.params['file_name']
            receipt['initialized_receipt_sha256'] = shell('sha256sum', source).split()[0]
        selected_media = []
        actions = binding['actions']
        if number == '73':
            # The rest of the archive reopens the label menu and eventually
            # focuses the blank phone field without changing the draft.
            actions = actions[:8]
        for index, action in enumerate(actions):
            kind = action['action']
            if kind == 'launch_app':
                require(action['package'] == package, 'Unexpected archive launch package')
                if number == '70':
                    # Earlier runs can leave Settings on a nested activity.
                    shell('am', 'start', '-a', 'android.settings.SETTINGS', '-f', '0x10008000')
                else:
                    shell('monkey', '-p', package, '1')
            elif kind == 'tap':
                tap(action['coordinate_px'])
            elif kind == 'swipe':
                shell('input', 'swipe', *map(str, action['coordinates_px']))
            elif kind == 'key':
                shell('input', 'keyevent', action['key'])
            elif kind == 'wait':
                time.sleep(action['seconds'])
            elif kind in {'click', 'fill', 'long_press'}:
                target = action['target']
                if number == '06' and target == 'Toggle filename visibility' and any(
                        n['text'] == task.params['file_name'] for n in nodes()):
                    receipt['gallery_filename_already_visible'] = True
                    continue
                if number == '06' and index == 4:
                    # The next frozen frame shows the system share sheet.
                    target = 'Share'
                    receipt['gallery_first_overflow_trace_correction'] = 'Share sheet shown in history 005'
                if number == '06' and target == 'More options':
                    matches = [n for n in nodes() if n['content-desc'] == target
                               and n['package'] == package and n['bounds'].startswith('[975,')]
                    require(len(matches) == 1, 'Gallery selection toolbar overflow is missing')
                    x, y = '1027', '212'
                else:
                    if number == '35' and target == 'Add to playlist':
                        receipt['vlc_selection'] = selected_media
                        receipt['vlc_selection_nodes'] = nodes()
                        selection_frame = owner.output / 'vlc_native_selection.png'
                        Image.fromarray(owner.env.get_state(wait_to_stabilize=True).pixels).save(selection_frame)
                        receipt['vlc_selection_frame_sha256'] = sha(selection_frame)
                        require(len(selected_media) == 5 and any(
                            n['text'] == '5 selected' for n in receipt['vlc_selection_nodes']),
                            'VLC does not show exactly five selected files')
                    x, y = _widget(owner, package, target, editable=kind == 'fill', allow_resource=True,
                                   match_resource='text1' if number == '73' and target == 'Home' else None)
                if number == '35' and target.endswith('.mp4'):
                    selected_media.append(target)
                if kind == 'long_press':
                    shell('input', 'swipe', x, y, x, y, '800')
                else:
                    tap((x, y))
                if kind == 'fill':
                    shell('input', 'keycombination', '113', '29')
                    shell('input', 'keyevent', '67')
                    if action['text']:
                        shell('input', 'text', action['text'].replace(' ', '%s'))
            else:
                raise ValueError(f'Unknown recorded action {action}')
            receipt['replayed_gui_steps'] += 1
            time.sleep(42 if number == '14' and index == 3 else .45)
        if number == '73':
            tap(_widget(owner, package, 'Phone', editable=True))
            time.sleep(.45)
            shell('input', 'swipe', '970', '1430', '970', '1030', '750')
        owner.env.get_state(wait_to_stabilize=True)
        observed = nodes()
        if number == '63':
            # Clipboard initialization is official, but its transient IME
            # suggestion is absent from the frozen decision frame.
            deadline = time.monotonic() + 75
            while any(n['text'] == '~~~RESET~~~' for n in observed) and time.monotonic() < deadline:
                time.sleep(3)
                observed = nodes()
            receipt['clipboard_reset_suggestion_visible'] = any(
                n['text'] == '~~~RESET~~~' for n in observed)
            require(not receipt['clipboard_reset_suggestion_visible'],
                    'Transient clipboard reset suggestion is still visible')
        receipt['native_nodes'] = observed
        labels = {n['text'] for n in observed} | {n['content-desc'] for n in observed}
        focused = [n for n in observed if n['focused'] == 'true' and n['class'] == 'android.widget.EditText']
        ime = shell('dumpsys', 'input_method')
        keyboard = 'mInputShown=true' in ime
        editor_info = [line.strip() for line in ime.splitlines()
                       if 'inputType=' in line or 'packageName=' in line]
        receipt.update(visible_labels=sorted(labels), focused_editors=focused,
                       keyboard_shown=keyboard, ime_editor_info=editor_info)
        ime_owns_editor = any('packageName=' + package in line for line in editor_info)
        required = {
            '06': {'Select a folder', 'Internal', 'DCIM', 'Download', 'Cancel', 'OK'},
            '14': {'New name', 'Record-1', 'Cancel', 'Save'},
            '30': {'Now playing queue', 'City of Stars', "Dreamer's Awake", 'Clear queue'},
            '35': {'Add to new playlist', 'Playlist name', 'SAVE'},
            '63': {'Search apps, web and more'},
            '70': set(),
            '73': {'Eva', 'Clark', 'Home', 'Save'},
        }.get(number)
        require(required is not None and required <= labels, f'Native decision labels differ: {labels}')
        if number in {'14', '35', '63', '73'}:
            require(keyboard, 'Native keyboard is hidden')
        if number == '14':
            editor = [n for n in observed if n['resource-id'].endswith('/input_name')]
            require(len(editor) == 1 and editor[0]['text'] == 'Record-1' and ime_owns_editor,
                    'Recorder filename editor is not connected to the keyboard')
        if number == '35':
            editors = [n for n in observed if n['package'] == package
                       and n['class'] == 'android.widget.EditText']
            require(len(editors) == 1 and editors[0]['hint-text'] == 'Playlist name'
                    and editors[0]['text'] in {'', 'Playlist name'} and ime_owns_editor
                    and '5 media' in labels, 'VLC playlist name or selected media count differs')
        if number == '30':
            ordered = [n['text'] for n in observed if n['text'] in {'City of Stars', "Dreamer's Awake"}]
            receipt['visible_queue_order'] = ordered
            require(ordered == ['City of Stars', "Dreamer's Awake"], 'Native queue order differs')
        if number == '73':
            phones = [n for n in observed if n['hint-text'] == 'Phone'
                      and n['class'] == 'android.widget.EditText']
            require(len(phones) == 1 and phones[0]['text'] in {'', 'Phone'} and 'Home Phone' in labels
                    and (phones[0]['focused'] == 'true' or
                         (ime_owns_editor and any('inputType=0x3 ' in line + ' ' for line in editor_info))),
                    'Phone editor is not focused and blank with the Home label')
        if number == '63':
            inputs = [n for n in observed if n['resource-id'] == package + ':id/input']
            require(len(inputs) == 1 and inputs[0]['text'] in {'', 'Search apps, web and more'}
                    and (inputs[0]['focused'] == 'true' or ime_owns_editor),
                    'Launcher search is not focused and blank')
        if number == '70':
            status = shell('cmd', 'wifi', 'status')
            receipt['wifi_status'] = status
            require('Wifi is enabled' in status and any('launcher' in n['package'] for n in observed)
                    and not any(n['package'] == 'com.android.settings' for n in observed),
                    'Wi-Fi-on launcher checkpoint differs')
        receipt['pre_actuation_gate_passed'] = True
    except Exception as exc:
        receipt['error'] = str(exc)
        Image.fromarray(owner.env.get_state(wait_to_stabilize=False).pixels).save(
            owner.output / 'failed_frontier.png')
        receipt.setdefault('native_nodes', nodes())
        raise
    finally:
        receipt['restore_seconds'] = round(time.monotonic() - started, 3)
        save(owner.output / 'direct_checkpoint_restore.json', receipt)
    return receipt
