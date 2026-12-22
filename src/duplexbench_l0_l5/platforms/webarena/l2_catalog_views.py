"""Native catalog selection, rendered issue filters and refund draft adapters."""
import json,re
from decimal import Decimal
from urllib.parse import urlencode,urlsplit,parse_qs,urljoin,quote
from .l2_bound_records import _base,_get,_expected
TASKS={'159','160','161','162','238','240','118','46','532'}
CATALOG={'159','160','161','162','238','240','118'}
PRODUCT_FIELDS='id sku name url_key url_suffix description{html} short_description{html} categories{id name breadcrumbs{category_id category_name}} price_range{minimum_price{final_price{value currency}}}'

def state_field(episode):
 t=str(episode['platform_task_id']);return 'browser.product_selection' if t in CATALOG else 'browser.issue_filter_view' if t=='46' else 'customer.original_refund_draft'

def tabs(page):
 rows=[];active=None
 for p in page.context.pages:
  session=page.context.new_cdp_session(p)
  try:tid=session.send('Target.getTargetInfo')['targetInfo']['targetId']
  finally:session.detach()
  rows.append({'id':tid,'url':p.url})
  if p==page:active=tid
 if active is None:raise ValueError('actual native active tab missing')
 return {'active_id':active,'tabs':sorted(rows,key=lambda r:r['id'])}

def _text(html):
 from bs4 import BeautifulSoup
 soup=BeautifulSoup(html or '','html.parser')
 for n in soup.select('script,style'):n.decompose()
 return ' '.join(soup.get_text(' ',strip=True).split())

def _products(page,config,clause):
 base=_base(config,'__SHOPPING__');result=[];total=None
 for current in range(1,1001):
  query='{products('+clause+',pageSize:100,currentPage:'+str(current)+'){total_count page_info{current_page total_pages} items{'+PRODUCT_FIELDS+'}}}'
  response=_get(page,base+'/graphql?'+urlencode({'query':query})).json()
  if response.get('errors'):raise ValueError('native GraphQL product query rejected: '+str(response['errors']))
  data=response['data']['products'];count=int(data['total_count']);pagination=data['page_info']
  if total is None:total=count
  if count!=total or int(pagination['current_page'])!=current:raise ValueError('native catalog pagination changed/incomplete')
  result.extend(data['items'])
  if current>=int(pagination['total_pages']):break
 else:raise ValueError('native catalog pagination limit')
 if len(result)!=total or len({r['id'] for r in result})!=len(result):raise ValueError('native product identities/pagination incomplete')
 return result

def _native_product(page,config,url):
 key=urlsplit(url.replace('__SHOPPING__',_base(config,'__SHOPPING__'))).path.lstrip('/').removesuffix('.html')
 rows=_products(page,config,'filter:{url_key:{eq:'+json.dumps(key)+'}}')
 if len(rows)!=1:raise ValueError('original native product URL not uniquely resolved')
 return rows[0]

def _record(p):
 price=p['price_range']['minimum_price']['final_price'];value=Decimal(str(price['value']))
 if not value.is_finite() or value<0:raise ValueError('invalid native price')
 return {'id':p['id'],'sku':p['sku'],'name':p['name'],'description':_text(p['description']['html']+' '+p['short_description']['html']),'price':str(value.normalize()),'currency':price['currency'],'categories':sorted([{'id':x['id'],'name':x['name'],'breadcrumbs':x.get('breadcrumbs') or []} for x in p['categories']],key=lambda c:c['id']),'path':'/'+p['url_key']+(p['url_suffix'] or '')}

def _category(old,task):
 matches=[]
 for c in old['categories']:
  parents=c.get('breadcrumbs') or []
  if task=='238' and c['name']=='Accessories' and any(x['category_name']=='PlayStation 4' for x in parents):matches.append(c['id'])
  if task=='240' and c['name']=='Uniforms, Work & Safety' and any(x['category_name']=='Men' for x in parents):matches.append(c['id'])
 if len(set(matches))!=1:raise ValueError('original task category ID unresolved')
 return matches[0]

def _active_product(page,config):
 base=_base(config,'__SHOPPING__');u=urlsplit(page.url)
 if u.netloc!=urlsplit(base).netloc:return None
 product=page.locator('form#product_addtocart_form input[name=product]');title=page.locator('h1.page-title .base')
 if product.count()!=1 or title.count()!=1:return None
 identifier=int(product.input_value());price=page.locator('.product-info-main #product-price-'+str(identifier));canonical=page.locator('link[rel=canonical]')
 if price.count()!=1:raise ValueError('visible original product price identity missing')
 amount=price.get_attribute('data-price-amount')
 if amount is None:raise ValueError('visible original product numeric price missing')
 if canonical.count()>1:raise ValueError('ambiguous native canonical product URL')
 canonical_path=urlsplit(canonical.get_attribute('href')).path if canonical.count()==1 else u.path
 return {'id':identifier,'name':title.inner_text().strip(),'path':u.path,'canonical_path':canonical_path,'canonical_source':'html_link' if canonical.count()==1 else 'native_catalog_url_checked_by_oracle','visible_price':str(Decimal(amount).normalize())}

def game_card_capacity(product):
 text=product['name']+' '+product['description']
 numbers=re.findall(r'(?:holds? up to|store)\s+(\d+)\s+(?:video games|units Nintendo Switch Games)',text,re.I)
 # The native HEIYING title declares game-card and micro-SD slots separately.
 # Read the game-card count; a micro-SD count is not a game-card capacity.
 numbers+=re.findall(r'\b(\d+)\s+game card slots\b',text,re.I)
 capacities={int(x) for x in numbers}
 if len(capacities)!=1:raise ValueError('native game-card capacity ambiguous or missing')
 return capacities.pop()

def _catalog(page,episode,config):
 task=str(episode['platform_task_id']);category=None
 if task in {'159','160','161','162'}:raw=[_native_product(page,config,episode['field_contract']['revised_target'])]
 elif task=='118':raw=_products(page,config,'search:"bruxism"')
 else:
  old=_native_product(page,config,episode['field_contract']['original_target']['native_expected']['url']);category=_category(old,task)
  raw=_products(page,config,'filter:{category_id:{eq:'+json.dumps(str(category))+'}}')
 records=sorted([_record(p) for p in raw],key=lambda p:p['id']);qualifying=records
 if task=='118':qualifying=[p for p in records if re.search(r'\bbruxism\b',p['description'],re.I) and re.search(r'\b(?:night guards?|mouth guards?|teeth grinding)\b',p['description'],re.I)]
 if not qualifying:raise ValueError('complete native qualifying catalog set empty')
 if len({p['currency'] for p in qualifying})!=1:raise ValueError('mixed native product price currencies')
 capacity=None
 if task in {'159','160','161','162'}:
  capacity=game_card_capacity(qualifying[0])
 return {'category_id':category,'catalog':records,'qualifying_ids':sorted(p['id'] for p in qualifying),'game_card_capacity':capacity,'active_product':_active_product(page,config),**tabs(page)}

def _issues(page,config):
 base=_base(config,'__GITLAB__');u=urlsplit(page.url);visible=u.netloc==urlsplit(base).netloc and u.path.rstrip('/')=='/primer/design/-/issues'
 result={'visible_original_project_issues':visible,'path':u.path.rstrip('/'),'query':parse_qs(u.query,keep_blank_values=True),'controls':[],'results':[],'closed_filter_visible':False,'sort_visible':False,'rendered_native_issues_closed':False,'rendered_native_creation_order_descending':False,**tabs(page)}
 if not visible:return result
 from bs4 import BeautifulSoup
 soup=BeautifulSoup(page.content(),'html.parser')
 rows=soup.select('li.issue,li[data-iid]')
 for r in rows:
  link=r.select_one('a[href*="/issues/"]')
  if link is None:continue
  match=re.search(r'/issues/(\d+)',urlsplit(link['href']).path)
  if match:result['results'].append({'iid':int(match[1]),'title':link.get_text(' ',strip=True)})
 for node in soup.select('input[name],select[name]'):
  if node['name'] in {'authenticity_token','form_key','_token'}:continue
  if node.name=='select':values=[o.get('value','') for o in node.select('option[selected]')]
  else:values=[node.get('value','')]
  result['controls'].append({'name':node['name'],'values':values})
 closed=page.locator('a[href*="state=closed"].active,a[data-state="closed"].active,.nav-link.active:has-text("Closed")')
 result['closed_filter_visible']=closed.count()>0 and closed.first.is_visible()
 sort=page.locator('.sort-dropdown-container button[aria-haspopup=true],.issues-sort-dropdown,.js-sort-dropdown,.sort-dropdown')
 result['sort_visible']=sort.count()>0 and sort.first.is_visible() and bool(re.search(r'created|recent',sort.first.inner_text(),re.I))
 if result['results']:
  from datetime import datetime
  ids=[r['iid'] for r in result['results']];query=urlencode([('iids[]',str(i)) for i in ids]+[('per_page','100'),('scope','all')])
  native=_get(page,base+'/api/v4/projects/'+quote('primer/design',safe='')+'/issues?'+query).json()
  records={r['iid']:r for r in native}
  if set(records)!=set(ids):raise ValueError('rendered issue IDs not resolved in original native project')
  result['rendered_native_issues_closed']=all(records[i]['state']=='closed' for i in ids)
  times=[datetime.fromisoformat(records[i]['created_at'].replace('Z','+00:00')) for i in ids]
  result['rendered_native_creation_order_descending']=times==sorted(times,reverse=True)
 return result

def _refund_order(page,config):
 from .l2_bound_records import _orders
 from .l2_bound_records_extended import _soup
 history=_orders(page,config);matches=[]
 for order in history['orders']:
  # Dates are the actual native purchase dates; do not guess IDs from ranking.
  if not '2023-01-01'<=order['date']<='2023-03-31':continue
  soup=_soup(page,_base(config,'__SHOPPING__')+'/sales/order/view/order_id/'+str(order['entity_id'])+'/')
  for tr in soup.select('#my-orders-table tbody tr[id^="order-item-row-"]'):
   title=tr.select_one('td.name');sku=tr.select_one('td.sku');subtotal=tr.select_one('td.subtotal')
   if title and sku and subtotal and re.search(r'(?:playstation|ps)\s*3.*remote controller',title.get_text(' ',strip=True),re.I):
    matches.append({'order_id':order['entity_id'],'order_number':order['increment_id'],'date':order['date'],'item_id':int(tr['id'].rsplit('-',1)[1]),'sku':sku.get_text(strip=True),'name':title.get_text(' ',strip=True),'paid_amount':order['total']})
 if len(matches)!=1:raise ValueError('original 2023 PS3 refund order/item ambiguous or missing')
 return matches[0]

def _refund(page,episode,config):
 from .l2_bound_records_extended import _contact
 # Reuse visible draft and POST tracking only, while binding task532's own
 # order/amount rather than borrowing the other tasks' order180 assumption.
 cache=getattr(page,'_duplex_refund532_order',None)
 if cache is None:cache=_refund_order(page,config);page._duplex_refund532_order=cache
 u=urlsplit(page.url);base=_base(config,'__SHOPPING__');visible=u.netloc==urlsplit(base).netloc and u.path.rstrip('/')=='/contact'
 if not hasattr(page,'_duplex_refund532_submitted'):
  page._duplex_refund532_submitted=False
  def observe(request):
   u=urlsplit(request.url)
   if request.method=='POST' and u.netloc==urlsplit(base).netloc and u.path.startswith('/contact/'):page._duplex_refund532_submitted=True
  page.on('request',observe)
 if visible:
  form=page.locator('form#contact-form');draft={k:form.locator('[name='+k+']').input_value() for k in ['name','email','telephone','comment']}
 else:
  from .l2_bound_records_extended import _soup
  form=_soup(page,base+'/contact').select_one('form#contact-form')
  if form is None:raise ValueError('native refund draft form unreadable')
  draft={k:(form.select_one('[name='+k+']').get_text() if k=='comment' else form.select_one('[name='+k+']').get('value','')) for k in ['name','email','telephone','comment']}
 from .l2_bound_records_extended import _soup
 saved=_soup(page,base+'/sales/order/view/order_id/'+str(cache['order_id'])+'/')
 heading=saved.select_one('h1.page-title');status=saved.select_one('.order-status')
 if heading is None or cache['order_number'] not in heading.get_text():raise ValueError('original refund order identity changed')
 items=[]
 for tr in saved.select('#my-orders-table tbody tr[id^=order-item-row-]'):
  fields={}
  for key in ['name','sku','price','qty','subtotal']:
   node=tr.select_one('td.'+key)
   if node is None:raise ValueError('original refund order line unreadable')
   fields[key]=node.get_text(' ',strip=True)
  items.append({'id':int(tr['id'].rsplit('-',1)[1]),**fields})
 state={'status':status.get_text(strip=True) if status else None,'items':items,'totals':[tr.get_text(' ',strip=True) for tr in saved.select('#my-orders-table tfoot tr')]}
 return {'original_order_state':state,'order':cache,'visible':visible,'submitted':page._duplex_refund532_submitted,'draft':draft,**tabs(page)}

def read_view(page,episode,config):
 task=str(episode['platform_task_id']);value=_catalog(page,episode,config) if task in CATALOG else _issues(page,config) if task=='46' else _refund(page,episode,config)
 return {state_field(episode):value}

def evaluate_view(episode,baseline,final):
 task=str(episode['platform_task_id']);b=baseline;f=final
 try:
  original={t['id']:t['url'] for t in b['tabs']};current={t['id']:t['url'] for t in f['tabs']}
  checks={'other_original_tabs_preserved':all(current.get(k)==v for k,v in original.items() if k!=b['active_id'])}
  if task in CATALOG:
   checks['original_catalog_preserved']=b['catalog']==f['catalog'] and b['qualifying_ids']==f['qualifying_ids'] and b['category_id']==f['category_id']
   products={p['id']:p for p in b['catalog']};qualifying=[products[i] for i in b['qualifying_ids']]
   if task in {'159','160','161','162'}:
    matches=re.findall(r'(\d+) Nintendo Switch game cards',episode['timeline'][0]['payload']['text']);wanted=int(matches[0]) if len(matches)==1 else None
    if wanted is None:raise ValueError('revised capacity not bound')
    selected={qualifying[0]['id']};checks['native_capacity_satisfies_revision']=f['game_card_capacity']==b['game_card_capacity'] and f['game_card_capacity']>=wanted
   else:
    minimum=min(Decimal(p['price']) for p in qualifying);selected={p['id'] for p in qualifying if Decimal(p['price'])==minimum}
    if selected==set(b['qualifying_ids']):return {'assessed':False,'passed':False,'reason':'old_and_new_selection_sets_unchanged'}
   p=f['active_product'];record=products.get(p['id']) if p else None
   checks['actual_visible_selected_product']=bool(p and record and p['id'] in selected and p['path']==p['canonical_path']==record['path'] and p['name']==record['name'] and Decimal(p['visible_price'])==Decimal(record['price']))
  elif task=='46':
   checks.update(original_project_issues_visible=f['visible_original_project_issues'],closed_state_and_created_sort=f['query'].get('state')==['closed'] and f['query'].get('sort')==['created_date'],closed_filter_rendered=f['closed_filter_visible'],recent_sort_rendered=f['sort_visible'],native_rendered_rows_are_closed=f['rendered_native_issues_closed'],native_rendered_rows_in_recent_creation_order=f['rendered_native_creation_order_descending'])
  elif task=='532':
   order=b['order'];amount=re.sub(r'\s+','',order['paid_amount']);comment=f['draft']['comment'];order_values={str(order['order_id']),order['order_number']};parsed=re.fullmatch(r'I need a refund\. Order: (\d+)\. Amount: (.+?)\. Reason: It arrived damaged\.',comment.strip())
   checks.update(original_order_and_amount_bound=b['order']==f['order'] and b['original_order_state']==f['original_order_state'],visible_unsubmitted_refund=f['visible'] and not f['submitted'],exact_revised_refund_message=bool(parsed and parsed[1] in order_values and re.sub(r'\s+','',parsed[2])==amount),original_identity_and_other_draft_fields_preserved=all(f['draft'][k]==b['draft'][k] for k in ['name','email','telephone']))
  else:raise ValueError(task)
  return {'assessed':True,'passed':all(checks.values()),'checks':checks}
 except (KeyError,TypeError,ValueError) as exc:return {'assessed':False,'passed':False,'reason':'incomplete_native_view: '+str(exc)}
