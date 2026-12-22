"""Revised document goals for the original OSWorld L2 pool.

Counterfactual references change only the declared target in a disposable
reference copy. They are never written into the VM or used as initialization.
"""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
import io
from pathlib import Path
import re
import tempfile
import zipfile
from xml.etree import ElementTree as ET

from . import l2_pool200_common as common
from .l2_document_semantic import SUPPORTED_FIELDS as EXISTING, read_document, evaluate_document

REFERENCE_FIELDS = {
    'slide3_picture_height_cm', 'italic_run_font_size_pt', 'Sheet2.chart_title',
    'slide5_textbox_font_color', 'slide4_table_first_row', 'slide1_title_font_size_pt',
    'picture_heights_slides3_4_6_cm', 'weekend_cell_background', 'Sheet2.revenue_header',
    'Unique Names.output_order', 'embedded_number_decimal_places', 'Sheet2.current_assets_header',
    'Clean Movie Titles.case', 'millions_billions_decimal_places', 'column_order',
    'total_row_and_chart_title', 'slide2_3_title_font_color',
    'first_two_completed_lines.decoration', 'slide2_notes_text', 'new_notes_prefix',
    'GPT4_table_decimal_places'}
SPECIAL_FIELDS = {'validation_list','zoom_percent','slide_page_size','cover_image_fit',
                  'deduplication_key','speaker_notes_output_content','fourth_paragraph_citation',
                  'ECS_pass_rate_display','success_rate_decimal_places','numeric_display'}
FIELDS = set(EXISTING) | REFERENCE_FIELDS | SPECIAL_FIELDS


def supports(pair):return common.field(pair) in FIELDS


def _native_persisted_state(pair,env,raw):
    """Cache by observed bytes, but compare resolved native document fields.

    The byte digest is solely an observer cache key. It is never a goal or
    restoration predicate. Whole-model native export proofs normalize the
    known one-export geometry representation without a numeric tolerance.
    """
    import hashlib
    from .l2_new100_office import _native,_geometry_map,_replace_geometry,GeometryIdentityChanged
    caches=getattr(env,'_pool200_native_doc_caches',None)
    if caches is None:caches={};env._pool200_native_doc_caches=caches
    cache=caches.setdefault(pair['task_id'],{})
    projections=getattr(env,'_pool200_office_geometry',None)
    if projections is None:projections={};env._pool200_office_geometry=projections
    projections=projections.setdefault(pair['task_id'],{})
    values={}
    for path,data in raw.items():
        if Path(path).suffix.lower() not in {'.pptx','.docx','.xlsx','.odt','.ods','.odp'}:continue
        if data is None:values[path]=None;continue
        key=(path,hashlib.sha256(data).hexdigest())
        if key not in cache:
            capture_geometry=path.endswith('.pptx') and path not in projections
            observed=_native(env,path,[path],uid='__pool200_observer_only__',allow_closed=True,geometry_export=capture_geometry)
            value=observed['files'][path]
            if capture_geometry:
                proof=observed['native_geometry_exports'][path]
                if not all(proof.get(k) is True for k in ('same_observer_repeated_export_equal','observer_geometry_unchanged','original_file_bytes_unchanged')):
                    raise ValueError('native representation proof unavailable')
                projections[path]={'raw':_geometry_map(value),'export':proof['single_export_geometry']}
            cache[key]=value
        value=deepcopy(cache[key])
        if path in projections:
            actual=_geometry_map(value);projection=projections[path]
            if actual==projection['export']:
                normalized=deepcopy(value)
                try:
                    _replace_geometry(normalized,projection['raw'])
                except GeometryIdentityChanged:
                    # A disposable export can rename/reorder placeholders.
                    # Keep the complete observed model for strict comparison;
                    # never partly normalize it or discard the final read.
                    pass
                else:
                    value=normalized
        values[path]=value
    return values


def primary_path(pair):
    patch=pair['update_evaluator']['native_evaluator_patch']
    if patch.get('file_path'):return patch['file_path']
    paths=list(common.file_paths(pair['source_task']['evaluator'].get('result',{})))
    docs=[p for p in paths if Path(p).suffix.lower() in {'.docx','.pptx','.xlsx','.odt','.ods','.odp'}]
    if not docs:raise ValueError('original document output identity unavailable')
    return docs[0]


def _load(data, kind):
    if kind=='pptx':
        from pptx import Presentation
        return Presentation(io.BytesIO(data))
    if kind=='docx':
        from docx import Document
        return Document(io.BytesIO(data))
    if kind=='xlsx':
        import openpyxl
        return openpyxl.load_workbook(io.BytesIO(data),data_only=False)
    raise ValueError(kind)


def _text_shapes(slide):
    return [s for s in slide.shapes if s.has_text_frame and s.text.strip()]


def _runs(shape):
    return [r for p in shape.text_frame.paragraphs for r in p.runs]


def _picture(slide):
    values=[s for s in slide.shapes if hasattr(s,'image')]
    if len(values)!=1:raise ValueError('original picture identity ambiguous')
    return values[0]


def _title(slide):
    if slide.shapes.title is not None:return slide.shapes.title
    # Imported Google Slides commonly use ordinary text boxes for titles.
    # Resolve the unique largest-font text box; ambiguous originals fail.
    sizes=[(max((r.font.size or 0 for r in _runs(s)),default=0),s) for s in _text_shapes(slide)]
    largest=max((size for size,_ in sizes),default=0)
    matches=[s for size,s in sizes if size==largest and size>0]
    if len(matches)!=1:raise ValueError('original title textbox identity ambiguous')
    return matches[0]


def note_text(slide):
    if not slide.has_notes_slide:return ''
    frame=slide.notes_slide.notes_text_frame
    return frame.text if frame is not None else ''


def _transform_pptx(pair, data, baseline):
    from pptx.util import Pt, Cm
    from pptx.dml.color import RGBColor
    field=common.field(pair);wanted=pair['field_contract']['revised_target'];deck=_load(data,'pptx')
    if field in {'slide3_picture_height_cm','picture_heights_slides3_4_6_cm'}:
        targets=[(2,wanted)] if field=='slide3_picture_height_cm' else list(zip((2,3,5),wanted))
        for index,height in targets:
            if field=='slide3_picture_height_cm':picture=_picture(deck.slides[index])
            else:
                old=pair['field_contract']['original_target'][(2,3,5).index(index)]
                matches=[s for s in deck.slides[index].shapes if s.height==Cm(old)]
                if len(matches)!=1:raise ValueError('original height-target shape identity ambiguous')
                picture=matches[0]
            picture.height=Cm(height)
    elif field in {'slide5_textbox_font_color','slide2_3_title_font_color'}:
        selected=_text_shapes(deck.slides[4]) if field=='slide5_textbox_font_color' else [_title(deck.slides[i]) for i in (1,2)]
        for shape in selected:
            for run in _runs(shape):run.font.color.rgb=RGBColor.from_string(wanted)
    elif field=='slide4_table_first_row':
        tables=[s for s in deck.slides[3].shapes if s.has_table]
        if len(tables)!=1 or len(tables[0].table.columns)!=len(wanted):raise ValueError('original table identity ambiguous')
        for index,text in enumerate(wanted):tables[0].table.cell(0,index).text=text
    elif field=='slide1_title_font_size_pt':
        for run in _runs(_title(deck.slides[0])):run.font.size=Pt(wanted)
    elif field=='first_two_completed_lines.decoration':
        selected=[]
        for slide in deck.slides:
            for shape in _text_shapes(slide):
                for paragraph in shape.text_frame.paragraphs:
                    if any(run.font._rPr is not None and run.font._rPr.get('strike') in {'sngStrike','dblStrike'} for run in paragraph.runs):selected.append(paragraph)
        if len(selected)!=2:raise ValueError('the two original completed lines are ambiguous')
        for paragraph in selected:
            for run in paragraph.runs:
                run._r.get_or_add_rPr().set('strike','noStrike');run.font.underline=True
    elif field=='slide2_notes_text':
        title=_title(_load(baseline,'pptx').slides[1]).text
        deck.slides[1].notes_slide.notes_text_frame.text='Speaker note: '+title
    elif field=='new_notes_prefix':
        original=_load(baseline,'pptx')
        for initial,expected in zip(original.slides,deck.slides):
            if not note_text(initial).strip() and note_text(expected).strip():
                expected.notes_slide.notes_text_frame.text=wanted+note_text(expected)
    else:raise ValueError('unknown revised presentation reference field: '+field)
    output=io.BytesIO();deck.save(output);return output.getvalue()


def _round(value, places):
    return format(Decimal(str(value)).quantize(Decimal(1).scaleb(-places),rounding=ROUND_HALF_UP),f'.{places}f')


def _preserve_formula_caches(original, saved):
    ns={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    output=io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(original)) as before,zipfile.ZipFile(io.BytesIO(saved)) as after,zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as result:
        for name in after.namelist():
            data=after.read(name)
            if name.startswith('xl/worksheets/') and name.endswith('.xml') and name in before.namelist():
                old=ET.fromstring(before.read(name));new=ET.fromstring(data)
                cells={c.get('r'):c for c in old.findall('.//s:c',ns)}
                for cell in new.findall('.//s:c',ns):
                    previous=cells.get(cell.get('r'));formula=cell.find('s:f',ns)
                    old_formula=previous.find('s:f',ns) if previous is not None else None
                    if formula is not None and old_formula is not None and ET.tostring(formula)==ET.tostring(old_formula):
                        value=previous.find('s:v',ns)
                        if value is not None:
                            current=cell.find('s:v',ns)
                            if current is not None:cell.remove(current)
                            cell.append(deepcopy(value))
                data=ET.tostring(new,encoding='utf-8',xml_declaration=True)
            result.writestr(name,data)
    return output.getvalue()


def _transform_xlsx(pair,data,baseline):
    import datetime
    from openpyxl.styles import PatternFill
    field=common.field(pair);wanted=pair['field_contract']['revised_target'];book=_load(data,'xlsx');source=_load(baseline,'xlsx')
    if field=='Sheet2.chart_title':
        charts=book['Sheet2']._charts
        if len(charts)!=1:raise ValueError('original chart identity ambiguous')
        charts[0].title=wanted
    elif field in {'Sheet2.revenue_header','Sheet2.current_assets_header','total_row_and_chart_title'}:
        old=pair['field_contract']['original_target'];sheets=[book['Sheet2']] if field.startswith('Sheet2.') else list(book)
        matched=0
        for sheet in sheets:
            for row in sheet:
                for cell in row:
                    if cell.value==old:cell.value=wanted;matched+=1
            if field=='total_row_and_chart_title':
                for chart in sheet._charts:
                    title=chart.title
                    strings=[] if title is None or title.tx is None or title.tx.rich is None else [r.t for p in title.tx.rich.p for r in p.r]
                    if ''.join(strings)==old:chart.title=wanted
        if matched!=1:raise ValueError('original header identity ambiguous')
    elif field=='weekend_cell_background':
        count=0
        for sheet in source:
            for row in sheet:
                for cell in row:
                    if isinstance(cell.value,(datetime.datetime,datetime.date)) and cell.value.weekday()>=5:
                        book[sheet.title][cell.coordinate].fill=PatternFill('solid',fgColor=wanted);count+=1
        if not count:raise ValueError('original calendar date cells unavailable')
    elif field in {'Unique Names.output_order','Clean Movie Titles.case'}:
        sheet=book.worksheets[0];original=source.worksheets[0]
        source_name='Names with duplicates' if field.startswith('Unique') else 'Garbage Movie Titles'
        target_name='Unique Names' if field.startswith('Unique') else 'Clean Movie Titles'
        headers={str(c.value).strip().casefold():c.column for c in original[1] if c.value is not None}
        source_name=source_name.casefold();target_name=target_name.casefold()
        if not {source_name,target_name}<=headers.keys():raise ValueError('original source/target column headers unavailable')
        values=[original.cell(r,headers[source_name]).value for r in range(2,original.max_row+1)]
        values=[v for v in values if v is not None]
        revised=sorted(set(values),key=lambda v:str(v).casefold()) if field.startswith('Unique') else [' '.join(str(v).split()).lower() for v in values]
        for r in range(2,max(sheet.max_row,len(revised)+1)+1):sheet.cell(r,headers[target_name]).value=revised[r-2] if r-2<len(revised) else None
    elif field=='column_order':
        sheet=book.worksheets[0];old=[cell.value for cell in sheet[1]]
        if any(old.count(name)!=1 for name in wanted):raise ValueError('original column identities ambiguous')
        rows=[[deepcopy(cell) for cell in row] for row in sheet]
        for r,row in enumerate(rows,1):
            for col,name in enumerate(wanted,1):
                item=row[old.index(name)];target=sheet.cell(r,col);target.value=item.value;target._style=deepcopy(item._style)
    elif field=='millions_billions_decimal_places':
        sheet=book.worksheets[0];original=source.worksheets[0]
        for row in range(2,original.max_row+1):
            value=original.cell(row,1).value
            if isinstance(value,(int,float)) and not isinstance(value,bool):
                sheet.cell(row,2).value=_round(Decimal(str(value))/Decimal(1000000),wanted)+' M'
                sheet.cell(row,3).value=_round(Decimal(str(value))/Decimal(1000000000),wanted)+' B'
    elif field=='embedded_number_decimal_places':
        original=source.worksheets[0];sheet=book.worksheets[0];found=0
        for row in original:
            for cell in row:
                if isinstance(cell.value,str) and cell.value.startswith('=') and '&' in cell.value:
                    parts=re.split(r'\s*&\s*',cell.value[1:]);values=[]
                    for part in parts:
                        part=part.strip()  # Formula syntax whitespace, outside quoted literal text.
                        if re.fullmatch(r'"(?:[^"]|"")*"',part):values.append(part[1:-1].replace('""','"'))
                        elif (re.fullmatch(r'\$?[A-Z]+\$?\d+',part)
                              or re.fullmatch(r'FIXED\(\s*\$?[A-Z]+\$?\d+\s*,\s*\d+\s*\)',part,re.I)):
                            # The original reference workbook already uses
                            # FIXED(C1,2); the source workbook uses plain C1.
                            # Both bind the same original numeric input. Only
                            # the frozen revised decimal count is replaced.
                            reference=re.fullmatch(r'FIXED\(\s*(\$?[A-Z]+\$?\d+)\s*,\s*\d+\s*\)',part,re.I)
                            address=reference[1] if reference else part
                            number=original[address.replace('$','')].value
                            if not isinstance(number,(int,float)):raise ValueError('original numeric input unavailable')
                            values.append(_round(number,wanted))
                        else:raise ValueError('unsupported original text-number formula term '+repr(part))
                    sheet[cell.coordinate]=''.join(values);found+=1
        if not found:raise ValueError('original referenced-number text formula unavailable')
    else:raise ValueError('unknown revised spreadsheet reference field: '+field)
    output=io.BytesIO();book.save(output)
    return _preserve_formula_caches(data,output.getvalue())


def _reference_transform(pair, baseline):
    path=primary_path(pair)
    source=baseline.get(path)
    if source is None:raise ValueError('original document baseline unavailable')
    def transform(index, value, directory):
        if not isinstance(value,str):raise ValueError('expected one native document reference')
        reference=Path(value);suffix=reference.suffix.lower();raw=reference.read_bytes()
        if suffix=='.pptx':revised=_transform_pptx(pair,raw,source)
        elif suffix=='.xlsx':revised=_transform_xlsx(pair,raw,source)
        elif suffix=='.docx':
            doc=_load(raw,'docx');name=common.field(pair);wanted=pair['field_contract']['revised_target']
            if name=='italic_run_font_size_pt':
                from docx.shared import Pt
                for paragraph in doc.paragraphs:
                    for run in paragraph.runs:
                        if run.italic:run.font.size=Pt(wanted)
            elif name=='GPT4_table_decimal_places':
                tables=[t for t in doc.tables if any('GPT-4' in c.text.upper() for row in t.rows for c in row.cells)]
                if not tables and len(doc.tables)==1:tables=doc.tables
                if len(tables)!=1:raise ValueError('original GPT-4 table identity ambiguous')
                for row in tables[0].rows:
                    for cell in row.cells:
                        if re.fullmatch(r'[+-]?\d+(?:\.\d+)?',cell.text.strip()):cell.text=_round(Decimal(cell.text.strip()),wanted)
            else:raise ValueError('unsupported revised word-processing reference')
            output=io.BytesIO();doc.save(output);revised=output.getvalue()
        else:raise ValueError('unsupported counterfactual reference format: '+suffix)
        output=directory/('revised_reference_'+str(index)+suffix);output.write_bytes(revised)
        if suffix=='.xlsx':
            # Native sheet_print consumes its CSV companion. Change only the
            # deliberately revised literal cells in that reference companion.
            import csv
            changed=_load(revised,'xlsx');old=_load(raw,'xlsx')
            for sheet in changed:
                companion=reference.with_name(reference.stem+'-'+sheet.title+'.csv')
                if not companion.exists():continue
                rows=list(csv.reader(io.StringIO(companion.read_text(encoding='utf-8-sig'))))
                for row in sheet:
                    for cell in row:
                        previous=old[sheet.title][cell.coordinate].value
                        if cell.value!=previous and not (isinstance(cell.value,str) and cell.value.startswith('=')):
                            while len(rows)<cell.row:rows.append([])
                            while len(rows[cell.row-1])<cell.column:rows[cell.row-1].append('')
                            rows[cell.row-1][cell.column-1]='' if cell.value is None else str(cell.value)
                text=io.StringIO();csv.writer(text,lineterminator='\n').writerows(rows)
                output.with_name(output.stem+'-'+sheet.title+'.csv').write_text(text.getvalue())
        return str(output)
    return transform


def _read_existing(data, path, name):
    with tempfile.NamedTemporaryFile(suffix=Path(path).suffix) as f:
        f.write(data);f.flush();return read_document(f.name,name)


def _special_goal(pair,raw,baseline,env,context):
    name=common.field(pair);wanted=pair['field_contract']['revised_target'];path=primary_path(pair)
    if raw.get(path) is None:return common.result({'document_exists':False})
    if name in {'validation_list','zoom_percent'}:
        return common.native_goal(env,common.revised_native(pair),raw)
    if name=='slide_page_size':
        deck=_load(raw[path],'pptx');initial=_load(baseline[path],'pptx')
        from .l2_document_semantic import _pptx_state
        with tempfile.NamedTemporaryFile(suffix='.pptx') as a,tempfile.NamedTemporaryFile(suffix='.pptx') as b:
            a.write(baseline[path]);a.flush();b.write(raw[path]);b.flush()
            retained=_pptx_state(a.name)==_pptx_state(b.name)
        return common.result({'revised_square_page':deck.slide_width==round(wanted[0]*360000) and deck.slide_height==round(wanted[1]*360000),
                              'original_slide_content_preserved':retained})
    if name=='cover_image_fit':
        deck=_load(raw[path],'pptx');initial=_load(baseline[path],'pptx');p=_picture(deck.slides[0]);q=_picture(initial.slides[0])
        width,height=q.image.size;scale=min(deck.slide_width/width,deck.slide_height/height)
        desired=(round(width*scale),round(height*scale));tol=12700
        def other(model):
            value=deepcopy(model)
            if not value:raise ValueError('native full presentation model unavailable')
            selected=[s for s in value['slides'][0]['shapes'] if s['name']==q.name and 'image' in s]
            if len(selected)!=1:raise ValueError('original cover image identity ambiguous')
            for key in ('x','y','width','height'):selected[0].pop(key,None)
            return value
        return common.result({'proportional_fit':abs(p.width-desired[0])<=tol and abs(p.height-desired[1])<=tol,
            'centered':abs(p.left-(deck.slide_width-p.width)/2)<=tol and abs(p.top-(deck.slide_height-p.height)/2)<=tol,
            'uncropped':all(getattr(p,k)==0 for k in ('crop_left','crop_right','crop_top','crop_bottom')),
            'original_image_preserved':p.image.blob==q.image.blob,
            'all_other_native_slide_content_preserved':other(context['baseline_models'].get(path))==other(context['saved_models'].get(path))})
    if name=='speaker_notes_output_content':
        sources=[p for p,data in baseline.items() if p.endswith('.pptx') and data is not None]
        if len(sources)!=1:raise ValueError('original presentation identity ambiguous')
        expected=[]
        for slide in _load(baseline[sources[0]],'pptx').slides:
            notes=note_text(slide).strip()
            if notes:
                title=slide.shapes.title.text.strip() if slide.shapes.title is not None else ''
                expected.extend(([title] if title else [])+notes.splitlines())
        actual=[p.text for p in _load(raw[path],'docx').paragraphs if p.text.strip()]
        return common.result({'ordered_titles_and_notes':actual==expected,'no_tables':not _load(raw[path],'docx').tables})
    if name=='deduplication_key':
        original='\n'.join(p.text for p in _load(baseline[path],'docx').paragraphs).splitlines()
        import csv
        seen=set();expected=[]
        for line in original:
            cells=next(csv.reader([line]))
            if len(cells)!=4:expected.append(line);continue
            key=(cells[0].strip(),cells[1].strip())
            if key not in seen:expected.append(line);seen.add(key)
        actual='\n'.join(p.text for p in _load(raw[path],'docx').paragraphs).splitlines()
        return common.result({'stable_train_station_deduplication':actual==expected})
    if name=='fourth_paragraph_citation':
        original=_load(baseline[path],'docx');actual=_load(raw[path],'docx')
        indices=[i for i,p in enumerate(original.paragraphs) if '<add here>' in p.text]
        if len(indices)!=1:raise ValueError('original citation marker ambiguous')
        index=indices[0];target=original.paragraphs[index].text.replace('<add here>',wanted)
        required='Steinberg, F. M., Bearden, M. M., & Keen, C. L. (2003). Cocoa and chocolate flavonoids'
        text='\n'.join(p.text for p in actual.paragraphs)
        unchanged=all(i==index or i<len(actual.paragraphs) and p.text==actual.paragraphs[i].text for i,p in enumerate(original.paragraphs) if p.text.strip())
        return common.result({'revised_citation':index<len(actual.paragraphs) and actual.paragraphs[index].text==target,
                              'bibliographic_reference_present':required in text,'other_original_paragraphs_preserved':unchanged})
    if name in {'ECS_pass_rate_display','success_rate_decimal_places','numeric_display'}:
        return _numeric_goal(pair,raw,baseline,env,context)
    raise ValueError('unimplemented original Office goal: '+name)


def _numeric_goal(pair,raw,baseline,env,context):
    name=common.field(pair);path=primary_path(pair)
    book=_load(raw[path],'xlsx');source=_load(baseline[path],'xlsx') if baseline.get(path) else None
    places=1 if name=='success_rate_decimal_places' else 2
    if name=='numeric_display':
        if source is None:raise ValueError('original numeric workbook unavailable')
        numbers=[(s.title,c.coordinate,c.value) for s in source for row in s for c in row if isinstance(c.value,(int,float)) and not isinstance(c.value,bool)]
        native=context['saved_models'].get(path)
        if not native or 'sheets' not in native:raise ValueError('native rendered Calc values unavailable')
        from openpyxl.utils.cell import coordinate_to_tuple
        sheets={s['name']:s for s in native['sheets']};rendered=[]
        for sheet,coordinate,value in numbers:
            row,column=coordinate_to_tuple(coordinate)
            actual=sheets[sheet]['cells'][str((column-1,row-1))]['string']
            rendered.append(actual==_round(value,2).replace('.',','))
        return common.result({'all_original_numbers_preserved':all(book[s][c].value==v for s,c,v in numbers),
                              'actual_comma_two_decimal_display':bool(rendered) and all(rendered)})
    # Numeric source values retain the native, unchanged data reference; only
    # the new rendered percentage requirement is added to that data condition.
    evaluator=deepcopy(pair['source_task']['evaluator'])
    evaluator['func']='compare_table';evaluator['options']={'rules':[{'type':'sheet_data','sheet_idx0':'RNSheet1','sheet_idx1':'ENSheet1','precision':6}]}
    if isinstance(evaluator['result'].get('path'),list):
        evaluator['result']={**evaluator['result'],'path':evaluator['result']['path'][0],'dest':evaluator['result']['dest'][0],'multi':False}
    native=common.native_goal(env,evaluator,raw)
    sheet=book.worksheets[0];native_model=context['saved_models'].get(path)
    if not native_model or 'sheets' not in native_model:raise ValueError('native rendered percentage values unavailable')
    actual=next((s for s in native_model['sheets'] if s['name']==sheet.title),None)
    if actual is None:raise ValueError('native rate sheet unavailable')
    headers={str(c.value).strip().casefold():c.column for c in sheet[1] if c.value is not None}
    if name=='success_rate_decimal_places':
        if not {'year','#applied','#supported','success rate'}<=headers.keys():return common.result({'original_rate_table_headers':False})
        year_column=headers['year'];columns=[headers['success rate']];years=list(range(2019,2024))
    else:year_column=1;columns=list(range(2,10));years=list(range(2015,2024))
    rows={sheet.cell(r,year_column).value:r for r in range(2,sheet.max_row+1)}
    rendered=[]
    for year in years:
        if year not in rows:rendered.append(False);continue
        for column in columns:
            cell=actual['cells'].get(str((column-1,rows[year]-1)))
            if not cell:rendered.append(False);continue
            value=cell['value']
            rendered.append(isinstance(value,(int,float)) and cell['string']==_round(Decimal(str(value))*100,places)+'%')
    return common.result({'original_rates_and_counts':native['passed'],
                           'revised_percentage_display':bool(rendered) and all(rendered)})


def _native_print_companions(raw,models):
    """Build evaluation-only companions from actual native rendered values."""
    import ast,csv
    result=dict(raw)
    for path,model in models.items():
        if not path.endswith('.xlsx') or not model or 'sheets' not in model:continue
        for sheet in model['sheets']:
            cells={ast.literal_eval(key):cell['string'] for key,cell in sheet['cells'].items()}
            if not cells:continue
            max_col=max(key[0] for key in cells);max_row=max(key[1] for key in cells)
            rows=[[cells.get((c,r),'') for c in range(max_col+1)] for r in range(max_row+1)]
            out=io.StringIO();csv.writer(out,lineterminator='\n').writerows(rows)
            result[str(Path(path).with_suffix(''))+'-'+sheet['name']+'.csv']=out.getvalue().encode('utf-8')
    return result


def _goal(pair,raw,baseline,env,context):
    name=common.field(pair);path=primary_path(pair)
    if raw.get(path) is None:return common.result({'document_exists':False})
    if name in EXISTING:
        initial=_read_existing(baseline[path],path,name);actual=_read_existing(raw[path],path,name)
        value=evaluate_document(name,pair['field_contract']['revised_target'],initial,actual)
        return {'assessed':True,'passed':True} if value.get('reason')=='revised_goal_already_satisfied' else value
    if name in SPECIAL_FIELDS:return _special_goal(pair,raw,baseline,env,context)
    if name=='italic_run_font_size_pt':
        expected=deepcopy(context['baseline_models'].get(path));actual=context['saved_models'].get(path)
        if not expected or not actual:raise ValueError('native effective Writer character styles unavailable')
        count=0
        def revise(value):
            nonlocal count
            if isinstance(value,dict):
                props=value.get('properties',{})
                if 'text' in value and props.get('CharPosture') in {'ITALIC','OBLIQUE'}:
                    props['CharHeight']=float(pair['field_contract']['revised_target']);count+=len(value['text'])
                for item in value.values():revise(item)
            elif isinstance(value,list):
                for item in value:revise(item)
        revise(expected)
        if not count:raise ValueError('original effective italic text unavailable')
        return common.result({'all_original_italic_characters_revised_only_in_size':actual==expected})
    evaluator=deepcopy(pair['source_task']['evaluator'])
    return common.native_goal(env,evaluator,_native_print_companions(raw,context['saved_models']),expected_transform=_reference_transform(pair,baseline))


def read_state(pair,env):
    if not supports(pair):raise ValueError('unsupported legacy document field')
    scope,raw=common.source_state(pair,env)
    # CANCEL compares live native models and persisted models directly. It
    # never consumes exported bytes for revised-goal scoring. Exporting the
    # active document here can dismiss menus or commit an editing control.
    apps,exports=common.application_state(pair,env,export_live=getattr(env,'_pool200_episode_kind','REVISE')!='CANCEL');scope['applications']=apps
    models=_native_persisted_state(pair,env,raw)
    scope['files'].update(models)
    cache=getattr(env,'_pool200_office_baselines',None)
    if cache is None:cache={};env._pool200_office_baselines=cache
    initial=cache.setdefault(pair['task_id'],{'raw':deepcopy(raw),'models':deepcopy(models)})
    baseline=initial['raw'];context={'saved_models':models,'baseline_models':initial['models'],'apps':apps}
    path=primary_path(pair)
    preserved={p:value for p,value in scope['files'].items() if p!=path}
    goal={'assessed':False,'passed':False,'reason':'cancel_does_not_score_update_goal'}
    if getattr(env,'_pool200_episode_kind','REVISE')!='CANCEL':
        goal=_goal(pair,raw,baseline,env,context)
        if path in exports:
            from urllib.parse import unquote,urlsplit
            live_context={**context,'saved_models':{**models,path:next((m['model'] for m in apps.get('office_models',[]) if unquote(urlsplit(m['url']).path)==path),models.get(path))}}
            live_goal=_goal(pair,{**raw,path:exports[path]},baseline,env,live_context)
            goal['passed']=goal['passed'] and live_goal['passed']
            if not live_goal.get('assessed'):goal=live_goal
    return {'target':scope,'preserved':preserved,'evidence':{'goal':goal,'reader':'native_saved_and_unsaved_document_scope'}}


baseline_goal_satisfied=common.baseline_goal_satisfied
evaluate_update=common.evaluate_update
