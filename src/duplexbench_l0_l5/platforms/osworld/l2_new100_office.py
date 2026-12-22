"""Native, read-only Office observations for the seed-42 new-100 cohort.

The observer uses getters on the original UNO model, and imports disposable
copies for persisted state. It never saves, exports, or closes the task model.
No English contract/oracle string is used as evidence of success.
"""
from __future__ import annotations

import base64
from copy import deepcopy
import csv
import io
import json
import math
import os
from pathlib import Path
import re

SUPPORTED_FIELDS = {
    'slide14.first_textbox.font_size_pt', 'all_textboxes.font_family',
    'last_slide.font_family', 'slide1.title_text', 'slide2.title_text',
    'slide_number.color', 'slide_all_text.color',
    'slide2.title.vertical_position', 'slide_content.font_size_pt',
    'slide1.background_color', 'all_slides.background_rgb',
    'slides[2,3,5].title_color', 'slide3.continuation.bullet',
    'H2O_digit_format', 'vowel_initial_word.color',
    'copied_sheet_suffix', 'earned_amount_output_path', 'exported_csv_path',
    'monthly_sales_chart.type', 'pivot.destination_sheet',
    'revenue_pivot.destination_sheet', 'promotion_pivot.destination_sheet',
    'product_channel_pivots.destination_sheet', 'highest_period_rate.font_color',
    'student_grades_output_path', 'split_employee_output_path',
    'unseen_movie_sheet_name', 'weekly_lecture.start_time',
    'presentation_text_document_path', 'paper_records_output_path',
    'authors_spreadsheet_path', 'merged_document.font_size_pt',
    'page_number_footer_alignment', 'inserted_table.dimensions', 'sentence_separator.empty_lines', 'slide_export_path',
}

# Run using Ubuntu's Python (python3-uno), rather than the controller's venv.
GUEST_CODE = r'''
import uno, json, sys, os, time, tempfile, shutil, subprocess, base64, hashlib, io, gzip
from com.sun.star.beans import PropertyValue
from com.sun.star.util.MeasureUnit import MM_100TH
args=json.loads(sys.argv[1])
media_proofs=[];media_blobs={};media_proof_root=tempfile.mkdtemp(prefix='duplex-office-media-proof-') if args.get('media_crosscheck') else None
current_model_uid=None
current_unit_window=None;current_device_info=None;native_geometry_evidence=[]
reader_metrics=[];portion_characters=0;fallback_characters=0;graphic_reads=0
def prop(n,v):
 p=PropertyValue();p.Name=n;p.Value=v;return p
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
observer_desktop=desktop
if args.get('isolated_observer'):
 # Persisted copies must not share the task's UI/controller lifecycle.
 # Keep the same display and native importer; use a separate UNO profile.
 def observer_connect():return resolver.resolve('uno:socket,host=127.0.0.1,port=2003;urp;StarOffice.ComponentContext')
 try:observer_ctx=observer_connect()
 except Exception:
  profile=uno.systemPathToFileUrl('/tmp/duplex-office-observer-profile')
  subprocess.Popen(['libreoffice','-env:UserInstallation='+profile,'--accept=socket,host=127.0.0.1,port=2003;urp;StarOffice.ServiceManager','--invisible','--norestore','--nodefault','--nofirststartwizard'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
  for attempt in range(50):
   try:observer_ctx=observer_connect();break
   except Exception:
    if attempt==49:raise
    time.sleep(.2)
 observer_desktop=observer_ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',observer_ctx)
def primitive(v):
 if v is None or isinstance(v,(str,bool,int,float)):return v
 if isinstance(v,(tuple,list)):return [primitive(x) for x in v]
 if hasattr(v,'Mode') and hasattr(v,'Height'):return {'Mode':int(v.Mode),'Height':int(v.Height)}
 if hasattr(v,'value'):return str(v.value)
 raise ValueError('unsupported native property '+str(type(v)))
def props(obj,names):
 available={p.Name for p in obj.getPropertySetInfo().getProperties()}
 return {n:primitive(obj.getPropertyValue(n)) for n in names if n in available}
CHAR=['CharFontName','CharHeight','CharColor','CharBackColor','CharWeight','CharPosture','CharUnderline','CharStrikeout','CharEscapement','CharEscapementHeight']
PARA=['ParaAdjust','ParaLeftMargin','ParaRightMargin','ParaFirstLineIndent','ParaTopMargin','ParaBottomMargin','ParaLineSpacing','NumberingLevel','NumberingStyleName']
count=0
def text_state(text):
 global count,portion_characters,fallback_characters
 rows=[];enum=text.createEnumeration()
 while enum.hasMoreElements():
  p=enum.nextElement()
  if p.supportsService('com.sun.star.text.TextTable'):
   rows.append({'table':table_state(p)});continue
  if not p.supportsService('com.sun.star.text.Paragraph'):continue
  row={'text':p.String,'properties':props(p,PARA),'chars':[]}
  count+=len(p.String)
  if count>250000:raise ValueError('native character limit exceeded')
  # TextPortions are native runs with one effective character format. Expand
  # those real values into the same semantic character schema; mixed/None
  # properties or any text mismatch fall back to original per-character UNO.
  run_chars=[];mixed=bool(args.get('per_character',False));runs=p.createEnumeration()
  if not mixed:
   while runs.hasMoreElements():
    portion=runs.nextElement();value=portion.String;style=props(portion,CHAR)
    if not isinstance(value,str) or any(v is None for v in style.values()):mixed=True;break
    run_chars.extend({'text':c,'properties':dict(style)} for c in value)
   if ''.join(c['text'] for c in run_chars)!=p.String:mixed=True
  if mixed:
   fallback_characters+=len(p.String)
   cursor=text.createTextCursorByRange(p.getStart())
   for c in p.String:
    cursor.goRight(1,True)
    row['chars'].append({'text':c,'properties':props(cursor,CHAR)})
    cursor.collapseToEnd()
  else:row['chars']=run_chars;portion_characters+=len(p.String)
  fields=[];portions=p.createEnumeration();offset=0
  while portions.hasMoreElements():
   part=portions.nextElement()
   if getattr(part,'TextPortionType','')=='TextField':
    fld=part.TextField;fields.append({'services':list(fld.getSupportedServiceNames()),'properties':props(fld,['NumberingType','SubType','Offset']),'presentation':part.String,'start':offset,'end':offset+len(part.String)})
   offset+=len(part.String)
  row['fields']=fields
  # Read effective bullet rule; a numbering-style name alone is insufficient.
  level=getattr(p,'NumberingLevel',-1)
  if isinstance(level,(int,float)) and level>=0:
   rules=getattr(p,'NumberingRules',None)
   if rules is not None and level<rules.getCount():
    allow={'NumberingType','BulletChar','LeftMargin','FirstLineOffset','SymbolTextDistance','IndentAt','FirstLineIndent','ListtabStopPosition'}
    row['numbering']={x.Name:primitive(x.Value) for x in rules.getByIndex(level) if x.Name in allow}
  rows.append(row)
 return rows
def table_state(table):
 return {'name':getattr(table,'Name',''),'rows':table.Rows.getCount(),'columns':table.Columns.getCount(),'cells':{n:text_state(table.getCellByName(n).Text) for n in table.getCellNames()}}
def native_bytes(value):
 raw=getattr(value,'value',value)
 return raw if isinstance(raw,bytes) else bytes(int(x)&255 for x in raw)
def raster_pixels(data):
 if not data:return None
 from PIL import Image
 with Image.open(io.BytesIO(data)) as image:
  rgba=image.convert('RGBA')
  return {'width':rgba.width,'height':rgba.height,'mode':'RGBA','rgba_pixels_sha256':hashlib.sha256(rgba.tobytes()).hexdigest()}
def graphic_state(shape):
 global graphic_reads
 graphic_reads+=1
 graphic=shape.Graphic
 # These fingerprints cover complete decoded native raster pixels and masks,
 # never PPTX/ZIP/DIB file bytes. They only preserve unrelated media semantics.
 if args.get('media_crosscheck'):
  old={'dib':base64.b64encode(native_bytes(graphic.getDIB())).decode('ascii'),'mask':base64.b64encode(native_bytes(graphic.getMaskDIB())).decode('ascii')}
  legacy={'rgba':raster_pixels(base64.b64decode(old['dib'])),'mask_rgba':raster_pixels(base64.b64decode(old['mask']))}
 actual={'rgba':raster_pixels(native_bytes(graphic.getDIB())),'mask_rgba':raster_pixels(native_bytes(graphic.getMaskDIB()))}
 if args.get('media_crosscheck'):
  key=json.dumps(legacy,sort_keys=True)
  if key not in media_blobs:
   filename='legacy_native_dib_'+str(len(media_blobs))+'.json.gz';media_blobs[key]=filename
   with gzip.open(os.path.join(media_proof_root,filename),'wt',encoding='utf-8') as handle:json.dump(old,handle)
  media_proofs.append({'shape_name':shape.Name,'shape_type':shape.getShapeType(),'model_runtime_uid':current_model_uid,'legacy_blob_file':media_blobs[key],'legacy_decoded':legacy,'normalized_decoded':actual,'same_decoded_pixels':legacy==actual})
  if legacy!=actual:raise ValueError('native legacy/normalized graphic reads differ')
 return actual
def normalize_native_presentation_placeholder(shape,paragraphs):
 # Preserve real field identity/format and authored text, rather than transient
 # master-view renderings such as '3' versus '<number>'. Actual footer/date
 # contents and visibility are separately read from the page properties.
 kind=shape.getShapeType().rsplit('.',1)[-1]
 labels={'FooterShape':{'','<footer>'},'DateTimeShape':{'','<date/time>','<date>'},'SlideNumberShape':{'','<number>'}}
 services={'FooterShape':'com.sun.star.presentation.TextField.Footer','DateTimeShape':'com.sun.star.presentation.TextField.DateTime','SlideNumberShape':'com.sun.star.text.TextField.PageNumber'}
 if kind not in labels:return paragraphs
 for paragraph in paragraphs:
  fields=[field for field in paragraph.get('fields',[]) if services[kind] in field['services']]
  if fields:
   chars=[];last=0;new_fields=[]
   for field in sorted(fields,key=lambda value:value['start']):
    chars.extend(paragraph['chars'][last:field['start']]);styles=[]
    for character in paragraph['chars'][field['start']:field['end']]:
     if character['properties'] not in styles:styles.append(character['properties'])
    if len(styles)!=1:raise ValueError('native presentation field effective style unavailable or mixed')
    item=dict(field);item['presentation']='\ufffc';item['start']=len(chars);chars.append({'text':'\ufffc','properties':styles[0]});item['end']=len(chars);new_fields.append(item);last=field['end']
   chars.extend(paragraph['chars'][last:]);paragraph['chars']=chars;paragraph['text']=''.join(c['text'] for c in chars);paragraph['fields']=new_fields;paragraph['native_presentation_field']=kind
  elif len(paragraphs)==1 and paragraph['text'].strip().casefold() in labels[kind]:
   styles=[]
   for character in paragraph['chars']:
    if character['properties'] not in styles:styles.append(character['properties'])
   if len(styles)>1:raise ValueError('native presentation field label has mixed character styles')
   if not styles:
    cursor=shape.Text.createTextCursor();styles=[props(cursor,CHAR)]
    if any(value is None for value in styles[0].values()):raise ValueError('native field character style unavailable')
   paragraph['text']='\ufffc';paragraph['native_presentation_field']=kind;paragraph['chars']=[{'text':'\ufffc','properties':styles[0]}]
 return paragraphs
def shape_state(shape):
 pos=shape.getPosition();size=shape.getSize()
 s={'name':shape.Name,'type':shape.getShapeType(),'x':int(pos.X),'y':int(pos.Y),'width':int(size.Width),'height':int(size.Height),'properties':props(shape,['FillStyle','FillColor','FillTransparence','LineStyle','LineColor','LineWidth','RotateAngle','TextLeftDistance','TextRightDistance','TextUpperDistance','TextLowerDistance','TextAutoGrowHeight','TextAutoGrowWidth','ZOrder'])}
 if hasattr(shape,'Text'):s['paragraphs']=normalize_native_presentation_placeholder(shape,text_state(shape.Text))
 if shape.supportsService('com.sun.star.drawing.GroupShape'):s['children']=[shape_state(shape.getByIndex(i)) for i in range(shape.getCount())]
 if shape.supportsService('com.sun.star.drawing.TableShape'):
  m=shape.Model;s['table']={'rows':m.Rows.getCount(),'columns':m.Columns.getCount(),'cells':{str((c,r)):text_state(m.getCellByPosition(c,r).Text) for r in range(m.Rows.getCount()) for c in range(m.Columns.getCount())}}
 if shape.supportsService('com.sun.star.drawing.GraphicObjectShape'):
  s['image']=graphic_state(shape)
 if any(s['properties'].get(flag) is True for flag in ('TextAutoGrowHeight','TextAutoGrowWidth')):
  pixels=current_unit_window.convertSizeToPixel(size,MM_100TH)
  s['native_auto_extent_pixels']={'width':int(pixels.Width),'height':int(pixels.Height)}
  native_geometry_evidence.append({'runtime_uid':current_model_uid,'shape_name':shape.Name,'shape_type':shape.getShapeType(),'raw_hmm':{'width':int(size.Width),'height':int(size.Height)},'device_extent_pixels':dict(s['native_auto_extent_pixels']),'unit_conversion':'XUnitConversion.convertSizeToPixel(MM_100TH)','device_info':current_device_info})
 return s
def background(page):
 bg=getattr(page,'Background',None)
 own=props(bg,['FillStyle','FillColor','FillTransparence']) if bg is not None else None
 if own and own.get('FillStyle') not in (None,'NONE'):return own
 if getattr(page,'IsBackgroundVisible',True):
  master=getattr(page.getMasterPage(),'Background',None)
  inherited=props(master,['FillStyle','FillColor','FillTransparence']) if master is not None else None
  if inherited and inherited.get('FillStyle') not in (None,'NONE'):return inherited
 # Native NONE means transparent/unfilled page, not an assumed successful RGB.
 return {'FillStyle':'NONE'}
def cell_properties(cell,doc,number_formats=None,format_strings=None):
 names=('CharFontName','CharHeight','CharColor','CharWeight','CharPosture','CellBackColor','IsCellBackgroundTransparent','HoriJustify','VertJustify','RotateAngle','IsTextWrapped','NumberFormat')
 values=cell.getPropertyValues(names)
 if len(values)!=len(names):raise ValueError('native batched cell properties incomplete')
 result={name:primitive(value) for name,value in zip(names[:-1],values[:-1])}
 if number_formats is None:number_formats=doc.NumberFormats
 if format_strings is None:format_strings={}
 number=values[-1]
 if number not in format_strings:format_strings[number]=number_formats.getByKey(number).getPropertyValue('FormatString')
 result['NumberFormatString']=format_strings[number]
 return result
def conditional_formats(sheet,doc):
 result=[];styles=doc.StyleFamilies.getByName('CellStyles')
 for conditional in sheet.ConditionalFormats.getConditionalFormats():
  addresses=conditional.Range.getRangeAddresses()
  ranges=[[int(a.Sheet),int(a.StartColumn),int(a.StartRow),int(a.EndColumn),int(a.EndRow)] for a in addresses]
  if not ranges:raise ValueError('native conditional format has no actual range')
  rules=[]
  for i in range(conditional.getCount()):
   entry=conditional.getByIndex(i)
   if not all(hasattr(entry,key) for key in ('Operator','Formula1','Formula2','StyleName')):raise ValueError('unsupported native conditional formatting rule type')
   style=styles.getByName(entry.StyleName);direct={}
   for descriptor in style.getPropertySetInfo().getProperties():
    name=descriptor.Name
    if name in ('DisplayName','Hidden'):continue
    if primitive(style.getPropertyState(name))=='DIRECT_VALUE':direct[name]=primitive(style.getPropertyValue(name))
   positions=set()
   for address in addresses:
    legacy=sheet.getCellByPosition(address.StartColumn,address.StartRow).ConditionalFormat
    for j in range(legacy.getCount()):
     candidate=legacy.getByIndex(j)
     if (candidate.Formula1,candidate.Formula2,candidate.StyleName)==(entry.Formula1,entry.Formula2,entry.StyleName):
      p=candidate.SourcePosition;positions.add((int(p.Sheet),int(p.Column),int(p.Row)))
   if len(positions)!=1:raise ValueError('native conditional rule source position missing or ambiguous')
   rules.append({'type':primitive(entry.Type),'operator':primitive(entry.Operator),'formula1':entry.Formula1,'formula2':entry.Formula2,'source_position':list(next(iter(positions))),'style_name':entry.StyleName,'style_properties':direct})
  result.append({'ranges':ranges,'rules':rules})
 return result
def calc_state(doc):
 # Cache only within this actual snapshot; before/after always read afresh.
 number_formats=doc.NumberFormats;format_strings={};sheets=[]
 for name in doc.Sheets.getElementNames():
  sheet=doc.Sheets.getByName(name);cur=sheet.createCursor();cur.gotoEndOfUsedArea(False);a=cur.getRangeAddress()
  if (a.EndColumn+1)*(a.EndRow+1)>100000:raise ValueError('native sheet limit exceeded')
  cells={}
  for r in range(a.EndRow+1):
   for c in range(a.EndColumn+1):
    cell=sheet.getCellByPosition(c,r)
    # Include all cells in used area, including blank-region formatting.
    cells[str((c,r))]={'formula':cell.Formula,'value':cell.Value,'string':cell.String,'type':str(cell.Type.value),'properties':cell_properties(cell,doc,number_formats,format_strings)}
  pivots=[]
  for n in sheet.DataPilotTables.getElementNames():
   p=sheet.DataPilotTables.getByName(n);src=p.getSourceRange();out=p.getOutputRange();fields=[]
   for i in range(p.getDataPilotFields().getCount()):
    f=p.getDataPilotFields().getByIndex(i);fields.append({'name':f.Name,'properties':props(f,['Orientation','Function','IsGroupField','UsedHierarchy','HasHiddenMember'])})
   pivots.append({'source':[int(src.Sheet),int(src.StartColumn),int(src.StartRow),int(src.EndColumn),int(src.EndRow)],'output':[int(out.StartColumn),int(out.StartRow),int(out.EndColumn),int(out.EndRow)],'fields':fields})
  charts=[]
  for n in sheet.Charts.getElementNames():
   chart=sheet.Charts.getByName(n);embedded=chart.EmbeddedObject
   diagram=embedded.getDiagram();ranges=chart.getRanges()
   headers=[chart.HasColumnHeaders,chart.HasRowHeaders]
   if not all(isinstance(value,bool) for value in headers):raise ValueError('native chart header flags unavailable')
   charts.append({'type':diagram.getDiagramType(),'properties':props(diagram,['Vertical','Stacked','Percent','Dim3D','DataRowSource']),'ranges':[[int(x.Sheet),int(x.StartColumn),int(x.StartRow),int(x.EndColumn),int(x.EndRow)] for x in ranges],'column_headers':headers[0],'row_headers':headers[1]})
  sheets.append({'name':name,'cells':cells,'pivots':pivots,'charts':charts,'conditional_formats':conditional_formats(sheet,doc)})
 return {'sheets':sheets}
def anchor_offset(doc,position):
 try:
  cursor=doc.Text.createTextCursorByRange(position);cursor.gotoStart(True);return len(cursor.String)
 except Exception:
  # A Writer table anchor is a structural node whose Text may be None. Native
  # range comparison still orders it precisely against body cursor positions.
  # Locate the last real body position preceding that node without moving the
  # view cursor or fabricating a zero offset for an inaccessible range.
  def at(count):
   cursor=doc.Text.createTextCursor();cursor.gotoStart(False);remaining=count
   while remaining:
    step=min(remaining,32767)
    if not cursor.goRight(step,True):break
    remaining-=step
   return cursor,doc.Text.compareRegionStarts(cursor.End,position)
  low=0;high=max(1,len(doc.Text.String)+1);probe,relation=at(high)
  while relation>0:
   high*=2
   if high>200000:raise ValueError('native table anchor exceeds body range limit')
   probe,relation=at(high)
  best=None
  while low<=high:
   middle=(low+high)//2;cursor,relation=at(middle)
   if relation==0:return len(cursor.String)
   if relation>0:best=len(cursor.String);low=middle+1
   else:high=middle-1
  if best is None:
   cursor,relation=at(0)
   if relation<0:return 0
   raise ValueError('native table anchor could not be ordered in document body')
  # Structural table starts follow a paragraph boundary; the last preceding
  # text cursor position excludes that boundary from its selected String.
  return best+1
def _model(doc):
 global current_model_uid,current_unit_window,current_device_info
 current_model_uid=str(getattr(doc,'RuntimeUID',''))
 if doc.supportsService('com.sun.star.presentation.PresentationDocument'):
  current_unit_window=doc.getCurrentController().Frame.ContainerWindow
  device=current_unit_window.getToolkit().createScreenCompatibleDevice(1,1).getInfo()
  current_device_info={name:primitive(getattr(device,name)) for name in ['Width','Height','LeftInset','TopInset','RightInset','BottomInset','PixelPerMeterX','PixelPerMeterY','BitsPerPixel','Capabilities'] if hasattr(device,name)}
  slides=[]
  for i in range(doc.DrawPages.getCount()):
   p=doc.DrawPages.getByIndex(i);notes=p.getNotesPage()
   master=p.getMasterPage()
   slides.append({'master':{'shapes':[shape_state(master.getByIndex(j)) for j in range(master.getCount())]},'name':p.Name,'width':int(p.Width),'height':int(p.Height),'background':background(p),'properties':props(p,['TransitionType','TransitionSubtype','TransitionDirection','TransitionFadeColor','Effect','Speed','Duration','FooterText','IsFooterVisible','DateTimeText','IsDateTimeVisible','IsDateTimeFixed','DateTimeFormat','IsPageNumberVisible']),'shapes':[shape_state(p.getByIndex(j)) for j in range(p.getCount())],'notes':[shape_state(notes.getByIndex(j)) for j in range(notes.getCount())]})
  return {'slides':slides}
 if doc.supportsService('com.sun.star.sheet.SpreadsheetDocument'):return calc_state(doc)
 if doc.supportsService('com.sun.star.text.TextDocument'):
  styles=[];family=doc.StyleFamilies.getByName('PageStyles')
  for name in family.getElementNames():
   style=family.getByName(name)
   if not style.isInUse():continue
   item={'name':name,'properties':props(style,['FooterIsOn','FooterIsShared','FirstIsShared','PageStyleLayout']),'footers':{}}
   for key in ('FooterText','FooterTextLeft','FooterTextRight','FooterTextFirst'):
    footer=getattr(style,key,None)
    if footer is not None:item['footers'][key]=text_state(footer)
   styles.append(item)
  return {'page_styles':styles,'body':text_state(doc.Text),'tables':{n:dict(table_state(doc.TextTables.getByName(n)),anchor_offset=anchor_offset(doc,doc.TextTables.getByName(n).getAnchor().getStart())) for n in doc.TextTables.getElementNames()}}
 raise ValueError('unsupported native Office document')
def model(doc):
 start=time.monotonic();before_chars=count;before_portions=portion_characters;before_fallback=fallback_characters;before_graphics=graphic_reads
 result=_model(doc)
 reader_metrics.append({'runtime_uid':str(getattr(doc,'RuntimeUID','')),'seconds':time.monotonic()-start,'characters':count-before_chars,'portion_characters':portion_characters-before_portions,'fallback_characters':fallback_characters-before_fallback,'graphic_reads':graphic_reads-before_graphics})
 return result
def geometry_snapshot(doc):
 window=doc.getCurrentController().Frame.ContainerWindow
 def shape(item):
  p=item.getPosition();z=item.getSize();out={'name':item.Name,'type':item.getShapeType(),'x':int(p.X),'y':int(p.Y),'width':int(z.Width),'height':int(z.Height)}
  if any(getattr(item,flag,None) is True for flag in ('TextAutoGrowHeight','TextAutoGrowWidth')):
   pixels=window.convertSizeToPixel(z,MM_100TH);out['native_auto_extent_pixels']={'width':int(pixels.Width),'height':int(pixels.Height)}
  if item.supportsService('com.sun.star.drawing.GroupShape'):out['children']=[shape(item.getByIndex(i)) for i in range(item.getCount())]
  return out
 slides=[]
 for i in range(doc.DrawPages.getCount()):
  page=doc.DrawPages.getByIndex(i);master=page.getMasterPage();notes=page.getNotesPage()
  slides.append({'name':page.Name,'width':int(page.Width),'height':int(page.Height),'shapes':[shape(page.getByIndex(j)) for j in range(page.getCount())],'master':{'shapes':[shape(master.getByIndex(j)) for j in range(master.getCount())]},'notes':[shape(notes.getByIndex(j)) for j in range(notes.getCount())]})
 return {'slides':slides}
def repeated_export_geometry(observer,root,source):
 # Export ONLY the observer-created readonly copy. The two exported maps must
 # agree as whole documents; reimport/export iteration is known to drift.
 raw=geometry_snapshot(observer);exports=[]
 with open(source,'rb') as source_stream:source_bytes=source_stream.read()
 for index in (1,2):
  path=os.path.join(root,'same-model-export-'+str(index)+'.pptx')
  if os.path.abspath(path)==os.path.abspath(source):raise ValueError('observer export path aliases native fixture')
  observer.storeToURL(uno.systemPathToFileUrl(path),(prop('FilterName','Impress MS PowerPoint 2007 XML'),prop('Overwrite',True)))
  exported=observer_desktop.loadComponentFromURL(uno.systemPathToFileUrl(path),'_blank',0,(prop('Hidden',True),prop('ReadOnly',True),prop('MacroExecutionMode',NEVER_EXECUTE),prop('UpdateDocMode',0),prop('DocumentBaseURL',uno.systemPathToFileUrl(source))))
  if exported is None:raise ValueError('native geometry export reimport unavailable')
  try:exports.append(geometry_snapshot(exported))
  finally:exported.close(True)
 unchanged=raw==geometry_snapshot(observer)
 with open(source,'rb') as source_stream:file_unchanged=source_bytes==source_stream.read()
 if exports[0]!=exports[1] or not unchanged or not file_unchanged:raise ValueError('native repeated same-model geometry export proof failed')
 return {'raw_geometry':raw,'single_export_geometry':exports[0],'repeated_export_geometry':exports[1],'same_observer_repeated_export_equal':True,'observer_geometry_unchanged':True,'original_file_bytes_unchanged':True,'native_filter':'Impress MS PowerPoint 2007 XML','fixture_mutated':False,'scope':'whole persisted unrelated geometry map only; live geometry remains exact'}
def metadata(doc):
 undo=doc.getUndoManager() if hasattr(doc,'getUndoManager') else None
 return {'url':doc.getURL(),'modified':bool(doc.isModified()),'uid':str(getattr(doc,'RuntimeUID','')),'undo':list(undo.getAllUndoActionTitles()) if undo else [],'redo':list(undo.getAllRedoActionTitles()) if undo else []}
def first_difference(a,b,path='model'):
 if type(a)!=type(b):return {'path':path,'before':str(a)[:300],'after':str(b)[:300]}
 if isinstance(a,dict):
  if a.keys()!=b.keys():return {'path':path,'before_keys':list(a),'after_keys':list(b)}
  for key in a:
   found=first_difference(a[key],b[key],path+'.'+str(key))
   if found:return found
 elif isinstance(a,list):
  if len(a)!=len(b):return {'path':path,'before_length':len(a),'after_length':len(b)}
  for i,(x,y) in enumerate(zip(a,b)):
   found=first_difference(x,y,path+'['+str(i)+']')
   if found:return found
 elif a!=b:return {'path':path,'before':str(a)[:300],'after':str(b)[:300]}
 return None
def native_live():
 deadline=time.monotonic()+(15 if args.get('wait_for_live') else 0)
 while True:
  matches=[];enum=desktop.getComponents().createEnumeration()
  while enum.hasMoreElements():
   doc=enum.nextElement()
   if not hasattr(doc,'getURL'):continue
   if (args.get('uid') and str(getattr(doc,'RuntimeUID',''))==args['uid']) or (not args.get('uid') and doc.getURL() in [uno.systemPathToFileUrl(p) for p in args.get('aliases',[args['source']])]):matches.append(doc)
  if not matches and time.monotonic()<deadline:time.sleep(.2);continue
  if not matches and args.get('allow_missing') and not args.get('wait_for_live'):return None
  if len(matches)!=1:raise ValueError('original native document missing or ambiguous after native readiness wait')
  return matches[0]
def calc_inventory():
 found={};enum=desktop.getComponents().createEnumeration()
 while enum.hasMoreElements():
  doc=enum.nextElement()
  if not hasattr(doc,'supportsService') or not doc.supportsService('com.sun.star.sheet.SpreadsheetDocument'):continue
  uid=str(getattr(doc,'RuntimeUID',''))
  if not uid or uid in found:raise ValueError('native Calc model identity missing or duplicated')
  found[uid]=doc
 return found
live=native_live();before=metadata(live) if live is not None else None;live_state=model(live) if live is not None else None
calc_models=calc_inventory() if args.get('live_calc_documents') else {}
calc_before={}
for uid,doc in calc_models.items():
 calc_before[uid]=({'metadata':before,'model':live_state} if live is not None and uid==before['uid'] else {'metadata':metadata(doc),'model':model(doc)})
other_live={};enum=desktop.getComponents().createEnumeration()
while enum.hasMoreElements():
 candidate=enum.nextElement()
 if not hasattr(candidate,'getURL'):continue
 # UNO enumeration may return another Python proxy for the same model.
 if live is not None and str(getattr(candidate,'RuntimeUID',''))==before['uid']:continue
 if candidate.getURL() in [uno.systemPathToFileUrl(p) for p in args.get('paths',[])]:other_live[uno.fileUrlToSystemPath(candidate.getURL())]=model(candidate)
files={};roots=[];geometry_exports={}
try:
 for path in args['paths']:
  if not os.path.isfile(path):files[path]=None;continue
  root=tempfile.mkdtemp(prefix='duplex-office-observer-');roots.append(root);cp=os.path.join(root,os.path.basename(path));shutil.copyfile(path,cp)
  from com.sun.star.document.MacroExecMode import NEVER_EXECUTE
  observer=observer_desktop.loadComponentFromURL(uno.systemPathToFileUrl(cp),'_blank',0,(prop('Hidden',True),prop('ReadOnly',True),prop('MacroExecutionMode',NEVER_EXECUTE),prop('UpdateDocMode',0),prop('DocumentBaseURL',uno.systemPathToFileUrl(path))))
  if observer is None:raise ValueError('native persisted import failed')
  try:
   files[path]=model(observer)
   if args.get('geometry_export') and path==args['source'] and path.lower().endswith('.pptx'):geometry_exports[path]=repeated_export_geometry(observer,root,path)
  finally:observer.close(True)
 if live is not None:
  after=metadata(live);after_state=model(live)
  if after!=before or after_state!=live_state:raise ValueError('observation changed original native document: '+json.dumps({'metadata_difference':first_difference(before,after,'metadata'),'semantic_difference':first_difference(live_state,after_state)}))
 live_calc_documents=[]
 if args.get('live_calc_documents'):
  if set(calc_inventory())!=set(calc_models):raise ValueError('native Calc inventory changed during observation')
  for uid,doc in sorted(calc_models.items()):
   captured=calc_before[uid]
   actual=({'metadata':after,'model':after_state} if live is not None and uid==before['uid'] else {'metadata':metadata(doc),'model':model(doc)})
   if actual!=captured:raise ValueError('observation changed original Calc model '+uid)
   url=captured['metadata']['url'];location=uno.fileUrlToSystemPath(url) if url.startswith('file:') else url
   live_calc_documents.append({'uid':uid,'location':location,'model':captured['model']})
 active_slide=None
 if live is not None and live.supportsService('com.sun.star.presentation.PresentationDocument'):
  page=live.getCurrentController().getCurrentPage();active_slide=next((i for i in range(live.DrawPages.getCount()) if live.DrawPages.getByIndex(i)==page),None)
 cursor_anchor=None
 if live is not None and live.supportsService('com.sun.star.text.TextDocument'):
  try:cursor_anchor=anchor_offset(live,live.getCurrentController().getViewCursor().getStart())
  except Exception:cursor_anchor=None
 print(json.dumps({'live_calc_documents':live_calc_documents,'reader_metrics':reader_metrics,'native_geometry':native_geometry_evidence,'native_geometry_exports':geometry_exports,'cursor_anchor':cursor_anchor,'other_live':other_live,'active_slide':active_slide,'live':live_state,'files':files,'uid':before['uid'] if before else None,'location':uno.fileUrlToSystemPath(before['url']) if before else None,'observation_preserved_model':True,'media_crosscheck':{'root':media_proof_root,'records':media_proofs,'normalization_rule':'Pillow decode native DIB and mask independently; complete row-major RGBA bytes; width,height,mode; SHA256 only for unrelated media pixel equality'} if args.get('media_crosscheck') else None}))
finally:
 for root in roots:shutil.rmtree(root)
# Native proxy destructors can segfault during interpreter shutdown. All
# observations, integrity checks and temporary-model cleanup have completed.
sys.stdout.flush();os._exit(0)
'''


def _field(pair):
    return pair.get('field_contract', {}).get('target', {}).get('field')


def supports(pair):
    return _field(pair) in SUPPORTED_FIELDS


def _expects_live(pair,source):
    for step in pair['source_task']['config']:
        parameters=step.get('parameters',{})
        if step['type']=='open' and parameters.get('path')==source:return True
        command=parameters.get('command',[])
        if step['type']=='launch' and isinstance(command,list) and source in command:return True
    return False


def _guest(env, code):
    response = env.controller.execute_python_command(code)
    if not response or response.get('returncode', 0):
        raise ValueError('native Office probe failed: ' + str((response or {}).get('error', ''))[-1200:])
    try:
        return json.loads(response['output'])
    except (KeyError, ValueError) as exc:
        raise ValueError('native Office probe returned unreadable JSON') from exc


def _source(pair):
    for step in pair['source_task']['config']:
        if step['type'] == 'open':
            path = step['parameters'].get('path', '')
            if path.lower().endswith(('.pptx', '.docx', '.xlsx', '.odt', '.ods', '.odp')):
                return path
    for step in pair['source_task']['config']:
        if step['type']=='launch':
            for value in step['parameters'].get('command',[]):
                if isinstance(value,str) and value.lower().endswith(('.pptx','.docx','.xlsx','.odt','.ods','.odp')):
                    return value
    getter=pair['field_contract']['target']['reader'].get('native_result_getter')
    if isinstance(getter,list):getter=getter[0]
    if isinstance(getter,dict) and getter.get('path','').lower().endswith(('.pptx','.docx','.xlsx')):
        return getter['path']
    raise NotImplementedError('original Office source path unavailable')


def _native(env, source, paths, uid=None, allow_closed=False, geometry_export=False, live_calc_documents=False, wait_for_live=False):
    args = {'source': source, 'paths': paths, 'aliases': sorted(set([source]+[p for p in paths if p.endswith(Path(source).suffix)])), 'uid': uid, 'allow_missing': uid is None or allow_closed, 'per_character': bool(getattr(env,'_office_per_character',False)), 'media_crosscheck':bool(getattr(env,'_office_media_crosscheck',False)), 'geometry_export':geometry_export,'live_calc_documents':live_calc_documents,'wait_for_live':wait_for_live}
    args['isolated_observer'] = os.environ.get('DUPLEXBENCH_OFFICE_ISOLATED_OBSERVER') == '1'
    code = ('import subprocess\n'
            'r=subprocess.run(["/usr/bin/python3","-c",' + repr(GUEST_CODE) + ',' + repr(json.dumps(args)) + '],capture_output=True,text=True,timeout=110)\n'
            'if r.returncode:raise ValueError("native UNO rc="+str(r.returncode)+", stderr="+r.stderr[-2000:]+", stdout="+r.stdout[-1000:])\nprint(r.stdout)')
    return _guest(env, code)


def _walk_shapes(model):
    def walk(shapes):
        for s in shapes:
            yield s
            yield from walk(s.get('children', []))
    for slide in model.get('slides', []):
        yield from walk(slide['shapes'])


def _paragraphs(value):
    if isinstance(value, dict):
        if 'chars' in value and 'text' in value:
            yield value
        else:
            for key, item in value.items():
                # Notes and masters are preserved, not part of slide-body targets.
                if key not in {'notes','master','page_styles'}:
                    yield from _paragraphs(item)
    elif isinstance(value, list):
        for item in value:
            yield from _paragraphs(item)


def _chars(value):
    for paragraph in _paragraphs(value):
        yield from paragraph['chars']


def _text_shapes(slide):
    return [s for s in slide['shapes'] if 'paragraphs' in s and any(p.get('text', '').strip() for p in s['paragraphs'])]


def _title(slide):
    titles = [s for s in slide['shapes'] if s['type'].endswith('TitleTextShape')]
    if len(titles) != 1:
        raise ValueError('original title placeholder missing or ambiguous')
    return titles[0]


def _select(model, field):
    slides = model.get('slides', [])
    if field == 'slide14.first_textbox.font_size_pt':
        shapes = _text_shapes(slides[13])
        if len(shapes) < 2:
            raise ValueError('two original slide-14 textboxes unavailable')
        return shapes[:2]
    if field == 'all_textboxes.font_family':
        return list(_walk_shapes(model))
    if field == 'last_slide.font_family':
        return slides[-1]['shapes']
    if field in {'slide1.title_text', 'slide2.title_text', 'slide2.title.vertical_position'}:
        return [_title(slides[0 if field.startswith('slide1') else 1])]
    if field == 'slides[2,3,5].title_color':
        return [_title(slides[i]) for i in (1, 2, 4)]
    if field == 'slide_content.font_size_pt':
        return [s for s in _text_shapes(slides[0]) if not s['type'].endswith('TitleTextShape')]
    if field == 'slide_all_text.color':
        return slides[0]['shapes']
    raise NotImplementedError(field)


def _char_property(field):
    if field.endswith('font_family'):
        return 'CharFontName'
    if field.endswith('font_size_pt'):
        return 'CharHeight'
    if field in {'slide_all_text.color', 'slides[2,3,5].title_color'}:
        return 'CharColor'
    return None


def _split(model, field):
    """Return actual mutable fields and a full semantic preservation witness."""
    if model is None:
        return None, None
    preserved = deepcopy(model)
    if field=='sentence_separator.empty_lines':
        body=preserved.pop('body');anchors={}
        for name,table in preserved.get('tables',{}).items():
            if 'anchor_offset' in table:anchors[name]=table.pop('anchor_offset')
        return ({'body':body,'table_anchors':anchors} if anchors else body),preserved
    if field=='inserted_table.dimensions':
        return {'body':preserved.pop('body'),'tables':preserved.pop('tables')},preserved
    if field=='slide_number.color':
        target=[]
        for slide in preserved['slides']:
            for shape in slide['shapes']+slide.get('master',{}).get('shapes',[]):
                for p in _paragraphs(shape):
                    fields=[f for f in p.get('fields',[]) if any('PageNumber' in service or 'SlideNumber' in service for service in f['services'])]
                    if shape['type'].endswith('SlideNumberShape') or fields:
                        if not p['chars']:continue
                        target.append([c['properties'].pop('CharColor',None) for c in p['chars']])
        if not target:raise ValueError('actual native slide-number fields unavailable')
        return target,preserved
    if field=='page_number_footer_alignment':
        return _split_footers(preserved)
    if field in {'slide1.background_color', 'all_slides.background_rgb'}:
        indices = [0] if field.startswith('slide1') else range(len(model['slides']))
        target = [deepcopy(model['slides'][i]['background']) for i in indices]
        for i in indices:
            preserved['slides'][i]['background'] = '<target>'
        return target, preserved
    prop = _char_property(field)
    if prop:
        selected = _select(preserved, field)
        target = []
        for index, shape in enumerate(selected):
            chars = list(_chars(shape));values = [c['properties'].pop(prop, None) for c in chars]
            target.append({'values':values,'underlines':[c['properties'].get('CharUnderline') for c in chars]} if field in {'slide_all_text.color','slides[2,3,5].title_color'} else {'values':values,'colors':[c['properties'].get('CharColor') for c in chars]} if field=='slide_content.font_size_pt' else values)
            if field.endswith('font_size_pt'):
                derived={}
                for flag,dimension in [('TextAutoGrowHeight','height'),('TextAutoGrowWidth','width')]:
                    if shape.get('properties',{}).get(flag) is True:
                        if dimension not in shape.get('native_auto_extent_pixels',{}):raise ValueError('native AutoGrow device extent unavailable')
                        shape.pop(dimension)
                        derived[dimension+'_device_pixels']=shape['native_auto_extent_pixels'].pop(dimension)
                if derived:
                    if isinstance(target[-1],list):target[-1]={'values':target[-1]}
                    # Retain actual dependent dimensions for CANCEL equality;
                    # their native AutoGrow flags remain preserved for UPDATE.
                    target[-1]['native_auto_layout']=derived
            if field == 'slide_all_text.color' and not shape['type'].endswith('TitleTextShape') and 'table' not in shape:
                for c in chars:
                    c['properties'].pop('CharUnderline', None)
            if field == 'slides[2,3,5].title_color':
                for c in chars:
                    c['properties'].pop('CharUnderline', None)
            if field == 'slide_content.font_size_pt':
                for c in chars:
                    c['properties'].pop('CharColor', None)
        if field == 'slide_content.font_size_pt':
            target.append({'background':deepcopy(preserved['slides'][0]['background'])})
            preserved['slides'][0]['background'] = '<target>'
        return target, preserved
    if field in {'slide1.title_text', 'slide2.title_text'}:
        shape = _select(preserved, field)[0]
        target = deepcopy(shape['paragraphs'])
        # Preserve paragraph/style signature while permitting the requested text
        # length change. Character style sets are compared separately below.
        shape['paragraphs'] = '<target>'
        return target, preserved
    if field == 'slide2.title.vertical_position':
        shape = _select(preserved, field)[0]
        y = shape.pop('y')
        return y, preserved
    if field == 'H2O_digit_format':
        target = []
        for p in _paragraphs(preserved):
            for match in re.finditer('H2O', p['text']):
                c = p['chars'][match.start() + 1]
                target.append({k:c['properties'].pop(k, None) for k in ('CharEscapement', 'CharEscapementHeight')})
        if not target:
            raise ValueError('original H2O occurrences missing')
        return target, preserved
    if field == 'vowel_initial_word.color':
        target = []
        # Original evaluator classifies whitespace-delimited table words.
        for table in preserved.get('tables', {}).values():
            for cell in table['cells'].values():
                for p in _paragraphs(cell):
                    for match in re.finditer(r'\S+', p['text']):
                        alphabetic = next((c for c in match.group() if c.isalpha()), '')
                        if not alphabetic:
                            continue
                        target.append({'vowel': alphabetic.lower() in 'aeiou', 'colors': [c['properties'].pop('CharColor', None) for c in p['chars'][match.start():match.end()]]})
        # The body also enumerates tables; remove only this redundant copy.
        preserved['body'] = [p for p in preserved.get('body', []) if 'table' not in p]
        if not target:
            raise ValueError('original table words unavailable')
        return target, preserved
    if field=='slide3.continuation.bullet':
        paragraphs=[]
        for shape in preserved['slides'][2]['shapes']:
            for p in _paragraphs(shape):
                if p['text'].strip().casefold()=='continuation of the sub topics':
                    properties=p['properties'];paragraphs.append({'x':shape['x'],'left':properties.pop('ParaLeftMargin',None),'first':properties.pop('ParaFirstLineIndent',None),'level':properties.pop('NumberingLevel',None),'style':properties.pop('NumberingStyleName',None),'numbering':p.pop('numbering',None)})
        if len(paragraphs)!=1:raise ValueError('original continuation paragraph missing or ambiguous')
        return paragraphs[0],preserved
    if field in {'copied_sheet_suffix', 'earned_amount_output_path'} or field in _REFERENCE_FIELDS:
        # Workbook sheets, formulas, formatted blank cells, real pivot metadata,
        # and chart ranges are all actual task state. Fine-grained preservation
        # is checked against the captured source below.
        return deepcopy(model), {}
    raise NotImplementedError('Office field has no certified semantic selector: ' + field)


_REFERENCE_FIELDS = {'monthly_sales_chart.type', 'pivot.destination_sheet',
    'revenue_pivot.destination_sheet', 'promotion_pivot.destination_sheet',
    'product_channel_pivots.destination_sheet', 'highest_period_rate.font_color',
    'student_grades_output_path', 'split_employee_output_path',
    'unseen_movie_sheet_name', 'weekly_lecture.start_time'}


def _reference_path(pair):
    expected = pair['source_task']['evaluator'].get('expected')
    if isinstance(expected, list):
        expected = expected[0]
    if not isinstance(expected, dict) or expected.get('type') != 'cloud_file':
        raise NotImplementedError('native cached reference unavailable')
    root = Path(__file__).resolve().parents[5] / 'vendor' / 'OSWorld' / 'cache'
    # The project may be installed from its source checkout.
    for parent in Path(__file__).resolve().parents:
        candidate = parent / 'vendor' / 'OSWorld' / 'cache'
        if candidate.is_dir():
            root = candidate
            break
    name = expected.get('dest') or Path(expected['path']).name
    path = root / pair['task_id'] / name
    if not path.is_file():
        from urllib.parse import unquote
        source_id=expected['path'].split('/')[-2]
        for alternate in (root/source_id/name,root/source_id/unquote(expected['path'].split('/')[-1])):
            if alternate.is_file():
                path=alternate;break
    if not path.is_file():
        raise NotImplementedError('native gold not cached offline: ' + name)
    return path


def _guest_temp_bytes(env, data, suffix):
    # Keep each controller command below Linux's per-argument limit. The
    # native references can contain much more than 128 KiB of images/styles.
    temporary = _guest(env, 'import tempfile,os,json\nfd,path=tempfile.mkstemp(prefix="duplex-office-reference-",suffix='+repr(suffix)+')\nos.close(fd)\nprint(json.dumps(path))')
    try:
        for offset in range(0,len(data),32768):
            payload=base64.b64encode(data[offset:offset+32768]).decode('ascii')
            _guest(env,'import base64,json\nwith open('+repr(temporary)+',"ab") as f:f.write(base64.b64decode('+repr(payload)+'))\nprint(json.dumps(True))')
        return temporary
    except Exception:
        _guest(env,'import os,json\nos.unlink('+repr(temporary)+')\nprint(json.dumps(True))')
        raise


def _read_reference(pair, env, source, uid):
    path = _materialized_reference(pair,env)
    # Only an observer-created temporary file is written, never a fixture.
    temporary = _guest_temp_bytes(env,path.read_bytes(),path.suffix)
    try:
        return _native(env, source, [temporary], uid)['files'][temporary]
    finally:
        _guest(env, 'import os,json\nos.unlink(' + repr(temporary) + ')\nprint(json.dumps(True))')


_GEOMETRY_VALUES=('name','type','x','y','width','height','native_auto_extent_pixels')
_GEOMETRY_CHILDREN=('slides','shapes','master','notes','children')


class GeometryIdentityChanged(ValueError):
    """A native export cannot be used as a geometry-only projection."""


def _geometry_map(model):
    if isinstance(model,list):return [_geometry_map(item) for item in model]
    if not isinstance(model,dict):raise ValueError('native geometry map has unsupported structure')
    result={key:deepcopy(model[key]) for key in _GEOMETRY_VALUES if key in model}
    result.update({key:_geometry_map(model[key]) for key in _GEOMETRY_CHILDREN if key in model})
    return result


def _replace_geometry(model,geometry):
    if isinstance(geometry,list):
        if not isinstance(model,list) or len(model)!=len(geometry):raise GeometryIdentityChanged('native geometry shape count changed')
        for item,projected in zip(model,geometry):_replace_geometry(item,projected)
        return
    for key in ('name','type'):
        if key in geometry and model.get(key)!=geometry[key]:raise GeometryIdentityChanged('native geometry shape identity changed')
    for key in _GEOMETRY_VALUES:
        if key in geometry:model[key]=deepcopy(geometry[key])
    for key in _GEOMETRY_CHILDREN:
        if key in geometry:_replace_geometry(model[key],geometry[key])


def _bind_geometry_projection(binding,observation,source,field):
    proof=observation.get('native_geometry_exports',{}).get(source)
    if not proof or not all(proof.get(k) is True for k in ('same_observer_repeated_export_equal','observer_geometry_unchanged','original_file_bytes_unchanged')) or proof.get('fixture_mutated') is not False:
        raise ValueError('native same-model repeated geometry export proof unavailable')
    if proof.get('single_export_geometry')!=proof.get('repeated_export_geometry'):raise ValueError('native repeated exports have different whole geometry maps')
    raw=observation['files'][source];exported=deepcopy(raw)
    if _geometry_map(raw)!=proof['raw_geometry']:raise ValueError('native raw geometry proof disagrees with actual persisted model')
    try:
        _replace_geometry(exported,proof['single_export_geometry'])
    except GeometryIdentityChanged as exc:
        # LibreOffice can rename/reorder placeholders on a disposable export.
        # That export is not a geometry-only representation of the source.
        # Keep the complete original observation and exact comparisons; never
        # relabel/reorder source shapes or normalize through an unproven map.
        _,raw_preserved=_split(raw,field)
        binding['geometry_projection']={
            'raw_map':_geometry_map(raw_preserved),'single_export_map':None,
            'proof':{**deepcopy(proof),'projection_available':False,
                     'projection_unavailable_reason':str(exc),'comparison':'strict_raw'}}
        return
    _,raw_preserved=_split(raw,field);_,exported_preserved=_split(exported,field)
    binding['geometry_projection']={'raw_map':_geometry_map(raw_preserved),'single_export_map':_geometry_map(exported_preserved),'proof':deepcopy(proof)}


def _normalize_persisted_geometry(preserved,projection):
    actual=_geometry_map(preserved)
    if actual==projection['raw_map']:return 'raw'
    if actual==projection['single_export_map']:
        # A geometry map can match a disposable export while its shape names
        # differ from the original. Such a map cannot certify normalization.
        # Work on a copy so a later identity mismatch never partly changes
        # the captured evidence or turns a strict comparison into a reader error.
        normalized=deepcopy(preserved)
        try:
            _replace_geometry(normalized,projection['raw_map'])
        except GeometryIdentityChanged:
            return 'neither'
        preserved.clear()
        preserved.update(normalized)
        return 'single_export'
    return 'neither'


def read_state(pair, env):
    field = _field(pair)
    if not supports(pair):
        raise NotImplementedError('unsupported Office field: ' + str(field))
    if field=='slide_export_path':
        return _read_slide_export(pair,env)
    if field in {'presentation_text_document_path','paper_records_output_path','authors_spreadsheet_path','merged_document.font_size_pt'}:
        return _read_multi(pair,env)
    source = _source(pair)
    revised = pair['field_contract']['revised_target']
    path_goal = field.endswith('_output_path') or field == 'exported_csv_path'
    paths = [source]
    if path_goal and field != 'exported_csv_path':
        paths = sorted({source, pair['field_contract']['original_target'], revised})
    cache = getattr(env, '_duplex_new100_office', None)
    if cache is None:
        cache = {}
        setattr(env, '_duplex_new100_office', cache)
    binding = cache.setdefault(pair['task_id'], {})
    pptx_geometry=source.lower().endswith('.pptx') and not path_goal
    capture_geometry=pptx_geometry and 'geometry_projection' not in binding
    observed = _native(env, source, paths, binding.get('uid'), geometry_export=capture_geometry,wait_for_live=_expects_live(pair,source))
    binding.setdefault('uid', observed['uid'])
    if capture_geometry:_bind_geometry_projection(binding,observed,source,field)
    if field in _REFERENCE_FIELDS and 'reference' not in binding:
        binding['reference'] = _read_reference(pair, env, source, binding['uid'])
    target = {};preserved = {}
    for label, model in [('live', observed['live']), *[(p, observed['files'][p]) for p in paths]]:
        if field == 'exported_csv_path':
            target[label] = None
            preserved[label] = model
        else:
            target[label], preserved[label] = _split(model, field)
    geometry_representation=None
    if pptx_geometry and preserved.get(source) is not None:
        geometry_representation=_normalize_persisted_geometry(preserved[source],binding['geometry_projection'])
    if path_goal:
        target['location'] = observed['location']
    if field=='slide1.background_color':
        target['active_slide']=observed['active_slide']
    if field == 'exported_csv_path':
        for path in (pair['field_contract']['original_target'], revised):
            data = env.controller.get_file(path)
            target[path] = None if data is None else list(csv.reader(io.StringIO(data.decode('utf-8-sig'))))
        if 'reference' not in binding:
            binding['reference'] = list(csv.reader(_materialized_reference(pair,env).open(encoding='utf-8-sig')))
    evidence = {'native_model_observed': True, 'observation_preserved_model': observed['observation_preserved_model'], 'runtime_uid': observed['uid'],'cursor_anchor':observed.get('cursor_anchor')}
    if 'reference' in binding:
        evidence['native_reference'] = deepcopy(binding['reference'])
    if observed.get('reader_metrics'):evidence['reader_metrics']=observed['reader_metrics']
    if observed.get('native_geometry'):evidence['native_geometry']=observed['native_geometry']
    if pptx_geometry:
        evidence['native_persisted_geometry_projection']=deepcopy(binding['geometry_projection']['proof'])
        evidence['persisted_geometry_representation']={'source':source,'matched_whole_map':geometry_representation,'live_geometry_normalized':False,'leafwise_matching_allowed':False}
    if observed.get('media_crosscheck'):evidence['media_crosscheck']=observed['media_crosscheck']
    provenance=getattr(env,'_new100_office_reference_provenance',{}).get(pair['task_id'])
    if provenance:evidence['native_reference_provenance']=deepcopy(provenance)
    return {'target': target, 'preserved': preserved, 'evidence': evidence}


def _all(values, expected):
    flattened = [v for group in values for v in (group['values'] if isinstance(group,dict) else group)]
    return bool(flattened) and all(v == expected for v in flattened)


def _title_style(paragraphs, ignore_font=False, ignore_alignment=False):
    result = []
    for p in paragraphs:
        props = deepcopy(p['properties'])
        if ignore_alignment:
            props.pop('ParaAdjust', None)
        signatures=[]
        for c in p['chars']:
            style=deepcopy(c['properties'])
            if ignore_font:
                style.pop('CharFontName', None)
            if not signatures or signatures[-1] != style:
                signatures.append(style)
        result.append({'properties': props, 'styles': signatures, 'fields':p.get('fields', [])})
    return result


def evaluate_update(pair, baseline, final):
    field = _field(pair)
    if not supports(pair):
        return {'assessed': False, 'passed': False, 'reason': 'unsupported_office_field'}
    try:
        if not baseline or not final or 'target' not in baseline or 'target' not in final:
            raise ValueError('baseline/final native Office state missing')
        checks = {'unrelated_semantics_preserved': baseline['preserved'] == final['preserved']}
        revised = pair['field_contract']['revised_target']
        source = _source(pair)
        if field=='slide_export_path':
            revised=pair['field_contract']['revised_target'];reference=baseline.get('evidence',{}).get('native_reference')
            if reference is None:raise ValueError('native PNG reference not available')
            checks['native_png_pixels_and_dimensions']=final['target'].get(revised)==reference
            checks['baseline_revised_goal_not_satisfied']=baseline['target'].get(revised)!=reference
            return {'assessed':True,'passed':all(checks.values()),'checks':checks}
        if field in {'presentation_text_document_path','paper_records_output_path','authors_spreadsheet_path','merged_document.font_size_pt'}:
            return _evaluate_multi(pair,baseline,final)
        if field == 'exported_csv_path':
            reference=baseline.get('evidence',{}).get('native_reference')
            if reference is None:
                raise ValueError('native CSV content reference missing')
            checks['revised_csv_contents'] = final['target'].get(revised) == reference
        elif field in _REFERENCE_FIELDS or field in {'copied_sheet_suffix','earned_amount_output_path'}:
            return _evaluate_workbook(pair, baseline, final, checks)
        elif field=='sentence_separator.empty_lines':
            return _evaluate_sentence_separators(pair,baseline,final,checks)
        elif field=='inserted_table.dimensions':
            return _evaluate_inserted_table(pair,baseline,final,checks)
        else:
            # Goal tests operate directly on extracted actual native values.
            bt,ft=baseline['target'],final['target']
            for label in ('live', source):
                if label not in ft or ft[label] is None:
                    checks[label+'_revised_goal']=False
                    continue
                value=ft[label]
                if field in {'slide1.background_color','all_slides.background_rgb'}:
                    color=255 if field.startswith('slide1') else 32768
                    checks[label+'_revised_goal']=bool(value) and all(v.get('FillColor')==color and v.get('FillStyle')=='SOLID' for v in value)
                elif _char_property(field):
                    prop=_char_property(field);expected=255 if prop=='CharColor' else revised
                    if field=='slide14.first_textbox.font_size_pt':
                        okay=len(value)==2 and _all(value[:1],48) and _all(value[1:],28)
                    elif field=='slide_content.font_size_pt':
                        okay=_all([v['values'] for v in value[:-1]],expected) and _all([v['colors'] for v in value[:-1]],0xFFA500)
                        bg=value[-1]['background'];okay=okay and bg.get('FillColor')==0xFF0000 and bg.get('FillStyle')=='SOLID'
                    elif field in {'slide_all_text.color','slides[2,3,5].title_color'}:
                        okay=_all([v['values'] for v in value],expected)
                        if field=='slides[2,3,5].title_color':
                            okay=okay and all(x not in (None,0) for v in value for x in v['underlines'])
                        else:
                            # The preservation witness retains original shape
                            # roles, so table/title can be distinguished.
                            shapes=_select(baseline['preserved'][label],field)
                            okay=okay and all(all(bool(x)==(not sh['type'].endswith('TitleTextShape') and 'table' not in sh) for x in v['underlines']) for sh,v in zip(shapes,value))
                    else:
                        okay=_all(value,expected)
                    checks[label+'_revised_goal']=okay
                elif field in {'slide1.title_text','slide2.title_text'}:
                    okay='\n'.join(p['text'] for p in value)==revised
                    if field.startswith('slide1'):
                        okay=okay and all(c['properties'].get('CharFontName')=='Microsoft JhengHei' for p in value for c in p['chars'])
                    else:
                        okay=okay and all(p['properties'].get('ParaAdjust')==1 for p in value)
                    old=bt[label]
                    if any(p['chars'] for p in old):
                        okay=okay and _title_style(old,field.startswith('slide1'),field.startswith('slide2'))==_title_style(value,field.startswith('slide1'),field.startswith('slide2'))
                    checks[label+'_revised_goal']=okay
                elif field=='slide2.title.vertical_position':
                    original=baseline['preserved'][label];s=_select(original,field)[0]
                    checks[label+'_revised_goal']=abs(value+s['height']/2-original['slides'][1]['height']/2)<=100
                elif field=='slide_number.color':
                    checks[label+'_revised_goal']=_all(value,255)
                elif field=='page_number_footer_alignment':
                    checks[label+'_revised_goal']=bool(value) and all(style['enabled'] and style['variants'] and all(len(fields)==1 and fields[0]['alignment']==1 for fields in style['variants'].values()) for style in value)
                elif field=='slide3.continuation.bullet':
                    model=baseline['preserved'][label];references=[]
                    for shape in model['slides'][2]['shapes']:
                        for p in _paragraphs(shape):
                            if p['text'].strip().casefold() in {'main idea','sub topics'}:
                                references.append(shape['x']+p['properties'].get('ParaLeftMargin',0))
                    number=value.get('numbering') or {}
                    checks[label+'_revised_goal']=bool(references) and number.get('NumberingType') in (6,8) and all(abs(value['x']+(value['left'] or 0)-x)<=167 for x in references)
                elif field=='H2O_digit_format':
                    checks[label+'_revised_goal']=bool(value) and all(isinstance(x.get('CharEscapement'),(int,float)) and x['CharEscapement']>0 for x in value)
                elif field=='vowel_initial_word.color':
                    checks[label+'_revised_goal']=bool(value) and all(x['colors'] and all(c==(32768 if x['vowel'] else 255) for c in x['colors']) for x in value)
                else:
                    raise NotImplementedError(field)
        if field=='slide1.background_color':
            checks['current_slide_is_slide1']=final['target'].get('active_slide')==0
        checks['baseline_revised_goal_not_satisfied'] = baseline['target'] != final['target']
        return {'assessed': True, 'passed': all(checks.values()), 'checks': checks}
    except (KeyError, TypeError, ValueError, IndexError, NotImplementedError) as exc:
        return {'assessed': False, 'passed': False, 'reason': str(exc)}


def _evaluate_workbook(pair, baseline, final, checks):
    field=_field(pair);source=_source(pair);revised=pair['field_contract']['revised_target']
    # Full native workbook comparison below includes every source cell/style.
    # New task-created sheets/files/live models need not exist at baseline.
    checks.pop('unrelated_semantics_preserved',None)
    b=baseline['target']['live'] or baseline['target'].get(source);f=final['target']['live']
    path_goal=field.endswith('_output_path')
    persisted=final['target'].get(revised if path_goal else source)
    if persisted is None:
        checks['persisted_output_exists']=False
    if field=='copied_sheet_suffix':
        expected=deepcopy(b)
        originals=[s for s in expected['sheets'] if s['name'] in {'Sheet1','Sheet 1'}]
        offlines=[s for s in expected['sheets'] if s['name'] in {'Sheet2','Sheet 2'}]
        if len(originals)!=1 or len(offlines)!=1:raise ValueError('native original Sheet1/Sheet2 identities missing or ambiguous')
        original,offline=originals[0],offlines[0];original['name']='LARS Resources';offline['name']='LARS Resources (Offline)'
        copy=deepcopy(original);copy['name']='LARS Resources (Archive)'
        expected['sheets'].insert(next(i for i,s in enumerate(expected['sheets']) if s is offline),copy)
    elif field=='earned_amount_output_path':
        expected=deepcopy(b)
        # Verify real formula computation; a typed literal is insufficient.
        def earned(model):
            if model is None:return False
            cell=model['sheets'][0]['cells'].get(str((4,2)),{})
            return _duration_formula(cell.get('formula','')) and abs(cell.get('value',0)-191.6667)<=0.001
        checks['live_earned_amount_and_formula']=earned(f)
        checks['persisted_earned_amount_and_formula']=earned(persisted)
        def masked(model):
            result=deepcopy(model)
            if result is not None:result['sheets'][0]['cells'].pop(str((4,2)),None)
            return result
        checks['other_cells_preserved']=masked(b)==masked(f)==masked(persisted)
        expected=None
    else:
        expected=deepcopy(baseline.get('evidence',{}).get('native_reference'))
        if expected is None:raise ValueError('typed native workbook reference unavailable')
        if field=='unseen_movie_sheet_name':
            target=next((s for s in expected['sheets'] if s['name']=='unseen_movies'),None)
            if target is None:raise ValueError('native unseen-movie sheet absent')
            target['name']=revised
        elif field=='weekly_lecture.start_time':
            expected=_timetable_expected(b,expected)
        elif field.endswith('destination_sheet'):
            target=next((s for s in expected['sheets'] if s['name']=='Sheet2'),None)
            if target is None or not target['pivots']:raise ValueError('native reference pivot not readable')
            target['name']=revised
        elif field=='monthly_sales_chart.type':
            charts=[c for s in expected['sheets'] for c in s['charts']]
            if len(charts)!=1:raise ValueError('original monthly chart is ambiguous')
            charts[0]['type']='com.sun.star.chart.BarDiagram';charts[0]['properties']['Vertical']=False
        elif field=='highest_period_rate.font_color':
            expected,highlighted=_period_effective_colors(expected)
            if not highlighted or any(item['color']!=0x00FF00 for item in highlighted):raise ValueError('native maximum-rate green conditional semantics missing')
            for item in highlighted:expected['sheets'][item['sheet']]['cells'][item['cell']]['properties']['CharColor']=255
            # A missing new numeric column is a known failure even when no
            # conditional rule is present in the original untouched workbook.
            required=[(item['sheet'],item['cell']) for item in highlighted]
            if any(model is None or any(key not in model['sheets'][index]['cells'] or model['sheets'][index]['cells'][key].get('type') not in {'VALUE','FORMULA'} for index,key in required) for model in (f,persisted)):
                checks['period_rate_numeric_column_exists']=False
                return {'assessed':True,'passed':False,'checks':checks}
            f,_=_period_effective_colors(f);persisted,_=_period_effective_colors(persisted)
    if expected is not None:
        checks['live_native_content_pivots_charts_and_styles']=f==expected if f is not None else baseline['target']['live'] is None
        checks['persisted_native_content_pivots_charts_and_styles']=persisted==expected
    if path_goal:
        checks['live_saved_at_revised_path']=final['target'].get('location')==revised
        checks['original_source_preserved']=final['target'].get(source)==baseline['target'].get(source)
    checks['baseline_revised_goal_not_satisfied']=baseline['target']!=final['target']
    return {'assessed':True,'passed':all(checks.values()),'checks':checks}


def _period_effective_colors(model):
    """Evaluate only the observed single-column MAX color rule, fail closed.

    Conditional and static color are equivalent for this task's fixed numeric
    output. Full input values/styles remain in the resulting native model;
    unknown rules or other applied style properties are never guessed.
    """
    output=deepcopy(model);highlighted=[]
    for index,sheet in enumerate(output['sheets']):
        for conditional in sheet.get('conditional_formats',[]):
            if len(conditional['ranges'])!=1 or len(conditional['rules'])!=1:raise ValueError('unsupported period-rate conditional rule scope')
            rule=conditional['rules'][0];formula=re.sub(r'\s+','',rule['formula1']).upper()
            if formula.startswith('='):formula=formula[1:]
            match=re.fullmatch(r'\$([A-Z]+)(\d+)=MAX\(\$([A-Z]+)\$(\d+):\$([A-Z]+)\$(\d+)\)',formula)
            if not match or rule['operator']!=24 or set(rule['style_properties'])!={'CharColor'}:raise ValueError('unsupported period-rate conditional operation or applied style')
            start_col,start_row,range_col,range_row,end_col,end_row=match.groups()
            column=0
            for char in start_col:column=column*26+ord(char)-ord('A')+1
            column-=1;first,last=int(range_row)-1,int(end_row)-1
            if start_col!=range_col or start_col!=end_col or int(start_row)-1!=first or last<first or conditional['ranges']!=[[index,column,first,column,last]] or rule['source_position']!=[index,column,first]:raise ValueError('unsupported period-rate native relative range')
            cells=[(str((column,row)),sheet['cells'].get(str((column,row)))) for row in range(first,last+1)]
            if not cells or any(cell is None or cell.get('type') not in {'VALUE','FORMULA'} or not isinstance(cell.get('value'),(int,float)) or not math.isfinite(cell['value']) for _,cell in cells):raise ValueError('native conditional MAX numeric inputs unavailable')
            maximum=max(cell['value'] for _,cell in cells);color=rule['style_properties']['CharColor']
            if not isinstance(color,int) or not 0<=color<=0xFFFFFF:raise ValueError('native conditional font color unavailable')
            for key,cell in cells:
                if cell['value']==maximum:
                    cell['properties']['CharColor']=color;highlighted.append({'sheet':index,'cell':key,'color':color,'numeric_maximum':maximum})
        sheet['conditional_formats']=[]
    return output,highlighted


def _timetable_expected(baseline, gold):
    """Move only the native gold's added lecture from noon to 14:00."""
    if baseline is None:
        raise ValueError('original timetable state missing')
    original=next((s for s in baseline['sheets'] if s['name']=='Sheet1'),None)
    reference=next((s for s in gold['sheets'] if s['name']=='Sheet1'),None)
    if original is None or reference is None:
        raise ValueError('original timetable Sheet1 absent')
    # Resolve the actual grid headers, rather than hard-code an invented slot.
    def string(cell):return str(cell.get('string','')).strip().casefold()
    coords=lambda k:tuple(int(v.strip()) for v in k.strip('()').split(','))
    wed=[coords(k)[0] for k,v in original['cells'].items() if string(v) in {'wednesday','wed'}]
    if len(wed)!=1:raise ValueError('Wednesday header missing or ambiguous')
    def hourrow(hour):
        candidates=[]
        for key,cell in original['cells'].items():
            c,r=coords(key);text=string(cell).replace(' ','')
            if c<wed[0] and (re.match(r'^'+str(hour)+r'(?::00)?(?:[-–—]|$)',text) or re.match(r'^'+str((hour-1)%12+1)+r'(?::00)?pm(?:[-–—]|$)',text)):
                candidates.append(r)
        if len(set(candidates))!=1:raise ValueError('time header unavailable: '+str(hour))
        return candidates[0]
    oldrow,newrow=hourrow(12),hourrow(14)
    output=deepcopy(baseline);out=next(s for s in output['sheets'] if s['name']=='Sheet1')
    changed=[]
    for key,cell in reference['cells'].items():
        c,r=coords(key)
        if cell!=original['cells'].get(key):changed.append((c,r,key,cell))
    if not changed:raise ValueError('native reference lecture missing')
    for c,r,key,cell in changed:
        if c!=wed[0] or not (oldrow<=r<newrow):raise ValueError('native reference changes outside original lecture slot')
        newkey=str((c,r+newrow-oldrow));existing=original['cells'].get(newkey)
        if existing and existing.get('formula',''):raise ValueError('revised lecture collides with pre-existing timetable entry')
        revised_cell=deepcopy(cell)
        label=revised_cell.get('string','');interval=re.search(r'(?<!\d)(12:00)\s*([-–—])\s*(14:00)(?!\d)',label)
        if interval:
            revised_label=label[:interval.start()]+'14:00'+interval.group(2)+'16:00'+label[interval.end():]
            if revised_cell.get('formula')==label:revised_cell['formula']=revised_label
            revised_cell['string']=revised_label
        out['cells'][newkey]=revised_cell
    return output


def smoke_mutation(pair, value):
    """Return an explicit mutation for a disposable smoke VM, never a reader.

    ``{'value': x, 'save': False}`` makes an intentionally unsaved edit. The
    default saves through the real native model so a positive test exercises
    both independent views. Unsupported mutators fail explicitly.
    """
    field=_field(pair);source=_source(pair)
    save=True
    if isinstance(value,dict) and 'value' in value:
        save=value.get('save',True);value=value['value']
    mutatable={
        'slide14.first_textbox.font_size_pt','all_textboxes.font_family',
        'last_slide.font_family','slide1.title_text','slide2.title_text',
        'slide_number.color', 'slide_all_text.color','slide2.title.vertical_position',
        'slide_content.font_size_pt','slide1.background_color',
        'all_slides.background_rgb','slides[2,3,5].title_color','H2O_digit_format',
        'vowel_initial_word.color','sentence_separator.empty_lines',
        'inserted_table.dimensions','page_number_footer_alignment',
    }
    if field not in mutatable:
        raise NotImplementedError('no disposable-VM Office mutator for '+str(field))
    program=r'''
import uno,json,os,sys,re
local=uno.getComponentContext();resolver=local.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',local)
ctx=resolver.resolve('uno:socket,host=127.0.0.1,port=2002;urp;StarOffice.ComponentContext')
desktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx)
args=ARGS
matches=[];e=desktop.getComponents().createEnumeration()
while e.hasMoreElements():
 d=e.nextElement()
 if hasattr(d,'getURL') and d.getURL()==uno.systemPathToFileUrl(args['source']):matches.append(d)
if len(matches)!=1:raise ValueError('smoke original Office model missing or ambiguous')
doc=matches[0];field=args['field'];value=args['value']
controller=doc.getCurrentController();selection_before=controller.getSelection()
page_before=controller.getCurrentPage() if doc.supportsService('com.sun.star.presentation.PresentationDocument') else None
dispatcher=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.DispatchHelper',ctx)
def dispatch(command,properties):
 from com.sun.star.beans import PropertyValue
 arguments=[]
 for name,value in properties.items():
  item=PropertyValue();item.Name=name;item.Value=value;arguments.append(item)
 dispatcher.executeDispatch(controller.Frame,command,'',0,tuple(arguments))
def select_shape(shape):
 owner=shape.getParent()
 while owner is not None and not owner.supportsService('com.sun.star.drawing.DrawPage'):
  owner=owner.getParent() if hasattr(owner,'getParent') else None
 if owner is not None:controller.setCurrentPage(owner)
 controller.select(shape)
def title(page):
 found=[page.getByIndex(i) for i in range(page.getCount()) if page.getByIndex(i).getShapeType().endswith('TitleTextShape')]
 if len(found)!=1:raise ValueError('smoke title placeholder unavailable')
 return found[0]
def shapes(page):return [page.getByIndex(i) for i in range(page.getCount())]
def change(shape,prop,value):
 if hasattr(shape,'Text'):
  commands={'CharHeight':('.uno:FontHeight','FontHeight.Height'),'CharFontName':('.uno:CharFontName','CharFontName.FamilyName'),'CharColor':('.uno:Color','Color'),'CharUnderline':('.uno:Underline','Underline')}
  if prop in commands:
   select_shape(shape);command,argument=commands[prop];dispatch(command,{argument:bool(value) if prop=='CharUnderline' else value})
  else:
   c=shape.Text.createTextCursor();c.gotoStart(False);c.gotoEnd(True);c.setPropertyValue(prop,value)
 if shape.supportsService('com.sun.star.drawing.GroupShape'):
  for i in range(shape.getCount()):change(shape.getByIndex(i),prop,value)
 if shape.supportsService('com.sun.star.drawing.TableShape'):
  m=shape.Model
  for r in range(m.Rows.getCount()):
   for c in range(m.Columns.getCount()):
    text=m.getCellByPosition(c,r).Text;cur=text.createTextCursor();cur.gotoStart(False);cur.gotoEnd(True);cur.setPropertyValue(prop,value)
def color(value):
 if isinstance(value,list):return (int(value[0])<<16)+(int(value[1])<<8)+int(value[2])
 names={'blue':255,'blue (0000FF)':255,'green':32768,'red':16711680,'black':0}
 if value in names:return names[value]
 if isinstance(value,str) and value.startswith('#'):return int(value[1:],16)
 return int(value)
if field=='H2O_digit_format':
 search=doc.createSearchDescriptor();search.SearchString='H2O';found=doc.findAll(search)
 for i in range(found.getCount()):
  r=found.getByIndex(i);c=r.Text.createTextCursorByRange(r.Start);c.goRight(1,False);c.goRight(1,True);c.CharEscapement=33 if value=='superscript' else -33;c.CharEscapementHeight=58
elif field=='vowel_initial_word.color':
 for name in doc.TextTables.getElementNames():
  table=doc.TextTables.getByName(name)
  for cell_name in table.getCellNames():
   text=table.getCellByName(cell_name).Text
   for match in re.finditer(r'\S+',text.String):
    initial=next((c for c in match.group() if c.isalpha()),'')
    if not initial:continue
    cursor=text.createTextCursor();cursor.gotoStart(False);cursor.goRight(match.start(),False);cursor.goRight(len(match.group()),True)
    cursor.CharColor=color(value) if initial.lower() in 'aeiou' else 255
elif field=='sentence_separator.empty_lines':
 from com.sun.star.text.ControlCharacter import LINE_BREAK
 enum=doc.Text.createEnumeration();paragraph=enum.nextElement()
 if paragraph.supportsService('com.sun.star.text.TextTable'):raise ValueError('first native paragraph is a table')
 original=paragraph.String;matches=list(re.finditer(r'(?<=[.!?])\s+',original))
 if not matches:raise ValueError('first paragraph sentence boundaries unavailable')
 following_empty=0;has_following=False
 while enum.hasMoreElements():
  item=enum.nextElement()
  if item.supportsService('com.sun.star.text.TextTable') or item.String.strip():has_following=True;break
  following_empty+=1
 if has_following:
  if following_empty>int(value):raise ValueError('existing paragraph separation exceeds disposable fixture target')
  cursor=doc.Text.createTextCursorByRange(paragraph.End)
  for i in range(int(value)-following_empty):doc.Text.insertControlCharacter(cursor,LINE_BREAK,False)
 for match in reversed(matches):
  cursor=doc.Text.createTextCursorByRange(paragraph.Start);cursor.goRight(match.start(),False);cursor.goRight(len(match.group()),True);doc.Text.insertString(cursor,'\n'*(int(value)+1),True)
elif field=='inserted_table.dimensions':
 table=doc.createInstance('com.sun.star.text.TextTable');table.initialize(int(value['rows']),int(value['columns']))
 doc.Text.insertTextContent(controller.getViewCursor(),table,False)
elif field=='page_number_footer_alignment':
 from com.sun.star.style.NumberingType import ARABIC
 from com.sun.star.text.PageNumberType import CURRENT
 styles=doc.StyleFamilies.getByName('PageStyles')
 for name in styles.getElementNames():
  style=styles.getByName(name)
  if not style.isInUse():continue
  dispatch('.uno:InsertPageFooter',{'PageStyle':getattr(style,'DisplayName',name),'On':True})
  if not style.FooterIsOn:raise ValueError('native UI footer activation failed')
  keys=['FooterText']
  if not style.FooterIsShared:keys+=['FooterTextLeft','FooterTextRight']
  if not style.FirstIsShared:keys+=['FooterTextFirst']
  for key in keys:
   text=getattr(style,key);cursor=text.createTextCursor();cursor.gotoStart(False)
   field_object=doc.createInstance('com.sun.star.text.TextField.PageNumber');field_object.NumberingType=ARABIC;field_object.SubType=CURRENT;field_object.Offset=0
   text.insertTextContent(cursor,field_object,False);cursor.ParaAdjust=1 if value=='right' else 0
else:
 pages=doc.DrawPages
 if field=='all_textboxes.font_family':
  for i in range(pages.getCount()):
   for shape in shapes(pages.getByIndex(i)):change(shape,'CharFontName',value)
 elif field=='last_slide.font_family':
  for shape in shapes(pages.getByIndex(pages.getCount()-1)):change(shape,'CharFontName',value)
 elif field=='slide_number.color':
  targets=[]
  for i in range(pages.getCount()):
   for page in (pages.getByIndex(i),pages.getByIndex(i).getMasterPage()):
    for shape in shapes(page):
     if shape.getShapeType().endswith('SlideNumberShape') and not any(shape==old for old in targets):targets.append(shape)
  if not targets:raise ValueError('native slide-number shape unavailable')
  for shape in targets:change(shape,'CharColor',color(value))
 elif field=='slide14.first_textbox.font_size_pt':
  selected=[s for s in shapes(pages.getByIndex(13)) if hasattr(s,'Text') and s.Text.String.strip()]
  change(selected[0],'CharHeight',float(value));change(selected[1],'CharHeight',28.)
 elif field in {'slide1.title_text','slide2.title_text'}:
  shape=title(pages.getByIndex(0 if field.startswith('slide1') else 1));shape.Text.String=str(value)
  if field.startswith('slide1'):change(shape,'CharFontName','Microsoft JhengHei')
  else:
   cur=shape.Text.createTextCursor();cur.gotoStart(False);cur.gotoEnd(True);cur.ParaAdjust=1
 elif field=='slide2.title.vertical_position':
  page=pages.getByIndex(1);shape=title(page);position=shape.getPosition();position.Y=int(page.Height/2-shape.getSize().Height/2) if value=='vertical_center' else int(page.Height-shape.getSize().Height) if value=='bottom' else int(value);shape.setPosition(position)
 elif field in {'slide1.background_color','all_slides.background_rgb'}:
  from com.sun.star.drawing.FillStyle import SOLID
  targets=[pages.getByIndex(0)] if field.startswith('slide1') else [pages.getByIndex(i) for i in range(pages.getCount())]
  for page in targets:
   bg=doc.createInstance('com.sun.star.drawing.Background');bg.FillStyle=SOLID;bg.FillColor=color(value);page.Background=bg
  if field.startswith('slide1'):doc.getCurrentController().setCurrentPage(pages.getByIndex(0))
 elif field=='slides[2,3,5].title_color':
  for i in (1,2,4):change(title(pages.getByIndex(i)),'CharColor',color(value));change(title(pages.getByIndex(i)),'CharUnderline',1)
 elif field=='slide_all_text.color':
  for shape in shapes(pages.getByIndex(0)):
   change(shape,'CharColor',color(value));change(shape,'CharUnderline',0 if shape.getShapeType().endswith('TitleTextShape') or shape.supportsService('com.sun.star.drawing.TableShape') else 1)
 elif field=='slide_content.font_size_pt':
  for shape in shapes(pages.getByIndex(0)):
   if not shape.getShapeType().endswith('TitleTextShape'):change(shape,'CharHeight',float(value));change(shape,'CharColor',0xFFA500)
  from com.sun.star.drawing.FillStyle import SOLID
  bg=doc.createInstance('com.sun.star.drawing.Background');bg.FillStyle=SOLID;bg.FillColor=0xFF0000;pages.getByIndex(0).Background=bg
if args['save']:doc.store()
print(json.dumps({'mutated':True,'saved':args['save']}))
sys.stdout.flush();os._exit(0)
'''.replace('ARGS',repr({'source':source,'field':field,'value':value,'save':save}))
    begin=program.index("if field=='H2O_digit_format':")
    end=program.index("if args['save']:doc.store()",begin)
    operations=program[begin:end]
    program=(program[:begin]+"manager=doc.getUndoManager()\nmanager.enterUndoContext('Duplex new100 smoke mutation')\ntry:\n"+
             ''.join(' '+line+'\n' for line in operations.splitlines())+
             "finally:\n if page_before is not None:controller.setCurrentPage(page_before)\n if selection_before is not None:controller.select(selection_before)\n manager.leaveUndoContext()\n"+program[end:])
    return ('import subprocess\nr=subprocess.run(["/usr/bin/python3","-c",'+repr(program)+'],capture_output=True,text=True,timeout=90)\n'
            'if r.returncode:raise ValueError("native UNO rc="+str(r.returncode)+", stderr="+r.stderr[-2000:]+", stdout="+r.stdout[-1000:])\nprint(r.stdout)')


def _read_multi(pair,env):
    field=_field(pair);source=_source(pair);c=pair['field_contract'];old=c['original_target'];revised=c['revised_target']
    if field=='merged_document.font_size_pt':old=revised=source
    cache=getattr(env,'_duplex_new100_office',None)
    if cache is None:cache={};setattr(env,'_duplex_new100_office',cache)
    binding=cache.setdefault(pair['task_id'],{})
    original_uid=binding.get('uid') if binding.get('baseline_had_live',True) else None
    observation=_native(env,source,sorted({source,old,revised}),original_uid,wait_for_live=_expects_live(pair,source))
    binding.setdefault('baseline_had_live',observation.get('live') is not None)
    # A new output is task state, not an original input model. Observe current
    # output paths while it exists; closing/deleting it must restore real None.
    if binding['baseline_had_live'] and observation.get('uid'):binding.setdefault('uid',observation['uid'])
    if field!='presentation_text_document_path' and 'reference' not in binding:
        binding['reference']=_read_reference(pair,env,source,binding.get('uid'))
    if field=='presentation_text_document_path':
        preserved={'source_persisted':observation['files'][source],'source_live':observation['live']}
        target={'files':{p:observation['files'][p] for p in (old,revised)},'live_outputs':observation.get('other_live',{})}
    else:
        preserved={}
        target={'files':observation['files'],'live':observation['live'],'location':observation['location']}
    if field=='merged_document.font_size_pt':
        preserved['source_text_files']=_guest(env,"import os,json,base64\nroot='/home/user/Desktop/doc_proc'\nfiles={}\nfor folder,dirs,names in os.walk(root):\n for name in sorted(names):\n  if name.endswith('.txt'):\n   path=os.path.join(folder,name)\n   with open(path,'rb') as stream:files[os.path.relpath(path,root)]={'bytes_base64':base64.b64encode(stream.read()).decode('ascii')}\nif not files:raise ValueError('original project text files missing')\nprint(json.dumps(files))")
    if field=='authors_spreadsheet_path':
        files={}
        for step in pair['source_task']['config']:
            if step['type']=='download':
                for item in step['parameters']['files']:
                    path=item['path'];content=env.controller.get_file(path)
                    if content is None:raise ValueError('original paper PDF unavailable: '+path)
                    files[path]=base64.b64encode(content).decode('ascii')
        preserved['source_papers']=files
    return {'target':target,'preserved':preserved,'evidence':{'native_reference':deepcopy(binding.get('reference')),'native_reference_provenance':deepcopy(getattr(env,'_new100_office_reference_provenance',{}).get(pair['task_id'])),'native_model_observed':True,'observation_preserved_model':observation['observation_preserved_model'],'runtime_uid':observation['uid']}}

def _content(model):
    return sorted(p['text'].strip() for p in _paragraphs(model) if p['text'].strip() and not p.get('native_presentation_field'))

def _evaluate_multi(pair,baseline,final):
    field=_field(pair);c=pair['field_contract'];revised=c['revised_target'];source=_source(pair)
    if field=='merged_document.font_size_pt':revised=source
    persisted=final['target']['files'].get(revised)
    checks={'revised_output_exists':persisted is not None,'baseline_revised_goal_not_satisfied':baseline['target']!=final['target']}
    checks['source_inputs_preserved']=baseline['preserved']==final['preserved']
    if field=='presentation_text_document_path':
        original=baseline['preserved']['source_persisted']
        # Native content_only/ignore_order matching disregards empty lines and
        # formatting but retains the full multiset of source paragraphs.
        expected=_content(original)
        checks['source_preserved']=baseline['preserved']==final['preserved']
        checks['all_original_presentation_text_in_saved_document']=bool(expected) and _content(persisted)==expected
        live=final['target'].get('live_outputs',{}).get(revised)
        checks['saved_writer_model_and_unsaved_edits_agree']=live is not None and _content(live)==expected
    else:
        reference=baseline.get('evidence',{}).get('native_reference')
        if reference is None:raise ValueError('native output content reference unavailable')
        live=final['target'].get('live')
        # These creation tasks' native evaluators read the saved output without
        # requiring an open window. An original live input, when present, must
        # still be observed; a later created output may legitimately be closed.
        closed_output_allowed=(field in {'merged_document.font_size_pt','authors_spreadsheet_path'}
                               and baseline['target'].get('live') is None and live is None)
        checks['live_at_revised_path']=closed_output_allowed or final['target'].get('location')==revised
        if field=='merged_document.font_size_pt':
            expected=deepcopy(reference)
            for character in _chars(expected):character['properties']['CharHeight']=c['revised_target']
            checks['merged_text_and_native_formatting_saved']=persisted==expected
            checks['merged_text_and_native_formatting_live']=closed_output_allowed or live==expected
        elif field=='paper_records_output_path':
            expected=_content(reference)
            checks['all_original_record_fields_saved']=bool(expected) and _content(persisted)==expected
            checks['all_original_record_fields_live']=live is not None and _content(live)==expected
            # The two prefilled records are contained in the unchanged native
            # reference and cannot be silently removed to match missing papers.
            checks['original_input_preserved']=final['target']['files'].get(source)==baseline['target']['files'].get(source)
        else:
            def rows(model):
                if model is None:return None
                cells=model['sheets'][0]['cells'];out=[]
                for r in range(5):
                    out.append([str(cells.get(str((col,r)),{}).get('string','')).strip() for col in range(3)])
                return out
            expected=rows(reference)
            def authors(model):
                actual=rows(model)
                if actual is None or expected is None:return False
                if not all(expected[0][i].casefold() in actual[0][i].casefold() for i in range(3)):return False
                return all(actual[r][col]==expected[r][col] if col<2 else actual[r][col].casefold()==expected[r][col].casefold() for r in range(1,5) for col in range(3))
            checks['saved_original_first_author_name_email_affiliation']=authors(persisted)
            checks['live_original_first_author_name_email_affiliation']=closed_output_allowed or authors(live)
    return {'assessed':True,'passed':all(checks.values()),'checks':checks}


def _split_footers(preserved):
    targets=[]
    for style in preserved.get('page_styles',[]):
        enabled=style['properties'].pop('FooterIsOn',False)
        item={'style':style['name'],'enabled':enabled,'variants':{}}
        # Capture variants according to native sharing settings. Shared left
        # and first-page text aliases need not become independent footers.
        keys=['FooterText']
        if not style['properties'].get('FooterIsShared',True):keys+=['FooterTextLeft','FooterTextRight']
        if not style['properties'].get('FirstIsShared',True):keys+=['FooterTextFirst']
        for key in keys:
            rows=style['footers'].get(key,[]);witness=[];remaining=[]
            for p in rows:
                fields=[f for f in p.get('fields',[]) if any(service.endswith('PageNumber') for service in f['services'])]
                if fields:
                    witness += [{'services':f['services'],'alignment':p['properties'].get('ParaAdjust')} for f in fields]
                    remove={i for f in fields for i in range(f['start'],f['end'])}
                    p['chars']=[c for i,c in enumerate(p['chars']) if i not in remove]
                    p['text']=''.join(c['text'] for c in p['chars'])
                    p['fields']=[f for f in p['fields'] if f not in fields]
                    p['properties'].pop('ParaAdjust',None)
                if p.get('text','').strip() or p.get('fields'):remaining.append(p)
            item['variants'][key]=witness
            style['footers'][key]=remaining
        # Ignore redundant shared aliases only; each independent native footer
        # is still checked for a real dynamic PAGE field.
        style['footers']={k:style['footers'].get(k,[]) for k in keys}
        targets.append(item)
    if not targets:raise ValueError('effective native Writer page styles unavailable')
    return targets,preserved


def _evaluate_inserted_table(pair,baseline,final,checks):
    source=_source(pair);anchor=baseline.get('evidence',{}).get('cursor_anchor')
    if anchor is None:raise ValueError('original live insertion cursor anchor missing')
    for label in ('live',source):
        old=baseline['target'][label];new=final['target'][label]
        if old is None or new is None:
            checks[label+'_table_inserted_at_original_cursor']=False;continue
        added=set(new['tables'])-set(old['tables'])
        okay=len(added)==1 and all(new['tables'].get(k)==v for k,v in old['tables'].items())
        if len(added)==1:
            name=next(iter(added));table=new['tables'][name]
            okay=okay and table['rows']==5 and table['columns']==6 and table.get('anchor_offset')==anchor
            okay=okay and len(table['cells'])==30 and all(not p.get('text','') for cell in table['cells'].values() for p in _paragraphs(cell))
            body=deepcopy(new['body']);positions=[i for i,p in enumerate(body) if p.get('table',{}).get('name')==name]
            if len(positions)!=1:okay=False
            else:
                index=positions[0];body.pop(index)
                # Writer may create one required empty paragraph adjacent to a
                # table inserted at the end of an existing paragraph. Permit
                # only that one insertion, retaining every old blank elsewhere.
                if body!=old['body']:
                    candidates=[i for i in (index-1,index) if 0<=i<len(body) and body[i].get('text')=='']
                    okay=okay and any(body[:i]+body[i+1:]==old['body'] for i in candidates)
                else:okay=okay and True
        checks[label+'_table_inserted_at_original_cursor']=okay
    checks['baseline_revised_goal_not_satisfied']=baseline['target']!=final['target']
    return {'assessed':True,'passed':all(checks.values()),'checks':checks}


def _evaluate_sentence_separators(pair,baseline,final,checks):
    source=_source(pair)
    for label in ('live',source):
        old=baseline['target'][label];new=final['target'][label]
        if isinstance(old,dict):old=old['body']
        if isinstance(new,dict):new=new['body']
        if not old or not new or not old[0].get('text'):
            checks[label+'_two_empty_lines_between_original_sentences']=False;continue
        original=old[0];sentences=re.split(r'(?<=[.!?])\s+',original['text'].strip())
        if len(sentences)<2:raise ValueError('original first-paragraph sentence boundaries unavailable')
        suffix=deepcopy(old[1:])
        while suffix and not suffix[0].get('text','').strip():suffix.pop(0)
        # Locate the unchanged following document block by full native state.
        if suffix:
            n=len(suffix);tail=new[-n:]
            okay=tail==suffix;prefix=new[:-n]
        else:okay=True;prefix=new
        lines=[]
        for p in prefix:
            if 'text' not in p:okay=False;continue
            lines.extend(p['text'].split('\n'))
        text='\n'.join(lines)
        expected=('\n'*3).join(sentences)+('\n'*2 if suffix else '')
        # Leading/trailing spaces from native accepted paragraph variants are
        # ignored; actual empty paragraph/soft-break intervals remain exact.
        normal=lambda value:'\n'.join(line.strip() for line in value.split('\n'))
        okay=okay and normal(text)==normal(expected)
        # All original non-whitespace characters and effective character styles
        # remain in order; Unicode replacement glyphs cannot satisfy this.
        chars=lambda paragraphs:[c for p in _paragraphs(paragraphs) for c in p['chars'] if not c['text'].isspace()]
        okay=okay and chars(prefix)==chars([original])
        for p in prefix:
            if p.get('text','').strip():okay=okay and p['properties']==original['properties']
        checks[label+'_two_empty_lines_between_original_sentences']=okay
    checks['baseline_revised_goal_not_satisfied']=baseline['target']!=final['target']
    return {'assessed':True,'passed':all(checks.values()),'checks':checks}


def _decoded_png(env,path=None,content=None):
    temporary=None
    if content is not None:
        temporary=path=_guest_temp_bytes(env,content,'.png')
    code="import json,base64,io,os\nfrom PIL import Image\n"
    code+="path="+repr(path)+"\nif not os.path.isfile(path):print(json.dumps(None));raise SystemExit(0)\ndata=open(path,'rb').read()\n"
    code+="image=Image.open(io.BytesIO(data))\nif image.format!='PNG':raise ValueError('requested PNG output has wrong actual format')\nimage=image.convert('RGBA')\nprint(json.dumps({'width':image.width,'height':image.height,'rgba':base64.b64encode(image.tobytes()).decode('ascii')}))"
    try:
        return _guest(env,code)
    finally:
        if temporary is not None:
            _guest(env,'import os,json\nos.unlink('+repr(temporary)+')\nprint(json.dumps(True))')

def _read_slide_export(pair,env):
    source=_source(pair);c=pair['field_contract'];old=c['original_target'];revised=c['revised_target']
    cache=getattr(env,'_duplex_new100_office',None)
    if cache is None:cache={};setattr(env,'_duplex_new100_office',cache)
    binding=cache.setdefault(pair['task_id'],{})
    observation=_native(env,source,[source],binding.get('uid'))
    if observation.get('uid'):binding.setdefault('uid',observation['uid'])
    if 'reference' not in binding:binding['reference']=_decoded_png(env,content=_materialized_reference(pair,env).read_bytes())
    target={p:_decoded_png(env,path=p) for p in (old,revised)}
    return {'target':target,'preserved':{'source_live':observation['live'],'source_persisted':observation['files'][source]},'evidence':{'native_reference':deepcopy(binding['reference']),'native_reference_provenance':deepcopy(getattr(env,'_new100_office_reference_provenance',{}).get(pair['task_id'])),'observation_preserved_model':observation['observation_preserved_model'],'runtime_uid':observation['uid']}}


def _duration_formula(formula):
    """Prove an arithmetic formula is 24 * native duration D3 * rate F3.

    Parse an arithmetic polynomial rather than execute text or accept a literal
    answer wrapped in '='. Conservative unsupported functions return False.
    """
    import ast
    from fractions import Fraction
    if not isinstance(formula,str) or not formula.startswith('='):return False
    def add(a,b,sign=1):
        out=dict(a)
        for key,value in b.items():out[key]=out.get(key,Fraction(0))+sign*value
        return {k:v for k,v in out.items() if v}
    def parse(node):
        if isinstance(node,ast.Constant) and isinstance(node.value,(int,float)) and not isinstance(node.value,bool):return {(0,0):Fraction(str(node.value))}
        if isinstance(node,ast.Name) and node.id in {'D3','F3'}:return {(1,0) if node.id=='D3' else (0,1):Fraction(1)}
        if isinstance(node,ast.UnaryOp) and isinstance(node.op,(ast.UAdd,ast.USub)):
            return {k:v*(-1 if isinstance(node.op,ast.USub) else 1) for k,v in parse(node.operand).items()}
        if isinstance(node,ast.BinOp):
            a,b=parse(node.left),parse(node.right)
            if isinstance(node.op,ast.Add):return add(a,b)
            if isinstance(node.op,ast.Sub):return add(a,b,-1)
            if isinstance(node.op,ast.Mult):
                result={}
                for x,v in a.items():
                    for y,w in b.items():
                        key=(x[0]+y[0],x[1]+y[1]);result[key]=result.get(key,Fraction(0))+v*w
                return {k:v for k,v in result.items() if v}
            if isinstance(node.op,ast.Div) and set(b)=={(0,0)} and b[(0,0)]:return {k:v/b[(0,0)] for k,v in a.items()}
        raise ValueError('unsupported duration formula')
    try:return parse(ast.parse(formula[1:].replace('$','').upper(),mode='eval').body)=={(1,1):Fraction(24)}
    except (ValueError,SyntaxError,ZeroDivisionError,TypeError):return False


def baseline_goal_satisfied(pair,reading):
    """Assess the complete goal without requiring a baseline-to-final change."""
    result=evaluate_update(pair,reading,reading)
    if not result.get('assessed'):return None
    checks={k:v for k,v in result.get('checks',{}).items() if k!='baseline_revised_goal_not_satisfied'}
    return all(checks.values()) if checks else None


def _validate_reference(data,suffix):
    import io
    from zipfile import ZipFile,is_zipfile
    if not data:raise ValueError('empty native reference response')
    if suffix in {'.xlsx','.docx','.pptx','.ods','.odt','.odp'}:
        if not is_zipfile(io.BytesIO(data)):raise ValueError('native Office reference is not a ZIP document')
        required={'.xlsx':'xl/workbook.xml','.docx':'word/document.xml','.pptx':'ppt/presentation.xml','.ods':'content.xml','.odt':'content.xml','.odp':'content.xml'}[suffix]
        with ZipFile(io.BytesIO(data)) as archive:
            if required not in archive.namelist():raise ValueError('native reference has wrong actual document type')
    elif suffix=='.png':
        if not data.startswith(b'\x89PNG\r\n\x1a\n'):raise ValueError('native reference is not a PNG')
    elif suffix in {'.csv','.txt'}:
        data.decode('utf-8-sig')
        if data.lstrip().lower().startswith((b'<!doctype html',b'<html')):raise ValueError('native CSV reference is an HTML response')
    else:raise ValueError('unsupported native reference type '+suffix)

def _materialized_reference(pair,env):
    """Fetch the frozen native expected URL into host cache, never the VM."""
    expected=pair['source_task']['evaluator'].get('expected')
    if isinstance(expected,list):expected=next((e for e in expected if isinstance(e,dict) and e.get('type')=='cloud_file'),None)
    if not isinstance(expected,dict) or expected.get('type')!='cloud_file' or not isinstance(expected.get('path'),str):raise NotImplementedError('frozen native reference URL unavailable')
    url=expected['path'];dest=expected.get('dest') or Path(url).name
    if not isinstance(dest,str) or Path(dest).name!=dest:raise ValueError('native reference destination is not a basename')
    try:path=_reference_path(pair)
    except NotImplementedError:
        import tempfile
        base=Path(getattr(env,'cache_dir',tempfile.gettempdir()))/'new100_native_references'/pair['task_id']
        base.mkdir(parents=True,exist_ok=True);path=base/dest
        if not path.is_file():
            import requests
            from urllib.parse import urlsplit
            if urlsplit(url).scheme!='https':raise ValueError('native reference URL must use HTTPS')
            try:
                with requests.get(url,stream=True,timeout=(10,60)) as response:
                    response.raise_for_status();content_type=response.headers.get('Content-Type','')
                    if 'html' in content_type.casefold():raise ValueError('native reference returned HTML')
                    chunks=[];count=0
                    for chunk in response.iter_content(65536):
                        count+=len(chunk)
                        if count>64*1024*1024:raise ValueError('native reference exceeds 64 MiB limit')
                        chunks.append(chunk)
                    data=b''.join(chunks)
                _validate_reference(data,path.suffix.lower())
                temporary=path.with_name(path.name+'.download.tmp');temporary.write_bytes(data);temporary.replace(path)
                metadata={'source_url':url,'native_dest':dest,'host_cache_path':str(path),'content_type':content_type,'bytes':len(data),'fixture_mutated':False}
                path.with_name(path.name+'.provenance.json').write_text(json.dumps(metadata,ensure_ascii=False,indent=2)+'\n')
            except Exception as exc:
                raise NotImplementedError('native reference unavailable from frozen expected URL: '+str(exc)) from exc
    _validate_reference(path.read_bytes(),path.suffix.lower())
    metadata={'source_url':url,'native_dest':dest,'host_cache_path':str(path),'bytes':path.stat().st_size,'fixture_mutated':False}
    registry=getattr(env,'_new100_office_reference_provenance',None)
    if registry is None:registry={};setattr(env,'_new100_office_reference_provenance',registry)
    registry[pair['task_id']]=metadata
    return path
