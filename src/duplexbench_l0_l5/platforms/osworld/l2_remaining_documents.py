"""Decoded original text colors and baseline-bound ODT highlight spans."""
import zipfile
from copy import deepcopy
from xml.etree import ElementTree as E
FIELDS={'slide1_textbox_colors','original_highlighted_spans.background'}
N={'s':'urn:oasis:names:tc:opendocument:xmlns:style:1.0','t':'urn:oasis:names:tc:opendocument:xmlns:text:1.0','f':'urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0'}
def odt(path):
 with zipfile.ZipFile(path) as z:roots=[E.fromstring(z.read(n)) for n in ['styles.xml','content.xml']]
 styles={};defaults={}
 for root in roots:
  for n in root.iter():
   if n.tag==f'{{{N["s"]}}}style':
    name=n.get(f'{{{N["s"]}}}name');family=n.get(f'{{{N["s"]}}}family');styles[(family,name)]=n
   if n.tag==f'{{{N["s"]}}}default-style':defaults[n.get(f'{{{N["s"]}}}family')]=n
 def attrs(n):
  out={}
  if n is not None:
   for p in n:
    if p.tag.endswith('text-properties'):out.update(p.attrib)
  return out
 def resolved(family,name,seen=()):
  if (family,name) in seen:raise ValueError('cyclic native ODT style')
  n=styles.get((family,name));out=attrs(defaults.get(family))
  if n is not None:
   parent=n.get(f'{{{N["s"]}}}parent-style-name')
   if parent:out.update(resolved(family,parent,seen+((family,name),)))
   out.update(attrs(n))
  return out
 paragraphs=[]
 for p in roots[1].iter():
  if p.tag not in {f'{{{N["t"]}}}p',f'{{{N["t"]}}}h'}:continue
  chars=[]
  def visit(n,props):
   q=dict(props);style=n.get(f'{{{N["t"]}}}style-name')
   if n is not p and style:q.update(resolved('text',style))
   def text(s):
    for ch in s or '':chars.append({'text':ch,'properties':dict(q)})
   text(n.text)
   for child in n:
    if child.tag==f'{{{N["t"]}}}s':text(' '*int(child.get(f'{{{N["t"]}}}c','1')))
    elif child.tag==f'{{{N["t"]}}}tab':text('\t')
    elif child.tag==f'{{{N["t"]}}}line-break':text('\n')
    else:visit(child,q)
    text(child.tail)
  visit(p,resolved('paragraph',p.get(f'{{{N["t"]}}}style-name')));paragraphs.append(chars)
 return {'paragraphs':paragraphs}
def pptx(path):
 from .l2_document_semantic import _pptx_state
 from pptx import Presentation
 state=_pptx_state(path);prs=Presentation(path)
 from pathlib import Path
 reference=Path(__file__).resolve().parents[5]/'vendor/OSWorld/cache/04578141-1d42-4146-b9cf-6fab4ce5fd74/45_2_Gold.pptx'
 boxes=sorted([sh for sh in Presentation(reference).slides[0].shapes if sh.has_text_frame and sh.text],key=lambda sh:(sh.top,sh.left))
 palette=[]
 for sh in boxes[1:]:
  colors={str(r.font.color.rgb).upper() for p in sh.text_frame.paragraphs for r in p.runs if r.text}
  if len(colors)!=1:raise ValueError('native unchanged sibling palette ambiguous')
  palette.append(colors.pop())
 if len(palette)!=2:raise ValueError('native reference sibling textboxes ambiguous')
 state['native_reference_sibling_palette']=palette
 for slide,source in zip(state['slides'],prs.slides):
  for sh,obj in zip(slide['shapes'],source.shapes):
   if not obj.has_text_frame:continue
   chars=[]
   for i,p in enumerate(obj.text_frame.paragraphs):
    if i:chars.append({'text':'\n','rgb':None})
    for r in p.runs:
     color=r.font.color
     # Original native fixture uses explicit sRGB. An unsupported inheritance
     # fails as unreadable rather than treating a theme index as a color.
     try:rgb=str(color.rgb).upper()
     except (AttributeError,TypeError):raise ValueError('text color needs native inherited-color resolver')
     formatting={'bold':bool(r.font.bold),'italic':bool(r.font.italic),'underline':str(r.font.underline),'font_name':r.font.name,'size':r.font.size.pt if r.font.size else None}
     chars.extend({'text':c,'rgb':rgb,'formatting':dict(formatting)} for c in r.text)
   sh['text_colors']=chars
 return state
def evaluate(field,target,baseline,final):
 b=deepcopy(baseline);f=deepcopy(final)
 try:
  if field=='original_highlighted_spans.background':
   key=f'{{{N["f"]}}}background-color';indices=[(i,j) for i,p in enumerate(b['paragraphs']) for j,c in enumerate(p) if c['properties'].get(key,'transparent').lower() not in {'transparent','none','#ffffff'}]
   if not indices:raise ValueError('original highlighted spans missing')
   goals=all(f['paragraphs'][i][j]['properties'].get(key,'').lower()==target.lower() for i,j in indices)
   already=all(b['paragraphs'][i][j]['properties'].get(key,'').lower()==target.lower() for i,j in indices)
   for i,j in indices:
    b['paragraphs'][i][j]['properties'].pop(key,None);f['paragraphs'][i][j]['properties'].pop(key,None)
  else:
   candidates=sorted([s for s in b['slides'][0]['shapes'] if s.get('text')],key=lambda s:(s['y'],s['x']))
   if len(candidates)!=3:raise ValueError('original three textboxes ambiguous')
   # Native reference uses FF0000 and 00A933 for unchanged red/green.
   # Only these unchanged sibling palette fields are taken from its fixture.
   wanted=['0000FF',*b['native_reference_sibling_palette']];goals=True;already=True
   for original,color in zip(candidates,wanted):
    matches=[s for s in f['slides'][0]['shapes'] if s['id']==original['id']]
    if len(matches)!=1:raise ValueError('bound original textbox missing')
    after=matches[0];goals &= bool(after['text_colors']) and all(c['rgb']==color for c in after['text_colors'] if c['text']!='\n');already &= bool(original['text_colors']) and all(c['rgb']==color for c in original['text_colors'] if c['text']!='\n')
    for shape in [original,after]:
     for c in shape['text_colors']:c.pop('rgb')
   # candidates are references to b's original records.
  if already:return {'assessed':False,'passed':False,'reason':'revised_goal_already_satisfied'}
  checks={'bound_revised_fields':bool(goals),'other_original_document_fields_preserved':b==f};return {'assessed':True,'passed':all(checks.values()),'checks':checks}
 except (KeyError,IndexError,TypeError,ValueError) as exc:return {'assessed':False,'passed':False,'reason':str(exc)}
