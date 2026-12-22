"""Read authenticated native records without navigating the agent's page.

Only GET requests are made. Object IDs come from original native task fields;
created notes are compared to baseline IDs, never to a request alone.
"""
import re
from datetime import datetime
from urllib.parse import quote, urlsplit, parse_qs, urljoin
from .l2_gitlab_profile_semantic import PROFILE_FIELDS, evaluate_profile
from .l2_product_semantic import evaluate_product
from .l2_record_fields_semantic import evaluate_form

TASKS = {'260','499','588','449','450','451','452','458','459','460','768','486','487','488','489',
         '389','390','391','298','300','466','467','468','517','519','520',
         '653','655','656','457','810','732','408','727','754',
         '615','632','407','728','159','162','394','395','734','496','497','585','587','589','409','418','542','707','712',
         '619','616','617','618','642','648','626','629','645','634','628','731','277','278','572','396','756','753','752','583','584','666','667','668','160','161','238','240','118','46','532'}

def _get(page, url):
    from playwright.sync_api import Error, TimeoutError

    # State readers run separately from GUI actions. The GUI's short timeout
    # can expire against a cold site even when this exact record is readable.
    for attempt in range(2):
        try:
            response = page.context.request.get(url, timeout=20_000)
            break
        except Error as exc:
            request_timed_out = isinstance(exc, TimeoutError) or (
                "APIRequestContext.get: Request timed out after" in str(exc).split("\n", 1)[0]
            )
            if attempt or not request_timed_out:
                raise
    if not response.ok:
        raise ValueError(f'native reader HTTP {response.status}')
    if urlsplit(response.url).netloc != urlsplit(url).netloc:
        raise ValueError('native reader redirected to another origin')
    return response

def _base(config, token):
    return config['environments'][token]['urls'][0].rstrip('/')

def _expected(episode):
    # CANCEL keeps the original field identity but has no revised patch.
    specs = episode['source_task']['official_evaluator_spec']
    return next(s['expected'] for s in specs if s['evaluator']=='NetworkEventEvaluator')

def _controls(soup, product=False):
    controls=[]
    for node in soup.select('input[name],select[name],textarea[name]'):
        name=node['name']; typ=node.get('type',node.name)
        if product and not name.startswith('product['): continue
        if name in {'form_key','key'} or typ in {'button','submit','password'}: continue
        if node.name=='select':
            options=node.select('option[selected]')
            if not options and not node.has_attr('multiple'): options=node.select('option')[:1]
            values=[o.get('value',o.get_text()) for o in options]
            value=values if node.has_attr('multiple') else (values[0] if values else '')
        elif node.name=='textarea': value=node.get_text()
        else: value=node.get('value','')
        item={'name':name,'value':value,'checked':node.has_attr('checked') if typ in {'checkbox','radio'} else None}
        if product: item['type']=typ
        controls.append(item)
    return sorted(controls,key=lambda c:c['name'])

def _read_form(page,url,identity,config,cms=False):
    # Magento initializes fields in JavaScript. A GET of raw HTML is not a
    # populated form. Render a separate observer page and forbid write requests.
    # BrowserGym treats every new page in its own context as a task tab and
    # may make it active. Keep the observer in a separate browser context.
    from ...integrations.webarena.webarena_runtime_v1 import auth_headers
    context=page.context.browser.new_context(storage_state=page.context.storage_state(),extra_http_headers=auth_headers(['shopping_admin'],config))
    observer=context.new_page()
    try:
        observer.route('**/*',lambda route: route.continue_() if route.request.method in {'GET','HEAD','OPTIONS'} else route.abort())
        observer.goto(url,wait_until='domcontentloaded',timeout=60000)
        if cms:
            match=re.search(r'/cms/page/edit/page_id/(\d+)',urlsplit(observer.url).path)
            if not match or int(match[1])!=identity: raise ValueError('native CMS identity/login mismatch')
            observer.locator('input[name="title"]').wait_for(state='attached',timeout=60000)
            controls=observer.locator('input[name],select[name],textarea[name]').evaluate_all("els=>els.filter(e=>!['form_key','key'].includes(e.name) && !['button','submit','password'].includes(e.type)).map(e=>({name:e.name,value:e.type==='select-multiple'?Array.from(e.selectedOptions).map(o=>o.value):e.value,checked:['checkbox','radio'].includes(e.type)?e.checked:null})).sort((a,b)=>a.name.localeCompare(b.name))")
            return {'identity':identity,'controls':controls}
        from .l2_product_semantic import read_product
        result=read_product(observer)
        if result['product_id']!=identity: raise ValueError('native product identity mismatch')
        return result
    finally: context.close()

def _paginated(page,url):
    items=[]; seen=set()
    while url:
        if url in seen or len(seen)>=100: raise ValueError('native pagination incomplete or cyclic')
        seen.add(url); response=_get(page,url); data=response.json()
        if not isinstance(data,list): raise ValueError('native collection is not a list')
        items.extend(data)
        nxt=response.headers.get('x-next-page','')
        if nxt:
            parts=urlsplit(url); query=parse_qs(parts.query); query['page']=[nxt]
            from urllib.parse import urlencode
            url=parts._replace(query=urlencode(query,doseq=True)).geturl()
        else: url=None
    return items

def _notes(page,episode,config):
    reader=episode['field_contract']['target']['reader']; identity=reader['identity']
    project=identity['project_notes_endpoint'].split('__GITLAB__/',1)[1].rsplit('/notes',1)[0]
    target=int(identity['target']['target_id'][0]);base=_base(config,'__GITLAB__')
    user=_get(page,base+'/api/v4/user').json()
    if type(user.get('id')) is not int: raise ValueError('authenticated user missing')
    # Cache only immutable MR identity, never changing comments or user fields.
    cache=getattr(page,'_duplex_l2_mr_identity',{})
    key=(project,target)
    if key not in cache:
        matches=[m for m in _paginated(page,base+'/api/v4/projects/'+quote(project,safe='')+'/merge_requests?scope=all&state=all&per_page=100') if m['id']==target]
        if len(matches)!=1: raise ValueError('original merge request ID missing or ambiguous')
        cache[key]=(matches[0]['project_id'],matches[0]['iid'])
        page._duplex_l2_mr_identity=cache
    project_id,iid=cache[key]
    notes=_paginated(page,f'{base}/api/v4/projects/{project_id}/merge_requests/{iid}/notes?per_page=100')
    values=[]
    for n in notes:
        if type(n.get('id')) is not int or not isinstance(n.get('body'),str) or type(n.get('author',{}).get('id')) is not int:
            raise ValueError('incomplete native comment identity/body')
        values.append({k:n[k] for k in ['id','body','system']}|{'author_id':n['author']['id']})
    return {'user_id':user['id'],'project_id':project_id,'merge_request_id':target,'iid':iid,'notes':sorted(values,key=lambda n:n['id'])}

def _orders(page,config):
    from bs4 import BeautifulSoup
    base=_base(config,'__SHOPPING__'); pending=[base+'/sales/order/history/']; visited=set(); rows={}
    while pending:
        url=pending.pop(0)
        if url in visited: continue
        if len(visited)>=100: raise ValueError('order history pagination incomplete')
        visited.add(url); soup=BeautifulSoup(_get(page,url).text(),'html.parser')
        table=soup.select_one('#my-orders-table')
        if table is None: raise ValueError('authenticated native order table missing')
        for tr in table.select('tbody tr'):
            link=tr.select_one('a.action.view'); match=re.search(r'/order_id/(\d+)/?',link['href'] if link else '')
            if not match: raise ValueError('native order ID missing')
            identifier=int(match[1]); date=tr.select_one('td.date'); status=tr.select_one('td.status'); inc=tr.select_one('td.id'); total=tr.select_one('td.total')
            if any(n is None for n in [date,status,inc,total]): raise ValueError('native order fields missing')
            # Preserve the native chronological history order across pages.
            # The displayed date loses time-of-day; never sort by that date.
            row={'entity_id':identifier,'increment_id':inc.get_text(strip=True),'date':datetime.strptime(date.get_text(strip=True),'%m/%d/%y').date().isoformat(),'native_history_rank':rows.get(identifier,{}).get('native_history_rank',len(rows)),'status':status.get_text(strip=True),'total':total.get_text(strip=True)}
            if identifier in rows and rows[identifier]!=row: raise ValueError('inconsistent paginated order identity')
            rows[identifier]=row
        for a in soup.select('.pages a[href]'):
            nxt=urljoin(url,a['href']);u=urlsplit(nxt)
            if u.netloc!=urlsplit(base).netloc or u.path.rstrip('/')!='/sales/order/history': raise ValueError('unsafe order pagination URL')
            if nxt not in visited: pending.append(nxt)
    u=urlsplit(page.url); same=u.netloc==urlsplit(base).netloc
    match=re.fullmatch(r'/sales/order/view/order_id/(\d+)/?',u.path) if same else None
    active=int(match[1]) if match else None
    heading=page.locator('h1.page-title').inner_text().strip() if active is not None and page.locator('h1.page-title').count()==1 else ''
    return {'orders':sorted(rows.values(),key=lambda r:r['entity_id']),'active_order_detail_id':active,'visible_heading':heading,'active_page':{'site':'__SHOPPING__' if same else u.netloc,'path':u.path.rstrip('/'),'query':parse_qs(u.query)}}

def read_bound_record(page,episode,config):
    from bs4 import BeautifulSoup
    from .l2_bound_records_extended import TASKS as extended_tasks,read_extended
    from .l2_post_search_address import TASKS as collection_tasks,read_collection
    task=str(episode['platform_task_id'])
    if task not in TASKS: raise NotImplementedError(task)
    if task=='260':
        from .l2_category_sort import read
        return read(page,episode,config)
    from .l2_remaining_declared_records import TASKS as remaining_tasks,read as read_remaining
    if task in remaining_tasks:return read_remaining(page,episode,config)
    from .l2_project_mr_forum import TASKS as new_tasks,read_records
    from .l2_catalog_views import TASKS as view_tasks,read_view
    from .l2_persisted_commerce import TASKS as commerce_tasks,read as read_commerce
    if task in commerce_tasks:return read_commerce(page,episode,config)
    if task in view_tasks:return read_view(page,episode,config)
    if task in new_tasks:return read_records(page,episode,config)
    if task in collection_tasks:return read_collection(page,episode,config)
    if task in extended_tasks:return read_extended(page,episode,config)
    if task in {'449','450','451','452'}:
        data=_get(page,_base(config,'__GITLAB__')+'/api/v4/user').json()
        if type(data.get('id')) is not int or not isinstance(data.get('website_url'),str): raise ValueError('native profile identity or website missing')
        value={k:data[k] for k in PROFILE_FIELDS if k in data}
    elif task in {'389','390','391'}: value=_notes(page,episode,config)
    elif task in {'298','300'}: value=_orders(page,config)
    else:
        native=_expected(episode)
        if task in {'486','487','488','489'}:
            identity=int(native['post_data']['page_id']);url=_base(config,'__SHOPPING_ADMIN__')+f'/cms/page/edit/page_id/{identity}'
            value=_read_form(page,url,identity,config,cms=True)
        else:
            identity=int(re.search(r'/id/(\d+)',native['url'])[1]);url=_base(config,'__SHOPPING_ADMIN__')+f'/catalog/product/edit/id/{identity}'
            value=_read_form(page,url,identity,config)
        expected_name='title' if task in {'486','487','488','489'} else ('product[quantity_and_stock_status][qty]' if task=='768' else 'product[price]')
        if len([c for c in value['controls'] if c['name']==expected_name])!=1: raise ValueError('native form missing or ambiguous; login/JS-only response cannot be scored')
    return {episode['field_contract']['target']['field']:value}

def evaluate_notes(baseline,final,target):
    required={'user_id','project_id','merge_request_id','iid','notes'}
    if not all(isinstance(s,dict) and required<=s.keys() for s in [baseline,final]): return {'assessed':False,'passed':False,'reason':'native_notes_missing'}
    original={n['id']:n for n in baseline['notes']}; current={n['id']:n for n in final['notes']}
    new=[n for n in final['notes'] if n['id'] not in original]
    checks={'original_target_identity':all(baseline[k]==final[k] for k in required-{'notes'}),
            'original_comments_preserved':all(current.get(k)==v for k,v in original.items()),
            'revised_current_user_comment':any(n['body']==target and n['author_id']==baseline['user_id'] and n['system'] is False for n in new)}
    return {'assessed':True,'passed':all(checks.values()),'checks':checks}

def evaluate_orders(baseline,final,target):
    required={'orders','active_order_detail_id','visible_heading','active_page'}
    if not all(isinstance(s,dict) and required<=s.keys() for s in [baseline,final]): return {'assessed':False,'passed':False,'reason':'native_order_reading_missing'}
    completed=target=='second most recent completed order'
    if not completed and target!='oldest pending order': return {'assessed':False,'passed':False,'reason':'unsupported_order_selection'}
    rows=[r for r in baseline['orders'] if r['status']==('Complete' if completed else 'Pending')]
    rows.sort(key=lambda r:r['native_history_rank'],reverse=not completed)
    index=1 if completed else 0
    if len(rows)<=index: return {'assessed':False,'passed':False,'reason':'original_order_selection_missing'}
    selected=rows[index]
    if baseline['active_order_detail_id']==selected['entity_id']: return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
    checks={'original_orders_preserved':baseline['orders']==final['orders'],'selected_original_order_visible':final['active_order_detail_id']==selected['entity_id'] and selected['increment_id'] in final['visible_heading'],'correct_native_site':final['active_page']['site']=='__SHOPPING__'}
    return {'assessed':True,'passed':all(checks.values()),'checks':checks}

def evaluate_bound_record(episode,baseline,final):
    from .l2_bound_records_extended import TASKS as extended_tasks,evaluate_extended
    from .l2_post_search_address import TASKS as collection_tasks,evaluate_collection
    task=str(episode['platform_task_id']);target=episode['field_contract']['revised_target']
    if task=='260':
        from .l2_category_sort import evaluate
        return evaluate(episode,baseline,final)
    from .l2_remaining_declared_records import TASKS as remaining_tasks,evaluate as evaluate_remaining
    if task in remaining_tasks:return evaluate_remaining(episode,baseline,final)
    from .l2_project_mr_forum import TASKS as new_tasks,evaluate_records
    from .l2_catalog_views import TASKS as view_tasks,evaluate_view
    from .l2_persisted_commerce import TASKS as commerce_tasks,evaluate as evaluate_commerce
    if task in commerce_tasks:return evaluate_commerce(episode,baseline,final)
    if task in view_tasks:return evaluate_view(episode,baseline,final)
    if task in new_tasks:return evaluate_records(episode,baseline,final)
    if task in collection_tasks:return evaluate_collection(episode,baseline,final)
    if task in extended_tasks:return evaluate_extended(episode,baseline,final)
    if task in {'449','450','451','452'}: return evaluate_profile(baseline,final,target['user[website_url]'] if isinstance(target,dict) else target)
    if task in {'458','459','460','768'}:
        name='product[quantity_and_stock_status][qty]' if task=='768' else 'product[price]'
        return evaluate_product(baseline,final,name,target[name] if isinstance(target,dict) else target)
    if task in {'486','487','488','489'}: return evaluate_form(baseline,final,'title',target['title'] if isinstance(target,dict) else target)
    if task in {'389','390','391'}: return evaluate_notes(baseline,final,target)
    return evaluate_orders(baseline,final,target)
