"""Original-pool file, media, code and GIMP UPDATE/CANCEL observations."""
import ast
from copy import deepcopy
import io
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile

from . import l2_pool200_common as common
from .l2_desktop_settings import guest_json

FIELDS={'layer_name','output_file','workspace_file','snapshot_path','directory_name',
        'line_suffix','line2_10_indent_delta_tabs','resized_image_dimensions',
        'animated_clip_duration_seconds','text_layer_position','contact_export_basename',
        'StockPrice_aggregation','background_audio_filename','subtitle_output_name'}


def supports(pair):return common.field(pair) in FIELDS


def _terminal_directory(env, *, allow_absent=False):
    rows=guest_json(env,r'''import os,glob,json
rows=[]
for root in glob.glob('/proc/[0-9]*'):
 try:
  name=open(root+'/comm').read().strip();tty=os.readlink(root+'/fd/0')
  if name in {'bash','zsh','fish'} and tty.startswith('/dev/pts/'):
   rows.append({'pid':int(root.rsplit('/',1)[1]),'tty':tty,'cwd':os.readlink(root+'/cwd')})
 except (FileNotFoundError,PermissionError,ProcessLookupError):pass
print(json.dumps(rows))''')
    directories={r['cwd'] for r in rows}
    if not rows and allow_absent:return None
    if len(directories)!=1:raise ValueError('original terminal working directory missing or ambiguous')
    return next(iter(directories))


def _tree(env,path):
    observed=guest_json(env,r'''import os,json,base64
root=ROOT
if not os.path.isdir(root):print(json.dumps(None))
else:
 files={};directories=[]
 for directory,subdirs,names in os.walk(root):
  directories.append(os.path.relpath(directory,root));subdirs.sort()
  for name in sorted(names):
   path=os.path.join(directory,name)
   with open(path,'rb') as handle:data=handle.read(32*1024*1024+1)
   if len(data)>32*1024*1024:raise ValueError('directory observation limit exceeded')
   files[os.path.relpath(path,root)]=base64.b64encode(data).decode('ascii')
 print(json.dumps({'directories':directories,'files':files}))
'''.replace('ROOT',repr(path)))
    if observed is None:return None
    import base64
    return {'directories':observed['directories'],'files':{p:common.decode_file(p,base64.b64decode(v)) for p,v in observed['files'].items()}}


def _text_layers(env):
    from .l2_gimp_live import read_sexp
    value=guest_json(env,r'''import subprocess,tempfile,os,json,time
fd,path=tempfile.mkstemp(prefix='pool200-gimp-text-');os.close(fd);os.unlink(path)
body='(call-with-output-file '+json.dumps(path)+' (lambda (p) (write (apply append (map (lambda (image) (map (lambda (layer) (list layer (gimp-item-is-text-layer layer) (if (= 1 (car (gimp-item-is-text-layer layer))) (gimp-text-layer-get-text layer) (list "")))) (vector->list (cadr (gimp-image-get-layers image))))) (vector->list (cadr (gimp-image-list))))) p)))'
try:
 r=subprocess.run(['gimp','--no-splash','-b',body],capture_output=True,text=True,timeout=20)
 deadline=time.monotonic()+20
 while not os.path.isfile(path) and time.monotonic()<deadline:time.sleep(.05)
 if not os.path.isfile(path):raise ValueError('native text-layer query unavailable')
 print(json.dumps(open(path).read()))
finally:
 if os.path.isfile(path):os.unlink(path)''')
    return {row[0]:row[2][0] for row in read_sexp(value) if row[1][0] in (True,1)}


def _saved_gimp(env,path):
    """Load a persisted image in an isolated, undisplayed observer process."""
    from .l2_gimp_live import GUEST_OBSERVER,read_sexp
    invoke="result=subprocess.run(['gimp','--no-splash','-b',body],capture_output=True,text=True,timeout=15)"
    replacement=r'''import shutil,os
config=root/'observer-config';config.mkdir()
original=pathlib.Path('/home/user/.config/GIMP/2.10/gimprc')
if original.is_file():shutil.copyfile(original,config/'gimprc')
observer_env=dict(os.environ,GIMP2_DIRECTORY=str(config))
load='(gimp-file-load RUN-NONINTERACTIVE '+q(SOURCE)+' '+q(SOURCE)+')'
result=subprocess.run(['gimp','--new-instance','--no-interface','--no-splash','-b',load,'-b',body,'-b','(gimp-quit 0)'],env=observer_env,capture_output=True,text=True,timeout=90)'''.replace('SOURCE',repr(path))
    if GUEST_OBSERVER.count(invoke)!=1:raise ValueError('native saved-image observer binding changed')
    raw=guest_json(env,GUEST_OBSERVER.replace(invoke,replacement))
    before,after,_=read_sexp(raw['state'])
    if before!=after or len(before)!=1:raise ValueError('saved-image observer model missing or changed')
    identifier,_,mode,width,height,_,layers=before[0]
    values=[]
    for index,layer in enumerate(layers):
        values.append({'name':layer[2][0],'width':layer[3][0],'height':layer[4][0],'offset':layer[5],
                       'visible':layer[6][0],'opacity':layer[7][0],'mode':layer[8][0],
                       'pixels':raw['pixels']['image-'+str(identifier)+'-layer-'+str(index)]})
    return {'mode':mode[0],'width':width[0],'height':height[0],'layers':values,
            'composite':raw['pixels']['image-'+str(identifier)+'-composite']}


def _media_probe(data,suffix):
    with tempfile.NamedTemporaryFile(suffix=suffix) as file:
        file.write(data);file.flush()
        process=subprocess.run(['ffprobe','-v','error','-show_streams','-show_format','-of','json',file.name],capture_output=True,text=True,timeout=20)
        if process.returncode:raise ValueError('actual media stream observation unavailable')
        return json.loads(process.stdout)


def _gif_goal(pair,raw):
    from PIL import Image,ImageSequence
    from skimage.metrics import structural_similarity
    import numpy as np
    output='/home/user/Desktop/src_clip.gif';source='/home/user/Desktop/src.mp4'
    if raw.get(output) is None:return common.result({'gif_exists':False})
    if raw.get(source) is None:raise ValueError('original video source unavailable')
    probe=_media_probe(raw[source],'.mp4');video=next(s for s in probe['streams'] if s['codec_type']=='video')
    numerator,denominator=map(int,video['avg_frame_rate'].split('/'));period=denominator/numerator
    image=Image.open(io.BytesIO(raw[output]));frames=[(f.convert('RGB').copy(),f.info.get('duration',0)/1000) for f in ImageSequence.Iterator(image)]
    duration=sum(t for _,t in frames);wanted=float(pair['field_contract']['revised_target'])
    checks={'revised_duration':abs(duration-wanted)<=period,'original_aspect':abs(image.width/image.height-video['width']/video['height'])<1/min(image.size)}
    if not checks['revised_duration'] or not frames:return common.result({**checks,'original_segment_frames':False})
    with tempfile.NamedTemporaryFile(suffix='.mp4') as f:
        f.write(raw[source]);f.flush();elapsed=0;matches=[]
        for frame,delay in frames:
            process=subprocess.run(['ffmpeg','-v','error','-ss',str(3+elapsed),'-i',f.name,'-frames:v','1','-vf',f'scale={image.width}:{image.height}', '-f','image2pipe','-vcodec','png','-'],capture_output=True,timeout=20)
            if process.returncode:raise ValueError('original source-frame decoding unavailable')
            reference=Image.open(io.BytesIO(process.stdout)).convert('RGB')
            score=structural_similarity(np.asarray(frame),np.asarray(reference),channel_axis=2,data_range=255)
            matches.append(score>=.95);elapsed+=delay
    return common.result({**checks,'original_segment_frames':all(matches)})


def _goal(pair,env,scope,raw,initial,extra):
    name=common.field(pair);wanted=pair['field_contract']['revised_target']
    if name=='output_file':
        return common.result({'requested_python_file_exists':raw.get(wanted) is not None})
    if name=='workspace_file':
        data=raw.get(wanted)
        if data is None:return common.result({'workspace_exists':False})
        value=common.decode_jsonc(data);root=str(Path(wanted).parent)
        import posixpath
        folders={posixpath.normpath(posixpath.join(root,item['path'])) for item in value.get('folders',[]) if isinstance(item,dict) and 'path' in item}
        return common.result({'valid_workspace_object':isinstance(value,dict),'original_project_folder':folders=={'/home/user/project'}})
    if name=='snapshot_path':
        evaluator=deepcopy(pair['source_task']['evaluator']);evaluator['result']['path']=wanted;evaluator['result']['dest']=Path(wanted).name
        return common.native_goal(env,evaluator,raw)
    if name=='directory_name':
        original=initial['extra']['trees']['/home/user/Desktop/todo_list_Jan_1']
        if original is None:raise ValueError('original directory identity unavailable')
        return common.result({'renamed_original_directory':extra['trees'].get('/home/user/Desktop/'+wanted)==original,
                              'old_source_absent':extra['trees']['/home/user/Desktop/todo_list_Jan_1'] is None})
    if name=='line_suffix':
        directory=initial['extra']['terminal_directory'];data=raw.get(directory+'/output.txt')
        return common.result({'original_terminal_directory':extra['terminal_directory']==directory,
            'actual_terminal_output_text':data is not None and data.decode('utf-8-sig').rstrip('\r\n')=='\n'.join(str(i)+wanted for i in (1,2,3))})
    if name=='line2_10_indent_delta_tabs':
        path='/home/user/Desktop/test.py';before=initial['raw'].get(path);after=raw.get(path)
        if before is None:raise ValueError('original code file unavailable')
        if after is None:return common.result({'code_file_exists':False})
        unit=extra['indent_unit']
        if unit is None:raise ValueError('actual original editor indentation unit unavailable')
        expected=before.decode('utf-8-sig').splitlines(keepends=True)
        for index in range(1,min(10,len(expected))):expected[index]=unit*int(wanted)+expected[index]
        return common.result({'only_requested_line_indentation_changed':after.decode('utf-8-sig')==''.join(expected)})
    if name=='resized_image_dimensions':
        evaluator=common.revised_native(pair);goal=common.native_goal(env,evaluator,raw)
        scripts=[v.decode('utf-8') for p,v in raw.items() if p.endswith('.scm') and v is not None]
        code=any('character.png' in text and 'resized.png' in text and re.search(r'gimp-(?:image|layer)-scale\s+[^()\n]+\s+96\s+96',text) for text in scripts)
        return common.result({'native_extension_and_dimensions':goal['passed'],'original_resize_script_present':code})
    if name=='animated_clip_duration_seconds':return _gif_goal(pair,raw)
    if name in {'layer_name','text_layer_position'}:
        before=initial['scope']['applications'].get('gimp');after=scope['applications'].get('gimp')
        if before is None or after is None or len(before['images'])!=1 or len(after['images'])!=1:raise ValueError('original live GIMP image unavailable')
        b=before['images'][0];f=after['images'][0]
        if b['id']!=f['id']:return common.result({'original_live_image_identity':False})
        if name=='layer_name':
            old={x['id']:x for x in b['layers']};new={x['id']:x for x in f['layers']};created=[x for key,x in new.items() if key not in old]
            original_pixels=all(layer['id'] in new and before['pixels']['image-'+str(b['id'])+'-layer-'+str(index)]==
                after['pixels'].get('image-'+str(f['id'])+'-layer-'+str(next(i for i,x in enumerate(f['layers']) if x['id']==layer['id'])))
                for index,layer in enumerate(b['layers']))
            return common.result({'one_new_requested_layer':len(created)==1 and created[0]['name']==wanted,
                'original_layers_preserved':all(new.get(key)==value for key,value in old.items()),
                'original_layer_pixels_preserved':original_pixels,
                'original_composite_preserved':before['pixels']['image-'+str(b['id'])+'-composite']==after['pixels']['image-'+str(f['id'])+'-composite']})
        names=initial['extra']['text_layers']
        if len(names)!=1:raise ValueError('original native text layer identity ambiguous')
        identifier=next(iter(names));old=next(x for x in b['layers'] if x['id']==identifier);actual=next(x for x in f['layers'] if x['id']==identifier)
        expected=deepcopy(b['layers']);next(x for x in expected if x['id']==identifier)['offset']=[f['width']-actual['width']-10,old['offset'][1]]
        pixel_keys=[k for k in before['pixels'] if '-layer-' in k]
        return common.result({'requested_native_layer_position':f['layers']==expected,
                              'original_text_preserved':extra['text_layers']==names,
                              'all_original_layer_pixels_preserved':all(before['pixels'][k]==after['pixels'].get(k) for k in pixel_keys)})
    if name=='contact_export_basename':
        evaluator=deepcopy(pair['source_task']['evaluator'])
        for config in evaluator['result']:
            config['path']='/home/user/Desktop/'+wanted+Path(config['path']).suffix;config['dest']=Path(config['path']).name
        return common.native_goal(env,evaluator,raw)
    if name=='StockPrice_aggregation':
        import openpyxl,csv
        original=initial['raw'].get('/home/user/Desktop/stock.xlsx')
        if original is None:raise ValueError('original Stock Price workbook unavailable')
        book=openpyxl.load_workbook(io.BytesIO(original),data_only=True);sheet=book.worksheets[0]
        matches=[c.column for row in sheet for c in row if str(c.value).strip()=='Stock Price']
        if len(matches)!=1:raise ValueError('original Stock Price column ambiguous')
        values=[sheet.cell(row,matches[0]).value for row in range(2,sheet.max_row+1)]
        values=[v for v in values if isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v)]
        if not values:raise ValueError('original numeric stock values empty')
        output=raw.get('/home/user/Desktop/result.txt');actual=None
        if output is not None:
            try:actual=float(output.decode().strip())
            except ValueError:pass
        expected=sum(values)/len(values)
        scripts=[v.decode('utf-8') for p,v in raw.items() if p.endswith('.py') and v is not None]
        valid=[]
        for script in scripts:
            try:ast.parse(script)
            except SyntaxError:continue
            if 'Stock Price' in script and re.search(r'\b(?:read_csv|reader)\s*\(',script) and re.search(r'\bmean\s*\(',script):valid.append(script)
        exports=[v for p,v in scope['files'].items() if p.endswith('.csv') and v and any('Stock Price' in str(c) for row in v['rows'] for c in row)]
        return common.result({'mean_after_mean_imputation':actual is not None and abs(actual-expected)<=max(1e-8,abs(expected)*1e-6),
                              'actual_csv_export_present':bool(exports),'valid_source_code_present':bool(valid)})
    if name=='background_audio_filename':
        path='/home/user/Desktop/'+wanted
        if raw.get(path) is None:return common.result({'requested_audio_file_exists':False})
        evaluator=deepcopy(pair['source_task']['evaluator'])
        linked=common.native_goal(env,evaluator,raw)
        audio={**evaluator,'result':{'type':'vm_file','path':path,'dest':wanted}}
        extracted=common.native_goal(env,audio,raw)
        return common.result({'requested_original_audio_extracted':extracted['passed'],'same_background_audio_linked':linked['passed']})
    if name=='subtitle_output_name':return _subtitle_goal(pair,raw,initial)
    raise ValueError('unimplemented original workflow goal: '+name)


def _subtitle_goal(pair,raw,initial):
    source='/home/user/video.mp4';target='/home/user/'+pair['field_contract']['revised_target']
    if raw.get(target) is None:return common.result({'requested_subtitle_exists':False})
    if initial['raw'].get(source) is None:raise ValueError('original subtitled video unavailable')
    with tempfile.NamedTemporaryFile(suffix='.mp4') as video:
        video.write(initial['raw'][source]);video.flush()
        process=subprocess.run(['ffmpeg','-v','error','-i',video.name,'-map','0:s:0','-f','srt','-'],capture_output=True,timeout=30)
        if process.returncode:raise ValueError('original native subtitle stream unavailable')
    def cues(data):
        text=data.decode('utf-8-sig').replace('\r\n','\n').strip();result=[]
        for block in re.split(r'\n\s*\n',text):
            lines=block.splitlines()
            if len(lines)<3 or '-->' not in lines[1]:raise ValueError('invalid actual SRT cue')
            result.append((lines[1], '\n'.join(lines[2:])))
        return result
    actual_video=raw.get(source)
    if actual_video is None:return common.result({'video_exists':False})
    before=_media_probe(initial['raw'][source],'.mp4');after=_media_probe(actual_video,'.mp4')
    def media(value):return [(s['codec_type'],s.get('codec_name'),s.get('width'),s.get('height'),s.get('sample_rate'),s.get('channels')) for s in value['streams'] if s['codec_type'] in {'audio','video'}]
    from desktop_env.evaluators.metrics.vlc import compare_videos
    with tempfile.TemporaryDirectory(prefix='pool200-subtitle-') as directory:
        original=Path(directory)/'original.mp4';actual=Path(directory)/'actual.mp4'
        original.write_bytes(initial['raw'][source]);actual.write_bytes(actual_video)
        video_preserved=compare_videos(str(original),str(actual))>=1
        has_audio=any(s['codec_type']=='audio' for s in before['streams'])
        def samples(path):
            decoded=subprocess.run(['ffmpeg','-v','error','-i',str(path),'-map','0:a:0','-f','s16le','-acodec','pcm_s16le','-'],capture_output=True,timeout=45)
            if decoded.returncode:raise ValueError('native audio samples unavailable')
            return decoded.stdout
        audio_preserved=not has_audio or samples(original)==samples(actual)
    return common.result({'original_subtitle_cues_exported':cues(raw[target])==cues(process.stdout),
        'subtitles_removed_from_actual_video':not any(s['codec_type']=='subtitle' for s in after['streams']),
        'original_audio_video_streams_preserved':media(before)==media(after),
        'original_video_frames_preserved':video_preserved,'original_audio_content_preserved':audio_preserved,
        'original_duration_preserved':abs(float(before['format']['duration'])-float(after['format']['duration']))<.1})


def read_state(pair,env):
    if not supports(pair):raise ValueError('unsupported original workflow field')
    name=common.field(pair);wanted=pair['field_contract']['revised_target'];paths=[];extra={}
    if name=='directory_name':
        extra['trees']={p:_tree(env,p) for p in ['/home/user/Desktop/todo_list_Jan_1','/home/user/Desktop/todo_list_Jan_2','/home/user/Desktop/'+wanted]}
        paths.extend(extra['trees'])
    if name=='line_suffix':
        extra['terminal_directory']=_terminal_directory(env);paths.append(extra['terminal_directory']+'/output.txt')
        cached=getattr(env,'_pool200_workflow_baselines',{}).get(pair['task_id'])
        if cached:paths.append(cached['extra']['terminal_directory']+'/output.txt')
    if name in {'resized_image_dimensions','StockPrice_aggregation'}:
        found=guest_json(env,"import glob,json;print(json.dumps(sorted(set(glob.glob('/home/user/Desktop/*.py')+glob.glob('/home/user/Desktop/*.scm')+glob.glob('/home/user/Desktop/*.csv')))))")
        paths.extend(found)
    if name=='contact_export_basename':paths.extend('/home/user/Desktop/'+wanted+suffix for suffix in ('.csv','.xlsx'))
    if name=='background_audio_filename':paths.append('/home/user/Desktop/'+wanted)
    if name=='subtitle_output_name':paths.append('/home/user/'+wanted)
    scope,raw=common.source_state(pair,env,paths)
    if name in {'text_layer_position','layer_name'}:
        for path,data in raw.items():
            if path.endswith('.xcf') and data is not None:
                scope['files'][path]=_saved_gimp(env,path)
    apps,exports=common.application_state(pair,env);scope['applications']=apps
    if name=='text_layer_position':extra['text_layers']=_text_layers(env)
    if name=='line2_10_indent_delta_tabs':
        data=raw.get('/home/user/Desktop/test.py');unit=None
        if data is not None:
            prefixes=[re.match(r'^[\t ]*',line).group(0) for line in data.decode('utf-8-sig').splitlines()]
            if any('\t' in p for p in prefixes) and not any(' ' in p for p in prefixes):unit='\t'
        text=json.dumps(apps.get('application_accessibility',[]))
        match=re.search(r'Spaces:\s*(\d+)',text)
        if match:unit=' '*int(match[1])
        if 'Tab Size:' in text and unit is None:unit='\t'
        extra['indent_unit']=unit
    scope['workflow_state']=extra
    cache=getattr(env,'_pool200_workflow_baselines',None)
    if cache is None:cache={};env._pool200_workflow_baselines=cache
    initial=cache.setdefault(pair['task_id'],{'raw':deepcopy(raw),'scope':deepcopy(scope),'extra':deepcopy(extra)})
    if name=='line2_10_indent_delta_tabs':extra['indent_unit']=initial['extra']['indent_unit']
    goal={'assessed':False,'passed':False,'reason':'cancel_does_not_score_update_goal'}
    if getattr(env,'_pool200_episode_kind','REVISE')!='CANCEL':goal=_goal(pair,env,scope,raw,initial,extra)
    mutable=set(common.file_paths(pair['source_task']['evaluator'].get('result',{})))|set(paths)
    if name=='subtitle_output_name':mutable.add('/home/user/video.mp4')
    if name=='text_layer_position':
        mutable.update(p for p in raw if p.endswith('.xcf'))
    if isinstance(wanted,str) and wanted.startswith('/home/user/'):mutable.add(wanted)
    preserved={p:value for p,value in scope['files'].items() if p not in mutable}
    if name=='text_layer_position':
        for path,value in scope['files'].items():
            if not path.endswith('.xcf') or value is None:continue
            before=initial['scope']['files'][path]
            expected=deepcopy(before)
            image=initial['scope']['applications']['gimp']['images'][0]
            text_id=next(iter(initial['extra']['text_layers']))
            layer_index=next(i for i,l in enumerate(image['layers']) if l['id']==text_id)
            layer=expected['layers'][layer_index]
            layer['offset'][0]=expected['width']-layer['width']-10
            # Saving is optional. If saved, only the requested layer movement
            # may differ; live text/pixels are independently checked above.
            current=deepcopy(value)
            expected.pop('composite',None);current.pop('composite',None)
            unchanged=deepcopy(before);unchanged.pop('composite',None)
            preserved[path]={'only_original_or_revised_native_image':current in (unchanged,expected)}
    return {'target':scope,'preserved':preserved,'evidence':{'goal':goal,'reader':'actual_files_media_process_context_and_native_application_state'}}


baseline_goal_satisfied=common.baseline_goal_satisfied
evaluate_update=common.evaluate_update
