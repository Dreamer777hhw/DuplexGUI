"""Typed document state readers and revised goals for selected pool416 tasks.

These readers compare semantic fields; ZIP bytes and file digests are not goals.
Unsupported fields fail explicitly instead of falling back to raw equality.
"""
from pathlib import Path
import re

SUPPORTED_FIELDS={'slide1_textbox_colors','original_highlighted_spans.background','paragraph1_2_line_spacing','Sheet2.A1','frozen_range','transposed_table_top_left','Features.table_dimensions','slide1_transition','document_text_case','slide2_content_text','slide3_table_top_margin','slide2_image_x'}

def _paragraph_spacing(paragraph):
 from docx.oxml.ns import qn
 nodes=[]
 if paragraph._p.pPr is not None:nodes.append(paragraph._p.pPr)
 style=paragraph.style;seen=set()
 while style is not None and style.style_id not in seen:
  seen.add(style.style_id)
  if style.element.pPr is not None:nodes.append(style.element.pPr)
  style=style.base_style
 for node in nodes:
  spacing=node.find(qn('w:spacing'))
  if spacing is not None and spacing.get(qn('w:line')) is not None:
   rule=spacing.get(qn('w:lineRule'),'auto');value=int(spacing.get(qn('w:line')))
   return {'rule':rule,'value':value/240 if rule=='auto' else value/20}
 return {'rule':'auto','value':1.0}

def _docx_state(path):
 from docx import Document
 d=Document(path);paragraphs=[]
 for p in d.paragraphs:
  if not p.text.strip():continue
  paragraphs.append({'text':p.text,'spacing':_paragraph_spacing(p),'style':p.style.style_id,'alignment':str(p.alignment),'runs':[{'text':r.text,'bold':r.bold,'italic':r.italic,'underline':str(r.underline),'font_name':r.font.name,'font_size':r.font.size.pt if r.font.size else None} for r in p.runs]})
 return {'paragraphs':paragraphs,'tables':[[[c.text for c in row.cells] for row in t.rows] for t in d.tables]}

def _xlsx_state(path):
 import openpyxl
 w=openpyxl.load_workbook(path,data_only=False);state={'sheets':[]}
 from datetime import datetime,date,time,timedelta
 def typed_value(value):
  if isinstance(value,(datetime,date,time)):return {'type':type(value).__name__,'iso8601':value.isoformat()}
  if isinstance(value,timedelta):return {'type':'timedelta','days':value.days,'seconds':value.seconds,'microseconds':value.microseconds}
  return value
 for s in w.worksheets:
  cells={c.coordinate:typed_value(c.value) for row in s for c in row if c.value is not None}
  pane=s.sheet_view.pane
  state['sheets'].append({'name':s.title,'cells':cells,'merges':sorted(str(m) for m in s.merged_cells.ranges),'pane':None if pane is None else {'state':pane.state,'xSplit':pane.xSplit or 0,'ySplit':pane.ySplit or 0,'topLeftCell':pane.topLeftCell}})
 return state

def _pptx_state(path):
 from pptx import Presentation
 from lxml import etree
 slides=[]
 for slide in Presentation(path).slides:
  title=slide.shapes.title.text if slide.shapes.title is not None else None;shapes=[]
  for sh in slide.shapes:
   shape={'id':sh.shape_id,'name':sh.name,'type':str(sh.shape_type),'x':sh.left,'y':sh.top,'width':sh.width,'height':sh.height,'text':sh.text if sh.has_text_frame else None}
   if sh.has_table:shape['table']=[[c.text for c in row.cells] for row in sh.table.rows]
   if hasattr(sh,'image'):
    from PIL import Image
    import io
    image=Image.open(io.BytesIO(sh.image.blob)).convert('RGBA')
    # Compare decoded pixels, not compressed document/image file bytes.
    # A digest preserves that equality check without duplicating hundreds of
    # MB of pixel strings in every baseline/boundary/final RPC and artifact.
    shape['image_pixels']={'size':list(image.size),'rgba_pixels_sha256':__import__('hashlib').sha256(image.tobytes()).hexdigest()}
   shapes.append(shape)
  node=slide._element.find('{http://schemas.openxmlformats.org/presentationml/2006/main}transition')
  children=[] if node is None else [etree.QName(c).localname for c in node if etree.QName(c).namespace=='http://schemas.openxmlformats.org/presentationml/2006/main']
  slides.append({'title':title,'shapes':shapes,'transition':children,'notes':slide.notes_slide.notes_text_frame.text if slide.has_notes_slide else ''})
 return {'slides':slides}

def read_document(path,field):
 if field not in SUPPORTED_FIELDS:raise NotImplementedError(field)
 from .l2_remaining_documents import FIELDS,odt,pptx
 if field in FIELDS:return odt(path) if field=='original_highlighted_spans.background' else pptx(path)
 if not Path(path).is_file():raise ValueError('native document missing')
 if field in {'paragraph1_2_line_spacing','document_text_case'}:return _docx_state(path)
 if field in {'Sheet2.A1','frozen_range','transposed_table_top_left'}:return _xlsx_state(path)
 return _pptx_state(path)

def _title_words(text):
 return re.sub(r'\b([^\W\d_])',lambda m:m[1].upper(),text,flags=re.UNICODE)

def evaluate_document(field,target,baseline,final):
 from copy import deepcopy
 from .l2_remaining_documents import FIELDS,evaluate
 if field in FIELDS:return evaluate(field,target,baseline,final)
 if field not in SUPPORTED_FIELDS:raise NotImplementedError(field)
 if not baseline or not final:return {'assessed':False,'passed':False,'reason':'document_reading_missing'}
 checks={};b=deepcopy(baseline);f=deepcopy(final)
 try:
  if field=='paragraph1_2_line_spacing':
   if len(b['paragraphs'])<2 or len(f['paragraphs'])<2:raise ValueError('first two nonempty paragraphs missing')
   checks['revised_spacing']=all(p['spacing']=={'rule':'auto','value':target} for p in f['paragraphs'][:2])
   already=all(p['spacing']=={'rule':'auto','value':target} for p in b['paragraphs'][:2])
   for state in [b,f]:
    for p in state['paragraphs'][:2]:p.pop('spacing')
   checks['other_document_fields_preserved']=b==f
  elif field=='document_text_case':
   transformed=[p['text'].upper() if target=='all letters uppercase' else _title_words(p['text']) for p in b['paragraphs']]
   already=[p['text'] for p in b['paragraphs']]==transformed
   checks['revised_text']=[p['text'] for p in f['paragraphs']]==transformed
   # Run boundaries can change on saving: retain concatenated text and ordered
   # formatting runs after merging equivalent adjacent formatting.
   def style_signature(paragraph):
    parts=[]
    for run in paragraph['runs']:
     key={k:v for k,v in run.items() if k!='text'}
     if not run['text']:continue
     if parts and parts[-1]['style']==key:parts[-1]['length']+=len(run['text'])
     else:parts.append({'style':key,'length':len(run['text'])})
    return parts
   checks['formatting_preserved']=len(b['paragraphs'])==len(f['paragraphs']) and all(style_signature(x)==style_signature(y) for x,y in zip(b['paragraphs'],f['paragraphs']))
   for state in [b,f]:
    for p in state['paragraphs']:p.pop('text');p.pop('runs')
   checks['structure_preserved']=b==f
  elif field=='Sheet2.A1':
   output=next((s for s in f['sheets'] if s['name']=='Sheet2'),None);initial=next((s for s in b['sheets'] if s['name']=='Sheet2'),None)
   required={'A1':target,'A2':'High Interest Rate','C2':'Low Interest Rate'}
   checks['new_sheet_headers_and_merges']=output is not None and all(output['cells'].get(k)==v for k,v in required.items()) and {'A1:C1','A2:B2','C2:D2'}<=set(output['merges'])
   already=initial is not None and initial['cells'].get('A1')==target
   checks['original_sheets_preserved']=[s for s in b['sheets'] if s['name']!='Sheet2']==[s for s in f['sheets'] if s['name']!='Sheet2']
  elif field=='frozen_range':
   goal={'state':'frozen','xSplit':3,'ySplit':2,'topLeftCell':'D3'};pane=f['sheets'][0]['pane'];already=b['sheets'][0]['pane']==goal
   checks['freeze_rows_and_columns']=pane is not None and pane['state'] in {'frozen','frozenSplit'} and all(pane[k]==v for k,v in goal.items() if k!='state')
   b['sheets'][0].pop('pane');f['sheets'][0].pop('pane');checks['sheet_content_preserved']=b==f
  elif field=='transposed_table_top_left':
   source=[[b['sheets'][0]['cells'].get(f'{chr(66+c)}{r}') for c in range(5)] for r in range(2,6)]
   expected={f'{chr(66+c)}{10+r}':source[c][r] for r in range(5) for c in range(4)}
   checks['correct_transposition']=all(f['sheets'][0]['cells'].get(k)==v for k,v in expected.items())
   checks['source_preserved']=all(f['sheets'][0]['cells'].get(f'{chr(66+c)}{r}')==source[r-2][c] for r in range(2,6) for c in range(5))
   already=all(b['sheets'][0]['cells'].get(k)==v for k,v in expected.items())
   allowed={f'{chr(66+c)}{r}' for r in range(8,15) for c in range(4)}
   for state in [b,f]:state['sheets'][0]['cells']={k:v for k,v in state['sheets'][0]['cells'].items() if k not in allowed}
   checks['other_sheet_content_preserved']=b==f
  elif field in {'slide2_content_text','slide3_table_top_margin','slide2_image_x'}:
   slide_index=2 if field=='slide3_table_top_margin' else 1
   shapes=b['slides'][slide_index]['shapes']
   if field=='slide2_content_text':
    candidates=[sh for sh in shapes if sh['text']=='' and 'PLACEHOLDER' in sh['type']];attribute='text';goal=target;tolerance=None
   elif field=='slide3_table_top_margin':
    candidates=[sh for sh in shapes if 'table' in sh];attribute='y';goal=360000;tolerance=12700
   else:
    candidates=[sh for sh in shapes if 'image_pixels' in sh];attribute='x';goal=720000;tolerance=12700
   if len(candidates)!=1:raise ValueError('baseline task shape missing or ambiguous')
   before=candidates[0];matches=[sh for sh in f['slides'][slide_index]['shapes'] if sh['id']==before['id']]
   if len(matches)!=1:raise ValueError('bound task shape missing or duplicated')
   after=matches[0]
   def matches_goal(value):return value==goal if tolerance is None else isinstance(value,int) and not isinstance(value,bool) and abs(value-goal)<=tolerance
   already=matches_goal(before[attribute]);checks['revised_bound_shape_field']=matches_goal(after[attribute])
   before.pop(attribute);after.pop(attribute);checks['other_document_fields_preserved']=b==f
  elif field=='slide1_transition':
   already=b['slides'][0]['transition']==[target];checks['correct_transition']=f['slides'][0]['transition']==[target]
   b['slides'][0].pop('transition');f['slides'][0].pop('transition');checks['slide_content_preserved']=b==f
  else:
   def feature(s):return next((slide for slide in s['slides'] if (slide['title'] or '').strip().casefold()=='features'),None)
   before,after=feature(b),feature(f)
   if before is None or after is None:raise ValueError('Features slide not identified')
   tables=[sh['table'] for sh in after['shapes'] if 'table' in sh];already=any(len(t)==target[0] and all(len(row)==target[1] for row in t) for t in [sh['table'] for sh in before['shapes'] if 'table' in sh])
   checks['correct_table_dimensions']=len(tables)==1 and len(tables[0])==target[0] and all(len(row)==target[1] for row in tables[0])
   before['shapes']=[sh for sh in before['shapes'] if 'table' not in sh];after['shapes']=[sh for sh in after['shapes'] if 'table' not in sh];checks['other_slide_content_preserved']=b==f
 except (KeyError,IndexError,ValueError,TypeError) as exc:return {'assessed':False,'passed':False,'reason':str(exc)}
 if already:return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
 return {'assessed':True,'passed':all(checks.values()),'checks':checks}
