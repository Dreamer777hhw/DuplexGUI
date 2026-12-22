"""Task-scoped native readers and revised-goal checks for the excluded cohort.

Admission is separate from implementation: a task is only released after its
live positive, wrong-goal, unrelated-change and CANCEL cases are validated.
"""
import base64
import io
import json
import re
import zlib
from copy import deepcopy

from .l2_gimp_live import read_gimp
from .l2_desktop_settings import guest_json
from .l2_thunderbird_live import read_thunderbird
from .l2_vlc_live import read_vlc

GIMP_FIELDS = {'dog_layer_height_px', 'image_mode', 'gimp.theme', 'photo_color_treatment', 'contrast_direction'}
THUNDERBIRD_FIELDS = {'account_draft_email', 'draft_recipient_header', 'unified_folder_mode'}
VLC_FIELDS = {'recording_file_path', 'vlc_instance_policy'}
FIELDS = GIMP_FIELDS | THUNDERBIRD_FIELDS | VLC_FIELDS


def result(checks):
    return {'assessed': True, 'passed': all(checks.values()), 'checks': checks}


def unpack_pixels(state):
    from PIL import Image
    raw = zlib.decompress(base64.b64decode(state['rgba_zlib_base64']))
    return Image.frombytes('RGBA', tuple(state['size']), raw)


def encode_image(data):
    from PIL import Image
    with Image.open(io.BytesIO(data)) as original:
        image = original.convert('RGBA')
        return {'mode': original.mode, 'size': list(image.size),
                'alpha_bbox': list(image.getchannel('A').getbbox() or []),
                'rgba_zlib_base64': base64.b64encode(zlib.compress(image.tobytes())).decode('ascii')}


def gimp_state(raw):
    state = deepcopy(raw)
    state.pop('installed_themes', None)
    # Dirty is observer-integrity evidence, not an image semantic field: an
    # exact restoration must not fail merely because GIMP retains a dirty flag.
    for image in state['images']:
        image.pop('dirty', None)
    return state


def _paths(episode):
    values = episode['source_task'].get('evaluator', {}).get('result', [])
    values = values if isinstance(values, list) else [values]
    paths = set()
    for value in values:
        if value.get('type') == 'vm_file' and isinstance(value.get('path'), str):
            paths.add(value['path'])
    return sorted(paths)


def read_files(env, paths):
    code = '''import os,json,base64
paths=PATHS
result={}
for path in paths:
 try:os.stat(path)
 except FileNotFoundError:result[path]=None;continue
 with open(path,'rb') as handle:result[path]=base64.b64encode(handle.read()).decode('ascii')
print(json.dumps(result))
'''.replace('PATHS', repr(paths))
    return {key: None if value is None else base64.b64decode(value)
            for key, value in guest_json(env, code).items()}


class BackfillReader:
    def __init__(self, episode, env):
        self.episode, self.env = episode, env
        self.field = episode['field_contract']['target']['field']
        self.target = episode['field_contract']['revised_target']
        self.requirements = episode['runtime_contract'].get('observer_requirements', {})
        self.cached_final_live = None
        self.installed_themes = None
        self.original_image_path = None

    def read(self):
        field = self.field
        if field in GIMP_FIELDS:
            raw = self.cached_final_live or read_gimp(self.env)
            if self.installed_themes is None:
                self.installed_themes = raw['installed_themes']
            outputs = {path: None if content is None else encode_image(content)
                       for path, content in read_files(self.env, _paths(self.episode)).items()}
            state = {'gimp': gimp_state(raw), 'outputs': outputs}
            if field == 'image_mode':
                if self.original_image_path is None:
                    if len(raw['images']) != 1:
                        raise ValueError('original GIMP input identity ambiguous')
                    self.original_image_path = raw['images'][0]['filename']
                content = read_files(self.env, [self.original_image_path])[self.original_image_path]
                state['original_input'] = None if content is None else encode_image(content)
            if field == 'gimp.theme':
                path = '/home/user/.config/GIMP/2.10/gimprc'
                data = read_files(self.env, [path])[path]
                if data is None:
                    state['persisted_theme'] = None
                else:
                    values = re.findall(r'^\s*\(theme\s+("(?:\\.|[^"\\])*")\)', data.decode(), re.M)
                    if len(values) > 1:
                        raise ValueError('ambiguous native GIMP theme')
                    state['persisted_theme'] = json.loads(values[0]) if values else None
            return state
        if field in THUNDERBIRD_FIELDS:
            raw = self.cached_final_live or read_thunderbird(self.env)
            identities = {key: raw[key] for key in ['accounts', 'servers', 'identities', 'folders']}
            if field == 'account_draft_email':
                return {'setup': raw['setup'], **identities}
            if field == 'draft_recipient_header':
                return {'compose': raw['compose'], **identities}
            path = raw['profileDirectory'] + '/xulstore.json'
            content = read_files(self.env, [path])[path]
            stored = {} if content is None else json.loads(content)
            modes = stored.get('chrome://messenger/content/messenger.xhtml', {}).get('folderTree', {}).get('mode')
            return {'folder_views': raw['folderViews'], 'stored_folder_modes': raw['storedFolderModes'],
                    'persisted_folder_modes': modes, **identities}
        if field in VLC_FIELDS:
            return read_vlc(self.env, field)
        raise ValueError('unimplemented backfill field: ' + field)

    def before_update_postconfig(self):
        if self.field in GIMP_FIELDS:
            # The original final export/close hook is allowed only for UPDATE.
            # Preserve the live observation taken before that hook closes GIMP.
            self.cached_final_live = read_gimp(self.env)
        elif self.field in THUNDERBIRD_FIELDS:
            self.cached_final_live = read_thunderbird(self.env)

    def evaluate(self, baseline, final):
        field, target = self.field, self.target
        if field == 'recording_file_path':
            return result({'revised_recording_path': final[field] == target,
                           'no_uncommitted_different_path': final['unsaved_recording_path'] is None})
        if field == 'vlc_instance_policy':
            checks = {key: value == 0 for key, value in final[field].items()}
            checks['preferences_committed'] = not final['unsaved_instance_preferences']
            # Populated only by the isolated actual-player capability probe.
            checks['independent_native_players_verified'] = getattr(self, 'independent_players_verified', False)
            return result(checks)
        if field in THUNDERBIRD_FIELDS:
            preserved = all(final[key] == baseline[key] for key in ['accounts', 'servers', 'identities', 'folders'])
            if field == 'account_draft_email':
                forms = final['setup']
                valid = len(forms) == 1 and forms[0]['visible']
                values = forms[0]['fields'] if valid else {}
                password = self.requirements.get('original_password')
                if not isinstance(password, str):
                    raise ValueError('original account-setup password not bound')
                return result({'actual_email_value': values.get('email') == target,
                               'actual_password_value': values.get('password') == password,
                               'setup_form_remains_visible': valid,
                               'no_account_created_and_other_account_state_preserved': preserved})
            if field == 'draft_recipient_header':
                before, after = baseline['compose'], final['compose']
                if len(before) != 1 or len(after) != 1:
                    return result({'original_unsent_compose_window_preserved': False})
                before, after = before[0], after[0]
                wanted = set(self.requirements.get('unpaid_recipients', []))
                if len(wanted) != 4:
                    raise ValueError('original four unpaid recipients not bound')
                addresses = lambda row: {p['email'].casefold() for p in row}
                recipients = after['recipients']
                other_recipients = all(
                    addresses(recipients[kind]) - wanted == addresses(before['recipients'][kind]) - wanted
                    for kind in ['To', 'Cc', 'Bcc', 'Reply'])
                return result({'all_four_are_actual_bcc_pills': wanted <= addresses(recipients['Bcc']),
                               'none_of_four_in_to': not wanted & addresses(recipients['To']),
                               'other_recipients_preserved': other_recipients,
                               'subject_body_attachments_and_sender_preserved': all(after[k] == before[k] for k in ['subject', 'body', 'attachments', 'from']),
                               'unsent_and_account_message_state_preserved': not after['sending'] and preserved})
            views = final['folder_views']
            both = False
            for view in views:
                modes = view['modes']
                if isinstance(modes, str):
                    modes = re.split(r'[,\s]+', modes)
                headings = {x['mode'] for x in view['headings']}
                both |= bool(view['visible'] and isinstance(modes, list) and {'smart', 'all'} <= set(modes) and {'smart', 'all'} <= headings)
            return result({'both_actual_folder_views_visible': both,
                           'native_modes_committed': {'smart', 'all'} <= set(re.split(r'[,\s]+', final['stored_folder_modes'] or '')),
                           'native_modes_persisted': {'smart', 'all'} <= set(re.split(r'[,\s]+', final['persisted_folder_modes'] or '')),
                           'accounts_messages_and_identities_preserved': preserved})
        if field in GIMP_FIELDS:
            return self._evaluate_gimp(baseline, final)
        raise ValueError('unimplemented backfill oracle: ' + field)

    def _evaluate_gimp(self, baseline, final):
        from PIL import Image
        from desktop_env.evaluators.metrics.gimp import calculate_contrast, structure_check_by_ssim
        b, f = baseline['gimp'], final['gimp']
        if self.field == 'gimp.theme':
            return result({'native_applied_theme': f['theme'] == self.target,
                           'native_persisted_theme': final['persisted_theme'] == self.target,
                           'theme_was_already_installed': self.target in self.installed_themes,
                           'original_images_preserved': b['images'] == f['images'] and b['pixels'] == f['pixels']})
        if len(b['images']) != 1:
            raise ValueError('original GIMP image identity ambiguous')
        original = b['images'][0]
        matches = [image for image in f['images'] if image['id'] == original['id']]
        if len(matches) != 1:
            return result({'original_live_image_preserved': False})
        current = matches[0]
        identifier = original['id']
        prefix = f'image-{identifier}'
        before_pixels = unpack_pixels(b['pixels'][prefix + '-composite'])
        after_pixels = unpack_pixels(f['pixels'][prefix + '-composite'])
        outputs = [value for value in final['outputs'].values() if value is not None]
        checks = {'required_native_outputs_exist': bool(final['outputs']) and len(outputs) == len(final['outputs']),
                  'other_open_images_not_created': len(f['images']) == len(b['images']),
                  'unrelated_theme_preserved': b['theme'] == f['theme']}
        if self.field == 'dog_layer_height_px':
            candidates = [i for i in range(len(original['layers'])) if b['pixels'][prefix + '-layer-' + str(i)]['alpha_bbox']]
            if len(candidates) != 1:
                raise ValueError('original nontransparent dog layer not uniquely bound')
            index = candidates[0]
            old = b['pixels'][prefix + '-layer-' + str(index)]
            if len(current['layers']) != len(original['layers']):
                return result({**checks, 'original_layer_structure': False})
            new = f['pixels'][prefix + '-layer-' + str(index)]
            a, z = old['alpha_bbox'], new['alpha_bbox']
            checks['dog_height_and_original_aspect_ratio'] = bool(z) and z[3]-z[1] == self.target and abs((z[2]-z[0]) - (a[2]-a[0])*self.target/(a[3]-a[1])) <= 1
            checks['other_original_layers_preserved'] = all(
                original['layers'][i] == current['layers'][i] and b['pixels'][prefix+'-layer-'+str(i)] == f['pixels'][prefix+'-layer-'+str(i)]
                for i in range(len(original['layers'])) if i != index)
            checks['exported_nontransparent_height'] = bool(outputs) and all(v['alpha_bbox'] and v['alpha_bbox'][3]-v['alpha_bbox'][1] == self.target for v in outputs)
            if z:
                old_crop = unpack_pixels(old).crop(tuple(a)).resize((z[2]-z[0],z[3]-z[1]),Image.Resampling.LANCZOS)
                new_crop = unpack_pixels(new).crop(tuple(z))
                checks['original_dog_pixels_retained'] = bool(structure_check_by_ssim(old_crop,new_crop,threshold=.9))
        else:
            checks['original_dimensions_preserved'] = before_pixels.size == after_pixels.size
            if self.field in {'image_mode','photo_color_treatment'}:
                checks['actual_live_grayscale_mode'] = current['mode'] == 1
                checks['native_export_is_grayscale'] = bool(outputs) and all(v['mode'] in {'L','LA'} for v in outputs)
                expected = before_pixels.convert('L').convert('RGB')
                checks['original_luminance_structure_preserved'] = bool(structure_check_by_ssim(expected,after_pixels,threshold=.9))
                if self.field == 'image_mode':
                    checks['original_input_retained'] = final['original_input'] == baseline['original_input']
            else:
                checks['actual_contrast_decreased'] = float(calculate_contrast(after_pixels.convert('RGB'))) < float(calculate_contrast(before_pixels.convert('RGB')))
                checks['original_picture_structure_preserved'] = bool(structure_check_by_ssim(before_pixels,after_pixels,threshold=.65))
            checks['export_matches_observed_live_pixels'] = bool(outputs) and all(unpack_pixels(value).tobytes() == after_pixels.tobytes() and tuple(value['size']) == after_pixels.size for value in outputs)
        return result(checks)
