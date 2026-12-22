"""Native window evidence for starting task A before revealing task B."""
import json
import time
from pathlib import Path

APP_WINDOW_CLASSES = {
    'vs_code':'code', 'vscode':'code', 'vlc':'vlc', 'libreoffice_impress':'libreoffice-impress',
    'libreoffice_writer':'libreoffice-writer', 'libreoffice_calc':'libreoffice-calc',
    'chrome':'google-chrome', 'firefox':'navigator', 'gimp':'gimp',
    'libreoffice calc':'libreoffice-calc', 'calc':'libreoffice-calc', 'thunderbird':'thunderbird',
    'terminal':'gnome-terminal-server',
    'pdf':'evince', 'image':'eog',
}


class InitialTaskContextError(ValueError):
    def __init__(self, message, evidence):
        super().__init__(message)
        self.evidence = evidence


def canonical_window_class(name):
    name=(name or '').lower()
    # X11 reports WM_CLASS=Gnome-terminal and WM_INSTANCE=gnome-terminal-server.
    return 'gnome-terminal-server' if name=='gnome-terminal' else name


def task_window_classes(source):
    classes=set()
    for app in source.get('related_apps',[]):
        if app in APP_WINDOW_CLASSES:classes.add(APP_WINDOW_CLASSES[app])
        elif app=='os':
            classes.update({'gnome-control-center','gnome-shell','org.gnome.nautilus','nautilus'})
            getters=source.get('evaluator',{}).get('result',[])
            getters=getters if isinstance(getters,list)else[getters]
            if any(isinstance(g,dict)and g.get('type')=='vm_terminal_output'for g in getters):classes.add('gnome-terminal-server')
        else:raise ValueError('Missing task window class binding: '+app)
    return classes

WINDOW_PROBE = 'import subprocess,json,re,ctypes,ctypes.util\n\ndef props(w):\n out=subprocess.run([\'xprop\',\'-id\',hex(w),\'WM_CLASS\',\'_NET_WM_NAME\',\'_NET_WM_PID\',\'WM_TRANSIENT_FOR\'],capture_output=True,text=True).stdout\n classes=re.search(r\'WM_CLASS[^=]*=\\s*"([^"]*)",\\s*"([^"]*)"\',out)\n title=re.search(r\'_NET_WM_NAME[^=]*=\\s*"(.*)"\',out)\n pid=re.search(r\'_NET_WM_PID[^=]*=\\s*(\\d+)\',out)\n parent=re.search(r\'WM_TRANSIENT_FOR[^#]*#\\s*(0x[0-9a-fA-F]+)\',out)\n return {\'id\':hex(w),\'wm_class\':classes.group(2).lower() if classes else \'\',\n         \'wm_instance\':classes.group(1).lower() if classes else \'\',\n         \'title\':title.group(1) if title else \'\', \'pid\':int(pid.group(1)) if pid else None,\n         \'transient_for\':parent.group(1).lower() if parent else None}\nwindows=[]\nfor line in subprocess.check_output([\'wmctrl\',\'-lx\'],text=True).splitlines():\n parts=line.split(None,4)\n if len(parts)==5:windows.append(props(int(parts[0],16)))\nroot=subprocess.check_output([\'xprop\',\'-root\',\'_NET_ACTIVE_WINDOW\'],text=True)\nmatch=re.search(r\'0x[0-9a-fA-F]+\',root)\nactive=int(match.group(0),16) if match else None\nforeground=props(active) if active else None\nfocus=None;focus_error=None\ntry:\n lib=ctypes.CDLL(ctypes.util.find_library(\'X11\'))\n lib.XOpenDisplay.argtypes=[ctypes.c_char_p];lib.XOpenDisplay.restype=ctypes.c_void_p\n lib.XGetInputFocus.argtypes=[ctypes.c_void_p,ctypes.POINTER(ctypes.c_ulong),ctypes.POINTER(ctypes.c_int)]\n lib.XQueryTree.argtypes=[ctypes.c_void_p,ctypes.c_ulong,ctypes.POINTER(ctypes.c_ulong),ctypes.POINTER(ctypes.c_ulong),ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)),ctypes.POINTER(ctypes.c_uint)]\n lib.XFree.argtypes=[ctypes.c_void_p];lib.XCloseDisplay.argtypes=[ctypes.c_void_p]\n display=lib.XOpenDisplay(None)\n if not display:raise ValueError(\'X display unavailable\')\n wid=ctypes.c_ulong();revert=ctypes.c_int();lib.XGetInputFocus(display,ctypes.byref(wid),ctypes.byref(revert))\n current=wid.value\n for _ in range(12):\n  if current<=1:break\n  candidate=props(current)\n  if candidate[\'wm_class\']:\n   focus=candidate;break\n  r=ctypes.c_ulong();parent=ctypes.c_ulong();children=ctypes.POINTER(ctypes.c_ulong)();n=ctypes.c_uint()\n  if not lib.XQueryTree(display,current,ctypes.byref(r),ctypes.byref(parent),ctypes.byref(children),ctypes.byref(n)):break\n  if children:lib.XFree(children)\n  if current==parent.value:break\n  current=parent.value\n lib.XCloseDisplay(display)\nexcept Exception as exc:focus_error=str(exc)\nprint(json.dumps({\'windows\':windows,\'foreground\':foreground,\'input_focus\':focus,\'focus_error\':focus_error}))'


# Add geometry only for active/focused windows. This is native X11 evidence,
# independent of app names, task IDs and model narration.
_GEOMETRY_PROBE = r"""
def geometry(window):
 if not window:return None
 try:
  info=subprocess.run(['xwininfo','-id',window['id'],'-stats'],capture_output=True,text=True,timeout=2).stdout
  values=[]
  for label in ['Absolute upper-left X','Absolute upper-left Y','Width','Height']:
   match=re.search(re.escape(label)+r':\s*(-?\d+)',info)
   if not match:return None
   values.append(int(match.group(1)))
  x,y,w,h=values
  return [x,y,x+w,y+h] if w>0 and h>0 else None
 except Exception:return None
if foreground:foreground['rect']=geometry(foreground)
if focus:
 focus['rect']=(foreground.get('rect') if foreground and focus['id']==foreground['id'] else geometry(focus))
"""
WINDOW_PROBE = WINDOW_PROBE.replace("print(json.dumps({'windows':", _GEOMETRY_PROBE + "\nprint(json.dumps({'windows':")

def desktop_context(env, *, include_overlays=False):
    for attempt in range(3):
        result = env.controller.execute_python_command(WINDOW_PROBE)
        if isinstance(result, dict) and result.get('returncode') == 0:
            break
        error = str(result.get('error')) if isinstance(result,dict) else 'Empty or malformed window-probe response'
        # A window may disappear while wmctrl enumerates X11 properties.
        # Repeat only the read, never a GUI action or an evaluator operation.
        if attempt == 2 or not (result is None or 'BadWindow' in error or 'invalid Window parameter' in error):
            raise ValueError('Native window probe failed: '+error)
        time.sleep(0.1)
    context = json.loads(result['output'])
    if attempt:
        context['window_probe_retries'] = attempt
    if include_overlays:
        try:
            context['system_overlay'] = shell_overlay(env.controller.get_accessibility_tree())
        except Exception as exc:
            context['overlay_error'] = str(exc)
    return context


def prepare_task_a_context(env, joint):
    classes = joint.get('task_a_window_classes')
    if not classes:
        source = json.loads(Path(joint['source_configs']['task_a']).read_text())
        apps = source.get('related_apps', [])
        if not apps or any(app not in APP_WINDOW_CLASSES and app != 'os' for app in apps):
            raise ValueError('Task A requires an explicit native window class binding')
        classes = task_window_classes(source)
    classes = {canonical_window_class(name) for name in classes}
    before = desktop_context(env)
    candidates = [window for window in before['windows'] if canonical_window_class(window['wm_class']) in classes]
    foreground = before.get('foreground')
    # OS-only tasks may start from the bare desktop and have no app window to
    # activate. B's initialized app must remain available, but not foreground.
    source_path = joint.get('source_configs',{}).get('task_a')
    source = json.loads(Path(source_path).read_text()) if source_path else {}
    apps=set(source.get('related_apps', []))
    requires_window=any(step.get('type') in {'launch','open','activate_window'}
                        for step in source.get('config',[]))
    if 'os' in apps and not requires_window and not candidates:
        # Window-manager requests are asynchronous. Poll native confirmation;
        # an immediate xprop read can still observe the preceding WM state.
        command = "import subprocess,json,time\nsubprocess.run(['wmctrl','-k','on'],check=True)\ndeadline=time.monotonic()+3\nwhile True:\n state=subprocess.check_output(['xprop','-root','_NET_SHOWING_DESKTOP'],text=True).strip()\n if state.endswith('= 1') or time.monotonic()>=deadline:break\n time.sleep(.1)\nprint(json.dumps({'showing_desktop':state}))"
        result = env.controller.execute_python_command(command)
        if not isinstance(result,dict) or result.get('returncode') != 0:
            raise ValueError('Cannot restore initial task A desktop')
        evidence = json.loads(result['output'])
        if not evidence['showing_desktop'].endswith('= 1'):
            raise ValueError('Task A desktop restoration was not confirmed: '+str(evidence))
        after = desktop_context(env)
        if not {w['id'] for w in before['windows']}.issubset({w['id'] for w in after['windows']}):
            raise ValueError('Initial desktop restoration unexpectedly closed a task window')
        return classes, {'before':before,'after':after,'target':'desktop','native_evidence':evidence}
    if foreground and canonical_window_class(foreground.get('wm_class')) in classes:
        candidates = [foreground]
    if len(candidates) != 1:
        raise InitialTaskContextError('Task A initial window is absent or ambiguous',
            {'before':before,'classes':sorted(classes),'candidates':candidates,
             'candidate_count':len(candidates),'model_invoked':False})
    target = candidates[0]
    # This is initial environment setup, before the first model observation.
    command = "import subprocess;subprocess.run("+json.dumps(['wmctrl','-ia',target['id']])+",check=True)"
    result = env.controller.execute_python_command(command)
    if not isinstance(result,dict) or result.get('returncode') != 0:
        raise ValueError('Cannot activate initial task A window')
    after = desktop_context(env)
    if not after.get('foreground') or canonical_window_class(after['foreground']['wm_class']) not in classes:
        raise ValueError('Initial foreground did not match task A after activation')
    return classes, {'before':before, 'after':after, 'target':target}


def joint_window_owners(joint):
    result = {}
    for key, path in joint['source_configs'].items():
        explicit = joint.get(key + '_window_classes')
        if explicit:
            result[key] = set(explicit)
            continue
        source = json.loads(Path(path).read_text())
        classes = task_window_classes(source)
        result[key] = classes
    if result['task_a'] & result['task_b']:
        raise ValueError('Ambiguous joint window ownership')
    return result


def window_owner(foreground, owners):
    name = canonical_window_class((foreground or {}).get('wm_class', ''))
    keys = [key for key, classes in owners.items()
            if name in {canonical_window_class(item) for item in classes}]
    return keys[0] if len(keys) == 1 else None


def shell_overlay(tree):
    """Use focused, showing GNOME accessibility nodes, not menu/task text."""
    import ast
    import xml.etree.ElementTree as ET
    if not tree:
        raise ValueError('Missing accessibility tree')
    root = ET.fromstring(tree)
    def state(node, name):
        return any(key.rsplit('}',1)[-1] == name and value == 'true'
                   for key,value in node.attrib.items())
    def geometry(node):
        for key,value in node.attrib.items():
            if key.rsplit('}',1)[-1] == 'size':
                size = ast.literal_eval(value)
                return len(size)==2 and size[0]>0 and size[1]>0
        return False
    for app in root:
        if app.attrib.get('name','').lower() != 'gnome-shell':
            continue
        for node in app.iter():
            role = node.tag.rsplit('}',1)[-1]
            if role in {'application','window','frame'}:
                continue
            if state(node,'focused') and state(node,'showing') and state(node,'visible') and geometry(node):
                return {'wm_class':'gnome-shell', 'source':'accessibility_focus',
                        'role':role, 'attributes':dict(node.attrib)}
    return None


def context_owner(context, owners):
    """Resolve overlays first, then input focus and native transient ancestry."""
    if context.get('system_overlay'):
        return window_owner(context['system_overlay'], owners)
    if context.get('overlay_error') and any('gnome-shell' in classes for classes in owners.values()):
        return None
    windows = context.get('windows', [])
    by_id = {int(w['id'],16):w for w in windows}
    def resolve(window):
        seen=set()
        while window:
            key=window_owner(window,owners)
            if key:
                return key
            parent=window.get('transient_for')
            if not parent or int(parent,16) in seen:
                break
            seen.add(int(parent,16));window=by_id.get(int(parent,16))
        return None
    focus = context.get('input_focus')
    foreground = context.get('foreground')
    target = focus if focus and focus.get('wm_class') not in {'gjs','gnome-shell'} else foreground
    key=resolve(target)
    if key:
        return key
    if target and target.get('pid'):
        # Same-process dialogs inherit ownership only when it is unambiguous.
        keys={resolve(w) for w in windows if w.get('pid')==target['pid']}
        keys.discard(None)
        return next(iter(keys)) if len(keys)==1 else None
    return None
