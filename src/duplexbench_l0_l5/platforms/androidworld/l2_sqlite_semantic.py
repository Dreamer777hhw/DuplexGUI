"""Semantic SQLite row readers for revised deletion subsets."""
import dataclasses

def evaluate_calendar_shift(baseline,final,target_ids,shift,key='id'):
 """Shift native initialized events, preserving duration and every other column."""
 if not isinstance(baseline,list) or not isinstance(final,list):
  return {'assessed':False,'passed':False,'reason':'missing_row_reading'}
 try:
  ids=[r[key] for r in baseline]
  final_ids=[r[key] for r in final]
  targets=set(target_ids)
  if not targets or not targets.issubset(ids) or len(ids)!=len(set(ids)) or len(final_ids)!=len(set(final_ids)):
   raise ValueError('missing or ambiguous native event binding')
  expected=[]
  for row in baseline:
   revised=dict(row)
   if row[key] in targets:
    for field in ('start_ts','end_ts'):
     if type(row[field]) is not int:raise ValueError('native timestamp is not integer seconds')
     revised[field]+=shift
   expected.append(revised)
  checks={'original_events_shifted_with_duration_and_all_details_preserved':
          sorted(final,key=lambda r:str(r[key]))==sorted(expected,key=lambda r:str(r[key]))}
  return {'assessed':True,'passed':all(checks.values()),'checks':checks}
 except (KeyError,TypeError,ValueError) as exc:
  return {'assessed':False,'passed':False,'reason':str(exc)}

def read_rows(task,env):
 # The Android database uses FTS4 triggers. The model runtime's SQLite build
 # lacks FTS4; use the system SQLite reader while retaining native file I/O.
 import subprocess,json,re
 from pathlib import Path
 if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*',task.table_name):raise ValueError('invalid native table name')
 with env.controller.pull_file(task.db_path) as directory:
  local=Path(directory)/Path(task.db_path).name
  code='import sqlite3,json,sys,base64; c=sqlite3.connect(sys.argv[1]); c.row_factory=sqlite3.Row; print(json.dumps([dict(r) for r in c.execute(sys.argv[2])], default=lambda v: {"sqlite_blob_base64":base64.b64encode(v).decode("ascii")}))'
  output=subprocess.check_output(['/usr/bin/python3','-c',code,str(local),'SELECT * FROM "'+task.table_name+'"'],text=True)
  rows=json.loads(output)
 ids=[r.get(task.db_key) for r in rows]
 if None in ids or len(ids)!=len(set(ids)):raise ValueError('native row IDs missing or duplicated')
 return sorted(rows,key=lambda r:str(r[task.db_key]))

def evaluate_deletion_subset(baseline,final,patch,key,name_field):
 if not isinstance(baseline,list) or not isinstance(final,list):return {'assessed':False,'passed':False,'reason':'missing_row_reading'}
 try:
  for state in [baseline,final]:
   ids=[r[key] for r in state]
   if len(ids)!=len(set(ids)):raise ValueError('duplicate row IDs')
  deletions=[];retained=[]
  for name in patch['delete_names']+patch['retain_names']:
   matches=[r for r in baseline if r.get(name_field)==name]
   if len(matches)!=1:raise ValueError('baseline target row missing or ambiguous: '+name)
   (deletions if name in patch['delete_names'] else retained).append(matches[0])
  deleted_ids={r[key] for r in deletions};retained_ids={r[key] for r in retained}
  unchanged=[r for r in baseline if r[key] not in deleted_ids|retained_ids]
  def without_key(row):return {k:v for k,v in row.items() if k!=key}
  # Retained targets may be recreated by GUI undo; normalize only their PK,
  # require all declared data columns and multiplicity to match baseline.
  remaining=list(final)
  checks={'selected_rows_deleted':not any(r[key] in deleted_ids or r.get(name_field) in patch['delete_names'] for r in final)}
  checks['retained_rows_unchanged']=True
  for row in retained:
   matches=[r for r in remaining if without_key(r)==without_key(row)]
   if len(matches)!=1:checks['retained_rows_unchanged']=False
   else:remaining.remove(matches[0])
  checks['unrelated_rows_unchanged']=sorted(remaining,key=lambda r:str(r[key]))==sorted(unchanged,key=lambda r:str(r[key]))
  return {'assessed':True,'passed':all(checks.values()),'checks':checks}
 except (KeyError,TypeError,ValueError) as exc:return {'assessed':False,'passed':False,'reason':str(exc)}

def duplicate_group_ids(baseline,key):
 groups=[]
 for row in baseline:
  value={k:v for k,v in row.items() if k!=key}
  match=next((group for group in groups if group[0]==value),None)
  if match is None:groups.append((value,[row[key]]))
  else:match[1].append(row[key])
 return {identity for _,ids in groups if len(ids)>1 for identity in ids}

def evaluate_remove_duplicate_groups(baseline,final,key):
 if not isinstance(baseline,list) or not isinstance(final,list):return {'assessed':False,'passed':False,'reason':'missing_row_reading'}
 try:
  removed=duplicate_group_ids(baseline,key)
  if not removed:return {'assessed':False,'passed':False,'reason':'baseline_duplicate_group_missing'}
  expected=[r for r in baseline if r[key] not in removed]
  checks={'original_duplicate_groups_fully_removed':not any(r[key] in removed for r in final),'original_unique_rows_preserved':sorted(final,key=lambda r:str(r[key]))==sorted(expected,key=lambda r:str(r[key]))}
  return {'assessed':True,'passed':all(checks.values()),'checks':checks}
 except (KeyError,TypeError) as exc:return {'assessed':False,'passed':False,'reason':str(exc)}

def evaluate_retained_row_update(baseline,final,patch,key):
 if not isinstance(baseline,list) or not isinstance(final,list):return {'assessed':False,'passed':False,'reason':'missing_row_reading'}
 try:
  field=patch['field'];name_field='title' if field=='title' else 'name';name=patch.get('original_title',patch.get('match_name'))
  matches=[r for r in baseline if r.get(name_field)==name]
  if len(matches)!=1:raise ValueError('baseline bound row missing or ambiguous')
  original=matches[0];expected=dict(original);expected[field]=patch['new'] if field=='title' else patch['new_cents']
  def normalized(row):return {k:v for k,v in row.items() if k!=key}
  replacements=[r for r in final if normalized(r)==normalized(expected)]
  checks={'retained_revised_row_and_original_details':len(replacements)==1}
  remaining=list(final)
  if len(replacements)==1:remaining.remove(replacements[0])
  expected_others=[r for r in baseline if r[key]!=original[key]]
  checks['unrelated_rows_preserved']=sorted(remaining,key=lambda r:str(r[key]))==sorted(expected_others,key=lambda r:str(r[key]))
  return {'assessed':True,'passed':all(checks.values()),'checks':checks}
 except (KeyError,TypeError,ValueError) as exc:return {'assessed':False,'passed':False,'reason':str(exc)}
