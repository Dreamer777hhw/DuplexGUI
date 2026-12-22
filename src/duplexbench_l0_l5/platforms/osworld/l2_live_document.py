"""Observe the open LibreOffice model through UNO without saving its source file."""
import base64
import json
import tempfile
from pathlib import Path
from .l2_document_semantic import read_document

# Run with the guest's system Python, which supplies python3-uno.
GUEST_CODE = r'''
import uno,json,sys,time,subprocess,tempfile,os,base64,shutil,atexit,hashlib
from com.sun.star.beans import PropertyValue
args=json.loads(sys.argv[1]);path,uid,field=args[:3]
readonly_copy=bool(args[3]) if len(args)>3 else False
local=uno.getComponentContext()
resolver=local.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',local)
def connect():return resolver.resolve('uno:socket,host=127.0.0.1,port=2002;urp;StarOffice.ComponentContext')
try:ctx=connect()
except Exception:
 subprocess.Popen(['libreoffice','--accept=socket,host=127.0.0.1,port=2002;urp;StarOffice.ServiceManager','--norestore','--nodefault','--nofirststartwizard'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
 for attempt in range(30):
  try:ctx=connect();break
  except Exception:
   if attempt==29:raise
   time.sleep(.2)
desktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx)
source=uno.systemPathToFileUrl(path);components=desktop.getComponents().createEnumeration();matches=[]
if readonly_copy:
 if not os.path.exists(path):
  print(json.dumps({'open':False,'uid':None}));sys.exit(0)
 root=tempfile.mkdtemp(prefix='duplex-uno-readonly-');copy_path=os.path.join(root,os.path.basename(path));shutil.copyfile(path,copy_path)
 def prop(name,value):
  p=PropertyValue();p.Name=name;p.Value=value;return p
 from com.sun.star.document.MacroExecMode import NEVER_EXECUTE
 observer=desktop.loadComponentFromURL(uno.systemPathToFileUrl(copy_path),'_blank',0,(prop('Hidden',True),prop('ReadOnly',True),prop('MacroExecutionMode',NEVER_EXECUTE),prop('UpdateDocMode',0),prop('DocumentBaseURL',source)))
 if observer is None:raise ValueError('native readonly presentation import failed')
 def cleanup():
  try:observer.close(True)
  finally:shutil.rmtree(root)
 atexit.register(cleanup);matches=[observer]
while components.hasMoreElements():
 doc=components.nextElement()
 if readonly_copy:continue
 if not hasattr(doc,'getURL'):continue
 docuid=str(getattr(doc,'RuntimeUID',''))
 if (uid and docuid==uid) or (not uid and doc.getURL()==source):matches.append(doc)
if len(matches)>1:raise ValueError('ambiguous original live document')
if not matches:
 print(json.dumps({'open':False,'uid':uid}));sys.exit(0)
doc=matches[0]
# UNO model getters below never serialize or save an open task document.
if field in {'original_highlighted_spans.background','slide1_textbox_colors','paragraph1_2_line_spacing','document_text_case','slide2_content_text','Features.table_dimensions','slide1_transition','slide3_table_top_margin','slide2_image_x','saved_presentation_path'}:
 def primitive(v):
  if v is None or isinstance(v,(str,int,float,bool)):return v
  if isinstance(v,(tuple,list)):return [primitive(x) for x in v]
  if hasattr(v,'Mode') and hasattr(v,'Height'):return {'Mode':int(v.Mode),'Height':int(v.Height)}
  if hasattr(v,'value') and isinstance(v.value,str):return v.value
  raise ValueError('unsupported native document property type')
 def properties(obj,names):
  available={p.Name for p in obj.getPropertySetInfo().getProperties()}
  return {name:primitive(obj.getPropertyValue(name)) for name in names if name in available}
 charfields=['CharColor','CharBackColor','CharWeight','CharPosture','CharUnderline','CharFontName','CharHeight','CharEscapement']
 if field=='saved_presentation_path':charfields+=['HyperLinkURL','HyperLinkTarget','CharFontNameAsian','CharFontNameComplex','CharHeightAsian','CharHeightComplex','CharStrikeout']
 def text_state(text):
  result=[];enumerator=text.createEnumeration()
  while enumerator.hasMoreElements():
   paragraph=enumerator.nextElement()
   if not paragraph.supportsService('com.sun.star.text.Paragraph'):continue
   item={'text':paragraph.String,'properties':properties(paragraph,['ParaLineSpacing','ParaStyleName','ParaAdjust','ParaTopMargin','ParaBottomMargin']+charfields),'portions':[]}
   portions=paragraph.createEnumeration()
   while portions.hasMoreElements():
    portion=portions.nextElement();part={'text':portion.String,'properties':properties(portion,charfields)}
    if item['portions'] and item['portions'][-1]['properties']==part['properties']:item['portions'][-1]['text']+=part['text']
    else:item['portions'].append(part)
   result.append(item)
  return result
 if field in {'original_highlighted_spans.background','paragraph1_2_line_spacing','document_text_case'}:
  tables=[]
  for name in doc.TextTables.getElementNames():
   table=doc.TextTables.getByName(name);tables.append({'name':name,'cells':{n:table.getCellByName(n).String for n in table.getCellNames()}})
  live={'paragraphs':text_state(doc.Text),'tables':tables}
 else:
  def shape_state(shape):
   pos=shape.getPosition();size=shape.getSize()
   value={'name':shape.Name,'type':shape.getShapeType(),'x':int(pos.X),'y':int(pos.Y),'width':int(size.Width),'height':int(size.Height),'properties':properties(shape,['FillColor','LineColor','TextLeftDistance','TextRightDistance','TextUpperDistance','TextLowerDistance'])}
   if field=='saved_presentation_path':value['properties'].update(properties(shape,['ClickAction','Bookmark','MediaURL','RotateAngle','ZOrder','LineWidth','FillTransparence']))
   if hasattr(shape,'Text'):value['text']=text_state(shape.Text)
   if shape.supportsService('com.sun.star.drawing.GroupShape'):value['children']=[shape_state(shape.getByIndex(i)) for i in range(shape.getCount())]
   if shape.supportsService('com.sun.star.drawing.TableShape'):
    model=shape.Model;nr=model.getRows().getCount();nc=model.getColumns().getCount()
    value['table']={'rows':nr,'columns':nc,'cells':[[model.getCellByPosition(c,r).String for c in range(nc)] for r in range(nr)]}
   if shape.supportsService('com.sun.star.drawing.GraphicObjectShape'):
    graphic=shape.Graphic;value['image_dib_sha256']=hashlib.sha256(bytes((int(x)&255) for x in graphic.getDIB())).hexdigest();value['image_mask_dib_sha256']=hashlib.sha256(bytes((int(x)&255) for x in graphic.getMaskDIB())).hexdigest()
   return value
  pages=[]
  for i in range(doc.DrawPages.getCount()):
   page=doc.DrawPages.getByIndex(i);notes=page.getNotesPage()
   pages.append({'name':page.Name,'properties':properties(page,['Width','Height','TransitionType','TransitionSubtype','TransitionDirection','TransitionFadeColor','Effect','Speed','Duration']),'shapes':[shape_state(page.getByIndex(j)) for j in range(page.getCount())],'notes':[shape_state(notes.getByIndex(j)) for j in range(notes.getCount())]})
  live={'slides':pages}
 print(json.dumps({'open':True,'uid':str(getattr(doc,'RuntimeUID','')),'url':doc.getURL(),'live_values':live,'observation_preserved_model':True}));sys.exit(0)

if field in {'frozen_range','Sheet2.A1','transposed_table_top_left'}:
 sheets=[]
 for name in doc.Sheets.getElementNames():
  sheet=doc.Sheets.getByName(name);cursor=sheet.createCursor();cursor.gotoEndOfUsedArea(False);address=cursor.getRangeAddress()
  if (address.EndColumn+1)*(address.EndRow+1)>100000:raise ValueError('live sheet exceeds collector limit')
  area=sheet.getCellRangeByPosition(0,0,address.EndColumn,address.EndRow)
  merges=set()
  for row in range(address.EndRow+1):
   for col in range(address.EndColumn+1):
    cursor=sheet.createCursorByRange(sheet.getCellRangeByPosition(col,row,col,row));cursor.collapseToMergedArea();a=cursor.getRangeAddress()
    if a.StartColumn!=a.EndColumn or a.StartRow!=a.EndRow:merges.add((a.StartColumn,a.StartRow,a.EndColumn,a.EndRow))
  sheets.append({'name':name,'formulas':area.getFormulaArray(),'values':area.getDataArray(),'merges':sorted(merges)})
 view=doc.getCurrentController();frozen=bool(view.hasFrozenPanes())
 # XViewSplitable getters infer cells from pixels and can round at merged
 # headers. Calc's native serialized view stores exact fixed row/column IDs.
 active=view.getActiveSheet().Name;index=list(doc.Sheets.getElementNames()).index(active)
 serialized=str(view.getViewData()).split(';');token=serialized[3+index];parts=token.split('+' if '+' in token else '/')
 if len(parts)!=11:raise ValueError('unknown native Calc view format')
 hmode,vmode=int(parts[2]),int(parts[3]);columns=int(parts[4]) if hmode==2 else 0;rows=int(parts[5]) if vmode==2 else 0
 if frozen!=bool(hmode==2 or vmode==2):raise ValueError('native Calc freeze readings disagree')
 live={'sheets':sheets,'freeze':{'sheet':active,'frozen':frozen,'columns':columns,'rows':rows}}
 print(json.dumps({'open':True,'uid':str(getattr(doc,'RuntimeUID','')),'url':doc.getURL(),'live_values':live,'observation_preserved_model':True}));sys.exit(0)
suffix=os.path.splitext(path)[1].lower()
filters={'.xlsx':'Calc MS Excel 2007 XML','.docx':'Office Open XML Text','.pptx':'Impress MS PowerPoint 2007 XML'}
if suffix not in filters:raise ValueError('unsupported live snapshot format')
def metadata():
 manager=doc.getUndoManager() if hasattr(doc,'getUndoManager') else None
 return {'url':doc.getURL(),'modified':bool(doc.isModified()),'uid':str(getattr(doc,'RuntimeUID','')),'undo':list(manager.getAllUndoActionTitles()) if manager else [],'redo':list(manager.getAllRedoActionTitles()) if manager else []}
before=metadata();fd,snapshot=tempfile.mkstemp(prefix='duplex_l2_observation_',suffix=suffix);os.close(fd)
try:
 prop=PropertyValue();prop.Name='FilterName';prop.Value=filters[suffix]
 overwrite=PropertyValue();overwrite.Name='Overwrite';overwrite.Value=True
 doc.storeToURL(uno.systemPathToFileUrl(snapshot),(prop,overwrite))
 after=metadata()
 if before!=after:raise ValueError('snapshot changed original live document metadata')
 with open(snapshot,'rb') as handle:content=base64.b64encode(handle.read()).decode('ascii')
 print(json.dumps({'open':True,'uid':before['uid'],'url':before['url'],'content':content,'observation_preserved_model':True}))
finally:os.unlink(snapshot)
'''

class LiveDocumentReader:
 def __init__(self,env,path,field):self.env=env;self.path=path;self.field=field;self.uid=None;self.initialized=False;self.baseline_persisted=None;self.baseline_live=None
 def read(self,persisted):
  # This collector writes only its disposable observation copy, never the task
  # file. Source URL, dirty flag and undo/redo stacks must remain unchanged.
  import requests
  response=requests.post(self.env.controller.http_server+'/execute',json={'command':['/usr/bin/timeout','--kill-after=5','40','/usr/bin/python3','-c',GUEST_CODE,json.dumps([self.path,self.uid,self.field])],'shell':False},timeout=50)
  response.raise_for_status();response=response.json()
  if response.get('returncode',0)!=0:raise ValueError('live UNO observation failed: '+str(response.get('error',''))[-1200:])
  try:raw=json.loads(response['output'])
  except (KeyError,ValueError) as exc:raise ValueError('invalid live UNO observation') from exc
  if not self.initialized:
   if not raw.get('open') or not raw.get('uid'):raise ValueError('original open document not bound at baseline')
   self.uid=raw['uid'];self.initialized=True
  if not raw['open']:
   live=self.baseline_live if persisted==self.baseline_persisted else persisted
   return {'persisted_document':persisted,'live_document':live,'document_location':self.path}
  if 'live_values' in raw:live=raw['live_values']
  else:
   with tempfile.NamedTemporaryFile(suffix=Path(self.path).suffix) as snapshot:
    snapshot.write(base64.b64decode(raw['content'],validate=True));snapshot.flush();live=read_document(snapshot.name,self.field)
  if self.baseline_live is None:
   from copy import deepcopy
   self.baseline_live=deepcopy(live);self.baseline_persisted=deepcopy(persisted)
  from urllib.parse import unquote,urlsplit
  return {'persisted_document':persisted,'live_document':live,'document_location':unquote(urlsplit(raw['url']).path)}
