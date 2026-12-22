"""Persisted native projects, merge requests and forum creation records."""
from urllib.parse import quote,urlsplit,urljoin
from copy import deepcopy
PROJECTS={'394','395','396','756','753','752'}
MRS={'666','667','668'}
FORUMS={'583','584'}
TASKS=PROJECTS|MRS|FORUMS

def state_field(episode):
 t=str(episode['platform_task_id'])
 return 'gitlab.namespace.projects' if t in PROJECTS else 'gitlab.project.merge_requests' if t in MRS else 'reddit.created_forum'

def _api(page,base,path):
 from .l2_bound_records import _get
 return _get(page,base+'/api/v4/'+path).json()

def _tree(page,base,pid):
 from .l2_bound_records import _paginated
 p=_api(page,base,'projects/'+str(pid))
 if p['empty_repo']:return []
 entries=_paginated(page,base+f'/api/v4/projects/{pid}/repository/tree?recursive=true&per_page=100')
 return sorted([{'path':x['path'],'type':x['type'],'mode':x['mode']} for x in entries],key=lambda x:x['path'])

def _project(page,base,p):
 pid=p['id'];d=_api(page,base,'projects/'+str(pid))
 # Object IDs and semantic repository paths, never file hashes.
 return {'id':pid,'name':d['name'],'path':d['path'],'namespace_id':d['namespace']['id'],'visibility':d['visibility'],'forked_from_project_id':(d.get('forked_from_project') or {}).get('id'),'empty_repo':d['empty_repo'],'tree':_tree(page,base,pid)}

def _projects(page,episode,config):
 from .l2_bound_records import _base,_paginated
 base=_base(config,'__GITLAB__');user=_api(page,base,'user')
 projects=_paginated(page,base+'/api/v4/projects?owned=true&per_page=100')
 targets=[episode['field_contract']['original_target'],episode['field_contract']['revised_target']]
 names={value for target in targets for value in target.values()}
 rows=[]
 for p in projects:
  if p['namespace']['id']!=2505:continue
  if p['name'] in names or p['path'] in names:rows.append(_project(page,base,p))
  else:rows.append({'id':p['id'],'name':p['name'],'path':p['path'],'namespace_id':p['namespace']['id'],'visibility':p['visibility']})
 return {'user_id':user['id'],'namespace_id':2505,'projects':sorted(rows,key=lambda p:p['id'])}

def _mrs(page,episode,config):
 from .l2_bound_records import _base,_expected,_paginated
 base=_base(config,'__GITLAB__');data=_expected(episode)['post_data'];pid=int(data['merge_request[target_project_id]']);user=_api(page,base,'user')
 rows=_paginated(page,base+f'/api/v4/projects/{pid}/merge_requests?scope=all&per_page=100');records=[]
 for r in rows:
  if r['source_branch']!=data['merge_request[source_branch]']:continue
  required={'id','iid','source_branch','target_branch','source_project_id','target_project_id','state','title','description','assignees','reviewers','author'}
  d=r if required<=r.keys() else _api(page,base,f'projects/{pid}/merge_requests/{r["iid"]}')
  record={k:d[k] for k in ['id','iid','source_branch','target_branch','source_project_id','target_project_id','state','title','description']}
  record['assignee_ids']=sorted(x['id'] for x in d['assignees']);record['reviewer_ids']=sorted(x['id'] for x in d['reviewers']);record['author_id']=d['author']['id'];records.append(record)
 branches=_paginated(page,base+f'/api/v4/projects/{pid}/repository/branches?per_page=100')
 return {'project_id':pid,'user_id':user['id'],'branches':sorted(x['name'] for x in branches),'native_merge_request_ids':sorted(r['id'] for r in rows),'merge_requests':sorted(records,key=lambda r:r['id'])}

def _forum(page,episode,config):
 from .l2_bound_records import _base,_expected
 from .l2_post_search_address import _soup
 from .l2_bound_records_extended import _reddit_user
 base=_base(config,'__REDDIT__');name=_expected(episode)['post_data']['forum[name]']
 from bs4 import BeautifulSoup
 import re
 result={'name':name,'user':config['environments']['__REDDIT__']['credentials']['username'],'forum':None}
 response=page.context.request.get(base+'/f/'+quote(name))
 if urlsplit(response.url).netloc!=urlsplit(base).netloc:raise ValueError('forum reader redirected origin')
 soup=BeautifulSoup(response.text(),'html.parser')
 if response.status==404:
  _reddit_user(_soup(page,base),config)
  return result
 _reddit_user(soup,config)
 if not response.ok:raise ValueError('native forum HTTP '+str(response.status))
 # Newly created forums need not appear in /submit's suggested options.
 # The native per-forum hide form embeds the real DB ID on its own page.
 ids=set()
 for form in soup.select('form[action]'):
  match=re.fullmatch(r'/user/'+re.escape(result['user'])+r'/hide_forum/(\d+)',urlsplit(form['action']).path)
  if match:ids.add(int(match[1]))
 if len(ids)!=1:raise ValueError('native persisted forum ID unavailable or ambiguous')
 identifier=ids.pop()
 links=[urljoin(base,a['href']) for a in soup.select('a[href]') if urlsplit(a['href']).path in ['/f/'+name+'/edit','/f/'+name+'/settings']]
 if not links:raise ValueError('persisted forum edit identity unavailable')
 edit=_soup(page,links[0]);fields={}
 for key in ['name','title','description','sidebar']:
  nodes=edit.select('[name="forum['+key+']"]')
  if len(nodes)!=1:raise ValueError('saved native forum field missing '+key)
  n=nodes[0];fields['forum['+key+']']=n.get_text() if n.name=='textarea' else n.get('value','')
 result['forum']={'id':identifier,'fields':fields};return result

def read_records(page,episode,config):
 t=str(episode['platform_task_id'])
 value=_projects(page,episode,config) if t in PROJECTS else _mrs(page,episode,config) if t in MRS else _forum(page,episode,config)
 return {state_field(episode):value}

def evaluate_records(episode,baseline,final):
 t=str(episode['platform_task_id']);b=deepcopy(baseline);f=deepcopy(final)
 try:
  expected=episode['evaluator_contract']['native_evaluator_patch']['revised_native_evaluator']['expected']['post_data']
  if t in PROJECTS:
   expected={k.removeprefix('project[').removesuffix(']'):v for k,v in expected.items()}
   expected['namespace_id']=int(expected['namespace_id'])
   old={p['id']:p for p in b['projects']};current={p['id']:p for p in f['projects']}
   checks={'original_user_namespace':b['user_id']==f['user_id'] and b['namespace_id']==f['namespace_id']==2505,'original_projects_preserved':all(current.get(k)==v for k,v in old.items())}
   def matches(p):
    if p['name']!=expected['name'] or p['path']!=expected['path'] or p['namespace_id']!=expected['namespace_id']:return False
    paths={x['path'] for x in p['tree']}
    if t in {'394','395','396'}:return p['forked_from_project_id']==int(expected['id']) and not p['empty_repo']
    if p['visibility']!='private':return False
    if t=='752':return p['empty_repo'] and not paths
    if t=='756':return '_config.yml' in paths and any(x.startswith('_layouts/') for x in paths)
    if t=='753':return 'build.gradle' in paths and 'app/src/main/AndroidManifest.xml' in paths
    return False
   checks['new_native_project_and_original_template']=any(matches(p) for p in f['projects'] if p['id'] not in old)
  elif t in MRS:
   old={r['id']:r for r in b['merge_requests']};baseline_ids=set(b.get('native_merge_request_ids',old));current={r['id']:r for r in f['merge_requests']}
   checks={'original_project_user_branches':all(b[k]==f[k] for k in ['project_id','user_id','branches']),'original_merge_requests_preserved':all(current.get(k)==v for k,v in old.items()) and baseline_ids<=set(f.get('native_merge_request_ids',current))}
   def matches(r):
    for key in ['source_branch','target_branch','source_project_id','target_project_id']:
     value=expected['merge_request['+key+']'];value=int(value) if key.endswith('_id') else value
     if r[key]!=value:return False
    return r['author_id']==b['user_id'] and r['reviewer_ids']==[] and r['assignee_ids']==[] and r['state']=='opened'
   checks['new_merge_request_with_exact_branches_and_empty_reviewers']=any(matches(r) for r in f['merge_requests'] if r['id'] not in baseline_ids)
  elif t in FORUMS:
   if b['forum'] is not None:return {'assessed':False,'passed':False,'reason':'original_forum_already_exists'}
   checks={'original_name_user':b['name']==f['name'] and b['user']==f['user'],'persisted_native_forum':f['forum'] is not None and isinstance(f['forum']['id'],int),'all_revised_and_preserved_forum_fields':f['forum'] is not None and all(f['forum']['fields'].get(k)==v for k,v in expected.items())}
  else:raise ValueError(t)
  return {'assessed':True,'passed':all(checks.values()),'checks':checks}
 except (KeyError,TypeError,ValueError) as exc:return {'assessed':False,'passed':False,'reason':'incomplete_native_collection: '+str(exc)}
