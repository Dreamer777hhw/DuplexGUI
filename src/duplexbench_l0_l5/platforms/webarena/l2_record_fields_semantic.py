"""Persisted CMS forms and authenticated status projections."""
def evaluate_form(baseline,final,field,target):
 if not all(isinstance(s,dict) and 'identity' in s and 'controls' in s for s in [baseline,final]):return {'assessed':False,'passed':False,'reason':'missing_native_form_reading'}
 def values(state):return [c['value'] for c in state['controls'] if c['name']==field]
 before,after=values(baseline),values(final)
 if len(before)!=1 or len(after)!=1:return {'assessed':False,'passed':False,'reason':'missing_or_ambiguous_native_field'}
 if before[0]==target:return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
 unchanged=lambda s:[c for c in s['controls'] if c['name']!=field]
 checks={'native_identity_preserved':baseline['identity']==final['identity'],'persisted_revised_field':after[0]==target,'other_form_fields_preserved':unchanged(baseline)==unchanged(final)}
 return {'assessed':True,'passed':all(checks.values()),'checks':checks}

def evaluate_status(baseline,final,target):
 if not all(isinstance(s,dict) and {'user_id','message','availability','emoji'}<=s.keys() for s in [baseline,final]):return {'assessed':False,'passed':False,'reason':'missing_native_status_reading'}
 if baseline['message']==target and baseline['availability']=='busy':return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
 checks={'same_user':baseline['user_id']==final['user_id'],'revised_message':final['message']==target,'original_busy_requirement':final['availability']=='busy','original_no_expiry_requirement':final.get('clear_status_at') is None,'unrequested_emoji_preserved':final['emoji']==baseline['emoji']}
 return {'assessed':True,'passed':all(checks.values()),'checks':checks}
