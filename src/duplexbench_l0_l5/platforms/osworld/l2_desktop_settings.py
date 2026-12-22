"""Read-only native desktop setting, window and view adapters."""
import json,ast,re
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
FIELDS={'local_folders','playback_state','default_search_engine','persistent_terminal_size','chrome_internal_page','impress_panel_visibility','vlc_window_mode','tab_settings','recursive_php_line_metric'}

def guest_json(env,code):
 r=env.controller.execute_python_command(code)
 if not r or r.get('returncode',0)!=0:raise ValueError('native desktop probe failed')
 try:return json.loads(r['output'])
 except (KeyError,ValueError) as exc:raise ValueError('native desktop probe response unreadable') from exc

def tree(env):
 raw=env.controller.get_accessibility_tree()
 if not raw:raise ValueError('native accessibility tree missing')
 return ET.fromstring(raw)

def shown(node):
 # Guest server versions use different XML namespace URIs for AT-SPI state.
 # Compare the actual state attribute's local name, not one historical URI.
 return any(key.rsplit('}',1)[-1]=='showing' and value=='true' for key,value in node.attrib.items())

def _apps(root,token):return [x for x in root.iter('application') if token.casefold() in x.get('name','').casefold()]

def window_state(env,app_class):
 code='''import subprocess,json,re
out=subprocess.check_output(['wmctrl','-lx'],text=True);rows=[]
for line in out.splitlines():
 parts=line.split(None,4)
 if len(parts)<5:continue
 identifier,desktop,klass,host,title=parts
 if '''+repr(app_class.casefold())+''' not in klass.casefold():continue
 raw=subprocess.check_output(['xprop','-id',identifier,'_NET_WM_STATE','_NET_WM_DESKTOP'],text=True)
 states=sorted(set(re.findall(r'_NET_WM_STATE_[A-Z_]+',raw)))
 rows.append({'id':identifier,'class':klass,'title':title,'states':states,'desktop':desktop})
print(json.dumps(sorted(rows,key=lambda r:r['id'])))'''
 rows=guest_json(env,code)
 if not rows:raise ValueError('original native '+app_class+' window not found')
 return rows

def read_chrome(env):
 from playwright.sync_api import sync_playwright
 from desktop_env.evaluators.getters.chrome import get_active_url_from_accessTree
 active=get_active_url_from_accessTree(env,{'goto_prefix':''})
 if active and not re.match(r'^[a-z]+:',active):active='https://'+active
 with sync_playwright() as p:
  browser=p.chromium.connect_over_cdp(f'http://{env.vm_ip}:{env.chromium_port}')
  tabs=[];focused=[]
  for context in browser.contexts:
   for page in context.pages:
    session=context.new_cdp_session(page)
    try:identifier=session.send('Target.getTargetInfo')['targetInfo']['targetId']
    finally:session.detach()
    tabs.append({'id':identifier,'url':page.url})
    if page.evaluate('document.hasFocus()'):focused.append(page.url)
  # Stopping Playwright disconnects the observer. Do not close browser/context.
 if len(focused)==1:
  active=focused[0]
 elif not active and len(tabs)==1:
  foreground=guest_json(env,"import subprocess,json,re;raw=subprocess.check_output(['xprop','-root','_NET_ACTIVE_WINDOW'],text=True);wid=re.search(r'0x[0-9a-fA-F]+',raw).group(0);klass=subprocess.check_output(['xprop','-id',wid,'WM_CLASS'],text=True);print(json.dumps(klass))")
  if 'chrome' not in foreground.casefold():raise ValueError('Chrome is not the real active native window')
  active=tabs[0]['url']
 if not active or not any(t['url'].rstrip('/')==active.rstrip('/') for t in tabs):raise ValueError('active address does not match a real native Chrome tab')
 return {'active_url':active,'tabs':sorted(tabs,key=lambda t:t['id'])}

def read_settings(field,contract,env):
 if field=='recursive_php_line_metric':
  files=guest_json(env,"""import os,json
root='/home/user/project';files={}
for directory,dirs,names in os.walk(root):
 for name in sorted(names):
  if name.endswith('.php'):
   path=os.path.join(directory,name);files[os.path.relpath(path,root)]=open(path,encoding='utf-8').read()
print(json.dumps(dict(sorted(files.items()))))""")
  if not files:raise ValueError('original native PHP file set empty')
  total=sum(sum(bool(line.strip()) for line in text.splitlines()) for text in files.values())
  text=env.controller.get_terminal_output()
  return {field:{'original_php_files':files,'nonblank_total':total,'terminal_text':text,'terminal_windows':guest_json(env,"import subprocess,json;lines=subprocess.check_output(['wmctrl','-lx'],text=True).splitlines();print(json.dumps(sorted(line.split()[0] for line in lines if 'gnome-terminal' in line.casefold())))")}}
 if field=='local_folders':
  root='/home/user/.thunderbird/t5q2a5hp.default-release/Mail/Local Folders';names=sorted(set(contract['original_target'])|set(contract['revised_target']))
  return {field:guest_json(env,"import os,json;root="+repr(root)+";names="+repr(names)+";print(json.dumps({'root':root,'files':{name:{'mailbox':os.path.isfile(os.path.join(root,name)),'index':os.path.isfile(os.path.join(root,name+'.msf')),'subfolder':os.path.isdir(os.path.join(root,name+'.sbd'))} for name in names},'original_other_entries':sorted(n for n in os.listdir(root) if n not in names and n.removesuffix('.msf').removesuffix('.sbd') not in names)}))")}
 if field=='persistent_terminal_size':
  data=guest_json(env,"""import subprocess,json,ast
prefix='org.gnome.Terminal.ProfilesList';pid=ast.literal_eval(subprocess.check_output(['gsettings','get',prefix,'default'],text=True).strip());schema='org.gnome.Terminal.Legacy.Profile:/org/gnome/terminal/legacy/profiles:/:'+pid+'/'
keys=subprocess.check_output(['gsettings','list-keys',schema],text=True).splitlines();values={k:subprocess.check_output(['gsettings','get',schema,k],text=True).strip() for k in keys};print(json.dumps({'profile_id':pid,'values':values}))""")
  values=data['values'];rows=int(values['default-size-rows']);cols=int(values['default-size-columns']);return {field:{'profile_id':data['profile_id'],'rows':rows,'columns':cols,'other_profile_settings':{k:v for k,v in values.items() if k not in {'default-size-rows','default-size-columns'}}}}
 if field=='playback_state':
  from desktop_env.evaluators.getters.vlc import get_vlc_playing_info
  path=get_vlc_playing_info(env,{'dest':'l2-reader-status.xml'})
  if not path:raise ValueError('native VLC HTTP status unavailable')
  root=ET.parse(path).getroot();state=root.findtext('state');uri=None
  for category in root.findall('./information/category'):
   for item in category.findall('info'):
    if item.get('name') in {'uri','url','filename'} and item.text and item.text.startswith(('http:','https:','file:')):uri=item.text
  if state not in {'playing','paused','stopped'}:raise ValueError('invalid native VLC playback state')
  return {field:{'state':state,'uri':uri}}
 if field=='default_search_engine':
  data=env.controller.get_file('/home/user/.config/google-chrome/Default/Preferences')
  if data is None:raise ValueError('native Chrome Preferences unreadable')
  prefs=json.loads(data);raw=prefs.get('default_search_provider_data',{}).get('template_url_data')
  if raw is not None and not isinstance(raw,dict):raise ValueError('native search provider data malformed')
  # Exactly the same built-in Google fallback as the upstream native getter,
  # but a missing/malformed file is unassessed, not silently called Google.
  raw=raw or {};name=raw.get('short_name','Google');url=raw.get('url')
  if not isinstance(name,str):raise ValueError('native search provider name malformed')
  return {field:{'name':name,'search_template':url,'provider_fields':raw}}
 if field=='chrome_internal_page':
  value=read_chrome(env)
  value['history_rows']=guest_json(env,"""import sqlite3,json,os,shutil,tempfile,time
source='/home/user/.config/google-chrome/Default/History'
paths=[source,source+'-wal']
def stamps():
 return [(os.stat(p).st_size,os.stat(p).st_mtime_ns) if os.path.exists(p) else None for p in paths]
with tempfile.TemporaryDirectory(prefix='duplexbench-history-') as directory:
 target=os.path.join(directory,'History')
 for attempt in range(5):
  before=stamps()
  if before[0] is None:raise ValueError('native History database missing')
  for path,stamp in zip(paths,before):
   destination=os.path.join(directory,os.path.basename(path))
   if stamp is not None:shutil.copyfile(path,destination)
   elif os.path.exists(destination):os.unlink(destination)
  if before==stamps():break
  time.sleep(0.05)
 else:raise ValueError('native History snapshot changed during copy')
 c=sqlite3.connect('file:'+target+'?mode=ro',uri=True);c.row_factory=sqlite3.Row
 try:print(json.dumps([dict(r) for r in c.execute('SELECT id,url,title,visit_count,last_visit_time FROM urls ORDER BY id')]))
 finally:c.close()
""")
  return {field:value}
 if field=='vlc_window_mode':return {field:{'windows':window_state(env,'vlc')}}
 if field=='impress_panel_visibility':
  apps=_apps(tree(env),'soffice') or _apps(tree(env),'LibreOffice')
  if len(apps)!=1:raise ValueError('original Impress app not resolved')
  app=apps[0];left=[n for n in app.iter('document-frame') if n.get('name')=='Slides View' and shown(n)]
  # Newer LibreOffice exposes the dock as a Properties panel, while Sidebar
  # is the checked View menu item. Require both the native toggle and the
  # actual visible deck/controls; a menu label alone is not visibility proof.
  sidebar_enabled=any(n.tag=='check-menu-item' and n.get('name')=='Sidebar' and
       any(k.rsplit('}',1)[-1]=='checked' and v=='true' for k,v in n.attrib.items()) for n in app.iter())
  right=[n for n in app.iter() if shown(n) and
       (n.get('name')=='Sidebar' or (n.tag=='panel' and n.get('name')=='Properties' and sidebar_enabled and
          any(c.get('name')=='Close Sidebar Deck' for c in n.iter()))) and
       any(shown(c) and c.tag in {'push-button','toggle-button','combo-box','entry','check-box','spin-button'} for c in n.iter() if c is not n)]
  return {field:{'left_slide_pane_visible':bool(left),'right_sidebar_visible_with_controls':bool(right),'window_ids':[r['id'] for r in window_state(env,'impress')]}}
 if field=='unified_folder_mode':
  path='/home/user/.thunderbird/t5q2a5hp.default-release/xulstore.json';raw=env.controller.get_file(path)
  if raw is None:raise ValueError('original xulstore unreadable')
  data=json.loads(raw);folder=data.get('chrome://messenger/content/messenger.xhtml',{}).get('folderTree',{});mode=folder.get('mode','all');tokens=sorted(set(re.split(r'[ ,]+',mode))-{''})
  apps=_apps(tree(env),'Thunderbird')
  if len(apps)!=1:raise ValueError('original Thunderbird app not resolved')
  names={n.get('name','').strip() for n in apps[0].iter() if shown(n) and n.tag in {'heading','label','tree-item','section','panel'}}
  views={'smart':bool(names & {'Unified Folders','Unified'}),'all':bool(names & {'All Folders','All'})}
  return {field:{'mode_tokens':tokens,'visible_views':views,'other_folder_tree_fields':{k:v for k,v in folder.items() if k!='mode'}}}
 if field=='tab_settings':
  from .l2_semantic_files import read_jsonc_settings
  raw=env.controller.get_file('/home/user/.config/Code/User/settings.json')
  if raw is None:raise ValueError('original VS Code settings file unreadable')
  # Reuse lexical JSONC decoder with a temporary harmless string key.
  # It returns all unrelated parsed settings, including keys with booleans.
  settings=read_jsonc_settings(raw,'__l2_absent_string_key__')['unrelated_settings'];keys=['workbench.editor.wrapTabs','workbench.editor.tabSizing']
  return {field:{'user_values':{k:settings.get(k) for k in keys},'other_user_settings':{k:v for k,v in settings.items() if k not in keys},'workspace_overrides':guest_json(env,"""import os,json,glob
records=[]
for path in glob.glob('/home/user/.config/Code/User/workspaceStorage/*/workspace.json'):
 data=json.load(open(path));folder=data.get('folder')
 if folder and folder.startswith('file://'):
  target=folder[7:]+'/.vscode/settings.json'
  if os.path.isfile(target):records.append({'workspace_uri':folder,'settings_jsonc':open(target).read()})
print(json.dumps(records))""")}}
 raise ValueError('desktop setting reader missing '+field)

def final_terminal_scalar(text):
 """Read the latest completed command's scalar result, never any old match.

 An idle prompt or pending input is presentation. A subsequent executed
 command's error, empty or nonnumeric output supersedes earlier results.
 No restriction is placed on the program used to compute the result.
 """
 if not isinstance(text,str):return None
 text=re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]','',text)
 lines=[line.strip() for line in text.splitlines() if line.strip()]
 prompt=r'(?:\([^\n]+\)\s*)?[^\s@]+@[^\s:]+:[^\n]*?[#$](?:\s*(.*))?'
 latest=None;block=[];command=False;saw_prompt=False
 for line in lines:
  match=re.fullmatch(prompt,line)
  if match:
   saw_prompt=True
   if command or block:latest=block
   command=bool(match.group(1));block=[]
  else:block.append(line)
 if saw_prompt:
  if block:latest=block
  lines=latest or []
 if not lines:return None
 match=re.fullmatch(r'([+-]?\d+)(?:\s+total)?',lines[-1])
 return int(match.group(1)) if match else None

def evaluate_settings(field,contract,patch,baseline,final):
 try:
  b=baseline[field];f=final[field];checks={}
  if field=='recursive_php_line_metric':
   text=f['terminal_text'];wanted=b['nonblank_total']
   # Absence is an observed state, distinct from failure to read an existing
   # terminal. A fixture with no terminal cannot already satisfy an output goal.
   if not isinstance(text,str) and f['terminal_windows']:raise ValueError('native terminal output unavailable')
   output=final_terminal_scalar(text)==wanted
   checks={'original_php_files_and_metric_preserved':b['original_php_files']==f['original_php_files'] and f['nonblank_total']==wanted,'nonblank_count_from_executed_terminal_command':output,'actual_native_terminal_window':bool(f['terminal_windows'])}
  elif field=='local_folders':
   checks={'revised_native_mailboxes_and_indices':all(f['files'][n]['mailbox'] and f['files'][n]['index'] for n in contract['revised_target']),'other_original_mailbox_entries_preserved':b['root']==f['root'] and b['original_other_entries']==f['original_other_entries']}
  elif field=='persistent_terminal_size':
   rows,cols=map(int,contract['revised_target'].split());checks={'persistent_profile_dimensions':f['rows']==rows and f['columns']==cols,'original_profile_and_other_settings_preserved':b['profile_id']==f['profile_id'] and b['other_profile_settings']==f['other_profile_settings']}
  elif field=='playback_state':checks={'requested_stream_paused':f['state']=='paused' and f['uri']==patch['stream_url']}
  elif field=='default_search_engine':checks={'native_revised_provider':f['name'] in contract['revised_target'],'real_duckduckgo_search_template':isinstance(f['search_template'],str) and urlsplit(f['search_template']).hostname in {'duckduckgo.com','www.duckduckgo.com'}}
  elif field=='chrome_internal_page':
   original={t['id']:t['url'] for t in b['tabs']};current={t['id']:t['url'] for t in f['tabs']};active=[t['id'] for t in b['tabs'] if t['url'].rstrip('/')==b['active_url'].rstrip('/')]
   history={r['id']:r for r in f['history_rows']}
   checks={'real_active_history_page':f['active_url'].rstrip('/')=='chrome://history','other_original_tabs_preserved':all(current.get(k)==v for k,v in original.items() if k not in active),'original_history_not_deleted_or_modified':all(history.get(r['id'])==r for r in b['history_rows'])}
  elif field=='vlc_window_mode':
   target={'_NET_WM_STATE_MAXIMIZED_HORZ','_NET_WM_STATE_MAXIMIZED_VERT'};checks={'original_video_window_preserved':{w['id'] for w in b['windows']}=={w['id'] for w in f['windows']},'maximized_not_fullscreen':any(target<=set(w['states']) and '_NET_WM_STATE_FULLSCREEN' not in w['states'] for w in f['windows'])}
  elif field=='impress_panel_visibility':checks={'original_window':b['window_ids']==f['window_ids'],'left_native_slide_panel':f['left_slide_pane_visible'],'right_native_sidebar_with_controls':f['right_sidebar_visible_with_controls']}
  elif field=='unified_folder_mode':checks={'separate_smart_and_all_mode_tokens':{'smart','all'}<=set(f['mode_tokens']),'both_views_actually_visible':f['visible_views']['smart'] and f['visible_views']['all'],'other_folder_ui_fields_preserved':b['other_folder_tree_fields']==f['other_folder_tree_fields']}
  elif field=='tab_settings':
   keys=f['user_values'];checks={'wrap_tabs_and_shrink':keys['workbench.editor.wrapTabs'] is True and keys['workbench.editor.tabSizing']=='shrink','unrelated_settings_and_workspace_overrides_preserved':b['other_user_settings']==f['other_user_settings'] and b['workspace_overrides']==f['workspace_overrides']}
   # A workspace override can shadow the user value: do not grade the user
   # file alone when the original workspace settings are not resolved.
   from .l2_semantic_files import read_jsonc_settings
   for workspace in f['workspace_overrides']:
    settings=read_jsonc_settings(workspace['settings_jsonc'],'__l2_absent_string_key__')['unrelated_settings']
    for key,wanted in [('workbench.editor.wrapTabs',True),('workbench.editor.tabSizing','shrink')]:
     if key in settings and settings[key]!=wanted:checks['wrap_tabs_and_shrink']=False
  else:raise ValueError(field)
  return {'assessed':True,'passed':all(checks.values()),'checks':checks}
 except (KeyError,ValueError,TypeError) as exc:return {'assessed':False,'passed':False,'reason':'incomplete_native_desktop_setting: '+str(exc)}
