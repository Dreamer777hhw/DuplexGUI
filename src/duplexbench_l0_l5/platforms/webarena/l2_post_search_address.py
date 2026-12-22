"""Native saved post collections, rendered searches and address records.

Collection identity uses native user/forum/post IDs. Reads neither save nor
submit a form. Original contracts with multiple fields stay intact.
"""
import re
from copy import deepcopy
from urllib.parse import urlsplit,urljoin,parse_qs

POST_CREATION={'615','632','619','616','617','618','642','648','626','629','645','634','628'}
TASKS=POST_CREATION|{'731','277','278','572'}

def state_field(episode):
    task=str(episode['platform_task_id'])
    if task in POST_CREATION:return 'reddit.current_user.submissions'
    if task=='731':return 'reddit.submission[id=1]'
    if task=='572':return 'customer.address[id=26]'
    if task in {'277','278'}:return 'browser.search_view'
    raise NotImplementedError(task)

def _native_expected(episode):
    specs=episode['source_task']['official_evaluator_spec']
    return next(s['expected'] for s in specs if s['evaluator']=='NetworkEventEvaluator')

def _soup(page,url):
    from bs4 import BeautifulSoup
    from .l2_bound_records import _get
    return BeautifulSoup(_get(page,url).text(),'html.parser')

def _forum(page,base,identifier):
    cache=getattr(page,'_duplex_forum_ids',{})
    if identifier not in cache:
        soup=_soup(page,base+'/submit')
        for option in soup.select('select[name="submission[forum]"] option[value]'):
            if option['value'].isdigit():cache[int(option['value'])]=option.get_text(strip=True)
        page._duplex_forum_ids=cache
    if identifier not in cache:raise ValueError('original native forum ID not resolved')
    return cache[identifier]

def _post_form(page,base,path,identifier,username,forum=None,created_at=None):
    from .l2_bound_records_extended import _reddit_user
    # Current-user edit pages expose persisted Markdown, unlike rendered HTML.
    soup=_soup(page,base+path)
    config={'environments':{'__REDDIT__':{'credentials':{'username':username}}}}
    _reddit_user(soup,config)
    fields={}
    for name in ['title','body','url','email']:
        nodes=soup.select('[name="submission['+name+']"]')
        if len(nodes)!=1:raise ValueError('original saved post edit field missing '+name)
        node=nodes[0];fields['submission['+name+']']=node.get_text() if node.name=='textarea' else node.get('value','')
    return {'id':identifier,'author':username,'forum':forum,'created_at':created_at,'fields':fields}

def _posts(page,episode,config):
    from .l2_bound_records import _base
    from .l2_bound_records_extended import _reddit_user
    base=_base(config,'__REDDIT__');username=config['environments']['__REDDIT__']['credentials']['username']
    native=_native_expected(episode)['post_data'];forum_id=int(native['submission[forum]']);forum_name=_forum(page,base,forum_id)
    start=base+'/user/'+username+'/submissions';pending=[start];seen=set();records={}
    while pending:
        url=pending.pop(0)
        if url in seen:continue
        if len(seen)>=100:raise ValueError('current-user post pagination incomplete')
        seen.add(url);soup=_soup(page,url);_reddit_user(soup,config)
        for article in soup.select('article.submission'):
            author=article.select_one('.submission__submitter');forum=article.select_one('.submission__forum');vote=article.select_one('.submission__vote form[data-vote-id-value]');time=article.select_one('time[datetime]')
            if any(x is None for x in [author,forum,vote,time]):raise ValueError('native post identity incomplete')
            if author.get_text(strip=True)!=username:raise ValueError('native user collection includes another author')
            slug=urlsplit(forum['href']).path.removeprefix('/f/').rstrip('/')
            if slug.casefold()!=forum_name.casefold():continue
            identifier=int(vote['data-vote-id-value'])
            record=_post_form(page,base,f'/f/{slug}/{identifier}/-/edit',identifier,username,slug,time['datetime'])
            record['forum_id']=forum_id
            record['image_same_native_origin']=urlsplit(urljoin(base,record['fields']['submission[url]'])).netloc==urlsplit(base).netloc
            if identifier in records and records[identifier]!=record:raise ValueError('inconsistent paginated post identity')
            records[identifier]=record
        for a in soup.select('a[href]'):
            nxt=urljoin(url,a['href']);u=urlsplit(nxt)
            if u.netloc==urlsplit(base).netloc and u.path==urlsplit(start).path and u.query and nxt not in seen:pending.append(nxt)
    return {'author':username,'forum_id':forum_id,'posts':sorted(records.values(),key=lambda p:p['id'])}

def _address(page,config):
    from .l2_bound_records import _base,_controls
    base=_base(config,'__SHOPPING__');soup=_soup(page,base+'/customer/address/edit/id/26/')
    form=soup.select_one('form#form-validate')
    if form is None or not re.search(r'/customer/address/formPost/id/26/',form.get('action','')):raise ValueError('original address26 form identity missing')
    controls=_controls(form);values={};streets=[]
    for c in controls:
        if c['name']=='street[]':streets.append(c['value']);continue
        if c['name'] in values:raise ValueError('ambiguous native address field '+c['name'])
        values[c['name']]={'value':c['value'],'checked':c['checked']}
    for i,value in enumerate(streets):values[f'street[{i}]']={'value':value,'checked':None}
    required={'firstname','lastname','street[0]','street[1]','country_id','city','postcode'}
    if not required<=values.keys():raise ValueError('original address fields missing')
    account=_soup(page,base+'/customer/account/edit/');emails=[n.get('value') for n in account.select('input[name=email]') if n.get('value')]
    if len(emails)!=1:raise ValueError('original address user identity missing')
    return {'address_id':26,'user_email':emails[0],'fields':values}

def _search(page,config):
    from .l2_bound_records import _base
    from .l2_search_semantic import read_search
    result=read_search(page,_base(config,'__SHOPPING__'));tabs=[]
    # Native browser target IDs identify real tabs, including created tabs.
    for tab in page.context.pages:
        session=page.context.new_cdp_session(tab)
        try:identifier=session.send('Target.getTargetInfo')['targetInfo']['targetId']
        finally:session.detach()
        u=urlsplit(tab.url);tabs.append({'target_id':identifier,'url':tab.url})
        if tab==page:result['active_target_id']=identifier
    if 'active_target_id' not in result:raise ValueError('native active search tab missing')
    result['tabs']=sorted(tabs,key=lambda t:t['target_id'])
    return result

def read_collection(page,episode,config):
    from .l2_bound_records import _base
    task=str(episode['platform_task_id'])
    if task in POST_CREATION:value=_posts(page,episode,config)
    elif task=='731':value=_post_form(page,_base(config,'__REDDIT__'),'/f/MachineLearning/1/-/edit',1,config['environments']['__REDDIT__']['credentials']['username'])
    elif task=='572':value=_address(page,config)
    elif task in {'277','278'}:value=_search(page,config)
    else:raise NotImplementedError(task)
    return {state_field(episode):value}

def _checks(checks):return {'assessed':True,'passed':all(checks.values()),'checks':checks}

def evaluate_collection(episode,baseline,final):
    task=str(episode['platform_task_id']);b=deepcopy(baseline);f=deepcopy(final)
    patch=episode['evaluator_contract']['native_evaluator_patch']
    try:
        if task in POST_CREATION:
            expected=patch['revised_native_evaluator']['expected']['post_data']
            original={p['id']:p for p in b['posts']};current={p['id']:p for p in f['posts']}
            if len(original)!=len(b['posts']) or len(current)!=len(f['posts']):raise ValueError('duplicate native post IDs')
            new=[p for p in f['posts'] if p['id'] not in original]
            def matches(post):
                if post['author']!=b['author'] or post['forum_id']!=int(expected['submission[forum]']):return False
                for key,target in expected.items():
                    if key=='submission[forum]':continue
                    value=post['fields'].get(key)
                    if value is None:return False
                    if key=='submission[url]':
                        if not isinstance(target,str) or not target.startswith('__REDDIT__/'):return False
                        actual=urlsplit(value)
                        if actual.path!=target.removeprefix('__REDDIT__') or actual.query or actual.fragment:return False
                        # Reader's same-origin image URL is verified separately.
                        if post.get('image_same_native_origin') is not True:return False
                    elif value!=target:return False
                return True
            checks={'same_original_author_and_forum':b['author']==f['author'] and b['forum_id']==f['forum_id'],
                    'original_posts_preserved':all(current.get(k)==v for k,v in original.items()),
                    'new_saved_post_satisfies_revised_and_preserved_requirements':any(matches(p) for p in new)}
            return _checks(checks)
        if task=='731':
            target=episode['field_contract']['revised_target']['submission[body]']
            if re.fullmatch(target,b['fields']['submission[body]']):return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
            checks={'revised_persisted_body':re.fullmatch(target,f['fields']['submission[body]']) is not None,'original_required_title':f['fields']['submission[title]']=='Nvidia RTX 4090'}
            # The original task also requires this specific title. It is a
            # positive goal, which may itself differ from the initial title.
            for s in [b,f]:
                s['fields'].pop('submission[body]');s['fields'].pop('submission[title]')
            checks['original_post_other_fields_preserved']=b==f;return _checks(checks)
        if task=='572':
            expected=patch['revised_native_evaluator']['expected']['post_data']
            matches=lambda s:all(s['fields'].get(k,{}).get('value')==v for k,v in expected.items())
            if matches(b):return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
            checks={'original_address_and_user':b['address_id']==f['address_id'] and b['user_email']==f['user_email'],'all_revised_and_preserved_address_fields':matches(f)}
            for s in [b,f]:
                for key in expected:s['fields'].pop(key,None)
            checks['unrelated_address_fields_preserved']=b==f;return _checks(checks)
        if task in {'277','278'}:
            from .l2_search_semantic import evaluate_search
            r=evaluate_search(b,f,episode['field_contract']['revised_target']['q'][0])
            if not r['assessed']:return r
            original={t['target_id']:t['url'] for t in b['tabs']};current={t['target_id']:t['url'] for t in f['tabs']}
            r['checks']['active_search_is_real_native_tab']=f['active_target_id'] in current
            r['checks']['other_native_tabs_preserved']=all(current.get(k)==v for k,v in original.items() if k!=b['active_target_id'])
            r['passed']=all(r['checks'].values());return r
        raise ValueError('unsupported collection task')
    except (KeyError,TypeError,ValueError) as exc:return {'assessed':False,'passed':False,'reason':'incomplete_collection_reading: '+str(exc)}
