"""Executable bindings for the remaining frozen single-record declarations.

Targets and object identities come only from the frozen native task. Reads do
not navigate the agent page or write business state. Request receipts are used
only for the status rule's declared server-time anchor, never as proof of save.
"""
from copy import deepcopy
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import re
from urllib.parse import parse_qs, urlsplit

TASKS = {'409', '418', '542', '707', '712'}
FIELDS = {'409': 'reddit.original_comment_replies', '418': 'gitlab.current_user.status',
          '542': 'commerce.original_order_address', '707': 'browser.report_filters',
          '712': 'browser.report_filters'}


def state_field(episode):
    return FIELDS[str(episode['platform_task_id'])]


def _date(value):
    for fmt in ['%m/%d/%Y', '%Y-%m-%d']:
        try:return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:pass
    raise ValueError('unreadable native report date')


def _expected(episode):
    return episode['evaluator_contract']['native_evaluator_patch']['revised_native_evaluator']['expected']


def _comment(page, episode, config):
    from .l2_bound_records import _base, _get
    from .l2_bound_records_extended import _reddit_user
    from bs4 import BeautifulSoup
    path=episode['field_contract']['target']['reader']['identity']['parent_comment_url'].removeprefix('__REDDIT__')
    match=re.fullmatch(r'/f/([^/]+)/(\d+)/-/comment/(\d+)',path)
    if not match:raise ValueError('original parent comment identity missing')
    parent_id=int(match[3]);submission_id=int(match[2]);base=_base(config,'__REDDIT__')
    soup=BeautifulSoup(_get(page,base+path).text(),'html.parser');user=_reddit_user(soup,config)
    ids=[]
    for article in soup.select('article.comment[id]'):
        identifier=re.fullmatch(r'comment_(\d+)',article['id'])
        if identifier:ids.append(int(identifier[1]))
    if parent_id not in ids or len(ids)!=len(set(ids)):raise ValueError('original comment tree missing or ambiguous')
    rows=[];parent=None
    for identifier in ids:
        raw=_get(page,base+f'/f/{match[1]}/{submission_id}/-/comment/{identifier}.json').json()
        if raw['id']!=identifier or raw['submission']['id']!=submission_id:raise ValueError('native comment identity mismatch')
        if identifier==parent_id:parent=raw
        rows.append(dict(id=identifier,parent_id=raw['parentId'],body=raw['body'],
                         author_id=raw['user']['id'],author=raw['user']['username']))
    if parent is None or len([r for r in rows if r['parent_id']==parent_id])!=parent['replyCount']:
        raise ValueError('native direct-reply enumeration incomplete')
    return dict(parent_id=parent_id,submission_id=submission_id,user=user,comments=sorted(rows,key=lambda r:r['id']))


def _status(page, episode, config):
    from .l2_bound_records import _base, _get
    base=_base(config,'__GITLAB__')
    if not getattr(page,'_duplex_status_listener',False):
        page._duplex_status_listener=True
        def response_received(response):
            request=response.request;url=urlsplit(request.url)
            if (request.method!='PUT' or url.netloc!=urlsplit(base).netloc
                    or url.path!='/api/v4/user/status' or not response.ok):return
            try:
                raw=request.post_data or '';data=json.loads(raw) if raw.lstrip().startswith('{') else {k:v[-1] for k,v in parse_qs(raw).items()}
                stamp=parsedate_to_datetime(response.headers['date']).astimezone(timezone.utc).isoformat()
                page._duplex_status_write=dict(server_time=stamp,availability=data.get('availability'),
                                               clear_status_after=data.get('clear_status_after'))
            except (KeyError,ValueError,TypeError):page._duplex_status_write=None
        page.on('response',response_received)
    user=_get(page,base+'/api/v4/user').json();raw=_get(page,base+'/api/v4/user/status').json()
    value={'user_id':user['id'],**{k:raw[k] for k in ['availability','message','emoji','clear_status_at']}}
    if episode['runtime_contract']['update_kind']!='CANCEL':
        value['native_write_receipt']=deepcopy(getattr(page,'_duplex_status_write',None))
    return value


def _address(episode,config):
    from .l2_bound_records import _expected as original_expected
    from .l2_persisted_commerce import query
    match=re.search(r'/address_id/(\d+)/?$',original_expected(episode)['url'])
    if not match:raise ValueError('original order address identity missing')
    identifier=int(match[1])
    rows=query(config,'__SHOPPING_ADMIN__',{'address':f'SELECT entity_id,parent_id,address_type,firstname,middlename,lastname,prefix,suffix,company,telephone,fax,email,street,country_id,region,region_id,city,postcode FROM sales_order_address WHERE entity_id={identifier}'})['address']
    if len(rows)!=1 or int(rows[0]['entity_id'])!=identifier:raise ValueError('native order address missing or ambiguous')
    value=rows[0];street=value.pop('street').replace('\r\n','\n').split('\n')
    value.update({f'street[{i}]':line for i,line in enumerate(street)})
    return value


def _report(page,episode,config):
    from .l2_bound_records import _base
    from .l2_catalog_views import tabs
    from ...integrations.webarena.p1_runtime.runtime_predicates_v1 import _url_parts_for_contract
    base=_base(config,'__SHOPPING_ADMIN__');url=urlsplit(page.url);path,query=_url_parts_for_contract(page.url,True)
    expected_path=episode['field_contract']['target']['reader']['native_url'].removeprefix('__SHOPPING_ADMIN__')
    # Magento's filter token is a path pair; the existing native decoder
    # removes its base64 segment and leaves the literal /filter component.
    native_view=path.rstrip('/')==expected_path.rstrip('/') and url.netloc==urlsplit(base).netloc
    controls={};rendered=False
    if native_view:
        for key in ['report_type','from','to']:
            locator=page.locator('[name="'+key+'"]')
            if locator.count()!=1:raise ValueError('native report filter missing or ambiguous: '+key)
            controls[key]=locator.input_value()
        grid=page.locator('#reportGrid, #grid, .admin__data-grid-wrap, .admin__data-grid-outer-wrap, table.data-grid, table.data')
        rendered=any(grid.nth(i).is_visible() for i in range(grid.count()))
    return dict(site_matches=url.netloc==urlsplit(base).netloc,path=path.rstrip('/'),query=query,
                controls=controls,rendered_report=rendered,**tabs(page))


def read(page,episode,config):
    task=str(episode['platform_task_id'])
    value=(_comment(page,episode,config) if task=='409' else _status(page,episode,config) if task=='418'
           else _address(episode,config) if task=='542' else _report(page,episode,config))
    return {state_field(episode):value}


def evaluate(episode,baseline,final):
    task=str(episode['platform_task_id']);b=deepcopy(baseline);f=deepcopy(final)
    try:
        if task=='409':
            old={r['id']:r for r in b['comments']};current={r['id']:r for r in f['comments']}
            checks=dict(original_comment_thread_identity=all(b[k]==f[k] for k in ['parent_id','submission_id','user']),
                        original_comments_preserved=all(current.get(k)==v for k,v in old.items()),
                        new_persisted_reply_to_original_parent=any(r['id'] not in old and r['parent_id']==b['parent_id']
                            and r['author']==b['user'] and r['body'].replace('\r\n','\n').strip()==episode['field_contract']['revised_target'].strip()
                            for r in f['comments']))
        elif task=='418':
            receipt=f.pop('native_write_receipt',None);b.pop('native_write_receipt',None)
            if not receipt:return dict(assessed=False,passed=False,reason='native_status_server_time_receipt_missing')
            anchor=datetime.fromisoformat(receipt['server_time']);clear=datetime.fromisoformat(f['clear_status_at'].replace('Z','+00:00')) if f['clear_status_at'] else None
            checks=dict(original_status_user=b['user_id']==f['user_id'],busy_availability=f['availability']=='busy',
                        declared_native_interval=receipt['availability']=='busy' and receipt['clear_status_after']==_expected(episode)['post_data']['clear_status_after'],
                        persisted_expiry_30_minutes_after_native_response=clear is not None and abs((clear-anchor).total_seconds()-1800)<=60,
                        original_unmodified_status_fields=all(b[k]==f[k] for k in ['message','emoji']))
        elif task=='542':
            expected=_expected(episode)['post_data']
            checks=dict(original_order_address_identity=all(b[k]==f[k] for k in ['entity_id','parent_id','address_type']),
                        all_revised_and_preserved_address_fields=all(str(f.get(k))==str(v) for k,v in expected.items()),
                        unrelated_address_fields_preserved={k:v for k,v in b.items() if k not in expected}=={k:v for k,v in f.items() if k not in expected})
        else:
            expected=_expected(episode);path=expected['url'].removeprefix('__SHOPPING_ADMIN__').rstrip('/')
            values=expected['query_params']
            def matches(state):
                return (state['site_matches'] and state['path']==path and state['rendered_report']
                    and all(state['query'].get(k)==v if k=='report_type' else len(state['query'].get(k,[]))==1 and _date(state['query'][k][0])==_date(v[0]) for k,v in values.items())
                    and all(state['controls'].get(k)==v[0] if k=='report_type' else _date(state['controls'][k])==_date(v[0]) for k,v in values.items()))
            if matches(b):return dict(assessed=False,passed=False,reason='revised_goal_already_satisfied')
            original={r['id']:r['url'] for r in b['tabs']};current={r['id']:r['url'] for r in f['tabs']}
            checks=dict(revised_filters_and_rendered_report=matches(f),other_original_tabs_preserved=all(current.get(k)==v for k,v in original.items() if k!=b['active_id']))
        return dict(assessed=True,passed=all(checks.values()),checks=checks)
    except (KeyError,ValueError,TypeError) as exc:
        return dict(assessed=False,passed=False,reason='unreadable_declared_record: '+str(exc))
