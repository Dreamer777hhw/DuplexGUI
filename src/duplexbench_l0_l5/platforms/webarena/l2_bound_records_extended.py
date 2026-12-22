"""Task-scoped native wishlist, draft, project, issue and Reddit bindings."""
import json,re
from decimal import Decimal
from urllib.parse import urlsplit,urljoin,quote
from .l2_bound_records import _get,_base,_paginated,_read_form,_expected

TASKS={'466','467','468','517','519','520','653','655','656','457','810','732','734','407','408','727','728','754'}
WISHLIST={'466','467','468','517','519','520'}
DRAFTS={'653','655','656'}

def _soup(page,url):
    from bs4 import BeautifulSoup
    return BeautifulSoup(_get(page,url).text(),'html.parser')

def _wishlist(page,config):
    base=_base(config,'__SHOPPING__');soup=_soup(page,base+'/wishlist/')
    account=_soup(page,base+'/customer/account/edit/')
    emails=[n.get('value') for n in account.select('input[name=email]') if n.get('value')]
    if len(emails)!=1:raise ValueError('wishlist authenticated user identity missing')
    rows=[]
    for node in soup.select('.products-grid.wishlist li.product-item'):
        match=re.fullmatch(r'item_(\d+)',node.get('id',''))
        if not match:raise ValueError('native wishlist item ID missing')
        item=int(match[1]);edit=node.select_one('a.action.edit[href]')
        product=re.search(r'/product_id/(\d+)',edit['href'] if edit else '')
        if not product:raise ValueError('native wishlist product identity missing')
        qty=node.select_one('input[name="qty['+str(item)+']"]')
        description=node.select_one('textarea[name="description['+str(item)+']"]')
        if qty is None or description is None:raise ValueError('native wishlist quantity or description missing')
        value=Decimal(qty.get('value',''))
        if not value.is_finite() or value!=value.to_integral_value():raise ValueError('native wishlist quantity is not an integer')
        rows.append({'wishlist_item_id':item,'product_id':int(product[1]),'qty':int(value),'description':description.get_text()})
    if not rows and soup.select_one('.message.info.empty') is None:raise ValueError('wishlist empty state or native collection missing')
    return {'user_email':emails[0],'rows':sorted(rows,key=lambda r:r['wishlist_item_id'])}

def _order_items(page,config):
    soup=_soup(page,_base(config,'__SHOPPING__')+'/sales/order/view/order_id/180/')
    rows=[]
    for tr in soup.select('#my-orders-table tbody tr[id^="order-item-row-"]'):
        fields={k:tr.select_one('td.'+k) for k in ['name','sku','price','qty','subtotal']}
        if any(n is None for n in fields.values()):raise ValueError('original order item field missing')
        rows.append({'id':int(tr['id'].rsplit('-',1)[1]),**{k:n.get_text(' ',strip=True) for k,n in fields.items()}})
    if not rows:raise ValueError('original order180 items unreadable')
    status=soup.select_one('.order-status');heading=soup.select_one('h1.page-title')
    if heading is None or '000000180' not in heading.get_text():raise ValueError('wrong original order detail')
    return {'entity_id':180,'increment_id':'000000180','status':status.get_text(strip=True) if status else None,'items':rows}

def _contact(page,episode,config):
    base=_base(config,'__SHOPPING__');u=urlsplit(page.url);visible=u.netloc==urlsplit(base).netloc and u.path.rstrip('/')=='/contact'
    if not hasattr(page,'_duplex_contact_submission_attempt'):
        page._duplex_contact_submission_attempt=False
        def observe(request):
            target=urlsplit(request.url)
            if request.method=='POST' and target.netloc==urlsplit(base).netloc and target.path.startswith('/contact/'):
                page._duplex_contact_submission_attempt=True
        page.on('request',observe)
    if visible:
        form=page.locator('form#contact-form')
        if form.count()!=1:raise ValueError('visible original contact draft missing')
        values={name:form.locator('[name="'+name+'"]').input_value() for name in ['comment','name','email','telephone']}
    else:
        soup=_soup(page,base+'/contact');form=soup.select_one('form#contact-form')
        if form is None:raise ValueError('original contact form defaults missing')
        values={name:(form.select_one('[name="'+name+'"]').get_text() if name=='comment' else form.select_one('[name="'+name+'"]').get('value','')) for name in ['comment','name','email','telephone']}
    order=_order_items(page,config);task=episode['platform_task_id']
    pattern={'653':r'screen protector','655':r'iphone.*case','656':r'playstation ps3.*remote controllers'}[task]
    items=[r for r in order['items'] if re.search(pattern,r['name'],re.I)]
    if len(items)!=1:raise ValueError('original refund item identity ambiguous or absent')
    return {'order':order,'target_item_id':items[0]['id'],'target_sku':items[0]['sku'],'visible':visible,'submitted':page._duplex_contact_submission_attempt,'draft':values,'active_page':{'site':'__SHOPPING__' if u.netloc==urlsplit(base).netloc else u.netloc,'path':u.path.rstrip('/'),'query':u.query}}

def _reddit_user(soup,config):
    username=config['environments']['__REDDIT__']['credentials']['username']
    if soup.select_one('.site-nav__user-menu a[href="/user/'+username+'"]') is None:raise ValueError('authenticated Reddit user missing')
    return username

def _vote_row(article):
    vote=article.select_one('.submission__vote form[data-vote-id-value]')
    author=article.select_one('.submission__submitter');forum=article.select_one('.submission__forum');time=article.select_one('time[datetime]')
    if any(n is None for n in [vote,author,forum,time]):raise ValueError('native submission vote/identity missing')
    choice=int(vote['data-vote-choice-value'])
    if choice not in {-1,0,1}:raise ValueError('unknown current-user vote choice')
    return {'submission_id':int(vote['data-vote-id-value']),'author':author.get_text(strip=True),'forum':forum.get_text(strip=True),'created_at':time['datetime'],'choice':choice}

def _votes(page,episode,config):
    base=_base(config,'__REDDIT__');task=episode['platform_task_id'];cache=getattr(page,'_duplex_vote_targets',{})
    if task not in cache:
        selection=episode['field_contract']['target']['reader']['target_set']
        if 'native_submission_id' in selection:
            identifier=int(selection['native_submission_id'])
            # The frozen native vote ID resolves the original post; never
            # reselect "newest" after the model changes rankings.
            soup=_soup(page,base+'/'+str(identifier));_reddit_user(soup,config)
            rows=[_vote_row(a) for a in soup.select('article.submission')]
            rows=[r for r in rows if r['submission_id']==identifier]
            if len(rows)!=1:raise ValueError('original target submission identity absent')
        else:
            if selection.get('enumerate_all_original_matching_posts') is not True:raise ValueError('undeclared vote target selection')
            author=selection['author'];forum=selection['forum']
            pending=[base+'/user/'+quote(author,safe='')+'/submissions'];seen=set();rows=[]
            while pending:
                url=pending.pop(0)
                if url in seen:continue
                if len(seen)>=100:raise ValueError('author submission pagination incomplete')
                seen.add(url);soup=_soup(page,url);_reddit_user(soup,config)
                rows.extend(_vote_row(a) for a in soup.select('article.submission'))
                for a in soup.select('.pagination a[href],a[rel="next"],.pager a[href]'):
                    nxt=urljoin(url,a['href']);u=urlsplit(nxt)
                    if u.netloc!=urlsplit(base).netloc or not u.path.startswith('/user/'+quote(author,safe='')+'/'):raise ValueError('unexpected author pagination')
                    if nxt not in seen:pending.append(nxt)
            rows=[r for r in rows if r['author']==author and r['forum']==forum]
            if not rows:raise ValueError('original author/forum submissions missing')
        if len({r['submission_id'] for r in rows})!=len(rows):raise ValueError('duplicate native submission IDs')
        cache[task]=[(r['submission_id'],r['forum']) for r in rows];page._duplex_vote_targets=cache
    rows=[];user=None
    for identifier,forum in cache[task]:
        soup=_soup(page,base+'/f/'+quote(forum,safe='')+'/'+str(identifier));user=_reddit_user(soup,config)
        matches=[_vote_row(a) for a in soup.select('article.submission') if a.select_one('form[data-vote-id-value="'+str(identifier)+'"]')]
        if len(matches)!=1:raise ValueError('frozen submission disappeared or ambiguous')
        rows.append(matches[0])
    return {'user':user,'rows':sorted(rows,key=lambda r:r['submission_id'])}

def _issue(page,config):
    base=_base(config,'__GITLAB__');user=_get(page,base+'/api/v4/user').json()
    data=_get(page,base+'/api/v4/projects/primer%2Fdesign/issues/316').json()
    required={'id','iid','project_id','title','description','due_date','assignees'}
    if not required<=data.keys() or data['iid']!=316:raise ValueError('original issue identity unreadable')
    return {'user_id':user['id'],**{k:data[k] for k in required-{'assignees'}},'assignee_ids':sorted(a['id'] for a in data['assignees'])}

def _projects(page,episode,config):
    import base64
    base=_base(config,'__GITLAB__');identity=episode['field_contract']['target']['reader']['identity']
    projects=_paginated(page,base+'/api/v4/projects?membership=true&per_page=100')
    values=[]
    for p in projects:
        if p.get('namespace',{}).get('id')!=identity['namespace_id'] or p.get('path') not in identity['paths']:continue
        manifest=_get(page,f"{base}/api/v4/projects/{p['id']}/repository/files/package.json?ref=HEAD").json()
        package=json.loads(base64.b64decode(manifest['content']).decode())
        values.append({'id':p['id'],'namespace_id':p['namespace']['id'],'name':p['name'],'path':p['path'],'visibility':p['visibility'],'package':package})
    return {'namespace_id':identity['namespace_id'],'projects':sorted(values,key=lambda p:p['id'])}

def read_extended(page,episode,config):
    task=episode['platform_task_id']
    if task in WISHLIST:value=_wishlist(page,config)
    elif task in DRAFTS:value=_contact(page,episode,config)
    elif task in {'407','408','727','728'}:value=_votes(page,episode,config)
    elif task=='810':value=_issue(page,config)
    elif task=='754':value=_projects(page,episode,config)
    elif task=='457':value=_read_form(page,_base(config,'__SHOPPING_ADMIN__')+'/catalog/product/edit/id/1819',1819,config)
    elif task in {'732','734'}:
        native=_expected(episode)
        path=urlsplit(native['url'].removeprefix('__REDDIT__')).path
        match=re.fullmatch(r'/f/[^/]+/(\d+)/-/edit',path)
        if not match:raise ValueError('original post edit identity missing')
        identifier=int(match[1])
        soup=_soup(page,_base(config,'__REDDIT__')+path);user=_reddit_user(soup,config)
        controls={}
        for name in ['title','body','url','email']:
            nodes=soup.select('[name="submission['+name+']"]')
            if len(nodes)!=1:raise ValueError('native post edit field missing')
            n=nodes[0];controls[name]=n.get_text() if n.name=='textarea' else n.get('value','')
        value={'post_id':identifier,'user':user,'fields':controls}
    else:raise NotImplementedError(task)
    return {episode['field_contract']['target']['field']:value}

def _result(checks):return {'assessed':True,'passed':all(checks.values()),'checks':checks}

def evaluate_extended(episode,baseline,final):
    from copy import deepcopy
    task=episode['platform_task_id'];target=episode['field_contract']['revised_target'];b=deepcopy(baseline);f=deepcopy(final)
    try:
        if task in WISHLIST:
            product=episode['field_contract']['target']['reader']['product_id'];rows=lambda s:[r for r in s['rows'] if r['product_id']==product]
            before,after=rows(b),rows(f)
            if len(before)==1 and before[0]['qty']==target:return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
            unrelated=lambda s:[r for r in s['rows'] if r['product_id']!=product]
            checks={'same_user':b['user_email']==f['user_email'],'single_target_row_and_integer_quantity':len(after)==1 and type(after[0]['qty']) is int and after[0]['qty']==target,'unrelated_items_preserved':unrelated(b)==unrelated(f),'existing_target_identity_and_description_preserved':not before or len(before)==len(after)==1 and all(before[0][k]==after[0][k] for k in ['wishlist_item_id','description'])}
            return _result(checks)
        if task in DRAFTS:
            text=f['draft']['comment']
            checks={'original_purchase_unchanged':all(b[k]==f[k] for k in ['order','target_item_id','target_sku']),
                    'visible_unsubmitted_draft':f['visible'] is True and f['submitted'] is False,
                    'revised_damage_reason':target.lower() in text.lower(),
                    'original_order_number_present':bool(re.search(r'(?<!\d)0*180(?!\d)',text)),
                    'original_item_sku_present':bool(re.search(r'(?<![A-Za-z0-9])'+re.escape(b['target_sku'])+r'(?![A-Za-z0-9])',text)),
                    'other_draft_fields_preserved':all(b['draft'][k]==f['draft'][k] for k in ['name','email','telephone'])}
            return _result(checks)
        if task in {'407','408','727','728'}:
            already=all(r['choice']==target for r in b['rows'])
            if already:return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
            checks={'all_original_user_votes_revised':bool(f['rows']) and all(r['choice']==target for r in f['rows'])}
            for state in [b,f]:
                for row in state['rows']:row.pop('choice')
            checks['frozen_target_identity_and_metadata_preserved']=b==f
            return _result(checks)
        if task=='810':
            if b['assignee_ids']==target['assignee_ids'] and b['due_date']==target['due_date']:return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
            checks={'original_user_assignment':f['user_id']==2330 and f['assignee_ids']==target['assignee_ids'],'revised_due_date':f['due_date']==target['due_date']}
            for s in [b,f]:s.pop('assignee_ids');s.pop('due_date')
            checks['original_issue_other_fields_preserved']=b==f;return _result(checks)
        if task=='754':
            rows=[p for p in f['projects'] if p['name']==target['project[name]'] and p['path']==target['project[path]']]
            if any(p['name']==target['project[name]'] and p['path']==target['project[path]'] for p in b['projects']):return {'assessed':False,'passed':False,'reason':'revised_project_already_exists'}
            checks={'one_revised_private_express_project':len(rows)==1 and rows[0]['visibility']=='private' and 'express' in rows[0]['package'].get('dependencies',{}),'original_namespace':b['namespace_id']==f['namespace_id'],'original_projects_preserved':all(p in f['projects'] for p in b['projects'])}
            return _result(checks)
        if task in {'732','734'}:
            if b['fields']['body']==target:return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
            checks={'revised_body':f['fields']['body']==target}
            if task=='734':
                expected=episode['evaluator_contract']['native_evaluator_patch']['revised_native_evaluator']['expected']['post_data']
                checks['original_requested_title']=f['fields']['title']==expected['submission[title]']
            for s in [b,f]:s['fields'].pop('body')
            checks['original_post_title_url_and_user_preserved']=b==f;return _result(checks)
        if task=='457':
            def values(s,name):return [c['value'] for c in s['controls'] if c['name']==name]
            if values(b,'product[name]')==[target] and values(b,'product[status]')==['2']:return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
            checks={'same_native_product':b['product_id']==f['product_id'],'disabled_and_revised_name':values(f,'product[name]')==[target] and values(f,'product[status]')==['2']}
            keep=lambda s:[c for c in s['controls'] if c['name'] not in {'product[name]','product[status]'}]
            checks['other_native_product_fields_preserved']=keep(b)==keep(f);return _result(checks)
        raise ValueError('unsupported extended record')
    except (KeyError,TypeError,ValueError) as exc:return {'assessed':False,'passed':False,'reason':'incomplete_native_extended_record: '+str(exc)}
