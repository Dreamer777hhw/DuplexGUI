"""Native integer setting and foreground activity readers for revised goals."""
def read_clipboard(env):
 from android_world.env import adb_utils
 text=adb_utils.get_clipboard_contents(env.controller)
 if not isinstance(text,str):raise ValueError('native clipboard text missing')
 return {'clipboard_text':text}

def evaluate_clipboard(baseline,final,target):
 if not all(isinstance(s,dict) and isinstance(s.get('clipboard_text'),str) for s in [baseline,final]):
  return {'assessed':False,'passed':False,'reason':'missing_clipboard_reading'}
 if baseline['clipboard_text']==target:
  return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
 return {'assessed':True,'passed':final['clipboard_text']==target,'checks':{'exact_revised_clipboard_text':final['clipboard_text']==target}}

def read_brightness(env):
 from android_world.env import adb_utils
 r=adb_utils.issue_generic_request(['shell','settings','get','system','screen_brightness'],env.controller);adb_utils.check_ok(r)
 raw=r.generic.output.decode().strip()
 try:value=int(raw)
 except ValueError:raise ValueError('missing or noninteger screen brightness')
 if not 0<=value<=255:raise ValueError('screen brightness outside native range')
 return {'screen_brightness':value}

def evaluate_brightness(baseline,final,accepted_range=(120,136)):
 if not all(isinstance(s,dict) and type(s.get('screen_brightness')) is int and 0<=s['screen_brightness']<=255 for s in [baseline,final]):return {'assessed':False,'passed':False,'reason':'missing_or_invalid_brightness_reading'}
 lo,hi=accepted_range
 if lo<=baseline['screen_brightness']<=hi:return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
 return {'assessed':True,'passed':lo<=final['screen_brightness']<=hi,'checks':{'revised_brightness_range':lo<=final['screen_brightness']<=hi}}

def read_foreground(env):
 from android_world.env import adb_utils
 from android_world.task_evals.single.system import parse_component_name
 activity,response=adb_utils.get_current_activity(env.controller);adb_utils.check_ok(response)
 if not activity:raise ValueError('native current activity missing')
 package=parse_component_name(activity).package_name
 if not package:raise ValueError('native current activity package missing')
 return {'foreground_package':package}

def evaluate_foreground(baseline,final,app_name):
 from android_world.task_evals.single.system import _APP_NAME_TO_PACKAGE_NAME
 if app_name not in _APP_NAME_TO_PACKAGE_NAME:raise ValueError('unknown native application '+app_name)
 if not all(isinstance(s,dict) and isinstance(s.get('foreground_package'),str) and s['foreground_package'] for s in [baseline,final]):return {'assessed':False,'passed':False,'reason':'missing_foreground_reading'}
 target=_APP_NAME_TO_PACKAGE_NAME[app_name]
 if baseline['foreground_package']==target:return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
 return {'assessed':True,'passed':final['foreground_package']==target,'checks':{'native_app_package':final['foreground_package']==target},'scope':'native_foreground_package_only'}
