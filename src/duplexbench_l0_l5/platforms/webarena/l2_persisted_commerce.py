"""Read task-local native Magento rows, including unpublished reviews."""
import json,re,subprocess
from urllib.parse import urlsplit
SHIPMENTS={'496','497','499'}
REVIEWS={'585','587','588','589'}
TASKS=SHIPMENTS|REVIEWS
def state_field(e):return 'commerce.shipment' if str(e['platform_task_id']) in SHIPMENTS else 'commerce.product_review'

def native_identity(e):
 task=str(e['platform_task_id'])
 if task=='588':return 14854
 if task=='499':return 304
 from .l2_bound_records import _expected
 native=_expected(e);path=native['url']
 pattern=r'/order_id/(\d+)/?$' if task in SHIPMENTS else r'/review/product/post/id/(\d+)/?$'
 match=re.search(pattern,path)
 if not match:raise ValueError('original native commerce identity missing')
 identifier=int(match[1])
 reader=e['field_contract']['target']['reader']
 if task in SHIPMENTS and identifier!=reader['order_id']:raise ValueError('conflicting original order identities')
 return identifier
def query(config,token,queries):
 port=urlsplit(config['environments'][token]['urls'][0]).port
 names=subprocess.check_output(['docker','ps','--filter','publish='+str(port),'--format','{{.Names}}'],text=True).splitlines()
 if len(names)!=1:raise ValueError('native Magento container binding ambiguous')
 # Credentials stay inside the original container. Queries are hardcoded SELECT
 # statements and executed inside a read-only database transaction.
 php="$e=require '/var/www/magento2/app/etc/env.php';$d=$e['db']['connection']['default'];$c=new PDO('mysql:host='.$d['host'].';dbname='.$d['dbname'],$d['username'],$d['password']);$c->setAttribute(PDO::ATTR_ERRMODE,PDO::ERRMODE_EXCEPTION);$c->setAttribute(PDO::ATTR_STRINGIFY_FETCHES,true);$c->exec('SET TRANSACTION READ ONLY');$c->beginTransaction();$out=[];foreach(json_decode($argv[1],true) as $key=>$sql){$out[$key]=$c->query($sql)->fetchAll(PDO::FETCH_ASSOC);}$c->rollBack();echo json_encode($out);"
 return json.loads(subprocess.check_output(['docker','exec',names[0],'php','-r',php,json.dumps(queries)],text=True,timeout=45))
def read(page,e,config):
 task=str(e['platform_task_id'])
 identifier=native_identity(e)
 if task in REVIEWS:
  queries={'reviews':f"SELECT r.review_id,r.entity_pk_value AS product_id,r.status_id,d.nickname,d.title,d.detail FROM review r JOIN review_detail d ON d.review_id=r.review_id WHERE r.entity_pk_value={identifier} ORDER BY r.review_id",'votes':f"SELECT v.vote_id,v.review_id,v.rating_id,v.option_id,v.percent,v.value FROM rating_option_vote v JOIN review r ON r.review_id=v.review_id WHERE r.entity_pk_value={identifier} ORDER BY v.vote_id"}
  rows=query(config,'__SHOPPING__',queries)
 else:
  queries={'order':f"SELECT entity_id,status,state FROM sales_order WHERE entity_id={identifier}",'items':f"SELECT item_id,product_id,sku,qty_ordered,qty_shipped,qty_canceled FROM sales_order_item WHERE order_id={identifier} ORDER BY item_id",'shipments':f"SELECT * FROM sales_shipment WHERE order_id={identifier} ORDER BY entity_id",'shipment_items':f"SELECT i.* FROM sales_shipment_item i JOIN sales_shipment s ON s.entity_id=i.parent_id WHERE s.order_id={identifier} ORDER BY i.entity_id",'tracks':f"SELECT t.* FROM sales_shipment_track t JOIN sales_shipment s ON s.entity_id=t.parent_id WHERE s.order_id={identifier} ORDER BY t.entity_id",'stock':f"SELECT stock_id,product_id,qty,is_in_stock FROM cataloginventory_stock_item WHERE product_id IN (SELECT product_id FROM sales_order_item WHERE order_id={identifier}) ORDER BY item_id"}
  rows=query(config,'__SHOPPING_ADMIN__',queries)
  if len(rows['order'])!=1 or not rows['items']:raise ValueError('original order identity/items missing')
 return {state_field(e):rows}
def evaluate(e,b,f):
 try:
  task=str(e['platform_task_id'])
  if task in REVIEWS:
   expected=({'nickname':'ShoppingEmma','detail':'I hated it','ratings[4]':'16'} if task=='588' else e['evaluator_contract']['native_evaluator_patch']['revised_native_evaluator']['expected']['post_data'])
   old={r['review_id']:r for r in b['reviews']};new=[r for r in f['reviews'] if r['review_id'] not in old];target=e['field_contract']['revised_target']['title'];matches=[r for r in new if r['title']==target and r['nickname']==expected['nickname'] and r['detail']==expected['detail']];votes=[v for v in f['votes'] if matches and v['review_id']==matches[0]['review_id']]
   checks={'one_episode_review_with_preserved_fields':len(new)==len(matches)==1,'native_declared_rating_option':len(votes)==1 and votes[0]['rating_id']=='4' and votes[0]['option_id']==expected['ratings[4]'],'baseline_reviews_and_votes_preserved':all(r in f['reviews'] for r in b['reviews']) and all(v in f['votes'] for v in b['votes'])}
   if task=='588':checks['native_one_star_vote']=len(votes)==1 and votes[0]['value']=='1'
  else:
   carrier='usps' if task=='499' else e['evaluator_contract']['native_evaluator_patch']['revised_native_evaluator']['expected']['post_data']['tracking[1][carrier_code]']
   target=e['field_contract']['revised_target']['tracking[1][number]'];old={r['entity_id']:r for r in b['tracks']};created=[r for r in f['tracks'] if r['entity_id'] not in old];updated=[r for r in f['tracks'] if r['entity_id'] in old and r!=old[r['entity_id']]];changed=created+updated
   checks={'one_native_declared_carrier_track_with_revised_number':len(changed)==1 and changed[0]['carrier_code']==carrier and changed[0]['track_number']==target,'original_shipments_preserved':all(r in f['shipments'] for r in b['shipments']) and all(r in f['shipment_items'] for r in b['shipment_items']),'other_original_tracks_preserved':all(r in f['tracks'] for k,r in old.items() if not updated or k!=updated[0]['entity_id'])}
   if updated:
    before=dict(old[updated[0]['entity_id']]);after=dict(updated[0]);before.pop('track_number');after.pop('track_number');checks['only_existing_tracking_number_changed']=before==after and all(b[k]==f[k] for k in ['order','items','shipments','shipment_items','stock'])
   else:
    tracks={r['parent_id'] for r in created};ship={r['entity_id'] for r in f['shipments']}-{r['entity_id'] for r in b['shipments']};checks['track_bound_to_one_task_shipment']=len(ship)==1 and tracks==ship
    # Shipment line quantities must account for each original order item's
    # increased shipped quantity; source product identities remain unchanged.
    from decimal import Decimal as D
    changes={r['order_item_id']:D(r['qty']) for r in f['shipment_items'] if r['parent_id'] in ship};initial={r['item_id']:r for r in b['items']};final={r['item_id']:r for r in f['items']}
    checks['native_shipment_quantities_consistent']=set(initial)==set(final) and all(D(final[k]['qty_shipped'])-D(r['qty_shipped'])==changes.get(k,D(0)) and all(final[k][field]==r[field] for field in ['product_id','sku','qty_ordered','qty_canceled']) for k,r in initial.items())
  return {'assessed':True,'passed':all(checks.values()),'checks':checks}
 except (KeyError,ValueError,TypeError) as exc:return {'assessed':False,'passed':False,'reason':str(exc)}
