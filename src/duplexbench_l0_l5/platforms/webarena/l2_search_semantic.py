"""Read rendered Magento search state rather than request URL alone."""
from urllib.parse import urlsplit,parse_qs

def read_search(page,base_url):
 u=urlsplit(page.url);base=urlsplit(base_url)
 inputs=page.locator('input#search')
 title=page.locator('h1.page-title')
 if inputs.count()!=1 or (u.path.rstrip('/') and title.count()!=1):raise ValueError('search form or rendered result heading missing')
 return {'site_matches':u.netloc==base.netloc,'path':u.path.rstrip('/'),'query':parse_qs(u.query),'search_value':inputs.input_value(),'result_heading':title.inner_text().strip() if title.count()==1 else '','error_page':page.locator('.message.error').count()>0}

def evaluate_search(baseline,final,target):
 required={'site_matches','path','query','search_value','result_heading','error_page'}
 if not all(isinstance(s,dict) and required<=s.keys() for s in [baseline,final]):return {'assessed':False,'passed':False,'reason':'missing_rendered_search_reading'}
 def checks(s):return {'correct_site':s['site_matches'] is True,'correct_search_path':s['path']=='/catalogsearch/result','correct_query':s['query'].get('q')==[target],'visible_search_value':s['search_value']==target,'rendered_search_heading':target in s['result_heading'],'no_error_page':s['error_page'] is False}
 if all(checks(baseline).values()):return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
 c=checks(final);return {'assessed':True,'passed':all(c.values()),'checks':c}
