"""Read VLC settings and visible unsaved preference controls without UI actions."""
from .l2_desktop_settings import guest_json


GUEST_CODE = r'''
import pathlib,json,subprocess,pyatspi,re
path=pathlib.Path('/home/user/.config/vlc/vlcrc')
preferences={};defaults={}
if path.exists():
 for line in path.read_text().splitlines():
  value=line.strip();commented=value.startswith('#')
  if commented:value=value[1:]
  key,sep,item=value.partition('=')
  if sep and re.fullmatch(r'[A-Za-z0-9_-]+',key):
   destination=defaults if commented else preferences
   if key in destination:raise ValueError('duplicate VLC preference '+key)
   destination[key]=item
native_defaults={name:subprocess.check_output(['xdg-user-dir',name],text=True).strip() for name in ['VIDEOS','MUSIC','DOWNLOAD']}
controls=[]
def visit(node):
 try:
  role=node.getRoleName()
  if node.getState().contains(pyatspi.STATE_SHOWING) and role in {'entry','text','check box'}:
   labels=[node.name] if node.name else []
   for relation in node.getRelationSet():
    if relation.getRelationType()==pyatspi.RELATION_LABELLED_BY:
     labels += [relation.getTarget(i).name for i in range(relation.getNTargets())]
   text=None
   if role in {'entry','text'}:
    try:text=node.queryText().getText(0,-1)
    except NotImplementedError:pass
   controls.append({'labels':labels,'role':role,'text':text,'checked':node.getState().contains(pyatspi.STATE_CHECKED)})
  for child in node:visit(child)
 except (LookupError,RuntimeError):pass
for app in pyatspi.Registry.getDesktop(0):
 if app.name.casefold().startswith('vlc'):visit(app)
print(json.dumps({'preferences':preferences,'compiled_defaults_in_file':defaults,'native_recording_defaults':native_defaults,'visible_controls':controls}))
'''


def read_vlc(env, field):
    raw = guest_json(env, GUEST_CODE)
    preferences = raw['preferences']
    defaults = raw['compiled_defaults_in_file']
    controls = raw['visible_controls']
    if field == 'recording_file_path':
        # VLC's blank/missing setting is a defined policy, not an unreadable
        # field: video/audio/other recordings use their respective XDG dirs.
        value = preferences.get('input-record-path', defaults.get('input-record-path', ''))
        persisted = value or {'native_default_by_media': raw['native_recording_defaults']}
        matching = [c for c in controls if any(
            'record directory' in label.casefold() or 'recording directory' in label.casefold()
            for label in c['labels']
        ) and c['text'] is not None]
        if len(matching) > 1:
            raise ValueError('ambiguous live VLC recording directory')
        draft = matching[0]['text'] if matching else None
        if draft is not None:
            draft = draft or {'native_default_by_media': raw['native_recording_defaults']}
        return {field: persisted, 'unsaved_recording_path': draft if draft != persisted else None}
    if field == 'vlc_instance_policy':
        values = {}
        for key in ['one-instance', 'one-instance-when-started-from-file']:
            value = preferences.get(key, defaults.get(key))
            if value not in {'0', '1'}:
                raise ValueError('native VLC boolean default unavailable: ' + key)
            values[key] = int(value)
        drafts = {}
        for control in controls:
            if control['role'] != 'check box':
                continue
            labels = ' '.join(control['labels']).casefold()
            if 'one instance' in labels or 'one running instance' in labels:
                key = 'one-instance-when-started-from-file' if 'file' in labels else 'one-instance'
                if key in drafts:
                    raise ValueError('ambiguous live VLC instance control')
                drafts[key] = int(control['checked'])
        return {field: values, 'unsaved_instance_preferences': {
            key: value for key, value in drafts.items() if value != values[key]
        }}
    raise ValueError('unsupported live VLC field: ' + field)
