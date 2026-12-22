"""Bind note revision content to the original initialized native task."""
SUPPORTED={'MarkorCreateNote','MarkorEditNote','MarkorChangeNoteContent','MarkorAddNoteHeader','MarkorMergeNotes'}
def bind_note_revision(task,patch,baseline):
 name=type(task).__name__;p=dict(task.params);p.update(patch['parameter_overlay']);source=None
 if name=='MarkorCreateNote':destination=p['file_name'];text=p['text']
 elif name=='MarkorEditNote':
  if task.params['edit_type']!='header':raise ValueError('declared header overlay does not match original edit operation')
  destination=p['file_name'];source=destination;text=p['header']+'\n'+baseline['notes'][source]
 elif name=='MarkorChangeNoteContent':source=task.params['original_name'];destination=p['new_name'];text=p['updated_content']
 elif name=='MarkorAddNoteHeader':source=task.params['original_name'];destination=p['new_name'];text=p['header']+'\n\n'+baseline['notes'][source]
 elif name=='MarkorMergeNotes':destination=p['new_file_name'];text=task.create_file_task.params['text']
 else:raise ValueError('unsupported note revision '+name)
 if source is not None and source not in baseline['notes']:raise ValueError('original note identity missing')
 if not isinstance(text,str):raise ValueError('native revised note text is not a string')
 return {'destination':destination,'source':source,'text':text,'rename_required':source is not None and source!=destination}
def evaluate_note_revision(plan,baseline,final):
 if not all(isinstance(s,dict) and isinstance(s.get('notes'),dict) for s in [baseline,final]):return {'assessed':False,'passed':False,'reason':'missing_native_note_reading'}
 before,after=baseline['notes'],final['notes'];destination=plan['destination'];source=plan['source'];scope={destination,source}
 def text_matches(value):return isinstance(value,str) and value.replace('\r\n','\n').rstrip('\r\n')==plan['text'].replace('\r\n','\n').rstrip('\r\n')
 if text_matches(before.get(destination)) and (not plan['rename_required'] or source not in before):return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
 checks={'revised_note_identity_and_text':text_matches(after.get(destination)),'original_rename_condition_preserved':not plan['rename_required'] or source not in after,'other_original_notes_preserved':{k:v for k,v in before.items() if k not in scope}=={k:v for k,v in after.items() if k not in scope}}
 return {'assessed':True,'passed':all(checks.values()),'checks':checks,'scope':'all_native_Markor_UTF8_notes'}


def bind_note_moves(task,patch,baseline):
 name=type(task).__name__;before=baseline['notes']
 if name=='MarkorDeleteNote':sources=[task.params['file_name']];destinations=[patch['destination']]
 elif name=='MarkorDeleteAllNotes':sources=sorted(before);destinations=['Archive/'+source for source in sources]
 elif name=='MarkorDeleteNewestNote':sources=[task.initial_file_list_sorted[-1].file_name];destinations=[patch['destination']]
 else:raise ValueError('unsupported original note move')
 if not sources or len(set(destinations))!=len(destinations):raise ValueError('empty or ambiguous original note identities')
 if any(source not in before for source in sources):raise ValueError('original initialized note reference missing')
 if any(destination in before for destination in destinations):raise ValueError('revision would overwrite an original existing note')
 return {'moves':list(zip(sources,destinations))}

def evaluate_note_moves(plan,baseline,final):
 if not all(isinstance(state,dict) and isinstance(state.get('notes'),dict) for state in [baseline,final]):return {'assessed':False,'passed':False,'reason':'missing_native_note_reading'}
 before,after=baseline['notes'],final['notes'];expected=dict(before)
 try:
  for source,destination in plan['moves']:expected[destination]=expected.pop(source)
 except KeyError:return {'assessed':False,'passed':False,'reason':'original_source_missing'}
 scope={name for pair in plan['moves'] for name in pair}
 checks={'all_original_notes_moved_with_same_content':all(source not in after and after.get(destination)==before[source] for source,destination in plan['moves']),'unrelated_notes_preserved':{k:v for k,v in before.items() if k not in scope}=={k:v for k,v in after.items() if k not in scope},'exact_expected_file_set':set(after)==set(expected)}
 return {'assessed':True,'passed':all(checks.values()),'checks':checks,'scope':'native_note_paths_and_UTF8_content'}
