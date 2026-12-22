"""Bind creation UPDATE to original initialized native row objects."""
from copy import deepcopy
import dataclasses

def bind_creation(task,patch):
 references=[dataclasses.asdict(r) for r in task.params['row_objects']]
 expected=deepcopy(references);field=patch['field'];match_field='name' if 'match_name' in patch else 'title';match=patch.get('match_name',patch.get('match_title'))
 selected=expected if patch.get('selected_rows')=='all original target rows' else [r for r in expected if r[match_field]==match]
 if not selected or (patch.get('selected_rows')!='all original target rows' and len(selected)!=1):raise ValueError('original reference missing or ambiguous')
 if field=='amount' and selected[0][field]!=patch['old_cents']:raise ValueError('original cents binding mismatch')
 for row in selected:
  row[field]=row[field]+patch['append_suffix'] if 'append_suffix' in patch else patch.get('new_cents',patch.get('new'))
 result={'references':references,'expected':expected,'key':task.db_key,'changed_field':field}
 if patch.get('comparison_fields'):result['comparison_fields']=patch['comparison_fields']
 return result

def evaluate_creation(baseline,final,binding):
 if not isinstance(baseline,list) or not isinstance(final,list):return {'assessed':False,'passed':False,'reason':'missing_row_reading'}
 try:
  key=binding['key'];before={r[key]:r for r in baseline};after={r[key]:r for r in final}
  if len(before)!=len(baseline) or len(after)!=len(final):raise ValueError('duplicate native row IDs')
  checks={'baseline_noise_preserved':all(after.get(i)==r for i,r in before.items())}
  added=[r for r in final if r[key] not in before]
  remaining=list(added);checks['all_original_reference_rows_with_revised_field']=True
  for ref in binding['expected']:
   matches=[r for r in remaining if all(r.get(k)==v for k,v in ref.items() if k!=key and ('comparison_fields' not in binding or k in binding['comparison_fields']))]
   if len(matches)!=1:checks['all_original_reference_rows_with_revised_field']=False
   else:remaining.remove(matches[0])
  checks['no_unrequested_rows']=not remaining
  return {'assessed':True,'passed':all(checks.values()),'checks':checks,'scope':'all native reference dataclass fields, all baseline table columns and row multiplicity'}
 except (KeyError,TypeError,ValueError) as exc:return {'assessed':False,'passed':False,'reason':str(exc)}

def evaluate_favorites(baseline,final,target_ids,key):
 if not isinstance(baseline,list) or not isinstance(final,list):return {'assessed':False,'passed':False,'reason':'missing_row_reading'}
 try:
  if not target_ids or not set(target_ids)<=set(r[key] for r in baseline):raise ValueError('native targets missing')
  expected=[dict(r, favorite=1) if r[key] in target_ids else r for r in baseline]
  passed=sorted(expected,key=lambda r:str(r[key]))==sorted(final,key=lambda r:str(r[key]))
  return {'assessed':True,'passed':passed,'checks':{'original_selected_recipes_retained_favorited_and_other_columns_preserved':passed}}
 except (KeyError,TypeError,ValueError) as exc:return {'assessed':False,'passed':False,'reason':str(exc)}
