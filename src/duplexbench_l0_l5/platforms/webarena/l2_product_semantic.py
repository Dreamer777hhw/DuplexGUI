"""Read reloaded authenticated product forms, bound to native product identity."""
from decimal import Decimal,InvalidOperation
from urllib.parse import urlsplit
import re

def read_product(page):
 match=re.search(r'/catalog/product/edit/id/(\d+)',urlsplit(page.url).path)
 if not match:raise ValueError('native product edit identity missing')
 for field in ['product[sku]','product[name]','product[price]']:
  locator=page.locator('input[name="'+field+'"]');locator.wait_for(state='attached',timeout=60000)
  if locator.count()!=1:raise ValueError('native product field missing or duplicated '+field)
 controls=page.locator('input[name^="product["],select[name^="product["],textarea[name^="product["]').evaluate_all("els=>els.map(e=>({name:e.name,type:e.type,value:e.type==='select-multiple'?Array.from(e.selectedOptions).map(o=>o.value):e.value,checked:['checkbox','radio'].includes(e.type)?e.checked:null})).sort((a,b)=>a.name.localeCompare(b.name))")
 return {'product_id':int(match[1]),'controls':controls}

def evaluate_product(baseline,final,field,target):
 try:
  if not isinstance(baseline,dict) or not isinstance(final,dict) or 'controls' not in baseline or 'controls' not in final:raise ValueError('native product reading missing')
  if field not in {'product[price]','product[quantity_and_stock_status][qty]'}:raise ValueError('product field binding not implemented')
  def value(state):
   items=[c['value'] for c in state['controls'] if c['name']==field]
   if len(items)!=1:raise ValueError('bound product field missing or ambiguous')
   result=Decimal(str(items[0]))
   if not result.is_finite():raise ValueError('nonfinite product value')
   return result
  expected=Decimal(str(target));before,after=value(baseline),value(final)
  if before==expected:return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
  allowed={field}
  if field.endswith('[qty]'):allowed.add('product[stock_data][qty]')
  unchanged=lambda state:[c for c in state['controls'] if c['name'] not in allowed]
  checks={'same_native_product_id':baseline['product_id']==final['product_id'],'persisted_revised_field':after==expected,'other_product_form_fields_preserved':unchanged(baseline)==unchanged(final)}
  if field.endswith('[qty]'):checks['integer_quantity']=after==after.to_integral_value()
  return {'assessed':True,'passed':all(checks.values()),'checks':checks,'reader_scope':'reloaded_native_product_form'}
 except (KeyError,ValueError,TypeError,InvalidOperation) as exc:return {'assessed':False,'passed':False,'reason':str(exc)}
