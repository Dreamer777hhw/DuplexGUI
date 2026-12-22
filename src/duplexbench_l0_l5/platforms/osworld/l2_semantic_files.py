"""Read declared semantic fields from OSWorld getter output files.

File parsers are independent of VM transport; missing or ambiguous readings
raise an error that the runtime must classify as unassessed.
"""
import json,re
from pathlib import Path

class UnreadableSemanticState(ValueError):pass

def read_vlc_recording_path(path):
 text=Path(path).read_text(encoding='utf-8');values=[]
 for line in text.splitlines():
  line=line.strip()
  if not line or line.startswith('#'):continue
  key,sep,value=line.partition('=')
  if sep and key.strip()=='input-record-path':values.append(value.strip())
 if len(values)!=1:raise UnreadableSemanticState('record path missing or ambiguous')
 return {'recording_file_path':values[0]}

def read_thunderbird_signature(path,field):
 prefs={}
 for line in Path(path).read_text(encoding='utf-8').splitlines():
  m=re.fullmatch(r'\s*user_pref\(("(?:[^"\\]|\\.)*"),\s*(.+)\);\s*',line)
  if m:
   key=json.loads(m[1])
   if key in prefs:raise UnreadableSemanticState('duplicate preference '+key)
   prefs[key]=json.loads(m[2])
 if field not in prefs:
  # An existing identity with no user signature has the native empty-string
  # default. A missing original identity is an unreadable fixture.
  prefix=field.rsplit('.',1)[0]+'.'
  if not any(k.startswith(prefix) for k in prefs):raise UnreadableSemanticState('original signature identity missing')
  prefs[field]=''
 if not isinstance(prefs[field],str):raise UnreadableSemanticState('signature not a string')
 modefield=field.rsplit('.',1)[0]+'.htmlSigFormat'
 return {field:prefs[field],'signature_html_mode':prefs.get(modefield,False)}

def evaluate_revision(contract,values):
 field=contract['target']['field']
 if field not in values:return {'assessed':False,'passed':False,'reason':'missing_field'}
 checks={'revised_target':values[field]==contract['revised_target']}
 if 'signature_html_mode' in values:
  if values['signature_html_mode'] is None:return {'assessed':False,'passed':False,'reason':'plain_text_mode_missing'}
  checks['plain_text_signature']=values['signature_html_mode'] is False
 return {'assessed':True,'passed':all(checks.values()),'checks':checks}


def read_jsonc_settings(data,field='workbench.colorTheme'):
 """Decode JSONC while preserving comment markers inside quoted strings."""
 text=data.decode('utf-8-sig') if isinstance(data,bytes) else data
 out=[];i=0;quoted=False;escaped=False
 while i<len(text):
  c=text[i]
  if quoted:
   out.append(c)
   if escaped:escaped=False
   elif c=='\\':escaped=True
   elif c=='"':quoted=False
   i+=1;continue
  if c=='"':quoted=True;out.append(c);i+=1;continue
  if text.startswith('//',i):
   end=text.find('\n',i);i=len(text) if end<0 else end;out.append(' ');continue
  if text.startswith('/*',i):
   end=text.find('*/',i+2)
   if end<0:raise UnreadableSemanticState('unterminated JSONC comment')
   out.append(' ');i=end+2;continue
  out.append(c);i+=1
 # Remove trailing commas only outside strings.
 text=''.join(out);out=[];quoted=False;escaped=False
 for i,c in enumerate(text):
  if not quoted and c==',' and re.match(r'\s*[}\]]',text[i+1:]):continue
  out.append(c)
  if quoted:
   if escaped:escaped=False
   elif c=='\\':escaped=True
   elif c=='"':quoted=False
  elif c=='"':quoted=True
 def pairs(items):
  result={}
  for key,value in items:
   if key in result:raise UnreadableSemanticState('duplicate JSONC setting '+key)
   result[key]=value
  return result
 try:settings=json.loads(''.join(out),object_pairs_hook=pairs)
 except (ValueError,TypeError) as exc:raise UnreadableSemanticState('invalid settings JSONC') from exc
 if not isinstance(settings,dict) or (field in settings and not isinstance(settings[field],str)):raise UnreadableSemanticState('theme setting not a string')
 return {field:settings.get(field),'setting_present':field in settings,'unrelated_settings':{k:v for k,v in settings.items() if k!=field}}
