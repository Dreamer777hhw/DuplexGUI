"""Persisted GitLab profile reader bound to the authenticated native user."""
PROFILE_FIELDS=('id','username','name','bio','location','organization','linkedin','twitter','public_email','website_url')
async def read_profile(page,base):
 response=await page.request.get(base.rstrip('/')+'/api/v4/user')
 if response.status!=200:raise ValueError('native profile getter HTTP '+str(response.status))
 data=await response.json()
 if type(data.get('id')) is not int or not isinstance(data.get('website_url'),str):raise ValueError('native user identity or website missing')
 return {key:data[key] for key in PROFILE_FIELDS if key in data}

def evaluate_profile(baseline,final,target):
 required={'id','username','website_url'}
 if not all(isinstance(s,dict) and required<=s.keys() for s in [baseline,final]):return {'assessed':False,'passed':False,'reason':'missing_persisted_user_reading'}
 if baseline['website_url']==target:return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
 checks={'same_authenticated_user':final['id']==baseline['id'],'persisted_revised_website':final['website_url']==target,'other_profile_fields_preserved':{k:v for k,v in baseline.items() if k!='website_url'}=={k:v for k,v in final.items() if k!='website_url'}}
 return {'assessed':True,'passed':all(checks.values()),'checks':checks}
