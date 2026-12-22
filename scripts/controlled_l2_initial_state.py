"""Reviewed native state recipes, separate from L2 events and model policies.

A recipe constructs the selected *pre-event* state. It contains no revised goal
or scoring target. Candidate recipes can only run in preparation mode; formal
runs require a receipt bound to the exact recipe and source context hashes.
Screenshots are retained for review, never used as a pixel-equality gate here.
"""
import hashlib
from functools import wraps
import json
import os
import re
import shlex
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET


def record_initialization(reset):
    """Record the setup stage so a failed start is not a model test result."""
    @wraps(reset)
    def wrapped(owner, *args, **kwargs):
        output = getattr(owner, 'output_dir', getattr(owner, 'output', None))
        target = Path(output)/'initialization_status.json'
        target.parent.mkdir(parents=True, exist_ok=True)
        def save(value):
            temp = target.with_suffix('.tmp')
            temp.write_text(json.dumps(value, indent=2)+'\n')
            temp.replace(target)
        save(dict(phase='initializing', prepared=False, is_model_result=False))
        try:
            result = reset(owner, *args, **kwargs)
        except Exception as exc:
            save(dict(phase='failed', prepared=False, is_model_result=False,
                      error=f'{type(exc).__name__}: {exc}'))
            raise
        save(dict(phase='ready', prepared=True, is_model_result=False))
        return result
    return wrapped


def classify_initialization_failure(result, output):
    status = Path(output)/'initialization_status.json'
    if status.exists() and json.loads(status.read_text()).get('phase') == 'failed':
        return {**result, 'original_outcome': result.get('outcome'),
                'outcome': 'initialization_failed', 'assessed': False,
                'passed': None, 'is_model_result': False,
                'initialization_error': json.loads(status.read_text()).get('error')}
    return result


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_recipe(episode):
    spec = episode['runtime_contract']['controlled_initialization']
    packet = json.loads(Path(spec['packet']).read_text())
    root = Path(os.environ.get('DUPLEXBENCH_CONTROLLED_STATE_ROOT',
        str(Path(spec['packet']).parents[2] / 'live_l2_20261031' / 'prepared_states')))
    path = root / packet['platform'] / packet['review_id'] / 'recipe.json'
    if not path.exists():
        return None
    recipe = json.loads(path.read_text())
    for key in ('packet', 'annotation'):
        if digest(spec[key]) != spec[key + '_sha256'] or recipe[key + '_sha256'] != spec[key + '_sha256']:
            raise ValueError('State recipe belongs to a different source ' + key)
    if recipe.get('schema') != 'controlled_native_state_v1' or recipe['platform'] != packet['platform']:
        raise ValueError('Unsupported native state recipe')
    if recipe['task_id'] != str(packet['task_id']) or not recipe.get('checks'):
        raise ValueError('State recipe identity or verification conditions missing')
    if os.environ.get('DUPLEXBENCH_CONTROLLED_PREPARE_ONLY') != '1':
        receipt_path = path.with_name('validation.json')
        receipt = json.loads(receipt_path.read_text()) if receipt_path.exists() else {}
        if (receipt.get('verified') is not True or receipt.get('recipe_sha256') != digest(path)
                or not receipt.get('source_visual_review') or not receipt.get('native_checks_passed')):
            raise ValueError('Native state recipe has not passed independent preparation review')
    return recipe, path


def subset_check(actual, expected):
    """Strict typed fields: absent, false and empty are distinct states."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(k in actual and subset_check(actual[k], v) for k, v in expected.items())
    return type(actual) is type(expected) and actual == expected


def verify(observed, checks):
    failures = [key for key, expected in checks.items()
                if key not in observed or not subset_check(observed[key], expected)]
    if failures:
        raise RuntimeError('Native initial state differs: ' + ', '.join(failures))


def web_control(page, selector):
    # Several native forms keep duplicate IDs in hidden template/import tabs.
    # Require exactly one visible control, never pick the first hidden match.
    locator = page.locator(selector).and_(page.locator(':visible'))
    locator.wait_for(state='visible', timeout=15000)
    if locator.count() != 1 or not locator.is_visible():
        raise RuntimeError('Initial-state control absent, hidden or ambiguous: ' + selector)
    return locator


def materialize_web(owner, recipe):
    page = owner.runtime.page
    def url(value):
        for token, config in owner.config['environments'].items():
            value = value.replace(token, config['urls'][config.get('active_url_idx', 0)])
        if '__' in value:
            raise ValueError('Unresolved environment URL in state recipe')
        return value
    for step in recipe['setup']:
        op = step['op']
        if op == 'goto':
            page.goto(url(step['url']), wait_until='domcontentloaded', timeout=60000)
        elif op == 'scroll':
            page.evaluate('([x,y])=>window.scrollTo(x,y)', [step.get('x', 0), step['y']])
        else:
            control = web_control(page, step['selector'])
            if op == 'fill':
                control.fill(step['value'])
            elif op == 'fill_url':
                control.fill(url(step['url']))
            elif op == 'click':
                control.click()
            elif op == 'focus':
                control.focus()
            elif op == 'press':
                control.press(step['key'])
            elif op == 'select_option':
                control.select_option(step['value'])
            elif op == 'select_all':
                control.focus()
                control.evaluate('(e)=>e.select()')
            elif op == 'align':
                control.evaluate('(e,y)=>window.scrollBy(0,e.getBoundingClientRect().top-y)', step['top'])
            else:
                raise ValueError('Unsupported Web state operation: ' + op)
        page.wait_for_timeout(300)
    baseline_unchanged = False
    if recipe.get('preserve_native_baseline'):
        from duplexbench_l0_l5.platforms.webarena.cancel_probes import read_cancel_state
        baseline = owner.cancel_snapshots.get('baseline', {})
        current = read_cancel_state(page, owner.episode, owner.config)
        if not baseline.get('ok') or any(k not in current or current[k] != v for k,v in baseline['values'].items()):
            output = getattr(owner, 'output_dir', getattr(owner, 'output', None))
            if output is not None:
                target = Path(output)/'controlled_initialization'
                target.mkdir(parents=True, exist_ok=True)
                (target/'native_baseline_difference.json').write_text(
                    json.dumps({'baseline':baseline,'current':current},indent=2)+'\n')
            raise RuntimeError('State preparation changed the persisted task baseline')
        baseline_unchanged = True
    observations = {'path': urlsplit(page.url).path,
                    'query': parse_qs(urlsplit(page.url).query, keep_blank_values=True)}
    if 'page_available' in recipe['checks']:
        observations['page_available'] = page.locator('body').count() == 1
    for selector in recipe.get('controls', []):
        control = web_control(page, selector)
        observations[selector] = control.evaluate('''e=>{const r=e.getBoundingClientRect();return {value:e.value, checked:e.checked,
            focused:document.activeElement===e, selectionStart:e.selectionStart,
            selectionEnd:e.selectionEnd, selected_all:e.selectionStart===0 && e.selectionEnd===e.value.length,
            in_viewport:r.width>0 && r.height>0 && r.top>=0 && r.left>=0 &&
                r.bottom<=window.innerHeight && r.right<=window.innerWidth}}''')
    for key, selector in recipe.get('visible_text', {}).items():
        observations[key] = web_control(page, selector).inner_text()
    # Explicit native form fields can be hidden (e.g. selected branch IDs).
    # They are read only; every materialization action still needs visibility.
    for selector in recipe.get('native_fields', []):
        field = page.locator(selector)
        field.wait_for(state='attached', timeout=15000)
        if field.count() != 1:
            raise RuntimeError('Native initial-state field ambiguous: ' + selector)
        observations[selector] = field.evaluate('(e)=>({value:e.value,checked:e.checked})')
    # Local resources keep their identity across isolated worker ports.
    # Explicit URL fields avoid rewriting ordinary draft text.
    for selector, expected_url in recipe.get('url_checks', {}).items():
        actual_url = web_control(page, selector).input_value()
        if actual_url != url(expected_url):
            raise RuntimeError('Native initial state URL differs: ' + selector)
        observations['url:' + selector] = actual_url
    verify(observations, recipe['checks'])
    if baseline_unchanged:
        observations['native_baseline_unchanged'] = True
    return observations


def android_shell(owner, argv):
    from android_world.env import adb_utils
    # adb shell invokes a remote shell; literal Activity names contain '$'.
    # Preserve argv semantics instead of expanding Activity suffixes away.
    result = adb_utils.issue_generic_request(['shell', shlex.join(argv)], owner.env.controller)
    adb_utils.check_ok(result)
    return result.generic.output.decode().strip()


def android_nodes(owner):
    # Reuse AndroidWorld's running accessibility service. A second UIAutomator
    # connection can suppress that service while native observations use it.
    forest = owner.env.get_state(wait_to_stabilize=False).forest
    if forest is None:
        raise RuntimeError('Android native accessibility forest is unavailable')
    root = ET.Element('hierarchy', source='androidworld_native_accessibility_forest')
    for window in forest.windows:
        for source in window.tree.nodes:
            if not source.is_visible_to_user:
                continue
            box = source.bounds_in_screen
            attrs = {'text': source.text, 'content-desc': source.content_description,
                     'resource-id': source.view_id_resource_name,
                     'hint-text': getattr(source, 'hint_text', ''),
                     'class': source.class_name, 'package': source.package_name,
                     'bounds': f'[{box.left},{box.top}][{box.right},{box.bottom}]'}
            for name in ('checked', 'enabled', 'focused', 'clickable', 'selected', 'scrollable'):
                attrs[name] = str(bool(getattr(source, 'is_' + name))).lower()
            ET.SubElement(root, 'node', attrs)
    (owner.output/'controlled_initialization'/'native_ui.xml').write_text(ET.tostring(root, encoding='unicode'))
    nodes = list(root.iter('node'))
    if any('accessibilityforwarder' in n.get('text', '') and 'stopping' in n.get('text', '') for n in nodes):
        raise RuntimeError('Android accessibility service crash dialog blocks state preparation')
    return nodes


def find_node(nodes, selector):
    matches = [n for n in nodes if all(n.get(key) == value for key, value in selector.items() if key not in ('occurrence', 'expected_count'))]
    if 'occurrence' in selector:
        if len(matches) != selector.get('expected_count') or not 0 <= selector['occurrence'] < len(matches):
            raise RuntimeError('Native initial-state duplicate count differs from reviewed source')
        return matches[selector['occurrence']]
    if len(matches) != 1:
        raise RuntimeError('Native initial-state widget absent or ambiguous: ' + repr(selector))
    return matches[0]


def wait_android_node(owner, selector, timeout=30):
    """Wait for a unique stable control without replaying a state mutation."""
    deadline = time.monotonic() + timeout
    previous = None
    while True:
        nodes = android_nodes(owner)
        matches = [n for n in nodes if all(n.get(k) == v for k, v in selector.items() if k not in ('occurrence', 'expected_count'))]
        if 'occurrence' in selector and matches:
            matches = [find_node(nodes, selector)]
        if len(matches) > 1:
            return find_node(nodes, selector)  # Ambiguity is never accepted.
        node = matches[0] if matches else None
        # Focus/caret accessibility properties can change while the same
        # control remains stationary. Only its tappable geometry must settle.
        signature = (node.get('bounds'), node.get('enabled')) if node is not None else None
        if signature is not None and signature == previous:
            return node
        if time.monotonic() >= deadline:
            raise RuntimeError('Native initial-state widget did not stabilize: ' + repr(selector))
        previous = signature
        time.sleep(.25)


def read_android_widgets(owner, recipe, timeout=10):
    """Wait for asynchronous focus/UI updates without repeating any action."""
    deadline = time.monotonic() + timeout
    while True:
        nodes = android_nodes(owner)
        try:
            observed = {key: dict(find_node(nodes, selector).attrib)
                        for key, selector in recipe.get('widgets', {}).items()}
            verify(observed, {key: value for key, value in recipe['checks'].items()
                              if key in recipe.get('widgets', {})})
            return observed
        except RuntimeError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.25)


def parse_android_input_editor(raw):
    """Use current IME client state; never accept historical focus records."""
    editors = []
    for client in re.split(r'(?m)^Input method client state for ', raw)[1:]:
        if not re.search(r'(?m)^  mActive=true\b', client):
            continue
        block = re.search(r'(?m)^  mCurrentTextBoxAttribute:\n((?:    [^\n]*\n)+)', client)
        connection = re.search(r'(?m)^  mServedInputConnection=(.*)$', client)
        if not block or not connection or connection[1] == 'null':
            continue
        text = block[1]
        def field(pattern):
            match = re.search(pattern, text)
            return match[1] if match else None
        editors.append(dict(package=field(r'\bpackageName=(\S+)'),
                            hint=field(r'\bhintText=(.*?) label='),
                            input_type=field(r'\binputType=(\S+)'),
                            selection_start=field(r'\binitialSelStart=(-?\d+)'),
                            selection_end=field(r'\binitialSelEnd=(-?\d+)'),
                            connection_active='mParentInputMethodManager.isActive()=true' in connection[1]))
    if len(editors) != 1:
        raise RuntimeError('Current Android input editor absent or ambiguous')
    editors[0]['keyboard_shown'] = bool(re.search(r'\bmInputShown=true\b', raw.split('Input method client state for ')[0]))
    return editors[0]


def calendar_day_node(nodes, year, month, day, first_weekday, leading_week_when_aligned=False):
    """Resolve a reviewed month grid by date, with no source pixel coordinates."""
    import calendar
    import datetime
    datetime.date(year, month, day)  # Reject invalid dates before any click.
    find_node(nodes, {'resource-id': 'com.simplemobiletools.calendar.pro:id/top_value',
                      'text': calendar.month_name[month]})
    cells = [n for n in nodes if n.get('resource-id') ==
             'com.simplemobiletools.calendar.pro:id/month_view_background']
    boxes = [(tuple(map(int, re.findall(r'\d+', n.get('bounds', '')))), n) for n in cells]
    if len(boxes) != 42 or any(len(b) != 4 or b[2] <= b[0] or b[3] <= b[1] for b,n in boxes):
        raise RuntimeError('Calendar must expose a complete six-week native grid')
    boxes.sort(key=lambda pair: (pair[0][1], pair[0][0]))
    rows = [boxes[i:i+7] for i in range(0,42,7)]
    if any(len({b[1] for b,n in row}) != 1 or len({b[0] for b,n in row}) != 7 for row in rows):
        raise RuntimeError('Calendar native grid is not seven columns per row')
    offset = (datetime.date(year, month, 1).weekday() - first_weekday) % 7
    if leading_week_when_aligned and offset == 0:
        offset = 7
    index = offset + day - 1
    return boxes[index][1]


def native_baseline_matches(baseline, current, fields=None):
    if not baseline.get('ok') or not current.get('ok'):
        return False
    before, after = baseline['values'], current['values']
    if fields is None:
        return before == after
    if not fields or len(fields) != len(set(fields)):
        raise ValueError('Persistent baseline fields must be explicit and nonempty')
    if any(k not in before or k not in after for k in fields):
        raise RuntimeError('Declared persistent baseline field is absent')
    return all(before[k] == after[k] for k in fields)


def open_joplin_notebook(owner, name):
    """Navigate to a source-observed notebook without changing note contents."""
    # React Native keeps hidden drawer nodes in UIAutomator. Start from a
    # closed drawer instead of inferring visibility from node presence.
    android_shell(owner, ['am', 'force-stop', 'net.cozic.joplin'])
    android_shell(owner, ['am', 'start', '-n', 'net.cozic.joplin/.MainActivity'])
    time.sleep(3)
    def nodes():
        # React Native drawer animations can produce a mixed-generation
        # accessibility-forwarder forest. UIAutomator waits for idle and
        # supplies one native hierarchy for this navigation transaction.
        path='/sdcard/duplex_joplin_navigation.xml'
        android_shell(owner,['uiautomator','dump',path])
        raw=android_shell(owner,['cat',path])
        (owner.output/'controlled_initialization'/'joplin_navigation.xml').write_text(raw)
        return list(ET.fromstring(raw).iter('node'))
    def box(node):
        return tuple(map(int,re.findall(r'\d+',node.attrib['bounds'])))
    def tap(node):
        x1,y1,x2,y2 = box(node)
        android_shell(owner, ['input','tap',str((x1+x2)//2),str((y1+y2)//2)])
        time.sleep(1)
    def wait_drawer(opened, title=None):
        deadline = time.monotonic() + 15
        while True:
            current = nodes()
            anchor = next((node for node in current if node.get('text') == 'New Notebook'), None)
            side = find_node(current, {'content-desc':'Sidebar'})
            # Joplin exposes drawer labels before the drawer shifts the main
            # screen. A tap then lands on a note instead of its drawer entry.
            if opened and anchor is not None and box(side)[0] >= box(anchor)[2]:
                return current
            if not opened and box(side)[0] == 0:
                headers = [node for node in current if node.get('text') == title
                           and box(node)[1::2] == box(side)[1::2]]
                if len(headers) == 1:
                    return current
            if time.monotonic() >= deadline:
                raise RuntimeError('Joplin drawer did not settle for source notebook navigation')
    def drawer():
        current = nodes()
        tap(find_node(current, {'content-desc':'Sidebar'}))
        return wait_drawer(True)
    def select(label):
        current = drawer()
        for attempt in range(6):
            anchor = find_node(current, {'text':'New Notebook'})
            right = box(anchor)[2]
            matches = []
            for node in current:
                if node.get('text') != label:
                    continue
                bounds = box(node)
                # The open drawer can expose the underlying heading too.
                # Select only a label contained inside the drawer's width.
                if len(bounds)==4 and bounds[2] <= right:
                    matches.append(node)
            if len(matches)>1:
                raise RuntimeError('Ambiguous source notebook in Joplin drawer')
            if matches:
                tap(matches[0])
                wait_drawer(False, label)
                return
            if attempt < 5:
                width,height=owner.env.logical_screen_size
                x=str(right//2)
                android_shell(owner,['input','swipe',x,str(int(height*.72)),x,str(int(height*.35)),'300'])
                time.sleep(1)
                current = nodes()
        raise RuntimeError('Source notebook absent from Joplin drawer: '+label)
    # Switching through All notes avoids inheriting a previous notebook's
    # scroll offset. Neither step edits a task record or creates a notebook.
    select('All notes')
    select(name)


def materialize_android(owner, recipe):
    import re
    for step in recipe['setup']:
        if step['op'] == 'joplin_notebook':
            open_joplin_notebook(owner, step['name'])
        elif step['op'] == 'shell':
            android_shell(owner, step['argv'])
        elif step['op'] in ('tap', 'long_press', 'tap_optional', 'calendar_day'):
            if step['op'] == 'tap_optional':
                nodes=android_nodes(owner)
                if not any(all(n.get(k)==v for k,v in step['selector'].items()) for n in nodes):
                    continue
            if step['op'] == 'calendar_day':
                node = calendar_day_node(android_nodes(owner), step['year'], step['month'], step['day'], step['first_weekday'], step.get('leading_week_when_aligned', False))
            else:
                node = wait_android_node(owner, step['selector'])
            x1, y1, x2, y2 = map(int, re.findall(r'\d+', node.attrib['bounds']))
            with (owner.output/'controlled_initialization'/'materialization_taps.jsonl').open('a') as log:
                log.write(json.dumps(dict(selector=step.get('selector', {k: step[k] for k in ('year','month','day','first_weekday') if k in step}),bounds=node.attrib['bounds'],
                    tap=[(x1+x2)//2,(y1+y2)//2]))+'\n')
            x,y=str((x1+x2)//2),str((y1+y2)//2)
            command=['input','swipe',x,y,x,y,'700'] if step['op']=='long_press' else ['input','tap',x,y]
            android_shell(owner, command)
        else:
            raise ValueError('Unsupported Android state operation')
        time.sleep(step.get('wait_s', .5))
    observed = read_android_widgets(owner, recipe)
    for key, argv in recipe.get('read_commands', {}).items():
        observed[key] = android_shell(owner, argv)
    if recipe.get('read_input_editor'):
        # The bundled forwarder omits the node isFocused assignment. Retain
        # its raw node fields and verify focus through Android's current IME.
        observed['input_editor'] = parse_android_input_editor(android_shell(owner, ['dumpsys', 'input_method']))
    if recipe.get('preserve_native_baseline'):
        baseline = owner.l2_snapshots.get('baseline', {})
        current = owner.l2_capture('state_preparation')
        if not native_baseline_matches(baseline, current, recipe.get('preserve_native_baseline_fields')):
            (owner.output/'controlled_initialization'/'baseline_difference.json').write_text(json.dumps({'baseline':baseline,'prepared':current},indent=2)+'\n')
            raise RuntimeError('State preparation changed the persisted task baseline')
        observed['native_baseline_unchanged'] = True
        observed['native_baseline_fields'] = recipe.get('preserve_native_baseline_fields', 'all')
    verify(observed, recipe['checks'])
    return observed


def materialize_os(owner, recipe):
    def guest_json(env, code):
        result = env.controller.execute_python_command(code)
        if not result or result.get('returncode', 0) != 0:
            (owner.output/'controlled_initialization'/'native_guest_failure.json').write_text(json.dumps(result,indent=2)+'\n')
            raise RuntimeError('Native desktop initialization command failed: ' +
                               str((result or {}).get('error', (result or {}).get('output', 'no response')))[-1800:])
        return json.loads(result['output'])
    for step in recipe['setup']:
        if step['op'] != 'command':
            raise ValueError('Unsupported OS state operation')
        code = ('import subprocess,json,time\n'
                'p=subprocess.Popen(' + repr(step['argv']) + ',stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n'
                + ('time.sleep(' + repr(step.get('wait_s', 2)) + ')\n' if step.get('background') else
                   'p.wait(timeout=30)\nassert p.returncode==0\n') + 'print(json.dumps(True))')
        guest_json(owner.env, code)
    ui_observed = None
    if recipe.get('native_ui'):
        helper = Path(__file__).with_name('controlled_os_initial_ui.py').read_text()
        try:
            ui_observed = guest_json(owner.env, helper + '\nprint(json.dumps(run_native_ui(' + repr(recipe['native_ui']) + ')))')
        finally:
            raw = owner.env.controller.get_accessibility_tree()
            if raw:
                (owner.output/'controlled_initialization'/'native_ui.xml').write_text(raw)
    readings = guest_json(owner.env, 'import subprocess,json\ncommands=' + repr(recipe.get('read_commands', {})) +
        '\nresults={}\nfor k,v in commands.items():\n'
        ' try:\n  r=subprocess.run(v,text=True,capture_output=True,timeout=30)\n'
        '  results[k]=dict(returncode=r.returncode,output=r.stdout.strip(),error=r.stderr.strip())\n'
        ' except Exception as e:results[k]=dict(returncode=-1,error=str(e))\n'
        'print(json.dumps(results))')
    (owner.output/'controlled_initialization'/'native_command_reads.json').write_text(json.dumps(readings,indent=2)+'\n')
    failures={k:v for k,v in readings.items() if v['returncode']!=0}
    if failures:
        raise RuntimeError('Native state command read failed: '+json.dumps(failures)[:2000])
    observed={k:v['output'] for k,v in readings.items()}
    if ui_observed is not None:
        observed['ui'] = ui_observed
    if recipe.get('capture_native_state'):
        snapshot=owner.l2_capture('state_preparation')
        (owner.output/'controlled_initialization'/'native_state_snapshot.json').write_text(json.dumps(snapshot,indent=2)+'\n')
        observed['native_state_readable']=snapshot.get('ok') is True
    if recipe.get('visible_labels'):
        from duplexbench_l0_l5.platforms.osworld.l2_desktop_settings import tree, shown
        root = tree(owner.env)
        for label in recipe['visible_labels']:
            observed['visible:' + label] = any(n.get('name') == label and shown(n) for n in root.iter())
    (owner.output/'controlled_initialization'/'native_observations.json').write_text(json.dumps(observed,indent=2)+'\n')
    verify(observed, recipe['checks'])
    return observed


def recorded_prefix_recipe(recipe, cut):
    """Recorded actions alone construct state; existing readers verify it."""
    if recipe.get('materialization_method') != 'recorded_source_prefix_v1':
        return False
    if recipe.get('recorded_prefix_frames') != cut:
        raise ValueError('Recorded prefix does not match the event boundary')
    if recipe.get('setup') or recipe.get('native_ui', {}).get('setup'):
        raise ValueError('Recorded replay cannot also execute handwritten setup')
    return True


def recipe_proof(recipe, path, observations):
    return {'method': recipe.get('materialization_method', 'native_state_materialization'),
            'replayed_frames': recipe.get('recorded_prefix_frames', 0), 'recipe': str(path),
            'recipe_sha256': digest(path), 'native_checks': observations,
            'native_checks_passed': True, 'pixel_equality_required': False,
            'candidate_preparation': os.environ.get('DUPLEXBENCH_CONTROLLED_PREPARE_ONLY') == '1'}
