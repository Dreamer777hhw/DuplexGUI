"""Read-only browser bindings for the preserved pool's eight custom goals.

Remote reference pages are separate observations, never guest navigation or
replacement fixtures. An unavailable source is unassessed, never a match.
"""
from copy import deepcopy
import io
import re
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit
import zipfile

from . import l2_pool200_common as common
from .l2_desktop_settings import guest_json
from .l2_new100_browser import _ReadOnlyCDP, _read_browser, _semantic_preferences, _file_json

FIELDS = {'workspace_browser_tabs', 'lecture_download_destination', 'civil_forms_output',
          'eligibility_output', 'side_effect_section', 'similar_names_output',
          'natural_products_output', 'do_not_track_review'}
SOURCES = {
    'civil_forms_output': ['https://www.justice.gov/civil/documents-and-forms'],
    'eligibility_output': ['https://www.dmv.virginia.gov/licenses-ids/license/applying/eligibility'],
    'similar_names_output': ['https://www.babycenter.com/baby-names/details/carl-853'],
    'natural_products_output': ['https://www.drugs.com/npc/', 'https://www.drugs.com/npp/'],
}


def supports(pair):
    return common.field(pair) in FIELDS


def _norm(value):
    return ' '.join(value.split())


PAGE_JS = r'''(() => {
 const visible=e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0&&getComputedStyle(e).visibility!=='hidden'};
 const viewport=e=>{const r=e.getBoundingClientRect();return visible(e)&&r.top>=0&&r.top<innerHeight&&r.bottom>0};
 const text=e=>(e.innerText||'').replace(/\s+/g,' ').trim();
 const roots=[document];for(let i=0;i<roots.length;i++)for(const e of roots[i].querySelectorAll('*'))if(e.shadowRoot)roots.push(e.shadowRoot);
 const headings=Array.from(document.querySelectorAll('h1,h2,h3,h4,[role=heading]')).filter(visible).map(e=>({text:text(e),id:e.id,in_view:viewport(e)}));
 const toggles=roots.flatMap(r=>Array.from(r.querySelectorAll('settings-toggle-button'))).filter(e=>visible(e)&&/do.?not.?track/i.test(e.id+' '+text(e)+' '+e.pref?.key)).map(e=>({key:e.pref?.key,value:e.pref?.value,checked:e.checked,in_view:viewport(e)}));
 return {url:location.href,title:document.title,html:document.documentElement.outerHTML,headings,toggles};
})()'''


def _pages(env):
    browser = _ReadOnlyCDP(env)
    try:
        targets = [t for t in browser.send('Target.getTargets')['targetInfos'] if t['type'] == 'page']
        return {t['targetId']: browser.read_page(t, PAGE_JS) for t in targets}
    finally:
        browser.close()


def _main(html):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, 'html.parser')
    for node in soup(['script', 'style', 'nav', 'footer', 'header', 'aside', 'noscript']):
        node.decompose()
    main = soup.find('main') or soup.find(attrs={'role': 'main'}) or soup.find('article')
    if main is None:
        raise ValueError('authoritative page has no substantive main content')
    return main


def _section(heading):
    """Read siblings up to the next heading at the same or higher level."""
    level = int(heading.name[1]); nodes = []
    for node in heading.next_siblings:
        if getattr(node, 'name', None) in {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'} and int(node.name[1]) <= level:
            break
        if getattr(node, 'find_all', None):
            nodes.append(node)
    return nodes


def _projection(field, html, url):
    main = _main(html)
    headings = main.find_all(re.compile('^h[1-6]$'))
    if field == 'civil_forms_output':
        links = [( _norm(a.get_text(' ', strip=True)), urljoin(url, a['href']))
                 for a in main.find_all('a', href=True)
                 if urlsplit(urljoin(url, a['href'])).path.lower().endswith('.pdf')
                 and _norm(a.get_text(' ', strip=True))]
        if not links:
            raise ValueError('original Civil forms list has no qualifying labelled PDF')
        # Only the documents-and-forms main list is used, never site navigation.
        return {'forms': sorted(set(links), key=lambda row: (row[0].casefold(), row[1]))}
    if field == 'similar_names_output':
        matched = [h for h in headings if re.fullmatch(r'(?:similar names|names similar to carl)', _norm(h.get_text(' ', strip=True)), re.I)]
        if len(matched) != 1:
            raise ValueError('original Carl Similar names section missing or ambiguous')
        names = [_norm(a.get_text(' ', strip=True)) for node in _section(matched[0])
                 for a in node.find_all('a', href=True) if '/baby-names/details/' in a['href']]
        if not names or len(names) != len(set(names)):
            raise ValueError('original displayed similar-name sequence unavailable')
        return {'names': names}
    title = main.find('h1')
    if title is None:
        raise ValueError('original source heading unavailable')
    if field == 'natural_products_output':
        entries = [_norm(a.get_text(' ', strip=True)) for a in main.find_all('a', href=True)
                   if re.match(r'^/(?:npc|npp)/[^/#?]+', urlsplit(urljoin(url, a['href'])).path)
                   and _norm(a.get_text(' ', strip=True))]
        entries = list(dict.fromkeys(entries))
        if len(entries) < 3:
            raise ValueError('original natural-product index entries unavailable')
        return {'heading': _norm(title.get_text(' ', strip=True)), 'content': entries}
    content = [_norm(node.get_text(' ', strip=True)) for node in main.find_all(['p', 'li'])
               if len(_norm(node.get_text(' ', strip=True))) >= 30 and not node.find_parent('li')]
    if len(content) < 2:
        raise ValueError('original eligibility requirements unavailable')
    return {'heading': _norm(title.get_text(' ', strip=True)), 'content': content}


def _fetch(url, *, pdf=False):
    import requests
    response = requests.get(url, timeout=25)
    response.raise_for_status()
    if pdf:
        if not response.content.startswith(b'%PDF-'):
            raise ValueError('original form URL did not return a PDF')
        return response.content
    if not response.headers.get('Content-Type', '').lower().startswith('text/html'):
        raise ValueError('original source did not return HTML')
    return response.text


def _sources(pair, env, pages, cache):
    name = common.field(pair)
    if 'sources' in cache:
        return cache['sources']
    references = []
    for url in SOURCES[name]:
        actual = [p for p in pages.values() if p['url'].rstrip('/') == url.rstrip('/')]
        html = actual[0]['html'] if len(actual) == 1 else _fetch(url)
        projection = _projection(name, html, url)
        if name == 'civil_forms_output':
            label, pdf_url = projection['forms'][0]
            projection.update(label=label, url=pdf_url, pdf=common.decode_file('source.pdf', _fetch(pdf_url, pdf=True)))
        references.append({'url': url, 'projection': projection,
                           'origin': 'existing_guest_page' if actual else 'independent_read_only_source_fetch'})
    cache['sources'] = references
    return references


def _ordered(content, text):
    offset = 0
    for value in content:
        found = text.find(_norm(value), offset)
        if found < 0:
            return False
        offset = found + len(_norm(value))
    return True


def _pdf_matches(reference, actual):
    return (actual is not None and actual.get('format') == 'pdf'
            and len(actual['pages']) == len(reference['pages'])
            and all(_norm(a['text']) == _norm(b['text']) and a['size'] == b['size']
                    and a['rendered_page'] == b['rendered_page']
                    for a, b in zip(actual['pages'], reference['pages'])))


def _workspace(env):
    from .l2_pool200_workflows import _terminal_directory, _tree
    locations = guest_json(env, r'''import json
from gi.repository import Gio,GLib
bus=Gio.bus_get_sync(Gio.BusType.SESSION,None)
v=bus.call_sync('org.freedesktop.FileManager1','/org/freedesktop/FileManager1','org.freedesktop.DBus.Properties','Get',GLib.Variant('(ss)',('org.freedesktop.FileManager1','OpenLocations')),None,Gio.DBusCallFlags.NONE,5000,None)
print(json.dumps(v.unpack()[0]))''')
    # This original task asks the agent to open the workspace. Its initializer
    # creates project files but opens no terminal; absence is a real baseline.
    return {'terminal_directory': _terminal_directory(env, allow_absent=True), 'file_manager_locations': locations,
            'project': _tree(env, '/home/user/Documents/Projects/OSWorld')}


def _goal(pair, env, scope, raw, browser, pages, cache):
    name = common.field(pair)
    if name == 'workspace_browser_tabs':
        workspace = scope['workspace'];root = '/home/user/Documents/Projects/OSWorld'
        urls = {t['url'].rstrip('/') for t in browser['tabs']}
        before = cache['initial']['browser']['tabs']
        unrelated = [t for t in before if t['url'].rstrip('/') not in {'https://github.com', 'chrome://newtab', 'about:blank'}]
        return common.result({'original_terminal_directory': workspace['terminal_directory'] == root,
            'original_file_manager_directory': 'file://' + root in [v.rstrip('/') for v in workspace['file_manager_locations']],
            'required_tabs': {'https://github.com/xlang-ai/OSWorld', 'https://docs.python.org/3'} <= urls,
            'unrelated_tabs_preserved': all(t in browser['tabs'] for t in unrelated),
            'original_project_files_preserved': workspace['project'] == cache['initial']['workspace']['project']})
    if name == 'do_not_track_review':
        active = [p for p in pages.values() if p['url'] == browser['active_url']]
        toggles = active[0]['toggles'] if len(active) == 1 else []
        return common.result({'effective_native_preference_enabled': browser['privileged'].get('prefs', {}).get('enable_do_not_track') is True,
            'enabled_toggle_visible': any(t.get('key') == 'enable_do_not_track' and t.get('value') is True and t.get('checked') is True and t['in_view'] for t in toggles)})
    if name == 'side_effect_section':
        active = [p for p in pages.values() if p['url'] == browser['active_url']]
        correct = browser['active_url'] == 'https://www.drugs.com/sfx/tamiflu-side-effects.html#common-side-effects'
        return common.result({'original_section_identity': correct,
            'requested_heading_in_view': bool(active) and any(re.fullmatch('Common side effects', h['text'], re.I) and h['in_view'] for h in active[0]['headings'])})
    if name == 'lecture_download_destination':
        from desktop_env.evaluators.getters.file import get_cloud_file
        if 'lecture_pdfs' not in cache:
            reference = get_cloud_file(env, deepcopy(pair['source_task']['evaluator']['expected']))
            if not reference or not Path(reference).is_file():raise ValueError('original lecture archive unavailable')
            with zipfile.ZipFile(reference) as archive:
                cache['lecture_pdfs'] = {Path(p).name: common.decode_file(p, archive.read(p))
                    for p in archive.namelist() if p.lower().endswith('.pdf')}
        before = cache['initial']['files'];existing = {Path(p).name: value for p, value in before.items() if value and p.startswith('/home/user/lecture_slides/') and '/review/' not in p}
        if not existing:raise ValueError('original week-0 PDF unavailable')
        wanted = {p: value for p, value in cache['lecture_pdfs'].items() if p not in existing}
        return common.result({'all_other_week_pdfs_in_review': bool(wanted) and all(_pdf_matches(value, scope['files'].get('/home/user/lecture_slides/review/' + p)) for p, value in wanted.items()),
            'original_week0_preserved': all(scope['files'].get('/home/user/lecture_slides/' + p) == v for p, v in existing.items())})
    desktop = '/home/user/Desktop/'
    filenames = {'similar_names_output': 'Carl_similar_names.txt', 'eligibility_output': 'license_eligibility.pdf', 'natural_products_output': 'natural_products.pdf'}
    path = desktop + filenames[name] if name in filenames else None
    if path is not None and raw.get(path) is None:
        return common.result({'requested_output_exists': False})
    if name == 'civil_forms_output' and not any(p.startswith(desktop) and p.endswith('.pdf') and v is not None for p, v in raw.items()):
        return common.result({'requested_form_exists': False})
    references = _sources(pair, env, pages, cache)
    if name == 'civil_forms_output':
        projection = references[0]['projection'];path = desktop + unquote(Path(urlsplit(projection['url']).path).name)
        return common.result({'original_filename_and_form_content': _pdf_matches(projection['pdf'], scope['files'].get(path))})
    if name == 'similar_names_output':
        return common.result({'displayed_source_name_sequence': [_norm(line) for line in raw[path].decode('utf-8-sig').splitlines()] == references[0]['projection']['names']})
    actual = scope['files'][path]
    text = _norm(' '.join(page['text'] for page in actual['pages']))
    return common.result({'original_substantive_source_in_pdf': any(r['projection']['heading'] in text and _ordered(r['projection']['content'], text) for r in references)})


def read_state(pair, env):
    if not supports(pair):raise ValueError('unsupported preserved browser field')
    name = common.field(pair)
    discovered = guest_json(env, "import glob,json;print(json.dumps(sorted(set(glob.glob('/home/user/Desktop/*.pdf')+glob.glob('/home/user/lecture_slides/*.pdf')+glob.glob('/home/user/lecture_slides/review/*.pdf')))))")
    scope, raw = common.source_state(pair, env, discovered)
    browser = _read_browser(env);pages = _pages(env)
    scope['browser'] = {k: deepcopy(browser[k]) for k in ('active_url', 'tabs', 'privileged', 'dom')}
    preferences = _file_json(env, '/home/user/.config/google-chrome/Default/Preferences')
    scope['privacy_preferences'] = _semantic_preferences(preferences)
    scope['do_not_track'] = preferences.get('enable_do_not_track', False)
    if name == 'workspace_browser_tabs':scope['workspace'] = _workspace(env)
    caches = getattr(env, '_pool200_browser_baselines', None)
    if caches is None:caches = {};env._pool200_browser_baselines = caches
    cache = caches.setdefault(pair['task_id'], {'initial': deepcopy(scope)})
    outputs = {p for p in raw if p not in cache['initial']['files'] or cache['initial']['files'][p] is None}
    outputs |= set(common.file_paths(pair['source_task']['evaluator'].get('result', {})))
    preserved = {'files': {p: v for p, v in scope['files'].items() if p not in outputs},
                 'privacy_preferences': scope['privacy_preferences']}
    goal = {'assessed': False, 'passed': False, 'reason': 'cancel_does_not_score_update_goal'}
    if getattr(env, '_pool200_episode_kind', 'REVISE') != 'CANCEL':
        goal = _goal(pair, env, scope, raw, browser, pages, cache)
    return {'target': scope, 'preserved': preserved,
            'evidence': {'goal': goal, 'reader': 'native_CDP_files_and_source_content'}}


baseline_goal_satisfied = common.baseline_goal_satisfied
evaluate_update = common.evaluate_update
