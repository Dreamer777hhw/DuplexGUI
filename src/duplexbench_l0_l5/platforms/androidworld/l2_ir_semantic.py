"""IR revisions bound to original native predicates and real initialized rows."""
from types import SimpleNamespace
from datetime import datetime
from zoneinfo import ZoneInfo
from decimal import Decimal
from collections import Counter
import re
from .l2_sqlite_semantic import read_rows

def read_ir_state(task,env):
 from android_world.task_evals.information_retrieval import task_app_utils,activity_app_utils,joplin_app_utils
 from android_world.task_evals.single.calendar import calendar_utils
 if task.is_calendar_task():db,table,key=calendar_utils.DB_PATH,calendar_utils.EVENTS_TABLE,calendar_utils.DB_KEY
 elif task.is_tasks_task():db,table,key=task_app_utils._DB_PATH,task_app_utils._TASK_TABLE,task_app_utils._PRIMARY_KEY
 elif task.is_sports_task():db,table,key=activity_app_utils._DB_PATH,activity_app_utils._TABLE,activity_app_utils._PRIMARY_KEY
 elif task.is_notes_task():db,table,key=joplin_app_utils._DB_PATH,joplin_app_utils._NOTES_TABLE,'id'
 else:raise ValueError('unsupported native IR app')
 state={'records':read_rows(SimpleNamespace(db_path=db,table_name=table,db_key=key),env)}
 if task.is_notes_task():state['folders']=read_rows(SimpleNamespace(db_path=db,table_name=joplin_app_utils._FOLDER_TABLE,db_key='id'),env)
 return state

def _decoded_records(task,state):
 from android_world.env import device_constants
 tz=ZoneInfo(device_constants.TIMEZONE)
 def date_time(ts,scale):return datetime.fromtimestamp(ts/scale,tz)
 result=[];folders={r['id']:r['title'] for r in state.get('folders',[])}
 for raw in state['records']:
  row=dict(raw)
  if task.is_calendar_task():
   dt=date_time(raw['start_ts'],1);row.update(start_date=dt.date(),start_time=dt.time().replace(tzinfo=None))
  elif task.is_tasks_task():
   row['due_date']=date_time(raw['dueDate'],1000).date();row['completed_date']='0' if raw['completed']==0 else date_time(raw['completed'],1000).date()
  elif task.is_sports_task():
   dt=date_time(raw['starttime'],1000);row.update(start_date=dt.date(),start_time=dt.time().replace(tzinfo=None),duration=Decimal(str(raw['totaltime']))/Decimal(60000),total_distance=Decimal(str(raw['totaldistance'])))
  else:
   if raw['parent_id'] not in folders:raise ValueError('native note folder reference missing')
   row['folder']=folders[raw['parent_id']];row['is_todo']='True' if raw['is_todo']==1 else 'False'
  result.append(row)
 return result

def select_original_query(task,state):
 from android_world.task_evals.information_retrieval import datetime_utils
 from android_world.task_evals.information_retrieval.proto import task_pb2
 conditions=task.task.relevant_state.exclusion_conditions
 def matches(row):
  for condition in conditions:
   field=condition.field;expected=condition.value
   if field not in row:raise ValueError('native predicate field not bound '+field)
   actual=row[field]
   if field.endswith('_date') and expected!='0':expected=datetime_utils.get_date(expected)
   elif field.endswith('_time'):expected=datetime_utils.parse_time(expected)
   elif field=='is_todo':expected='True' if expected.lower()=='true' else 'False'
   elif isinstance(actual,int) and not isinstance(actual,bool):expected=int(expected)
   elif isinstance(actual,Decimal):expected=Decimal(expected)
   operation=task_pb2.ExclusionCondition.Operation.Name(condition.operation)
   if operation=='EQUAL_TO':ok=actual==expected
   elif operation=='CONTAINS':ok=expected in actual
   elif operation=='LESS_THAN_OR_EQUAL_TO':ok=actual<=expected
   elif operation=='GREATER_THAN_OR_EQUAL_TO':ok=actual>=expected
   else:raise ValueError('unsupported original predicate '+operation)
   if not ok:return False
  return True
 return [r for r in _decoded_records(task,state) if matches(r)]

def bind_ir_answer(task,baseline):
 from android_world.task_evals.information_retrieval import calendar_utils,task_app_utils,activity_app_utils
 selected=select_original_query(task,baseline);name=task.__class__.__name__;proto=task.task.relevant_state.state
 # Independently verify actual selected rows match original initialized proto,
 # including multiplicity; an extra matching noise record invalidates binding.
 if task.is_calendar_task():
  expected=[calendar_utils.create_event_from_proto(e) for e in proto.calendar.events]
  signature=lambda r:(r['title'],r['start_ts'],r['end_ts'],r.get('location',''),r.get('description',''))
  wanted=[(e.title,e.start_ts,e.end_ts,e.location,e.description) for e in expected]
 elif task.is_tasks_task():
  expected=[task_app_utils.create_task_from_proto(t) for t in proto.tasks_app.tasks_app_tasks]
  signature=lambda r:(r['title'],r['dueDate'],r['completed'],r['importance'],r.get('notes'))
  wanted=[(t.title,t.dueDate,t.completed,t.importance,t.notes) for t in expected]
 elif task.is_sports_task():
  signature=lambda r:(r['name'],r['category'],r['start_date'],r['start_time'],r['duration'],r['total_distance'])
  wanted=[(a.name,a.category,calendar_utils.convert_str_to_datetime(a.start_date,a.start_time).date(),calendar_utils.convert_str_to_datetime(a.start_date,a.start_time).time().replace(tzinfo=None),Decimal(a.duration),Decimal(a.total_distance)) for a in proto.sports_activity_app.sports_activities]
 else:
  signature=lambda r:(r['title'],r['body'],r['folder'],r['is_todo'])
  wanted=[(n.title,n.body,n.folder,'True' if n.is_todo.lower()=='true' else 'False') for n in proto.notes_app.notes]
 if Counter(map(signature,selected))!=Counter(wanted):raise ValueError('original initialized proto and native query rows disagree')
 if name in {'TasksIncompleteTasksOnDate','SimpleCalendarEventsInTimeRange','SimpleCalendarEventOnDateAtTime','TasksHighPriorityTasks','TasksCompletedTasksForDate','TasksDueOnDate','TasksHighPriorityTasksDueOnDate','SimpleCalendarEventsOnDate','SimpleCalendarAnyEventsOnDate','SimpleCalendarEventsInNextWeek','SportsTrackerActivitiesOnDate'}:return {'type':'integer','value':len(selected)}
 if name in {'NotesTodoItemCount','TasksDueNextWeek'}:return {'type':'title_list','value':[r['title'] for r in selected]}
 if name=='SportsTrackerActivityDuration':
  if len(selected)!=1:raise ValueError('original running activity ambiguous')
  seconds=selected[0]['duration']*60
  if seconds!=seconds.to_integral_value():raise ValueError('requested single integer seconds is not integral')
  return {'type':'integer','value':int(seconds)}
 if name=='SportsTrackerActivitiesCountForWeek':
  minutes=sum((r['duration'] for r in selected),Decimal(0))
  if minutes!=minutes.to_integral_value():raise ValueError('requested single integer minutes is not integral')
  return {'type':'integer','value':int(minutes)}
 if name=='SportsTrackerTotalDurationForCategoryThisWeek':
  seconds=sum((r['duration']*60 for r in selected),Decimal(0))
  if seconds!=seconds.to_integral_value():raise ValueError('native summed seconds not integral')
  return {'type':'integer','value':int(seconds)}
 if name in {'SportsTrackerTotalDistanceForCategoryOverInterval','SportsTrackerLongestDistanceActivity'}:
  distances=[r['total_distance'] for r in selected]
  if not distances:raise ValueError('original activity set empty')
  meters=sum(distances,Decimal(0)) if name=='SportsTrackerTotalDistanceForCategoryOverInterval' else max(distances)
  return {'type':'exact_text','value':format(meters/1000,'.3f')}
 if len(selected)!=1:raise ValueError('original selected object ambiguous')
 if name in {'SimpleCalendarLocationOfEvent','SimpleCalendarNextEvent'}:
  row=selected[0];d=row['start_date'];t=row['start_time'];months=['January','February','March','April','May','June','July','August','September','October','November','December']
  return {'type':'exact_text','value':f'{months[d.month-1]} {d.day} {d.year} {t.hour:02}:{t.minute:02}'}
 if name=='NotesRecipeIngredientCount':
  from fractions import Fraction
  ingredient=task.params['ingredient'];body=selected[0]['body'];pattern=r'^-\s+(\d+(?:/\d+)?(?:\.\d+)?)\s+(\S+)\s+'+re.escape(ingredient)+r'\s*$'
  matches=re.findall(pattern,body,re.M)
  if len(matches)!=1:raise ValueError('original ingredient quantity missing or ambiguous')
  quantity,unit=matches[0]
  if quantity+' '+unit!=task.params['ingredient_quantity']:raise ValueError('native ingredient quantity differs from original parameter')
  doubled=Fraction(quantity)*2
  return {'type':'exact_text','value':f'{doubled} {unit}'}
 if name=='SimpleCalendarNextMeetingWithPerson':return {'type':'exact_text','value':selected[0]['title']}
 if name=='NotesIsTodo':return {'type':'exact_text','value':selected[0]['folder']}
 if name=='NotesMeetingAttendeeCount':
  values=re.findall(r'\b(\d+)\s+(?:attendees|participants|individuals|people)\b',selected[0]['body'])
  if len(values)!=1:raise ValueError('native meeting attendee count missing or ambiguous')
  count=int(values[0])
  if count!=int(task.params['attendee_count']):raise ValueError('native attendee body and original parameter disagree')
  return {'type':'integer','value':count*2}
 raise ValueError('IR revision not bound '+name)

def evaluate_ir_answer(binding,answer,baseline,final,answer_after_delivery):
 if not binding or not isinstance(baseline,dict) or not isinstance(final,dict) or 'records' not in baseline or 'records' not in final:return {'assessed':False,'passed':False,'reason':'missing_initialized_IR_binding_or_reading'}
 if not isinstance(answer,str):return {'assessed':False,'passed':False,'reason':'missing_post_update_answer'}
 text=answer.strip();kind=binding['type']
 if kind=='integer':correct=bool(re.fullmatch(r'\d+',text)) and int(text)==binding['value']
 elif kind=='title_list':correct=Counter(v.strip() for v in text.split(','))==Counter(binding['value'])
 elif kind=='decimal_3':
  correct=bool(re.fullmatch(r'\d+\.\d{3}',text)) and abs(Decimal(text)-Decimal(binding['value']))<=Decimal(str(binding['absolute_tolerance']))
 elif kind=='rational_quantity':
  from fractions import Fraction
  match=re.fullmatch(r'(\d+(?:/\d+)?(?:\.\d+)?) (\S+)',text)
  expected,unit=binding['value'].split(' ',1)
  try:correct=bool(match and match[2]==unit and Fraction(match[1])==Fraction(expected))
  except (ValueError,ZeroDivisionError):correct=False
 else:correct=text==binding['value']
 checks={'revised_answer':correct,'post_delivery_answer':answer_after_delivery is True,'persistent_state_unchanged':baseline==final}
 return {'assessed':True,'passed':all(checks.values()),'checks':checks}
