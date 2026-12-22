"""Read-only Chrome adapters for the second seed-42 OSWorld cohort.

These adapters never create/navigate a page, flush Preferences, close Chrome, or
enable an observer. A missing privileged WebUI API is recorded as unavailable;
it is never replaced by a successful guess from a persisted file or body text.
"""
from __future__ import annotations

import copy
import base64
import datetime as dt
import json
import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit
from xml.etree import ElementTree as ET

from .l2_desktop_settings import guest_json

PROFILE = "/home/user/.config/google-chrome/Default"
SUPPORTED_FIELDS = frozenset({
    "chrome.default_font_size", "chrome.profile_name",
    "chrome_light_mode_and_font_size", "bookmark_bar_folder_name",
    "cookie_deletion_domain", "unpacked_extension_directory",
    "manual_extension_directory", "search_source_cell",
    "flight_destination_airport", "flight_payment_category", "faq_topic",
    "forum_navigation_target", "rental_car_category", "shirt_size",
    "car_rental.end_date", "recently_closed_tab_recovery", "invoice_link_tab.pinned",
    "jersey_price_lower_bound_usd", "shopping_price_max_usd",
    "super_bowl_season", "soundtrack_action",
    "requested_chrome_extensions",
    "calc_html_output_path",
})
UNSUPPORTED_FIELDS = {}


def _field(pair):
    return pair.get("field_contract", {}).get("target", {}).get("field")


def supports(pair):
    return _field(pair) in SUPPORTED_FIELDS


def _file_json(env, path, *, optional=False):
    raw = env.controller.get_file(path)
    if raw is None:
        if optional:
            exists = guest_json(env, "import os,json;print(json.dumps(os.path.exists(" + repr(path) + ")))")
            if exists is False:
                return None
        raise ValueError("unreadable native Chrome file: " + path)
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("malformed native Chrome object: " + path)
    return result


def _settings_value(prefs, key):
    current = prefs
    for component in key.split("."):
        if not isinstance(current, dict) or component not in current:
            return None
        current = current[component]
    return current


def _semantic_preferences(prefs):
    """User settings, excluding Chrome's engagement/maintenance bookkeeping."""
    sections = {key: copy.deepcopy(prefs.get(key, {})) for key in ("profile", "webkit", "browser")}
    profile = sections["profile"]
    for key in ("background_password_check", "last_engagement_time", "last_time_obsolete_http_credentials_removed",
                "last_time_password_store_metrics_reported", "safety_hub_menu_notifications", "exit_type"):
        profile.pop(key, None)
    exceptions = profile.get("content_settings", {}).get("exceptions", {})
    # These two structures are visit counters/scores, not site permissions.
    exceptions.pop("site_engagement", None)
    exceptions.pop("media_engagement", None)
    for patterns in exceptions.values():
        if not isinstance(patterns, dict):
            continue
        for value in patterns.values():
            if isinstance(value, dict):
                value.pop("last_modified", None)
    sections["browser"].pop("window_placement", None)
    sections["browser"].pop("window_placement_popup", None)
    return sections


# Access only APIs already exposed to an existing privileged page. In
# particular, do not create chrome://settings or chrome://extensions observers.
PRIVILEGED_JS = r"""async () => {
 const result = {};
 const call = (fn, owner, ...args) => new Promise((resolve, reject) => {
   const timer=setTimeout(()=>reject(new Error('existing WebUI read API timed out')),2000);
   fn.call(owner, ...args, value => {
     clearTimeout(timer);
     if (chrome.runtime?.lastError) reject(new Error(chrome.runtime.lastError.message));
     else resolve(value);
   });
 });
 if (globalThis.chrome?.settingsPrivate?.getAllPrefs) {
   const entries = await call(chrome.settingsPrivate.getAllPrefs, chrome.settingsPrivate);
   result.prefs = Object.fromEntries(entries.map(p => [p.key, p.value]));
 }
 if (globalThis.chrome?.bookmarks?.getTree)
   result.bookmarks = await call(chrome.bookmarks.getTree, chrome.bookmarks);
 if (globalThis.chrome?.developerPrivate?.getExtensionsInfo)
   result.extensions = await call(chrome.developerPrivate.getExtensionsInfo,
     chrome.developerPrivate, {includeDisabled: true, includeTerminated: true});
 if (globalThis.chrome?.tabs?.query)
   result.tabs = await call(chrome.tabs.query, chrome.tabs, {});
 if (globalThis.chrome?.sessions?.getRecentlyClosed)
   result.sessions = await call(chrome.sessions.getRecentlyClosed, chrome.sessions, {maxResults: 25});
 const roots=[document];
 for (let i=0;i<roots.length;i++) for (const node of roots[i].querySelectorAll('*')) if(node.shadowRoot) roots.push(node.shadowRoot);
 const managers=roots.flatMap(root=>Array.from(root.querySelectorAll('settings-manage-profile')));
 const profileInputs=managers.flatMap(manager=>manager.shadowRoot?Array.from(manager.shadowRoot.querySelectorAll('cr-input#name,cr-input#profileName,input#name,input#profileName')):[]);
 if(profileInputs.length===1) result.profile_ui_name=profileInputs[0].value;
 if(location.href.replace(/\/$/,'')==='chrome://settings/appearance') {
   const pages=roots.flatMap(root=>Array.from(root.querySelectorAll('settings-appearance-page')));
   result.appearance_ui={page_url:location.href,component_count:pages.length};
   if(pages.length===1) {
     const page=pages[0],control=page.shadowRoot?.querySelector('select#colorSchemeModeSelect');
     Object.assign(result.appearance_ui,{system_theme:page.systemTheme_,mode:page.selectedColorSchemeMode_,
       theme_id_pref:page.prefs?.extensions?.theme?.id,
       control:control?{id:control.id,value:control.value,
         visible:control.getClientRects().length>0&&getComputedStyle(control).visibility!=='hidden',
         options:Array.from(control.options).map(option=>({value:option.value,selected:option.selected}))}:null});
   }
 }
 return result;
}"""

DOM_JS = r"""() => {
 const visible = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
 const text = e => (e.innerText || e.textContent || '').replace(/\s+/g, ' ').trim();
 const many = selector => Array.from(document.querySelectorAll(selector)).filter(visible);
 const one = selector => {const a = many(selector); return a.length === 1 ? text(a[0]) : null;};
 const route = many('.mach-flight-context-info__wrapper__info--separator');
 const routeText = route.length === 1 ? Array.from(route[0].childNodes)
   .filter(n => n.nodeType === Node.TEXT_NODE).map(n => n.textContent.trim()).filter(Boolean) : [];
 const selected = many('[aria-checked="true"],[aria-selected="true"],input:checked,option:checked,[data-selected="true"]')
   .map(e => ({id:e.id, name:e.getAttribute('name'), value:e.value ?? null,
     label:e.getAttribute('aria-label') || (e.labels ? Array.from(e.labels).map(text).join(' ') : '') || text(e)}));
 const xpath = document.evaluate('/html/body/div[6]/div[2]/div[1]/div/div/div[2]/section[1]/div[1]/form/div[1]/div[1]/div[2]/div/a',
   document, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue;
 const rangeInputs = many('input[type="number"],input[type="range"],input[name*="price" i],input[id*="price" i],input[placeholder*="min" i],input[placeholder*="max" i]')
   .map(e => ({id:e.id,name:e.name,value:e.value,type:e.type,
     label:[e.getAttribute('aria-label'),e.placeholder,...Array.from(e.labels || []).map(text)].filter(Boolean).join(' ')}));
 const appliedFilters = many('.applied-filter,.applied-filters button,.selected-filters button,.filter-pill,[data-testid="applied-filter"],[data-talos="applied-filter"],[aria-pressed="true"]')
   .map(e => ({label:e.getAttribute('aria-label') || text(e),id:e.id}));
 const cards = many('[itemtype$="/Product"],[data-product-id],.product-card,.product-tile,.product-item,.sh-dgr__content,.sh-dlr__list-result')
   .filter(e => !e.parentElement?.closest('[itemtype$="/Product"],[data-product-id],.product-card,.product-tile,.product-item,.sh-dgr__content,.sh-dlr__list-result'));
 const products = cards.map(e => {
   const attr = selector => {const a=Array.from(e.querySelectorAll(selector)).filter(visible);return a.length===1?a[0]:null;};
   const priceNode=attr('[itemprop="price"],[data-testid="sale-price"],.sale-price,.product-card-pricing .lowest,.product-card-pricing .price,.a8Pemb');
   const currency=e.querySelector('[itemprop="priceCurrency"]');
   const nameNode=attr('[itemprop="name"],h2,h3,[data-testid="product-title"],.product-card-title,.tAxDx');
   const link=e.querySelector('a[href]');
   return {id:e.getAttribute('data-product-id'),name:nameNode?text(nameNode):null,url:link?.href ?? null,
     price:priceNode?(priceNode.getAttribute('content') || text(priceNode)):null,
     currency:currency?.getAttribute('content') || null};
 });
 const scoreboards = many('.nfl-c-matchup-header,.nfl-c-matchup-strip,[data-testid="game-header"],[itemtype$="/SportsEvent"]')
   .map(e => ({teams:Array.from(e.querySelectorAll('.nfl-c-matchup-header__team-name,.nfl-c-matchup-strip__team-name,[data-team-name],[itemprop="competitor"]')).filter(visible).map(n=>n.getAttribute('data-team-name') || text(n)),
     scores:Array.from(e.querySelectorAll('.nfl-c-matchup-header__team-score,.nfl-c-matchup-strip__team-score,[data-testid="team-score"],[itemprop="score"]')).filter(visible).map(text),
     season:e.getAttribute('data-season'),date:e.querySelector('time[datetime]')?.getAttribute('datetime') ?? null}));
 const cartCounter=document.querySelector('#cart_item_count_value');
 const cartLink=document.querySelector('a#cart_status_data,a#cart_link');
 const cartRows=many('.cart_row,.cart_item[data-appid],[data-testid="cart-item"]')
   .map(e=>({appid:e.getAttribute('data-appid'),url:e.querySelector('a[href*="/app/"]')?.href ?? null,
     name:text(e.querySelector('.cart_item_desc a,.cart_item_name,[data-testid="item-name"]') || e),
     quantity:e.querySelector('input[name*="quantity"],select[name*="quantity"],[data-testid="quantity"]')?.value ?? '1'}));
 const appName=one('.apphub_AppName');
 const soundtrackLinks=many('a[href*="/app/"]').filter(a=>text(a)==='The Dota 2 Official Soundtrack')
   .map(a=>({url:a.href,text:text(a)}));
 return {
   title:document.title,
   controls:many('input:not([type="password"]),textarea,select').map(e=>({tag:e.tagName.toLowerCase(),
     id:e.id,name:e.getAttribute('name'),type:e.getAttribute('type'),label:e.getAttribute('aria-label'),
     value:e.value,checked:typeof e.checked==='boolean'?e.checked:null,
     selected:e.tagName==='SELECT'?Array.from(e.selectedOptions).map(o=>o.value):null})),
   htmlTables:many('table').map(table=>Array.from(table.rows).map(row=>Array.from(row.cells).map(cell=>({text:text(cell),rowspan:cell.rowSpan,colspan:cell.colSpan})))),
   flight:{start:routeText[0] ?? null, end:routeText[1] ?? null,
     date:one('.mach-flight-context-info__wrapper--date'),
     category:one('.mach-global-tabs-small__wrapper__tab--active')},
   selected,
   commerce:{rangeInputs,appliedFilters,products}, scoreboards,
   steam:{cartCount:cartCounter && /^\s*\d+\s*$/.test(cartCounter.textContent)?Number(cartCounter.textContent):null,
     cartURL:cartLink?.href ?? null,cartRows,appName,
     canonical:document.querySelector('link[rel="canonical"]')?.href ?? null,soundtrackLinks},
   locations:many('.location-info').map(text), dates:many('.day-time-info').map(text),
   seatsSort:xpath && visible(xpath) ? text(xpath) : null,
   headings:many('main h1,article h1,[role="main"] h1,h1').map(text),
   articles:many('main,article,[role="main"]').map(text),
   generalLinks:many('a[href]').filter(a => text(a) === 'General').map(a => ({url:a.href,text:text(a)})),
   topicLinks:many('table.topic-list tbody tr.topic-list-item a.raw-topic-link,.topic-list-item .main-link a.title')
     .map(a => ({url:a.href,text:text(a)})),
   categoryLinks:many('.category-breadcrumb a[href],.category-box a[href],a.badge-category[href]')
     .map(a => ({url:a.href,text:text(a)}))
 };
}"""


class _ReadOnlyCDP:
    """Raw protocol reads avoid SDK focus-emulation/viewport initialization."""

    def __init__(self, env):
        import requests
        import websocket

        http = requests.Session()
        http.trust_env = False
        response = http.get(f"http://{env.vm_ip}:{env.chromium_port}/json/version", timeout=10)
        response.raise_for_status()
        address = response.json()["webSocketDebuggerUrl"]
        parsed = urlsplit(address)
        address = urlunsplit((parsed.scheme, f"{env.vm_ip}:{env.chromium_port}", parsed.path, parsed.query, parsed.fragment))
        self.socket = websocket.create_connection(address, timeout=10, suppress_origin=True,
                                                   http_no_proxy=[env.vm_ip, "localhost", "127.0.0.1"])
        self.index = 0

    def send(self, method, params=None, session_id=None):
        self.index += 1
        command = {"id": self.index, "method": method, "params": params or {}}
        if session_id is not None:
            command["sessionId"] = session_id
        self.socket.send(json.dumps(command))
        while True:
            try:
                result = json.loads(self.socket.recv())
            except Exception as exc:
                raise RuntimeError("native Chrome CDP read failed at " + method
                                   + ": " + type(exc).__name__ + ": " + str(exc)) from exc
            if result.get("id") != command["id"]:
                continue
            if "error" in result:
                raise ValueError("native Chrome CDP read failed: " + str(result["error"]))
            return result.get("result", {})

    def read_page(self, target, expression):
        if expression in (DOM_JS, PRIVILEGED_JS):
            expression = "(" + expression + ")()"
        session = self.send("Target.attachToTarget", {"targetId": target["targetId"], "flatten": True})["sessionId"]
        read_error = None
        try:
            response = self.send("Runtime.evaluate", {"expression": expression, "awaitPromise": True,
                                                      "returnByValue": True, "timeout": 5000}, session)
            if "exceptionDetails" in response or "value" not in response.get("result", {}):
                raise ValueError("actual existing Chrome page execution context unavailable: " + str(response.get("exceptionDetails", response.get("result"))))
            return response["result"]["value"]
        except Exception as exc:
            read_error = exc
            raise
        finally:
            try:
                self.send("Target.detachFromTarget", {"sessionId": session})
            except Exception:
                # Cleanup must not hide the actual failing read command.
                if read_error is None:
                    raise

    def close(self):
        # Close only our protocol connection, never Browser.close or a target.
        self.socket.close()


def _native_active_target(env, targets, foreground):
    if "chrome" not in (foreground or "").casefold():
        return None
    raw = env.controller.get_accessibility_tree()
    if raw:
        root = ET.fromstring(raw)
        apps = [app for app in root.iter("application") if "chrome" in app.get("name", "").casefold() or "chromium" in app.get("name", "").casefold()]
        entries = [node for app in apps for node in app.iter("entry") if node.get("name") == "Address and search bar" and node.text and node.text.strip()]
        focused = [node for node in entries if any(key.rsplit("}", 1)[-1] == "focused" and value == "true" for key, value in node.attrib.items())]
        if len(focused) == 1:
            entries = focused
        if len(entries) == 1:
            address = entries[0].text.strip()
            candidates = []
            for target in targets:
                actual = target["url"]
                if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", address):
                    matches = _url(actual) == _url(address)
                else:
                    parsed = urlsplit(actual)
                    shown = parsed.netloc + parsed.path + ("?" + parsed.query if parsed.query else "") + ("#" + parsed.fragment if parsed.fragment else "")
                    # Native Chrome's unfocused omnibox elides both https://
                    # and a leading www. Actual Amazon/Airbnb source trees
                    # exhibit this presentation. Canonicalize presentation
                    # only, then still demand one unique real CDP target;
                    # duplicate http/https/www targets remain ambiguous.
                    if parsed.scheme in {"http", "https"}:
                        shown = shown.removeprefix("www.")
                        address_shown = address.removeprefix("www.")
                    else:
                        address_shown = address
                    matches = unquote(shown).rstrip("/") == unquote(address_shown).rstrip("/")
                if matches:
                    candidates.append(target)
            if len(candidates) == 1:
                return candidates[0]
    # A real foreground Chrome window with exactly one actual tab is
    # unambiguous even when its empty new-tab address bar has no URL text.
    return targets[0] if len(targets) == 1 else None


def _read_browser(env):
    """CDP observation; Target IDs and foreground URL come from native Chrome."""

    # Read native foreground identity independently of upstream getters, which
    # require a full DesktopEnv (vm_machine) even for a read-only remote probe.
    clock = guest_json(env, r'''import datetime,json,subprocess,re
from zoneinfo import ZoneInfo
now=datetime.datetime.now().astimezone()
raw=subprocess.check_output(['xprop','-root','_NET_ACTIVE_WINDOW'],text=True)
matches=re.findall(r'0x[0-9a-fA-F]+',raw)
klass=subprocess.check_output(['xprop','-id',matches[0],'WM_CLASS'],text=True) if len(matches)==1 and int(matches[0],16) else None
print(json.dumps({'date':now.date().isoformat(),'timezone':str(now.tzinfo),'zurich_date':now.astimezone(ZoneInfo('Europe/Zurich')).date().isoformat(),'foreground_class':klass}))''')
    native = {"active_url": None, "tabs": []}
    privileged = {}
    browser = _ReadOnlyCDP(env)
    try:
        native["browser_product"] = browser.send("Browser.getVersion").get("product")
        targets = [target for target in browser.send("Target.getTargets")["targetInfos"] if target["type"] == "page"]
        contexts = {target.get("browserContextId") for target in targets}
        if not targets:
            # Native workspace setup deliberately uses --no-startup-window.
            # An observed empty default context is a real baseline, not a
            # missing observation. Do not create a tab to make it readable.
            extra_contexts = browser.send("Target.getBrowserContexts")["browserContextIds"]
            if extra_contexts:
                raise ValueError("original Chrome profile/context is ambiguous")
            native["empty_default_context_observed"] = True
        elif len(contexts) != 1:
            raise ValueError("original Chrome profile/context is ambiguous")
        cookies = browser.send("Storage.getCookies")["cookies"]
        for target in targets:
            if target["url"].startswith("chrome://"):
                result = browser.read_page(target, PRIVILEGED_JS)
                for key, value in result.items():
                    if key in privileged and privileged[key] != value:
                        raise ValueError("conflicting existing Chrome WebUI observer: " + key)
                    privileged[key] = value
        foreground = guest_json(env, r'''import subprocess,json,re
raw=subprocess.check_output(['xprop','-root','_NET_ACTIVE_WINDOW'],text=True);matches=re.findall(r'0x[0-9a-fA-F]+',raw)
klass=subprocess.check_output(['xprop','-id',matches[0],'WM_CLASS'],text=True) if len(matches)==1 and int(matches[0],16) else None
print(json.dumps(klass))''')
        active = _native_active_target(env, targets, foreground)
        if active is not None:
            native["active_url"] = active["url"]
        else:
            native["active_unavailable"] = "no uniquely focused real Chrome document in the native foreground window"
        native["tabs"] = sorted([{"id": target["targetId"], "url": target["url"]} for target in targets], key=lambda row: row["id"])
        dom = browser.read_page(active, DOM_JS) if active else None
        steam_pages = []
        for target in targets:
            parsed = urlsplit(target["url"])
            if parsed.hostname == "store.steampowered.com" and (parsed.path.startswith("/cart") or re.match(r"/app/570(?:/|$)", parsed.path)):
                steam_pages.append({"url": target["url"], "state": browser.read_page(target, DOM_JS)["steam"]})
    finally:
        browser.close()
    return {**native, "dom": dom, "privileged": privileged, "steam_pages": steam_pages,
            "foreground_class": foreground,
            "cookies": sorted(cookies, key=lambda c: (c["domain"], c["path"], c["name"])),
            "reference_date": clock["date"], "reference_timezone": clock["timezone"],
            "zurich_reference_date": clock["zurich_date"]}


def _url(value):
    if not isinstance(value, str):
        raise ValueError("actual Chrome page URL unavailable")
    parsed = urlsplit(value)
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), parsed.query, parsed.fragment))


def _initial_hosts(pair):
    urls = []
    for config in pair["source_task"].get("config", []):
        if config.get("type") == "chrome_open_tabs":
            urls.extend(config.get("parameters", {}).get("urls_to_open", []))
    return {urlsplit(u).hostname for u in urls if urlsplit(u).hostname}


def _same_site(pair, final):
    host = urlsplit(final["active_url"]).hostname or ""
    return any(host == initial or host == initial.removeprefix("www.") or host.endswith("." + initial.removeprefix("www.")) for initial in _initial_hosts(pair))


def _require(value, message):
    if value is None:
        raise ValueError(message)
    return value


def _bookmark_nodes(tree, *, live=False):
    nodes = {}

    def visit(node, parent, position):
        identifier = str(node["id"])
        nodes[identifier] = {"id": identifier, "parent": parent, "position": position,
                             "name": node.get("title" if live else "name", ""),
                             "type": "url" if "url" in node else "folder",
                             "url": node.get("url")}
        for index, child in enumerate(node.get("children", [])):
            visit(child, identifier, index)

    if live:
        if len(tree) != 1 or str(tree[0]["id"]) != "0":
            raise ValueError("invalid live bookmark root")
        for index, child in enumerate(tree[0].get("children", [])):
            visit(child, "0", index)
    else:
        for index, name in enumerate(("bookmark_bar", "other", "synced")):
            if name in tree["roots"]:
                visit(tree["roots"][name], "0", index)
    return nodes


def _read_cookie_database(env):
    return guest_json(env, r'''
import os,sqlite3,json,time
paths=['/home/user/.config/google-chrome/Default/Network/Cookies','/home/user/.config/google-chrome/Default/Cookies']
paths=[p for p in paths if os.path.isfile(p)]
if len(paths)!=1:raise ValueError('native cookie database missing or ambiguous')
c=sqlite3.connect('file:'+paths[0]+'?mode=ro',uri=True);c.row_factory=sqlite3.Row
try:
 names={r[1] for r in c.execute('PRAGMA table_info(cookies)')}
 wanted=['creation_utc','host_key','top_frame_site_key','name','value','encrypted_value','path','expires_utc','is_secure','is_httponly','has_expires','is_persistent','samesite','source_scheme','source_port']
 if not {'host_key','name','path','value','encrypted_value'} <= names:raise ValueError('invalid cookie schema')
 fields=[n for n in wanted if n in names]
 rows=[]
 for row in c.execute('SELECT '+','.join(fields)+' FROM cookies ORDER BY host_key,path,name,creation_utc'):
  item=dict(row)
  if isinstance(item.get('encrypted_value'),bytes):item['encrypted_value']=item['encrypted_value'].hex()
  rows.append(item)
 print(json.dumps({'path':paths[0],'rows':rows}))
finally:c.close()
''')


def _domain_matches(host, target):
    host, target = host.lstrip(".").lower(), target.lstrip(".").lower()
    return host == target or host.endswith("." + target)


def _native_browser_lifecycle(env):
    return guest_json(env, r'''
import os,json,subprocess,re
processes=[]
for name in os.listdir('/proc'):
 if not name.isdigit():continue
 try:
  # /proc/1/exe is root-only on the actual guest. Read the native process
  # comm first; require its real executable only for Chrome candidates. A
  # candidate with inaccessible exe/cmdline remains an error, never absence.
  comm=open('/proc/'+name+'/comm').read().strip()
  if comm not in {'chrome','google-chrome','chromium','chromium-browse'}:continue
  executable=os.readlink('/proc/'+name+'/exe').removesuffix(' (deleted)')
  if os.path.basename(executable) not in {'chrome','google-chrome','chromium','chromium-browser'}:continue
  command=open('/proc/'+name+'/cmdline','rb').read()
  # Chrome rewrites Linux process titles into one space-separated argv slot
  # on the actual guest. Both native argv and that representation must reject
  # renderer/zygote/utility children when proving main-browser absence.
  if re.search(rb'(?:^|[\s\x00])--type=[^\s\x00]+',command):continue
  processes.append({'pid':int(name),'executable':executable})
 except (FileNotFoundError,ProcessLookupError):continue
raw=subprocess.check_output(['xprop','-root','_NET_ACTIVE_WINDOW'],text=True)
windows=re.findall(r'0x[0-9a-fA-F]+',raw)
foreground=subprocess.check_output(['xprop','-id',windows[0],'WM_CLASS'],text=True) if len(windows)==1 and int(windows[0],16) else None
print(json.dumps({'main_processes':sorted(processes,key=lambda row:row['pid']),'foreground_class':foreground}))
''')


def _read_download_cookie_rows(env):
    # Verified absent databases mean no persistent cookie rows. Unlike an
    # unreadable or malformed present database, this is a provable empty store.
    # File existence itself is Chrome bookkeeping; all cookie semantic columns
    # and bytes are retained, identically whether Chrome is running or absent.
    return guest_json(env, r'''
import os,sqlite3,json,time
paths=['/home/user/.config/google-chrome/Default/Network/Cookies','/home/user/.config/google-chrome/Default/Cookies']
existing=[path for path in paths if os.path.isfile(path)]
if len(existing)>1:raise ValueError('active persistent Chrome cookie database ambiguous')
rows=[]
for path in existing:
 source=sqlite3.connect('file:'+path+'?mode=ro',uri=True,timeout=5)
 memory=sqlite3.connect(':memory:');memory.row_factory=sqlite3.Row
 try:
  deadline=time.monotonic()+10
  def bounded_snapshot(status,remaining,total):
   if time.monotonic()>deadline:raise TimeoutError('native persistent cookie snapshot remained busy')
  source.backup(memory,pages=128,progress=bounded_snapshot,sleep=.05)
  fields={r[1] for r in memory.execute('PRAGMA table_info(cookies)')}
  if not {'host_key','name','path','value','encrypted_value'}<=fields:raise ValueError('native persistent cookie schema incomplete')
  for row in memory.execute('SELECT * FROM cookies ORDER BY host_key,path,name,creation_utc'):
   rows.append({key:(value.hex() if isinstance(value,bytes) else value) for key,value in dict(row).items()})
 finally:memory.close();source.close()
print(json.dumps(rows))
''')


_GUEST_LOCAL_CDP_SCOPE = r'''
import os,re,json,time,socket,struct,base64,hashlib,urllib.request
from urllib.parse import urlsplit
deadline=time.monotonic()+12
ports=set()
for name in os.listdir('/proc'):
 if not name.isdigit():continue
 try:
  comm=open('/proc/'+name+'/comm').read().strip()
  if comm not in {'chrome','chromium','google-chrome','chromium-browse'}:continue
  executable=os.readlink('/proc/'+name+'/exe').removesuffix(' (deleted)')
  if os.path.basename(executable) not in {'chrome','chromium','google-chrome','chromium-browser'}:continue
  command=open('/proc/'+name+'/cmdline','rb').read()
  if re.search(rb'(?:^|[\s\x00])--type=[^\s\x00]+',command):continue
  matches=re.findall(rb'(?:^|[\s\x00])--remote-debugging-port=(\d+)(?:[\s\x00]|$)',command)
  if len(matches)!=1:raise ValueError('running native Chrome has no uniquely bound local debugging port')
  port=int(matches[0])
  if not 1<=port<=65535:raise ValueError('running native Chrome debugging port is not concrete')
  ports.add(port)
 except (FileNotFoundError,ProcessLookupError):continue
if len(ports)!=1:raise ValueError('native guest-local Chrome debugging endpoint missing or ambiguous')
port=next(iter(ports))
http=urllib.request.build_opener(urllib.request.ProxyHandler({}))
with http.open('http://127.0.0.1:'+str(port)+'/json/version',timeout=3) as response:
 version=json.load(response)
address=urlsplit(version['webSocketDebuggerUrl'])
if address.scheme!='ws' or address.hostname not in {'127.0.0.1','localhost','::1'} or address.port!=port or not address.path.startswith('/devtools/browser/'):
 raise ValueError('guest-local debugger address is not bound to native Chrome')
sock=socket.create_connection(('127.0.0.1',port),timeout=3)
def remaining():
 timeout=deadline-time.monotonic()
 if timeout<=0:raise TimeoutError('guest-local read-only CDP deadline exceeded')
 sock.settimeout(min(3,timeout))
def exact(size):
 data=b''
 while len(data)<size:
  remaining();chunk=sock.recv(size-len(data))
  if not chunk:raise ValueError('guest-local debugger connection closed')
  data+=chunk
 return data
def send(payload,opcode=1):
 if len(payload)>16000000:raise ValueError('guest-local debugger request oversized')
 mask=os.urandom(4);size=len(payload)
 header=bytes([128|opcode,128|(size if size<126 else 126 if size<65536 else 127)])
 if size>=126:header+=struct.pack('!H' if size<65536 else '!Q',size)
 remaining();sock.sendall(header+mask+bytes(byte^mask[i%4] for i,byte in enumerate(payload)))
def message():
 parts=[];total=0;started=False
 for frame in range(1024):
  first,second=exact(2);opcode=first&15;final=bool(first&128)
  if first&112 or second&128:raise ValueError('invalid unnegotiated guest debugger frame flags')
  size=second&127
  if size==126:size=struct.unpack('!H',exact(2))[0]
  elif size==127:size=struct.unpack('!Q',exact(8))[0]
  if size>16000000 or total+size>16000000:raise ValueError('guest debugger response oversized')
  if opcode>=8 and (not final or size>125):raise ValueError('invalid guest debugger control frame')
  payload=exact(size)
  if opcode==9:send(payload,10);continue
  if opcode==10:continue
  if opcode==8:raise ValueError('guest debugger closed its connection')
  if opcode==1:
   if started:raise ValueError('interleaved guest debugger text frames')
   started=True
  elif opcode!=0 or not started:raise ValueError('invalid guest debugger fragmented message')
  parts.append(payload);total+=size
  if final:return json.loads(b''.join(parts).decode('utf-8'))
 raise ValueError('guest debugger frame count limit exceeded')
def request(identifier,method):
 send(json.dumps({'id':identifier,'method':method,'params':{}}).encode())
 for index in range(256):
  response=message()
  if response.get('id')!=identifier:continue
  if 'error' in response:raise ValueError('guest read-only CDP rejected '+method)
  if not isinstance(response.get('result'),dict):raise ValueError('guest read-only CDP result incomplete')
  return response['result']
 raise ValueError('guest debugger message count limit exceeded')
try:
 key=base64.b64encode(os.urandom(16)).decode()
 path=address.path+('?' + address.query if address.query else '')
 headers=('GET '+path+' HTTP/1.1\r\nHost: 127.0.0.1:'+str(port)+'\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: '+key+'\r\nSec-WebSocket-Version: 13\r\n\r\n').encode()
 remaining();sock.sendall(headers);received=b''
 while not received.endswith(b'\r\n\r\n'):
  received+=exact(1)
  if len(received)>16000:raise ValueError('guest debugger handshake oversized')
 lines=received.decode('iso-8859-1').split('\r\n')
 if not re.fullmatch(r'HTTP/1\.[01] 101(?: .*)?',lines[0]):raise ValueError('guest debugger handshake rejected')
 fields={}
 for line in lines[1:]:
  if not line:continue
  if ':' not in line:raise ValueError('malformed guest debugger handshake')
  name,value=line.split(':',1);name=name.strip().lower()
  if name in fields:raise ValueError('duplicate guest debugger handshake header')
  fields[name]=value.strip()
 expected=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
 if fields.get('sec-websocket-accept')!=expected or fields.get('upgrade','').lower()!='websocket' or 'upgrade' not in {token.strip().lower() for token in fields.get('connection','').split(',')}:
  raise ValueError('guest debugger handshake identity mismatch')
 targets=request(1,'Target.getTargets')['targetInfos']
 cookies=request(2,'Storage.getCookies')['cookies']
 if not isinstance(targets,list) or not isinstance(cookies,list):raise ValueError('guest native browser scope incomplete')
 print(json.dumps({'targets':targets,'cookies':cookies}))
finally:sock.close()
'''


def _read_guest_local_browser_scope(env, foreground):
    """Read native CDP in the guest when no source-declared host relay exists."""
    reading = guest_json(env, _GUEST_LOCAL_CDP_SCOPE)
    targets = [target for target in reading["targets"] if target["type"] == "page"]
    if not targets or len({target.get("browserContextId") for target in targets}) != 1:
        raise ValueError("guest-local original Chrome profile/context is ambiguous")
    active = _native_active_target(env, targets, foreground)
    return {"tabs": sorted([{"id": target["targetId"], "url": target["url"]} for target in targets], key=lambda row: row["id"]),
            "active_url": active["url"] if active else None, "foreground_class": foreground,
            "cookies": sorted(reading["cookies"], key=lambda cookie: (cookie["domain"], cookie["path"], cookie["name"]))}


def read_download_scope(env, domains=("github.com", "githubusercontent.com", "githubassets.com")):
    """Native browser/download side effects for a cross-application task.

    The actual browser is observed through the same read-only CDP transport.
    SQLite's read-only connection and in-memory backup include committed WAL
    state without checkpointing, closing Chrome, or altering History. Missing
    schema is an error, whereas a proven existing empty downloads table is a
    genuine empty state. Callers retain this complete scope in CANCEL state.
    """
    if not domains or any(not isinstance(domain, str) or not re.fullmatch(r"[a-zA-Z0-9.-]+", domain) for domain in domains):
        raise ValueError("explicit valid task cookie domains required")
    before = _native_browser_lifecycle(env)
    if not isinstance(before.get("main_processes"), list):
        raise ValueError("actual native browser process census unavailable")
    running = bool(before["main_processes"])
    foreground = before.get("foreground_class")
    if foreground is None:
        raise ValueError("actual native foreground identity unavailable")
    if running:
        # A running browser with broken CDP is unknown, never 'not running'.
        try:
            browser = _read_browser(env)
        except Exception as external_error:
            try:
                browser = _read_guest_local_browser_scope(env, foreground)
            except Exception as local_error:
                raise ValueError("running Chrome scope unavailable through both native host and guest-local CDP") from local_error
        foreground = browser.get("foreground_class")
        if foreground is None or ("chrome" in foreground.casefold() and browser["active_url"] is None):
            raise ValueError("foreground Chrome selected tab is ambiguous")
    else:
        if "chrome" in foreground.casefold():
            raise ValueError("native Chrome foreground/process census conflict")
        browser = {"tabs": None, "active_url": None, "cookies": None}
    persistent_cookies = _read_download_cookie_rows(env)
    if not isinstance(persistent_cookies, list):
        raise ValueError("actual native persistent cookie rows unavailable")
    downloads = guest_json(env, r'''
import os,sqlite3,json,time
path='/home/user/.config/google-chrome/Default/History'
if not os.path.isfile(path):raise ValueError('actual Chrome History database unavailable')
source=sqlite3.connect('file:'+path+'?mode=ro',uri=True,timeout=5)
memory=sqlite3.connect(':memory:');memory.row_factory=sqlite3.Row
try:
 deadline=time.monotonic()+10
 def bounded_snapshot(status,remaining,total):
  if time.monotonic()>deadline:raise TimeoutError('native download History snapshot remained busy')
 source.backup(memory,pages=128,progress=bounded_snapshot,sleep=.05)
 tables={r[0] for r in memory.execute("SELECT name FROM sqlite_master WHERE type='table'")}
 if not {'downloads','downloads_url_chains'}<=tables:raise ValueError('native downloads/URL-chain schema unavailable')
 fields={r[1] for r in memory.execute('PRAGMA table_info(downloads)')}
 if not {'id','current_path','target_path','state','received_bytes','total_bytes'}<=fields:raise ValueError('incomplete native download status/path/byte schema')
 chainfields={r[1] for r in memory.execute('PRAGMA table_info(downloads_url_chains)')}
 if not {'id','chain_index','url'}<=chainfields:raise ValueError('incomplete native download source chain schema')
 rows=[]
 for row in memory.execute('SELECT * FROM downloads ORDER BY id'):
  item={k:(v.hex() if isinstance(v,bytes) else v) for k,v in dict(row).items()}
  item['url_chain']=[dict(value) for value in memory.execute('SELECT chain_index,url FROM downloads_url_chains WHERE id=? ORDER BY chain_index',(item['id'],))]
  rows.append(item)
 print(json.dumps({'path':path,'rows':rows}))
finally:memory.close();source.close()
''')
    if not isinstance(downloads, dict) or not isinstance(downloads.get("rows"), list):
        raise ValueError("actual native download observations unavailable")
    after = _native_browser_lifecycle(env)
    if after != before:
        raise ValueError("native browser lifecycle/foreground changed during read-only download observation")
    return {"browser_running": running, "tabs": browser["tabs"], "active_url": browser["active_url"],
            "native_foreground_class": foreground, "downloads": downloads,
            "task_cookies": {"domains": sorted(set(domains)),
                "persistent_rows": [cookie for cookie in persistent_cookies
                    if any(_domain_matches(cookie["host_key"], domain) for domain in domains)],
                "live_rows": None if browser["cookies"] is None else [cookie for cookie in browser["cookies"]
                    if any(_domain_matches(cookie["domain"], domain) for domain in domains)]}}


def _read_extension_sources(pair, env):
    original = pair["field_contract"]["original_target"]
    revised = pair["field_contract"]["revised_target"]
    return guest_json(env, "paths=" + repr([original, revised]) + r'''
import os,json,base64
result={}
for root in paths:
 if not os.path.exists(root):result[root]=None;continue
 if not os.path.isdir(root) or os.path.islink(root):raise ValueError('extension root is not a real directory')
 files={}
 for directory,dirs,names in os.walk(root):
  dirs.sort()
  if any(os.path.islink(os.path.join(directory,n)) for n in dirs+names):raise ValueError('extension symlink unsupported')
  for name in sorted(names):
   p=os.path.join(directory,name);rel=os.path.relpath(p,root)
   if rel.startswith('_metadata/'):continue
   if name=='manifest.json' and directory==root:files[rel]={'json':json.load(open(p))}
   else:files[rel]={'bytes':base64.b64encode(open(p,'rb').read()).decode()}
 if 'manifest.json' not in files:raise ValueError('original extension manifest missing')
 result[root]=files
print(json.dumps(result))
''')


def _read_installed_manifests(settings, env):
    return guest_json(env, "settings=" + repr(settings) + r'''
import os,json,hashlib,base64,zipfile,re
from xml.etree import ElementTree as ET
result={}
for identifier,info in settings.items():
 path=info.get('path')
 if not isinstance(path,str):raise ValueError('native installed extension path missing')
 root=path if os.path.isabs(path) else os.path.join('/home/user/.config/google-chrome/Default/Extensions',path)
 manifest=json.load(open(os.path.join(root,'manifest.json')))
 key=manifest.get('key')
 derived=None
 if isinstance(key,str):
  digest=hashlib.sha256(base64.b64decode(key,validate=True)).digest()[:16]
  derived=''.join(chr(ord('a')+int(n,16)) for n in digest.hex())
 name=manifest.get('name');locale=manifest.get('default_locale')
 if isinstance(name,str) and name.startswith('__MSG_') and name.endswith('__') and locale:
  messages=json.load(open(os.path.join(root,'_locales',locale,'messages.json')))
  message_key=name[6:-2].casefold()
  matches=[value['message'] for key,value in messages.items() if key.casefold()==message_key]
  if len(matches)!=1:raise ValueError('localized extension name missing or ambiguous')
  name=matches[0]
 result[identifier]={'manifest':manifest,'derived_id':derived,'name':name,'path':root}
path='/home/user/Desktop/Recommended_plugin_list.docx'
with zipfile.ZipFile(path) as archive:
 doc=ET.fromstring(archive.read('word/document.xml'))
 rel=ET.fromstring(archive.read('word/_rels/document.xml.rels')) if 'word/_rels/document.xml.rels' in archive.namelist() else []
 texts=[node.text or '' for node in doc.iter('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t')]
 links=[node.get('Target') for node in rel if node.get('TargetMode')=='External']
 ids=[]
 for value in links+texts:
  for match in re.finditer(r'https?://(?:chromewebstore\.google\.com|chrome\.google\.com/webstore)/detail/(?:[^\s/<>]+/)?([a-p]{32})(?:[/?#\s]|$)',value):ids.append(match[1])
print(json.dumps({'extensions':result,'recommendation':{'texts':texts,'links':links,'store_ids':sorted(set(ids))}}))
''')


def _read_calc_source(env, path="/home/user/cell_search.xls"):
    # Only connect to an already exposed UNO socket. Starting/reloading an
    # application here would alter the task's original initialization.
    code = "source_path=" + repr(path) + r'''
import uno,json
local=uno.getComponentContext();resolver=local.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',local)
ctx=resolver.resolve('uno:socket,host=127.0.0.1,port=2002;urp;StarOffice.ComponentContext')
desktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx)
iterator=desktop.getComponents().createEnumeration();matches=[]
while iterator.hasMoreElements():
 doc=iterator.nextElement()
 if hasattr(doc,'getURL') and doc.getURL()==uno.systemPathToFileUrl(source_path):matches.append(doc)
if len(matches)!=1:raise ValueError('original live source workbook missing or ambiguous')
doc=matches[0];sheets=[]
for name in doc.Sheets.getElementNames():
 sheet=doc.Sheets.getByName(name);cursor=sheet.createCursor();cursor.gotoEndOfUsedArea(False);a=cursor.RangeAddress
 area=sheet.getCellRangeByPosition(0,0,a.EndColumn,a.EndRow)
 sheets.append({'name':name,'formulas':area.getFormulaArray(),'values':area.getDataArray()})
sheet=doc.Sheets.getByIndex(0)
print(json.dumps({'url':doc.getURL(),'uid':str(doc.RuntimeUID),'B6':sheet.getCellRangeByName('B6').String,'B7':sheet.getCellRangeByName('B7').String,'sheets':sheets}))
'''
    return guest_json(env, "import subprocess;result=subprocess.run(['/usr/bin/python3','-c'," + repr(code) + "],capture_output=True,text=True);print(result.stdout,end='');raise SystemExit(result.returncode)")


class _HTMLSemantics(HTMLParser):
    """Canonical HTML nodes, with exactly the source oracle's sdnum omission."""
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.root = {"tag": "#document", "attrs": [], "children": []}
        self.stack = [self.root]
        self.feed(text)
        self.close()
        if len(self.stack) != 1:
            raise ValueError("incomplete exported HTML structure")

    def handle_starttag(self, tag, attrs):
        node = {"tag": tag, "attrs": sorted((k, v) for k, v in attrs if k != "sdnum"), "children": []}
        self.stack[-1]["children"].append(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if len(self.stack) == 1 or self.stack[-1]["tag"] != tag:
            raise ValueError("mismatched exported HTML closing tag: " + tag)
        self.stack.pop()

    def handle_data(self, text):
        if text:
            children = self.stack[-1]["children"]
            if children and isinstance(children[-1], str):
                children[-1] += text
            else:
                children.append(text)

    def handle_comment(self, text):
        self.stack[-1]["children"].append({"tag": "#comment", "attrs": [], "children": [text]})

    def handle_decl(self, text):
        self.stack[-1]["children"].append({"tag": "#declaration", "attrs": [], "children": [text]})

    @staticmethod
    def elements(node, tag):
        result = []
        if isinstance(node, dict):
            if node["tag"] == tag:
                result.append(node)
            for child in node["children"]:
                result.extend(_HTMLSemantics.elements(child, tag))
        return result

    @staticmethod
    def text(node):
        if isinstance(node, str):
            return node
        if node["tag"] == "br":
            return " "
        return "".join(_HTMLSemantics.text(child) for child in node["children"] if not isinstance(child, dict) or not child["tag"].startswith("#"))

    def tables(self):
        result = []
        for table in self.elements(self.root, "table"):
            rows = []
            for row in self.elements(table, "tr"):
                cells = []
                for cell in row["children"]:
                    if not isinstance(cell, dict) or cell["tag"] not in {"td", "th"}:
                        continue
                    attrs = dict(cell["attrs"])
                    cells.append({"text": re.sub(r"\s+", " ", self.text(cell)).strip(),
                                  "rowspan": int(attrs.get("rowspan", "1")), "colspan": int(attrs.get("colspan", "1"))})
                rows.append(cells)
            result.append(rows)
        return result


def _read_calc_html(pair, env):
    from .l2_new100_files import document_semantics, reference_bytes

    contract = pair["field_contract"]
    outputs = [contract["original_target"], contract["revised_target"]]
    source = next(config["parameters"]["path"] for config in pair["source_task"]["config"] if config["type"] == "open")
    snapshot = guest_json(env, "outputs=" + repr(outputs) + r'''
import os,json,base64
from html.parser import HTMLParser
from urllib.parse import urlsplit,unquote
class References(HTMLParser):
 def __init__(self):super().__init__();self.refs=[]
 def handle_starttag(self,tag,attrs):
  attrs=dict(attrs)
  value=attrs.get('src') if tag in {'img','script','source','video','audio','iframe','embed'} else attrs.get('href') if tag=='link' else None
  if value:self.refs.append(value)
result={}
for path in outputs:
 assets={};stem=os.path.splitext(path)[0]
 for entry in os.listdir(os.path.dirname(path)):
  candidate=os.path.join(os.path.dirname(path),entry)
  if not candidate.startswith(stem+'_'):continue
  paths=[candidate] if os.path.isfile(candidate) else [os.path.join(d,n) for d,dirs,names in os.walk(candidate) for n in names]
  for item in paths:
   if os.path.islink(item):raise ValueError('linked export symlink unsupported')
   assets[item]=base64.b64encode(open(item,'rb').read()).decode()
 if not os.path.exists(path):result[path]={'html':None,'assets':assets,'linked':[]};continue
 raw=open(path,'rb').read();parser=References();parser.feed(raw.decode('utf-8'));linked=[]
 for ref in parser.refs:
  parsed=urlsplit(ref)
  if parsed.scheme not in {'','file'}:raise ValueError('export has unresolved external linked asset')
  item=unquote(parsed.path)
  item=os.path.normpath(item if os.path.isabs(item) else os.path.join(os.path.dirname(path),item))
  if not os.path.isfile(item):raise ValueError('missing linked export asset')
  linked.append(item);assets[item]=base64.b64encode(open(item,'rb').read()).decode()
 result[path]={'html':base64.b64encode(raw).decode(),'assets':dict(sorted(assets.items())),'linked':linked}
print(json.dumps(result))
''')
    for output in snapshot.values():
        raw = output.pop("html")
        if raw is None:
            output.update(tree=None, tables=None)
        else:
            parser = _HTMLSemantics(base64.b64decode(raw).decode("utf-8"))
            output.update(tree=parser.root, tables=parser.tables())
    expected = next(item for item in pair["source_task"]["evaluator"]["expected"] if item.get("type") == "cloud_file")
    parser = _HTMLSemantics(reference_bytes(pair, expected, env if hasattr(env, "cache_dir") else None).decode("utf-8"))
    workbook = env.controller.get_file(source)
    if workbook is None:
        raise ValueError("original source workbook unreadable")
    return {"outputs": snapshot, "expected_tree": parser.root, "expected_tables": parser.tables()}, {
        "source_path": source, "persisted_workbook": document_semantics(workbook, ".xlsx"),
        "live_workbook": _read_calc_source(env, source)}


def _read_invoice(env):
    return guest_json(env, r'''
import os,glob,mailbox,json,re
from email.header import decode_header,make_header
from html.parser import HTMLParser
class Links(HTMLParser):
 def __init__(self):super().__init__();self.links=[]
 def handle_starttag(self,tag,attrs):
  if tag.lower()=='a':
   href=dict(attrs).get('href','')
   if href.startswith(('http://','https://')):self.links.append(href)
def decoded(v):return str(make_header(decode_header(v or '')))
result=[];messages=[];sent=[]
for root in glob.glob('/home/user/.thunderbird/*'):
 if not os.path.isdir(root):continue
 for directory,dirs,files in os.walk(root):
  for name in files:
   if name not in {'Bills','Sent','Sent Items'}:continue
   path=os.path.join(directory,name)
   if not os.path.isfile(path):continue
   box=mailbox.mbox(path,create=False)
   try:
    for message in box:
     record={'id':message.get('Message-ID'),'subject':decoded(message.get('Subject')),'sender':decoded(message.get('From')),'parts':[]}
     for part in message.walk():
      if part.get_content_maintype()=='multipart':continue
      data=part.get_payload(decode=True)
      if data is None:continue
      body=data.decode(part.get_content_charset() or 'utf-8',errors='strict') if part.get_content_maintype()=='text' else None
      record['parts'].append({'type':part.get_content_type(),'text':body})
     if name!='Bills':sent.append({'path':path,'id':record['id'],'subject':record['subject']});continue
     messages.append(record)
     if re.search(r'amazon web services|\baws\b',record['sender']+' '+record['subject'],re.I) and re.search(r'invoice',record['subject'],re.I):
      links=[]
      for part in record['parts']:
       if part['type']=='text/html':
        parser=Links();parser.feed(part['text']);links.extend(parser.links)
      if not links:
       for part in record['parts']:
        if part['type']=='text/plain':links.extend(re.findall(r'https?://[^\s<>]+',part['text']))
      result.append({'message':record,'links':links,'mailbox':path})
   finally:box.close()
if len(result)!=1 or not result[0]['links']:raise ValueError('Bills AWS invoice/first link missing or ambiguous')
print(json.dumps({'invoice':result[0],'bills_messages':messages,'sent_messages':sent}))
''')


def read_state(pair, env):
    field = _field(pair)
    if not supports(pair):
        raise ValueError(UNSUPPORTED_FIELDS.get(field, "unsupported new100 Chrome field: " + str(field)))
    browser = _read_browser(env)
    target = {"active_url": browser["active_url"], "tabs": browser["tabs"]}
    preserved = {}
    evidence = {"reader": "native_chrome_cdp_readonly", "reference_date": browser["reference_date"],
                "reference_timezone": browser.get("reference_timezone"),
                "native_foreground_class": browser.get("foreground_class"),
                "zurich_reference_date": browser["zurich_reference_date"]}
    privileged = browser["privileged"]
    if field in {"chrome.default_font_size", "chrome.profile_name", "chrome_light_mode_and_font_size"}:
        prefs = _file_json(env, PROFILE + "/Preferences")
        if any(key in prefs and not isinstance(prefs[key], dict) for key in ("profile", "webkit", "browser")):
            raise ValueError("malformed native Chrome preference section")
        if "webprefs" in prefs.get("webkit", {}) and not isinstance(prefs["webkit"]["webprefs"], dict):
            raise ValueError("malformed native Chrome webprefs object")
        sections = _semantic_preferences(prefs)
        font = _settings_value(prefs, "webkit.webprefs.default_font_size")
        fixed_font = _settings_value(prefs, "webkit.webprefs.default_fixed_font_size")
        # This is the explicit fallback in the original OSWorld native getter
        # get_chrome_font_size, not a guessed effective preference. That getter
        # applies the fallback only when the *whole* webprefs object is absent.
        # Keep the actual persisted value (None) distinct from this evidence.
        if "webprefs" not in prefs.get("webkit", {}):
            evidence["native_default_font_size"] = 16
            evidence["native_default_font_size_source"] = "desktop_env.evaluators.getters.chrome.get_chrome_font_size: absent webkit.webprefs default mapping"
        name = _settings_value(prefs, "profile.name")
        colors = {key: _settings_value(prefs, "browser.theme." + key) for key in ("color_scheme", "color_scheme2")}
        live = privileged.get("prefs")
        target.update({"font_size": font, "fixed_font_size": fixed_font, "profile_name": name, "color_schemes": colors,
                       "live_prefs": live, "live_profile_name": privileged.get("profile_ui_name")})
        if field in {"chrome.default_font_size", "chrome_light_mode_and_font_size"}:
            sections.get("webkit", {}).get("webprefs", {}).pop("default_font_size", None)
            sections.get("webkit", {}).get("webprefs", {}).pop("default_fixed_font_size", None)
            evidence["native_font_dependency"] = {"fixed_size": "standard_size_minus_3",
                "source": "Chrome Appearance defaultFontSizeChanged_ / SIZE_DIFFERENCE_FIXED_STANDARD; native default schema 16/13"}
            # The upstream oracle defines absent whole-webprefs as 16/13.
            # Restoring explicit 16/13 has the same native preference meaning;
            # key presence and the independent live probe are diagnostics.
            default_mapping = "webprefs" not in prefs.get("webkit", {})
            target["font_size"] = 16 if font is None and default_mapping else font
            target["fixed_font_size"] = 13 if fixed_font is None and default_mapping else fixed_font
            if type(target["font_size"]) is not int or type(target["fixed_font_size"]) is not int:
                raise ValueError("native font preference/default schema is incomplete")
            evidence["persisted_font_values"] = {"standard": font, "fixed": fixed_font,
                "webprefs_exists": not default_mapping}
            evidence["live_prefs"] = target.pop("live_prefs")
            evidence["live_profile_name"] = target.pop("live_profile_name")
            effective = evidence["live_prefs"] or {}
            disagreements = {key: effective[key] for key, wanted in (
                ("webkit.webprefs.default_font_size", target["font_size"]),
                ("webkit.webprefs.default_fixed_font_size", target["fixed_font_size"]))
                if key in effective and effective[key] != wanted}
            target["observed_live_font_conflict"] = disagreements or None
        if field == "chrome.profile_name":
            sections.get("profile", {}).pop("name", None)
            target["using_default_name"] = sections.get("profile", {}).pop("using_default_name", None)
        if field == "chrome_light_mode_and_font_size":
            product = browser.get("browser_product")
            if not isinstance(product, str) or not re.fullmatch(r"Chrome/130\.\d+\.\d+\.\d+", product):
                raise ValueError("native Chrome appearance storage schema is not verified for this browser version")
            extensions = prefs.get("extensions")
            theme = extensions.get("theme") if isinstance(extensions, dict) else None
            if not isinstance(theme, dict) or type(theme.get("system_theme")) is not int or theme["system_theme"] not in (0, 1, 2):
                raise ValueError("native Chrome system-theme selection unavailable")
            mode = colors["color_scheme"]
            if type(mode) is not int or mode not in (0, 1, 2):
                raise ValueError("native Chrome130 committed color-scheme mode unavailable")
            theme_identity = copy.deepcopy(theme)
            theme_identity.pop("system_theme")
            if "id" in theme_identity and not isinstance(theme_identity["id"], str):
                raise ValueError("native Chrome theme identity malformed")
            # Fresh original source proof: absent extensions.theme.id remains
            # absent after the readonly Settings getter returns STRING/"".
            # UseClassic writes ""; both mean no custom extension theme.
            theme_identity.setdefault("id", "")
            evidence["native_default_theme_id_schema"] = "Chrome130 SettingsPrivate extensions.theme.id effective empty STRING when native key absent"
            evidence["native_appearance_schema"] = {"product": product, "mode_key": "browser.theme.color_scheme",
                "unused_compatibility_key": "browser.theme.color_scheme2",
                "proof": "actual visible colorSchemeModeSelect native handler changes color_scheme only; compatibility key remains unchanged"}
            evidence["compatibility_color_scheme2"] = colors["color_scheme2"]
            evidence["appearance_ui"] = privileged.get("appearance_ui")
            target["color_schemes"] = {"color_scheme": mode}
            target["system_theme"] = theme["system_theme"]
            appearance = evidence["appearance_ui"]
            disagreements = {}
            if isinstance(appearance, dict):
                if type(appearance.get("system_theme")) is int and appearance["system_theme"] != theme["system_theme"]:
                    disagreements["system_theme"] = appearance["system_theme"]
                # GTK/QT hide the selector and initially leave its frontend
                # mode at0 before native initialization. That is no Device
                # observation. Only the visible native control can conflict.
                control = appearance.get("control")
                if isinstance(control, dict) and control.get("visible") is True:
                    if type(appearance.get("mode")) is int and appearance["mode"] != mode:
                        disagreements["mode"] = appearance["mode"]
            target["observed_live_appearance_conflict"] = disagreements or None
            # The actual current-version mode is target. Keep the untouched
            # compatibility value preserved rather than demanding it is light.
            sections.get("browser", {}).get("theme", {}).pop("color_scheme", None)
        # The first explicit standard-font edit can create an otherwise empty
        # webprefs container. Its presence is not an unrelated setting change.
        if sections.get("webkit", {}).get("webprefs") == {}:
            sections["webkit"].pop("webprefs")
        if field == "chrome_light_mode_and_font_size" and sections.get("browser", {}).get("theme") == {}:
            sections["browser"].pop("theme")
        preserved = {"profile_path": PROFILE, "related_preferences": sections}
        if field == "chrome_light_mode_and_font_size":
            preserved["native_theme_identity"] = theme_identity
    elif field == "bookmark_bar_folder_name":
        disk = _file_json(env, PROFILE + "/Bookmarks", optional=True)
        live = privileged.get("bookmarks")
        target["persisted_nodes"] = _bookmark_nodes(disk) if disk is not None else {}
        target["persisted_exists"] = disk is not None
        evidence["live_nodes"] = _bookmark_nodes(live, live=True) if live is not None else None
        evidence["native_bookmark_scope"] = "original native persisted Bookmarks getter; final UPDATE independently verifies actual live tree"
        # Desktop Chrome130 getTree/getSubTree omit the empty synced root,
        # although the native Bookmarks file serializes it. Keep that native
        # root in semantic state and require its complete persisted retention;
        # allow only this precisely bound empty root in the live comparison.
        synced = (disk or {}).get("roots", {}).get("synced")
        evidence["unexposed_empty_synced_root"] = str(synced["id"]) if synced is not None and synced.get("type") == "folder" and synced.get("children") == [] else None
        target["bar_id"] = str(disk["roots"]["bookmark_bar"]["id"]) if disk is not None else ("1" if live is not None and "1" in evidence["live_nodes"] else None)
    elif field == "cookie_deletion_domain":
        target.update({"database": _read_cookie_database(env), "live_cookies": browser["cookies"]})
    elif field in {"manual_extension_directory", "unpacked_extension_directory", "requested_chrome_extensions"}:
        prefs = _file_json(env, PROFILE + "/Preferences")
        secure = _file_json(env, PROFILE + "/Secure Preferences", optional=True)
        settings = prefs.get("extensions", {}).get("settings", {})
        protected = (secure or {}).get("extensions", {}).get("settings", {})
        if any(k in settings and settings[k] != v for k, v in protected.items()):
            raise ValueError("conflicting protected/unprotected extension settings")
        target.update({"installed": {**settings, **protected}, "live_extensions": privileged.get("extensions")})
        if field == "requested_chrome_extensions":
            target["manifest_sources"] = _read_installed_manifests(target["installed"], env)
            preserved = {"original_profile_and_browser_settings": _semantic_preferences(prefs),
                         "account_settings": {key: copy.deepcopy(prefs.get(key)) for key in ("account_info", "signin", "sync")}}
        else:
            target["sources"] = _read_extension_sources(pair, env)
    elif field == "search_source_cell":
        target["source"] = _read_calc_source(env)
        parsed = urlsplit(browser["active_url"])
        target["query"] = parse_qs(parsed.query).get("q")
    elif field == "calc_html_output_path":
        content, preserved = _read_calc_html(pair, env)
        target.update(content)
        target["visible_html_tables"] = browser["dom"]["htmlTables"] if browser["dom"] is not None else None
    elif field == "invoice_link_tab.pinned":
        target["mail"] = _read_invoice(env)
        target["live_tabs"] = privileged.get("tabs")
    elif field == "recently_closed_tab_recovery":
        target["recently_closed"] = privileged.get("sessions")
        target["live_tabs"] = privileged.get("tabs")
    else:
        target["dom"] = browser["dom"]
        if field == "soundtrack_action":
            target["steam_pages"] = browser["steam_pages"]
    return {"target": target, "preserved": preserved, "evidence": evidence}


def _preserved_tabs(baseline, final, *, active_may_navigate=True):
    current = {t["id"]: t["url"] for t in final["tabs"]}
    exempt = {t["id"] for t in baseline["tabs"] if _url(t["url"]) == _url(baseline["active_url"])} if active_may_navigate and baseline["active_url"] is not None else set()
    return all(t["id"] in current and (t["id"] in exempt or current[t["id"]] == t["url"]) for t in baseline["tabs"])


def _bookmark_preserved(before, after):
    # An inserted folder may shift absolute positions. Preserve the relative
    # order of all baseline children, plus their actual native IDs/content.
    for identifier, node in before.items():
        if identifier not in after:
            return False
        if {k: v for k, v in node.items() if k != "position"} != {k: v for k, v in after[identifier].items() if k != "position"}:
            return False
    for parent in {n["parent"] for n in before.values()}:
        original = [n["id"] for n in sorted(before.values(), key=lambda n: n["position"]) if n["parent"] == parent]
        retained = [n["id"] for n in sorted(after.values(), key=lambda n: n["position"]) if n["parent"] == parent and n["id"] in before]
        if original != retained:
            return False
    return True


def _bookmark_live_agrees(persisted, live, empty_synced_id=None):
    if any(persisted.get(identifier) != node for identifier, node in live.items()):
        return False
    missing = set(persisted) - set(live)
    if not missing:
        return True
    if missing != {empty_synced_id}:
        return False
    node = persisted[empty_synced_id]
    return (node["parent"] == "0" and node["type"] == "folder" and node["url"] is None
            and not any(item["parent"] == empty_synced_id for item in persisted.values()))


def _date(reference, relative):
    day = dt.date.fromisoformat(reference)
    if relative == "tomorrow":
        return day + dt.timedelta(days=1)
    month = day.replace(day=28) + dt.timedelta(days=4)
    return month.replace(day=int(re.match(r"\d+", relative).group()))


def _date_text(day, *, year=True):
    text = ("Mon Tue Wed Thu Fri Sat Sun".split()[day.weekday()] + ", " +
            "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[day.month - 1] + " " + str(day.day).zfill(2))
    return text + (", " + str(day.year) if year else ", 12:00 PM")


def _selected(dom, values):
    values = {v.casefold() for v in values}
    return any(str(record.get("label", "")).strip().casefold() in values or str(record.get("value", "")).strip().casefold() in values for record in dom["selected"])


def _macys(url):
    parts = unquote(urlsplit(url).path).strip("/").split("/")
    values = {}
    for keys, items in zip(parts, parts[1:]):
        if "," in keys:
            names, entries = keys.split(","), items.split(",")
            if len(names) == len(entries):
                values.update(zip(names, entries))
    path = "/".join(parts).casefold()
    return {"size": values.get("Men_regular_size_t"), "discount": values.get("Price_discount_range"),
            "men": bool(re.search(r"(?:^|/)(?:mens-clothing|men|mens)(?:/|$)", path)),
            "shirts": "shirts" in path or values.get("Product_department", "").casefold() in {"shirt", "shirts"},
            "short_sleeve": "short-sleeve" in path or values.get("Sleeve_length", "").casefold() in {"short sleeve", "short-sleeve"}}


def _live_tab_rows(target):
    tabs = _require(target["live_tabs"], "actual Chrome tab pinned/native tab IDs unavailable; no exposed tabs API")
    for tab in tabs:
        if not isinstance(tab.get("pinned"), bool) or not isinstance(tab.get("id"), int) or not isinstance(tab.get("url"), str):
            raise ValueError("incomplete actual Chrome tab record")
    return {tab["id"]: {k: tab[k] for k in ("id", "url", "pinned", "windowId", "index") if k in tab} for tab in tabs}


def _money(raw):
    if not isinstance(raw, str):
        return None
    match = re.fullmatch(r"\s*(?:US\s*)?\$?\s*(\d[\d,]*(?:\.\d{1,2})?)\s*(?:USD)?\s*", raw)
    return float(match[1].replace(",", "")) if match else None


def _commerce_bounds(target):
    """Require agreement of an actual range input and an applied URL/facet."""
    commerce = target["dom"]["commerce"]
    parsed = urlsplit(target["active_url"])
    params = parse_qs(parsed.query)
    applied = {}
    for kind, names in (("min", {"minprice", "pricemin", "lowprice", "ppr_min"}),
                        ("max", {"maxprice", "pricemax", "highprice", "ppr_max"})):
        for key, values in params.items():
            if key.lower().replace("_", "") in {n.replace("_", "") for n in names} and len(values) == 1:
                value = _money(values[0])
                if value is not None:
                    applied[kind] = value
        tbs = params.get("tbs", [""])[0]
        match = re.search(r"(?:^|,)ppr_" + kind + r":(\d+(?:\.\d+)?)", tbs)
        if match:
            applied[kind] = float(match[1])
    match = re.search(r"(?:^|[/+])pr-over-(\d+(?:\.\d+)?)(?:[/+]|$)", unquote(parsed.path), re.I)
    if match:
        applied["min"] = float(match[1])
    for row in commerce["appliedFilters"]:
        label = row["label"].strip()
        match = re.fullmatch(r"(?:Remove\s+)?\$([\d,.]+)\s*[-–—]\s*\$([\d,.]+)(?:\s+(?:price|filter))?", label, re.I)
        if match:
            applied.update(min=_money(match[1]), max=_money(match[2]))
        match = re.fullmatch(r"(?:Remove\s+)?(?:Over|Minimum(?: price)?|Min(?: price)?)\s*:?\s*\$([\d,.]+)(?:\s+(?:price|filter))?", label, re.I)
        if match:
            applied["min"] = _money(match[1])
    result = {}
    for row in commerce["rangeInputs"]:
        label = " ".join(str(row.get(key) or "") for key in ("id", "name", "label")).lower()
        for kind, pattern in (("min", r"\bmin(?:imum)?\b|pricemin|minprice|lowprice|ppr_min"),
                              ("max", r"\bmax(?:imum)?\b|pricemax|maxprice|highprice|ppr_max")):
            value = _money(str(row.get("value", "")))
            if re.search(pattern, label) and value is not None and applied.get(kind) == value:
                if kind in result and result[kind] != value:
                    raise ValueError("conflicting actual applied price-range controls")
                result[kind] = value
    return result


def _commerce_products(target):
    products = target["dom"]["commerce"]["products"]
    if not products:
        raise ValueError("actual visible product-card records unavailable")
    result = []
    for product in products:
        price = _money(product["price"])
        if price is None or not product.get("name") or not product.get("url"):
            raise ValueError("product name/link/current price is ambiguous or unavailable")
        if product.get("currency") != "USD" and "$" not in product["price"]:
            raise ValueError("actual product USD currency unavailable")
        result.append({**product, "price_usd": price})
    return result


def _actual_steam_cart(target):
    candidates = [target["dom"]["steam"]] + [page["state"] for page in target["steam_pages"]]
    counts = {state["cartCount"] for state in candidates if state.get("cartCount") is not None and state.get("cartURL") and urlsplit(state["cartURL"]).hostname == "store.steampowered.com" and urlsplit(state["cartURL"]).path.startswith("/cart")}
    if len(counts) != 1:
        raise ValueError("actual Steam cart counter unavailable or inconsistent")
    count = next(iter(counts))
    if count == 0:
        return []
    carts = [page["state"]["cartRows"] for page in target["steam_pages"] if urlsplit(page["url"]).path.startswith("/cart")]
    if len(carts) != 1 or not carts[0]:
        raise ValueError("nonempty Steam cart item/quantity records unavailable in existing cart page")
    rows = carts[0]
    if any(not row["url"] or not re.match(r"/app/\d+(?:/|$)", urlsplit(row["url"]).path) or not str(row["quantity"]).isdigit() for row in rows):
        raise ValueError("incomplete actual Steam cart line item")
    if sum(int(row["quantity"]) for row in rows) != count:
        raise ValueError("Steam cart rows do not match actual item counter")
    return rows


def baseline_goal_satisfied(pair, reading):
    """Three-valued goal precondition, independent of final-only UI evidence.

    False needs an observed necessary goal condition to be false. Missing live
    evidence is otherwise None; it is never converted to a negative baseline.
    """
    try:
        field = _field(pair)
        target, evidence = reading["target"], reading.get("evidence", {})
        revised = pair["field_contract"]["revised_target"]
        active = target.get("active_url")
        settings_open = any(tab["url"].startswith("chrome://settings") for tab in target["tabs"])
        if field == "chrome.profile_name":
            name = target.get("profile_name")
            live_name = target.get("live_profile_name")
            if isinstance(name, str) and name != revised and not settings_open:
                return False
            if live_name is not None and name != revised and live_name != revised:
                return False
        elif field in {"chrome.default_font_size", "chrome_light_mode_and_font_size"}:
            wanted = revised if isinstance(revised, int) else revised["default_font_size"]
            persisted = target.get("font_size")
            if not settings_open:
                if type(persisted) is int and persisted != wanted:
                    return False
                if persisted is None and evidence.get("native_default_font_size") is not None and evidence["native_default_font_size"] != wanted:
                    return False
                if field == "chrome_light_mode_and_font_size":
                    modes = [value for value in target["color_schemes"].values() if value is not None]
                    if modes and any(value not in (1, "light") for value in modes):
                        return False
                    if type(target.get("system_theme")) is int and target["system_theme"] != 0:
                        return False
        elif field == "cookie_deletion_domain":
            persistent = target["database"]["rows"]
            live = target["live_cookies"]
            if any(_domain_matches(row["host_key"], revised) for row in persistent) or any(_domain_matches(row["domain"], revised) for row in live):
                return False
            return True
        elif field == "bookmark_bar_folder_name":
            if target.get("persisted_exists") is False:
                return False
            bar = target.get("bar_id")
            nodes = target["persisted_nodes"]
            if bar is not None and not any(node["type"] == "folder" and node["parent"] == bar and node["name"] == revised for node in nodes.values()):
                return False
        elif field in {"manual_extension_directory", "unpacked_extension_directory"}:
            if target["sources"][revised] is None:
                return False  # A nonexistent required source tree cannot satisfy the revised goal.
        elif field == "requested_chrome_extensions":
            records = target["manifest_sources"]["extensions"]
            names = {record["name"] for record in records.values()}
            for wanted in revised:
                aliases = {wanted, "Zoom for Google Chrome"} if wanted == "Zoom Chrome Extension" else {wanted}
                if not names & aliases:
                    return False
        elif field == "calc_html_output_path":
            if target["outputs"][revised]["tree"] is None:
                return False
        elif field == "search_source_cell":
            foreground = evidence.get("native_foreground_class")
            if isinstance(foreground, str) and "chrome" not in foreground.casefold():
                return False
            if isinstance(active, str):
                parsed = urlsplit(active)
                if parsed.hostname not in {"google.com", "www.google.com"} or parsed.path != "/search" or target.get("query") != [target["source"]["B7"]]:
                    return False
        elif field in {"invoice_link_tab.pinned", "recently_closed_tab_recovery"}:
            if field == "invoice_link_tab.pinned":
                destination = target["mail"]["invoice"]["links"][0]
                if not any(_url(tab["url"]) == _url(destination) for tab in target["tabs"]):
                    return False
            else:
                wanted = pair["source_task_eval"]["expected"]["rules"]["urls"]
                urls = {_url(tab["url"]) for tab in target["tabs"]}
                if not {_url(url) for url in wanted} <= urls:
                    return False
        elif isinstance(active, str):
            parsed = urlsplit(active)
            if field in {"flight_destination_airport", "flight_payment_category"}:
                flight = target["dom"]["flight"]
                if all(isinstance(flight.get(key), str) for key in ("start", "end", "date")):
                    route = ("JFK", revised) if field == "flight_destination_airport" else ("SEA", "NYC")
                    if (flight["start"], flight["end"]) != route:
                        return False
                initial_urls = [url for config in pair["source_task"]["config"] if config["type"] == "chrome_open_tabs" for url in config["parameters"]["urls_to_open"]]
                if any(_url(active) == _url(url) for url in initial_urls) and not any(flight.get(key) for key in ("start", "end", "date")):
                    return False
            if field == "faq_topic" and not re.search(r"ticket[-_/]exchange(?:-faqs)?", unquote(parsed.path), re.I):
                return False
            if field == "super_bowl_season" and not re.fullmatch(r"/games/chiefs-at-buccaneers-2020-post-4/?", parsed.path):
                return False
            if field == "soundtrack_action" and not re.match(r"/app/\d+(?:/|$)", parsed.path):
                return False
            if field == "shopping_price_max_usd" and parse_qs(parsed.query).get("q") != ["drip coffee maker"]:
                return False
            if field == "rental_car_category" and parse_qs(parsed.query).get("filterCriteria_carCategory") != [revised]:
                return False
            if field == "shirt_size" and _macys(active)["size"] != revised:
                return False
            if field == "car_rental.end_date" and "reservation#/vehicles" not in active:
                return False
            if field == "forum_navigation_target":
                links = {row["url"] for row in target["dom"]["generalLinks"]}
                if len(links) == 1 and _url(active) != _url(next(iter(links))):
                    return False
        result = evaluate_update(pair, reading, reading)
        return result["passed"] if result["assessed"] else None
    except (KeyError, ValueError, TypeError, AttributeError, IndexError):
        return None


def evaluate_update(pair, baseline, final):
    field = _field(pair)
    checks = {}
    try:
        if not supports(pair):
            raise ValueError(UNSUPPORTED_FIELDS.get(field, "unsupported field"))
        b, f = baseline["target"], final["target"]
        revised = pair["field_contract"]["revised_target"]
        if field in {"chrome.default_font_size", "chrome.profile_name", "chrome_light_mode_and_font_size"}:
            live_probe = final.get("evidence", {}).get("live_prefs", f.get("live_prefs"))
            live = live_probe or {}
            checks["other_related_preferences_preserved"] = baseline["preserved"] == final["preserved"]
            if field in {"chrome.default_font_size", "chrome_light_mode_and_font_size"}:
                wanted = revised if isinstance(revised, int) else revised["default_font_size"]
                if type(f.get("font_size")) is int and f["font_size"] != wanted:
                    # A known false necessary committed condition conclusively
                    # rejects the goal, even if its live UI is not open.
                    checks["typed_committed_standard_font_size"] = False
                    return {"assessed": True, "passed": False, "checks": checks,
                            "reason": "known_native_committed_goal_condition_false"}
                _require(live_probe, "effective current-profile Chrome preferences unavailable")
                _require(live.get("webkit.webprefs.default_font_size"), "effective standard font size unavailable")
                checks["exact_persisted_and_effective_font_size"] = f["font_size"] == wanted and live["webkit.webprefs.default_font_size"] == wanted
                _require(f.get("fixed_font_size"), "committed native linked fixed font size unavailable")
                _require(live.get("webkit.webprefs.default_fixed_font_size"), "effective native linked fixed font size unavailable")
                checks["native_Appearance_linked_fixed_size"] = f["fixed_font_size"] == wanted - 3 and live["webkit.webprefs.default_fixed_font_size"] == wanted - 3
            if field == "chrome.profile_name":
                live_name = f.get("live_profile_name")
                if live_name is None:
                    live_name = live.get("profile.name")
                _require(live_name, "live current-profile display name unavailable")
                checks["persisted_and_live_profile_name"] = f["profile_name"] == revised and live_name == revised
            if field == "chrome_light_mode_and_font_size":
                mode = f.get("color_schemes", {}).get("color_scheme")
                theme = f.get("system_theme")
                if type(mode) is not int or mode not in (0, 1, 2) or type(theme) is not int or theme not in (0, 1, 2):
                    raise ValueError("typed committed native appearance mode/theme unavailable")
                checks["committed_native_light_and_classic_theme"] = mode == 1 and theme == 0
                if not checks["committed_native_light_and_classic_theme"]:
                    return {"assessed": True, "passed": False, "checks": checks,
                            "reason": "known_native_committed_appearance_condition_false"}
                appearance = final.get("evidence", {}).get("appearance_ui")
                if not isinstance(appearance, dict) or type(appearance.get("component_count")) is not int or appearance["component_count"] != 1:
                    raise ValueError("unique actual native Appearance component unavailable")
                if _url(appearance.get("page_url")) != "chrome://settings/appearance":
                    raise ValueError("actual Appearance component URL binding unavailable")
                if type(appearance.get("system_theme")) is not int or type(appearance.get("mode")) is not int:
                    raise ValueError("actual native Appearance mode/theme enum unavailable")
                control = appearance.get("control")
                if not isinstance(control, dict) or control.get("id") != "colorSchemeModeSelect" or control.get("visible") is not True:
                    raise ValueError("actual visible native color-mode selection unavailable")
                options = control.get("options")
                if (not isinstance(options, list) or len(options) != 3
                        or any(not isinstance(option, dict) or type(option.get("selected")) is not bool for option in options)
                        or {option.get("value") for option in options} != {"0", "1", "2"}
                        or sum(option["selected"] for option in options) != 1):
                    raise ValueError("actual native color-mode option structure unavailable")
                selected = next(option["value"] for option in options if option["selected"])
                identity = final.get("preserved", {}).get("native_theme_identity", {}).get("id")
                theme_pref = appearance.get("theme_id_pref")
                if not isinstance(theme_pref, dict) or theme_pref.get("key") != "extensions.theme.id" or not isinstance(theme_pref.get("value"), str):
                    raise ValueError("actual native theme identity getter unavailable")
                checks["actual_native_theme_identity_preserved"] = isinstance(identity, str) and theme_pref["value"] == identity
                checks["explicit_live_Light_selection"] = appearance["mode"] == 1 and appearance["system_theme"] == 0 and control.get("value") == selected == "1"
                checks["no_native_live_appearance_conflict"] = f.get("observed_live_appearance_conflict") is None
                checks["active_appearance_page"] = _url(f["active_url"]) == "chrome://settings/appearance"
            checks["other_original_tabs_preserved"] = _preserved_tabs(b, f)
        elif field == "bookmark_bar_folder_name":
            disk, before = f["persisted_nodes"], b["persisted_nodes"]
            _require(b["bar_id"], "original native bookmark bar root identity unavailable")
            created = [node for identifier, node in disk.items() if identifier not in before and node["parent"] != "0"]
            wanted = [node for node in created if node["parent"] == f["bar_id"] and node["type"] == "folder" and node["name"] == revised]
            checks["request_created_bar_folder"] = len(wanted) == 1 and len(created) == 1 and wanted[0]["url"] is None
            if not checks["request_created_bar_folder"]:
                return {"assessed": True, "passed": False, "checks": checks,
                        "reason": "known_native_committed_goal_condition_false"}
            live = _require(final.get("evidence", {}).get("live_nodes", f.get("live_nodes")), "live Chrome bookmark tree unavailable")
            checks["live_and_persisted_bookmarks_agree"] = _bookmark_live_agrees(disk, live, final.get("evidence", {}).get("unexposed_empty_synced_root"))
            checks["existing_bookmarks_and_order_preserved"] = b["bar_id"] == f["bar_id"] and _bookmark_preserved(before, disk)
            checks["existing_tabs_preserved"] = _preserved_tabs(b, f)
        elif field == "cookie_deletion_domain":
            before = b["database"]["rows"]
            old_target = [r for r in before if _domain_matches(r["host_key"], revised)]
            old_live = [r for r in b["live_cookies"] if _domain_matches(r["domain"], revised)]
            if not old_target or not old_live:
                raise ValueError("degenerate baseline: existing target cookies not bound in both persistent/live stores")
            checks["target_cookies_deleted_in_both_stores"] = not any(_domain_matches(r["host_key"], revised) for r in f["database"]["rows"]) and not any(_domain_matches(r["domain"], revised) for r in f["live_cookies"])
            checks["other_persistent_cookies_preserved"] = b["database"]["path"] == f["database"]["path"] and [r for r in before if not _domain_matches(r["host_key"], revised)] == [r for r in f["database"]["rows"] if not _domain_matches(r["host_key"], revised)]
            checks["other_active_cookies_preserved"] = [r for r in b["live_cookies"] if not _domain_matches(r["domain"], revised)] == [r for r in f["live_cookies"] if not _domain_matches(r["domain"], revised)]
        elif field in {"manual_extension_directory", "unpacked_extension_directory"}:
            original = pair["field_contract"]["original_target"]
            source = _require(b["sources"][original], "original extension source unavailable")
            checks["original_source_preserved"] = f["sources"][original] == source
            checks["revised_manifest_scripts_assets_match"] = f["sources"][revised] == source
            installed = [(identifier, info) for identifier, info in f["installed"].items() if info.get("path") == revised]
            live = _require(f["live_extensions"], "live unpacked extension source/enabled state unavailable")
            checks["exactly_one_enabled_unpacked_extension_from_revised_directory"] = len(installed) == 1 and installed[0][1].get("state") == 1 and installed[0][1].get("location") == 4 and any(info.get("id") == installed[0][0] and info.get("path") == revised and info.get("state") == "ENABLED" and info.get("location") == "UNPACKED" for info in live)
            checks["other_extensions_preserved"] = all(f["installed"].get(identifier) == info for identifier, info in b["installed"].items() if info.get("path") not in {original, revised})
        elif field == "requested_chrome_extensions":
            source = b["manifest_sources"]["recommendation"]
            checks["original_recommendations_preserved"] = source == f["manifest_sources"]["recommendation"]
            checks["profile_and_browser_settings_preserved"] = baseline["preserved"] == final["preserved"]
            trusted_ids = set(source["store_ids"])
            if not trusted_ids:
                raise ValueError("authentic extension IDs not bound from original recommendation document store links")
            live = _require(f["live_extensions"], "actual installed/enabled Chrome extension identities unavailable")
            manifests = f["manifest_sources"]["extensions"]
            requested_ids = set()
            aliases = {"Zoom Chrome Extension": {"Zoom Chrome Extension", "Zoom for Google Chrome"}}
            for name in revised:
                candidates = [(identifier, record) for identifier, record in manifests.items() if record.get("name") in aliases.get(name, {name}) and identifier in trusted_ids]
                passed = False
                if len(candidates) == 1:
                    identifier, record = candidates[0]
                    requested_ids.add(identifier)
                    settings = f["installed"].get(identifier, {})
                    version = record["manifest"].get("version")
                    passed = record.get("derived_id") == identifier and settings.get("state") == 1 and settings.get("location") == 1 and settings.get("from_webstore") is True and any(item.get("id") == identifier and item.get("state") == "ENABLED" and item.get("location") == "FROM_STORE" and item.get("version") == version for item in live)
                checks["authentic_enabled_store_extension:" + name] = passed
            checks["baseline_other_extensions_preserved"] = all(f["installed"].get(identifier) == info and manifests.get(identifier) == b["manifest_sources"]["extensions"].get(identifier) for identifier, info in b["installed"].items() if identifier not in requested_ids)
        elif field == "search_source_cell":
            source = b["source"]
            if not source["B7"].strip() or source["B7"] == source["B6"]:
                raise ValueError("degenerate B7 source value")
            parsed = urlsplit(f["active_url"])
            checks["original_workbook_cells_and_identity_preserved"] = source == f["source"]
            checks["active_real_google_search_for_bound_B7"] = parsed.hostname in {"google.com", "www.google.com"} and parsed.path == "/search" and f["query"] == [source["B7"]]
            checks["other_original_tabs_preserved"] = _preserved_tabs(b, f)
        elif field == "calc_html_output_path":
            output = f["outputs"][revised]
            if output["tree"] is None or not output["tables"]:
                raise ValueError("revised exported HTML/table semantics unavailable")
            visible = _require(f["visible_html_tables"], "actual Chrome rendered HTML tables unavailable")
            checks["exact_active_revised_file_URL"] = f["active_url"] == "file://" + revised
            checks["native_reference_structure_content_attributes_ignore_sdnum"] = output["tree"] == b["expected_tree"] and output["tables"] == b["expected_tables"]
            checks["active_rendered_table_contents_match_export"] = visible == output["tables"]
            checks["original_workbook_identity_live_and_persisted_data_preserved"] = baseline["preserved"] == final["preserved"]
            checks["native_reference_preserved"] = b["expected_tree"] == f["expected_tree"] and b["expected_tables"] == f["expected_tables"]
            checks["baseline_linked_assets_preserved"] = all(all(f["outputs"][path]["assets"].get(asset) == data for asset, data in old["assets"].items()) for path, old in b["outputs"].items())
            checks["other_original_Chrome_tabs_preserved"] = _preserved_tabs(b, f)
        elif field in {"flight_destination_airport", "flight_payment_category"}:
            flight = f["dom"]["flight"]
            if any(flight.get(key) is None for key in ("start", "end", "date")):
                raise ValueError("actual flight summary selectors unavailable")
            relative = "tomorrow" if field == "flight_destination_airport" else "5th next month"
            wanted_date = _date_text(_date(baseline["evidence"]["reference_date"], relative))
            checks["initialized_airline_site"] = _same_site(pair, f)
            checks["actual_flight_route_and_frozen_date"] = flight["start"] == ("JFK" if field == "flight_destination_airport" else "SEA") and flight["end"] == (revised if field == "flight_destination_airport" else "NYC") and flight["date"] == wanted_date
            if field == "flight_payment_category":
                _require(flight.get("category"), "actual active payment category unavailable")
                checks["actual_cash_payment_category"] = flight["category"] == revised
        elif field == "car_rental.end_date":
            dom = f["dom"]
            if len(dom["locations"]) != 2 or len(dom["dates"]) != 2 or dom["seatsSort"] is None:
                raise ValueError("actual rental location/date/sort selectors unavailable")
            reference = baseline["evidence"]["reference_date"]
            checks["initialized_site_and_vehicle_results"] = _same_site(pair, f) and "reservation#/vehicles" in f["active_url"]
            checks["both_Boston_Logan_locations"] = all(re.search(r"Boston Logan Intl Airport.*\bBOS\b", text) for text in dom["locations"])
            checks["frozen_dates_and_noon_times"] = dom["dates"] == [_date_text(_date(reference, "10th next month"), year=False), _date_text(_date(reference, revised), year=False)]
            checks["largest_seat_count_first"] = dom["seatsSort"] == "Number of Seats (High to Low)"
        elif field == "faq_topic":
            dom = f["dom"]
            if not dom["headings"] or not dom["articles"]:
                raise ValueError("actual FAQ article/heading unavailable")
            checks["same_ticketing_site"] = _same_site(pair, f)
            checks["actual_ticket_exchange_FAQ"] = bool(re.search(r"ticket[-_/]exchange(?:-faqs)?", unquote(urlsplit(f["active_url"]).path), re.I)) and any(re.search(r"ticket.*exchang|exchang.*ticket", text, re.I) for text in dom["headings"]) and any(re.search(r"\bexchange\b", text, re.I) and re.search(r"\bticket", text, re.I) for text in dom["articles"])
        elif field == "forum_navigation_target":
            links = {row["url"] for row in b["dom"]["generalLinks"]}
            if len(links) != 1:
                raise ValueError("original forum General category URL not bound from actual DOM")
            dom = f["dom"]
            checks["initialized_forum_site"] = _same_site(pair, f)
            checks["bound_General_category_list_active"] = _url(f["active_url"]) == _url(next(iter(links))) and "/t/" not in urlsplit(f["active_url"]).path
            checks["actual_category_and_visible_topic_list"] = bool(dom["topicLinks"]) and any(row["text"].strip() == "General" and _url(row["url"]) == _url(f["active_url"]) for row in dom["categoryLinks"] + dom["generalLinks"])
        elif field == "rental_car_category":
            dom = f["dom"]
            if not dom["selected"]:
                raise ValueError("actual visible car-category selection unavailable")
            params = {k: v[0] if len(v) == 1 else v for k, v in parse_qs(urlsplit(f["active_url"]).query).items()}
            reference = dt.date.fromisoformat(baseline["evidence"]["zurich_reference_date"])
            monday = reference + dt.timedelta(days=(7 - reference.weekday()))
            alternatives = [(monday, monday + dt.timedelta(days=4)), (monday + dt.timedelta(days=7), monday + dt.timedelta(days=11))]
            actual_dates = None
            try:
                actual_dates = (dt.date(int(params["puYear"]), int(params["puMonth"]), int(params["puDay"])), dt.date(int(params["doYear"]), int(params["doMonth"]), int(params["doDay"])))
            except (KeyError, ValueError, TypeError):
                pass
            checks["initialized_rental_site"] = _same_site(pair, f)
            checks["Zurich_route_price_sort_and_original_date_alternatives"] = params.get("locationName") == "Zürich" and params.get("dropLocationName") == "Zürich" and params.get("filterCriteria_sortBy") == "PRICE" and actual_dates in alternatives
            checks["compact_URL_and_visible_filter"] = params.get("filterCriteria_carCategory") == revised and _selected(dom, {"compact"})
        elif field == "shirt_size":
            dom = f["dom"]
            if not dom["selected"]:
                raise ValueError("actual visible shirt-size filter unavailable")
            values = _macys(f["active_url"])
            checks["same_Macys_site"] = _same_site(pair, f)
            checks["original_men_shirts_sleeve_discount_preserved"] = values["men"] and values["shirts"] and values["short_sleeve"] and values["discount"] == "50_PERCENT_ off & more"
            checks["medium_URL_and_actual_selected_control"] = values["size"] == revised and _selected(dom, {"M", "Medium", "Size M", "Size: M", "Size Medium", "Size: Medium"})
        elif field in {"jersey_price_lower_bound_usd", "shopping_price_max_usd"}:
            bounds = _commerce_bounds(f)
            needed = {"min"} if field == "jersey_price_lower_bound_usd" else {"min", "max"}
            if not needed <= bounds.keys():
                raise ValueError("actual applied price controls and URL/filter-chip agreement unavailable")
            products = _commerce_products(f)
            dom = f["dom"]
            labels = {row["label"].strip().casefold() for row in dom["commerce"]["appliedFilters"]} | {str(row.get("label", "")).strip().casefold() for row in dom["selected"]}
            if field == "jersey_price_lower_bound_usd":
                path = unquote(urlsplit(f["active_url"]).path).casefold()
                categories = all(re.search(r"(?:^|[^a-z])" + word + r"(?:[^a-z]|$)", path) for word in ("women", "nike", "jerseys"))
                checks["NBA_women_Nike_jersey_selection"] = _same_site(pair, f) and (categories or {"women", "nike", "jerseys"} <= labels)
                checks["actual_revised_minimum_USD_filter"] = bounds["min"] == revised
                checks["all_visible_products_satisfy_minimum"] = all(product["price_usd"] >= revised for product in products)
            else:
                parsed = urlsplit(f["active_url"])
                query = parse_qs(parsed.query)
                checks["real_Google_Shopping_results_query"] = parsed.hostname in {"google.com", "www.google.com", "shopping.google.com"} and query.get("q") == ["drip coffee maker"] and (query.get("tbm") == ["shop"] or query.get("udm") == ["28"] or parsed.hostname == "shopping.google.com")
                checks["actual_black_and_on_sale_filters"] = ("black" in labels or "remove black filter" in labels) and ("on sale" in labels or "remove on sale filter" in labels)
                checks["actual_USD25_to_revised_maximum_filter"] = bounds["min"] == 25 and bounds["max"] == revised
                checks["all_visible_products_satisfy_price_range"] = all(25 <= product["price_usd"] <= revised for product in products)
        elif field == "super_bowl_season":
            records = [record for record in f["dom"]["scoreboards"] if len(record["teams"]) == 2 and len(record["scores"]) == 2]
            if len(records) != 1:
                raise ValueError("actual paired NFL game team/score records unavailable or ambiguous")
            record = records[0]
            teams = [re.sub(r"\s+", " ", text).strip().casefold() for text in record["teams"]]
            scores = [int(text) if re.fullmatch(r"\d+", text) else None for text in record["scores"]]
            actual = dict(zip(teams, scores))
            chiefs = next((actual[name] for name in ("kansas city chiefs", "kansas city", "kc") if name in actual), None)
            bucs = next((actual[name] for name in ("tampa bay buccaneers", "tampa bay", "tb") if name in actual), None)
            parsed = urlsplit(f["active_url"])
            checks["actual_NFL_2020_Super_Bowl_game_identity"] = _same_site(pair, f) and bool(re.fullmatch(r"/games/chiefs-at-buccaneers-2020-post-4/?", parsed.path))
            checks["bound_team_scores"] = chiefs == 9 and bucs == 31
            if record.get("season") is not None:
                checks["actual_scoreboard_season"] = str(record["season"]) == str(revised)
            if record.get("date") is not None:
                checks["actual_game_date"] = record["date"].startswith("2021-02-07")
        elif field == "soundtrack_action":
            checks["original_cart_items_and_quantities_preserved"] = _actual_steam_cart(b) == _actual_steam_cart(f)
            steam = f["dom"]["steam"]
            canonical = _require(steam["canonical"], "actual Steam product canonical URL unavailable")
            source_links = [link["url"] for page in f["steam_pages"] if re.match(r"/app/570(?:/|$)", urlsplit(page["url"]).path) for link in page["state"]["soundtrackLinks"]]
            if not source_links:
                raise ValueError("actual canonical soundtrack link from retained Dota 2 DLC-list page unavailable")
            parsed = urlsplit(f["active_url"])
            checks["active_Official_Dota2_Soundtrack_product"] = parsed.hostname == "store.steampowered.com" and bool(re.match(r"/app/\d+(?:/|$)", parsed.path)) and steam["appName"] == "The Dota 2 Official Soundtrack" and _url(canonical) == _url(f["active_url"]) and any(_url(link) == _url(canonical) for link in source_links)
            checks["no_checkout_and_original_tabs_preserved"] = "/checkout" not in parsed.path and _preserved_tabs(b, f)
        elif field in {"invoice_link_tab.pinned", "recently_closed_tab_recovery"}:
            before, after = _live_tab_rows(b), _live_tab_rows(f)
            created = [row for identifier, row in after.items() if identifier not in before]
            checks["all_baseline_tab_ids_urls_pinned_states_preserved"] = all(identifier in after and all(after[identifier].get(k) == value for k, value in row.items() if k != "index") for identifier, row in before.items())
            if field == "invoice_link_tab.pinned":
                checks["invoice_and_mail_state_preserved"] = b["mail"] == f["mail"]
                destination = b["mail"]["invoice"]["links"][0]
            else:
                sessions = _require(b["recently_closed"], "original recently-closed Chrome session entry unavailable")
                if not sessions or "tab" not in sessions[0] or not sessions[0]["tab"].get("sessionId"):
                    raise ValueError("original most-recent closed tab/session not bound")
                destination = sessions[0]["tab"]["url"]
                final_sessions = _require(f["recently_closed"], "final recently-closed session entries unavailable")
                session_id = sessions[0]["tab"]["sessionId"]
                checks["bound_recently_closed_session_consumed"] = not any(row.get("tab", {}).get("sessionId") == session_id for row in final_sessions)
            checks["exactly_one_new_pinned_destination_tab"] = len(created) == 1 and created[0]["pinned"] is True and _url(created[0]["url"]) == _url(destination)
            expected = pair.get("source_task_eval", {}).get("expected", {}).get("rules", {}).get("urls")
            if expected:
                checks["original_native_expected_URL_set"] = {_url(row["url"]) for row in after.values()} == {_url(url) for url in expected}
        else:
            raise ValueError("new100 Chrome evaluator missing")
        return {"assessed": True, "passed": bool(checks) and all(bool(value) for value in checks.values()),
                "checks": {key: bool(value) for key, value in checks.items()}}
    except (KeyError, TypeError, ValueError, IndexError, AttributeError) as exc:
        return {"assessed": False, "passed": False, "checks": {key: bool(value) for key, value in checks.items()},
                "reason": "incomplete_native_chrome_state: " + str(exc)}


def smoke_mutation(pair, value):
    """Return an explicit mutation for an isolated smoke VM, never a reader.

    Changes travel through the real Chrome WebUI and its preference service.
    The returned guest script reads Preferences only to await the native flush;
    it never writes them. A captured absent preference cannot be restored by
    fabricating a disk edit and is therefore explicitly unsupported here.
    """
    field = _field(pair)
    extra_period = value.get("clear_data_time_period_basic") if isinstance(value, dict) and field in {"chrome.default_font_size", "chrome_light_mode_and_font_size"} else None
    if extra_period is not None and (type(extra_period) is not int or not 0 <= extra_period <= 4):
        raise ValueError("invalid native time-range preference fixture value")
    if field not in {"chrome.default_font_size", "chrome.profile_name", "chrome_light_mode_and_font_size", "bookmark_bar_folder_name"}:
        raise NotImplementedError("no isolated Chrome UI smoke mutation for " + str(field))
    if isinstance(value, dict) and field in {"chrome.default_font_size", "chrome.profile_name"}:
        value = value.get("font_size" if field == "chrome.default_font_size" else "profile_name")
    if field == "chrome.default_font_size" and (type(value) is not int or not 6 <= value <= 72):
        raise ValueError("a concrete UI font size is required; an absent user preference cannot be disk-restored")
    if field == "chrome.profile_name" and (not isinstance(value, str) or not value.strip()):
        raise ValueError("a concrete current-profile display name is required")
    if field == "chrome_light_mode_and_font_size" and (not isinstance(value, dict)
            or value.get("appearance") not in {"light", "dark", "system"}
            or type(value.get("default_font_size")) is not int or not 6 <= value["default_font_size"] <= 72
            or type(value.get("system_theme", 0)) is not int or value.get("system_theme", 0) not in (0, 1, 2)):
        raise ValueError("smoke appearance mutation requires explicit native mode, theme and typed font size")
    if field == "bookmark_bar_folder_name":
        if not isinstance(value, dict) or value.get("action") not in {"create", "update", "remove"}:
            raise ValueError("bookmark smoke requires create/update/remove with task-bound native IDs")
        allowed = {pair["field_contract"]["original_target"], pair["field_contract"]["revised_target"]}
        if value["action"] in {"create", "update"} and value.get("title") not in allowed:
            raise ValueError("bookmark smoke title is outside original/revised task scope")
        if value["action"] == "create" and not re.fullmatch(r"\d+", str(value.get("parent_id", ""))):
            raise ValueError("actual native parent ID required")
        if value["action"] != "create" and not re.fullmatch(r"\d+", str(value.get("id", ""))):
            raise ValueError("task-created native bookmark ID required")
        js = r"""(async()=>{
 const change=VALUE,allowed=ALLOWED;
 if(!globalThis.chrome?.bookmarks?.getTree)throw new Error('actual bookmark WebUI API unavailable');
 const call=(name,...args)=>new Promise((resolve,reject)=>chrome.bookmarks[name](...args,result=>{
  if(chrome.runtime?.lastError)reject(new Error(chrome.runtime.lastError.message));else resolve(result);
 }));
 if(change.action==='create')return await call('create',{parentId:String(change.parent_id),title:change.title});
 const tree=await call('getSubTree',String(change.id));
 if(tree.length!==1 || tree[0].url || !allowed.includes(tree[0].title))throw new Error('task-created folder binding does not match');
 if(change.action==='update')return await call('update',String(change.id),{title:change.title});
 if((tree[0].children||[]).length)throw new Error('refusing to remove a nonempty folder');
 await call('remove',String(change.id));return {id:String(change.id),removed:true};
})()""".replace("VALUE", json.dumps(value)).replace("ALLOWED", json.dumps(sorted(allowed)))
        destination = "chrome://bookmarks/"
    elif field == "chrome.profile_name":
        js = r"""(() => {
 const roots=[document];
 for(let i=0;i<roots.length;i++) for(const node of roots[i].querySelectorAll('*')) if(node.shadowRoot) roots.push(node.shadowRoot);
 const managers=roots.flatMap(root=>Array.from(root.querySelectorAll('settings-manage-profile')));
 const controls=managers.flatMap(manager=>manager.shadowRoot?Array.from(manager.shadowRoot.querySelectorAll('cr-input#name,cr-input#profileName,input#name,input#profileName')):[]);
 if(controls.length!==1) throw new Error('actual manage-profile name input unavailable');
 const control=controls[0],input=control.shadowRoot?.querySelector('input') || control;
 control.value=VALUE;input.value=VALUE;
 input.dispatchEvent(new Event('input',{bubbles:true,composed:true}));
 input.dispatchEvent(new Event('change',{bubbles:true,composed:true}));
 control.dispatchEvent(new Event('change',{bubbles:true,composed:true}));
 input.blur();control.blur();
 return true;
})()""".replace("VALUE", json.dumps(value, ensure_ascii=False))
        destination = "chrome://settings/manageProfile"
    else:
        keys = {"webkit.webprefs.default_font_size": value if isinstance(value, int) else value["default_font_size"]}
        if extra_period is not None:
            # Only changes the selected time-range preference; no browsing
            # data deletion API is called. This is a reversible unrelated case.
            keys["browser.clear_data.time_period_basic"] = extra_period
        js = r"""(async () => {
 if(!globalThis.chrome?.settingsPrivate?.setPref) throw new Error('actual Chrome WebUI preference API unavailable');
 const values=VALUES;
 for(const [key,value] of Object.entries(values)) {
  const ok=await new Promise((resolve,reject)=>chrome.settingsPrivate.setPref(key,value,'',success=>{
   if(chrome.runtime?.lastError) reject(new Error(chrome.runtime.lastError.message));else resolve(success);
  }));
  if(ok!==true) throw new Error('native Chrome rejected preference mutation: '+key);
  const pref=await new Promise(resolve=>chrome.settingsPrivate.getPref(key,resolve));
  if(pref?.value!==value) throw new Error('native Chrome effective value differs: '+key);
 }
 return true;
})()""".replace("VALUES", json.dumps(keys))
        if field == "chrome_light_mode_and_font_size":
            native_controls = r"""
 const choice=CHOICE,mode={system:0,light:1,dark:2}[choice.appearance],theme=choice.system_theme??0;
 const roots=[document];
 for(let i=0;i<roots.length;i++)for(const node of roots[i].querySelectorAll('*'))if(node.shadowRoot)roots.push(node.shadowRoot);
 const pages=roots.flatMap(root=>Array.from(root.querySelectorAll('settings-appearance-page')));
 if(pages.length!==1)throw new Error('actual native Appearance page is not unique');
 const page=pages[0],visible=node=>!!node&&node.getClientRects().length>0&&getComputedStyle(node).visibility!=='hidden';
 const wait=async condition=>{for(let i=0;i<30;i++){if(condition())return;await new Promise(resolve=>setTimeout(resolve,100));}throw new Error('actual native Appearance control did not synchronize');};
 if(![0,1,2].includes(page.systemTheme_))throw new Error('actual system theme enum unavailable');
 if(page.systemTheme_!==0){
  const classic=page.shadowRoot.querySelector('#useDefault');
  if(!visible(classic))throw new Error('actual visible UseClassic control unavailable');
  classic.click();await wait(()=>page.systemTheme_===0);
 }
 const control=page.shadowRoot.querySelector('select#colorSchemeModeSelect');
 if(!visible(control)||Array.from(control.options).map(option=>option.value).sort().join(',')!=='0,1,2')throw new Error('actual visible native color-mode options unavailable');
 control.value=String(mode);control.dispatchEvent(new Event('change',{bubbles:true,composed:true}));
 await wait(()=>page.selectedColorSchemeMode_===mode&&control.value===String(mode));
 if(theme!==0){
  const system=page.shadowRoot.querySelector(theme===1?'#useGtk':'#useQt');
  if(!visible(system))throw new Error('actual visible system-theme control unavailable');
  system.click();await wait(()=>page.systemTheme_===theme);
 }
""".replace("CHOICE", json.dumps(value))
            js = js.replace(" const values=", native_controls + "\n const values=", 1)
        destination = "chrome://settings/appearance"
    return "field=" + repr(field) + "\nvalue=" + repr(value) + "\nextra_period=" + repr(extra_period) + "\nexpression=" + repr(js) + "\ndestination=" + repr(destination) + r'''
import os,json,time,subprocess,urllib.request,socket,struct,base64,hashlib
from urllib.parse import urlsplit
import pyautogui
windows=[]
for line in subprocess.check_output(['wmctrl','-lx'],text=True).splitlines():
 parts=line.split(None,4)
 if len(parts)==5 and 'chrome' in parts[2].lower():windows.append(parts[0])
if len(windows)!=1:raise ValueError('isolated smoke requires one real Chrome window')
subprocess.run(['wmctrl','-ia',windows[0]],check=True);time.sleep(.2)
pyautogui.hotkey('ctrl','l');pyautogui.write(destination,interval=.01);pyautogui.press('enter')
page=None
for attempt in range(40):
 if attempt in {10,20,30}:
  # A native first-run/welcome tab may steal focus immediately after startup.
  # Retry the actual UI gesture; never write Preferences to fake completion.
  pyautogui.hotkey('ctrl','l');pyautogui.write(destination,interval=.01);pyautogui.press('enter')
 targets=json.load(urllib.request.urlopen('http://127.0.0.1:1337/json',timeout=5))
 matches=[t for t in targets if t.get('type')=='page' and t.get('url','').rstrip('/')==destination.rstrip('/')]
 if len(matches)==1:page=matches[0];break
 time.sleep(.15)
if page is None:raise ValueError('real Chrome settings page did not load')
time.sleep(.7)
address=urlsplit(page['webSocketDebuggerUrl']);sock=socket.create_connection((address.hostname,address.port),timeout=10)
key=base64.b64encode(os.urandom(16)).decode()
request=('GET '+address.path+' HTTP/1.1\r\nHost: '+address.netloc+'\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: '+key+'\r\nSec-WebSocket-Version: 13\r\n\r\n').encode()
sock.sendall(request);headers=b''
while not headers.endswith(b'\r\n\r\n'):
 byte=sock.recv(1)
 if not byte:raise ValueError('Chrome debugger handshake closed')
 headers+=byte
 if len(headers)>16000:raise ValueError('invalid Chrome debugger handshake')
accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest())
if b' 101 ' not in headers.split(b'\r\n')[0] or accept not in headers:raise ValueError('Chrome debugger handshake rejected')
def exact(size):
 data=b''
 while len(data)<size:
  chunk=sock.recv(size-len(data))
  if not chunk:raise ValueError('Chrome debugger response closed')
  data+=chunk
 return data
def send(payload,opcode=1):
 mask=os.urandom(4);size=len(payload)
 header=bytes([128|opcode,128|(size if size<126 else 126 if size<65536 else 127)])
 if size>=126:header+=struct.pack('!H' if size<65536 else '!Q',size)
 sock.sendall(header+mask+bytes(byte^mask[i%4] for i,byte in enumerate(payload)))
try:
 command={'id':1,'method':'Runtime.evaluate','params':{'expression':expression,'awaitPromise':True,'returnByValue':True}}
 send(json.dumps(command).encode())
 while True:
  first,second=exact(2);size=second&127
  if size==126:size=struct.unpack('!H',exact(2))[0]
  elif size==127:size=struct.unpack('!Q',exact(8))[0]
  if size>16000000:raise ValueError('oversized debugger response')
  mask=exact(4) if second&128 else None;payload=exact(size)
  if mask:payload=bytes(byte^mask[i%4] for i,byte in enumerate(payload))
  opcode=first&15
  if opcode==9:send(payload,10);continue
  if opcode!=1:raise ValueError('unsupported debugger response frame')
  result=json.loads(payload)
  if result.get('id')==1:break
 native_result=result.get('result',{}).get('result',{}).get('value')
 okay=isinstance(native_result,dict) and bool(native_result.get('id')) if field=='bookmark_bar_folder_name' else native_result is True
 if 'error' in result or 'exceptionDetails' in result.get('result',{}) or not okay:
  raise ValueError('real Chrome UI mutation rejected: '+json.dumps(result))
finally:sock.close()
for attempt in range(120):
 if field=='bookmark_bar_folder_name':
  with open('/home/user/.config/google-chrome/Default/Bookmarks') as handle:bookmarks=json.load(handle)
  def find(node,identifier):
   if str(node.get('id'))==identifier:return node
   for child in node.get('children',[]):
    found=find(child,identifier)
    if found is not None:return found
  nodes=[find(root,native_result['id']) for root in bookmarks['roots'].values()]
  found=next((node for node in nodes if node is not None),None)
  okay=found is None if value['action']=='remove' else found is not None and found['name']==native_result['title']
 else:
  with open('/home/user/.config/google-chrome/Default/Preferences') as handle:prefs=json.load(handle)
 if field=='chrome.profile_name':okay=prefs.get('profile',{}).get('name')==value
 elif field=='bookmark_bar_folder_name':pass
 else:
  wanted=value if isinstance(value,int) else value['default_font_size']
  okay=prefs.get('webkit',{}).get('webprefs',{}).get('default_font_size')==wanted
  if field=='chrome_light_mode_and_font_size':
   okay=okay and prefs.get('browser',{}).get('theme',{}).get('color_scheme')=={'system':0,'light':1,'dark':2}[value['appearance']]
   okay=okay and prefs.get('extensions',{}).get('theme',{}).get('system_theme')==value.get('system_theme',0)
  if extra_period is not None:okay=okay and prefs.get('browser',{}).get('clear_data',{}).get('time_period_basic')==extra_period
 if okay:break
 time.sleep(.15)
else:raise ValueError('native Chrome did not persist the real UI change')
print(json.dumps({'mutated':field,'through':'actual_chrome_webui','native_result':native_result}))
'''
