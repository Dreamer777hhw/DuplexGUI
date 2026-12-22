"""Observed code, CSV and sysstat workflows for the new-100 cohort.

Source behavior is tested only by the explicit UPDATE hook. Readers never run
fixture code, fabricate terminal execution, or infer provenance from history.
"""
from __future__ import annotations

import ast
import base64
import csv
from copy import deepcopy
import io
import json
import math
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

SUPPORTED_FIELDS={'algorithm_output_path','calculator_output_path','merged_csv_output_path','sar_sampling.duration_seconds'}
SORT_CASES=[[],[1],[2,1],[3,-1,3,0],[0,0,0],list(range(20,-1,-1)),[-4,-8,-1]]


def _field(pair):return pair.get('field_contract',{}).get('target',{}).get('field')
def supports(pair):return _field(pair) in SUPPORTED_FIELDS


def _guest(env,code):
    result=env.controller.execute_python_command(code)
    if not result or result.get('returncode',0):raise ValueError('workflow native probe failed: '+str((result or {}).get('error',''))[-1000:])
    try:return json.loads(result['output'])
    except (ValueError,KeyError) as exc:raise ValueError('workflow native probe returned unreadable JSON') from exc


def _cached_gold(pair,env=None):
    expected=pair['source_task']['evaluator'].get('expected',[])
    if isinstance(expected,dict):expected=[expected]
    files=[];metadata=[]
    root=None
    for parent in Path(__file__).resolve().parents:
        candidate=parent/'vendor'/'OSWorld'/'cache'
        if candidate.is_dir():root=candidate;break
    for item in expected:
        if not isinstance(item,dict) or item.get('type')!='cloud_file':continue
        urls=item.get('path',[]);names=item.get('dest',[])
        if isinstance(urls,str):urls=[urls]
        if isinstance(names,str):names=[names]
        for index,url in enumerate(urls):
            name=names[index] if index<len(names) else url.split('/')[-1]
            if env is not None:
                from .l2_new100_office import _materialized_reference
                configured=deepcopy(pair)
                configured['source_task']['evaluator']['expected']={**item,'path':url,'dest':name}
                path=_materialized_reference(configured,env)
                files.append(path.read_text(encoding='utf-8-sig'))
                metadata.append(deepcopy(getattr(env,'_new100_office_reference_provenance',{}).get(pair['task_id'])))
            elif root is not None:
                for path in (root/pair['task_id']/name,root/pair['task_id']/url.split('/')[-1]):
                    if path.is_file():files.append(path.read_text(encoding='utf-8-sig'));break
    if env is not None:
        registry=getattr(env,'_new100_workflow_gold_provenance',None)
        if registry is None:registry={};setattr(env,'_new100_workflow_gold_provenance',registry)
        registry[pair['task_id']]=metadata
    return files


def _read_text(env,path,*,preserve_utf8_bom=False):
    encoding='utf-8' if preserve_utf8_bom else 'utf-8-sig'
    return _guest(env,'import os,json\npath='+repr(path)+'\nif not os.path.isfile(path):print(json.dumps(None))\nelse:\n with open(path,encoding='+repr(encoding)+') as f:print(json.dumps(f.read()))')


def _read_sources(pair,env):
    filename='bubbleSort.py' if _field(pair)=='algorithm_output_path' else 'calculator.py'
    return _guest(env,"import os,json\nroot='/home/user/Desktop';files={}\nfor folder,dirs,names in os.walk(root):\n if os.path.relpath(folder,root).count(os.sep)>2:dirs[:]=[];continue\n if "+repr(filename)+" in names:\n  path=os.path.join(folder,"+repr(filename)+");files[path]=open(path,encoding='utf-8-sig').read()\nif len(files)!=1:raise ValueError('original source missing or ambiguous')\nprint(json.dumps(files))")


def _input_files(pair,env,excluded=()):
    paths=[]
    for step in pair['source_task'].get('config',[]):
        if step['type']=='download':
            paths.extend(item['path'] for item in step['parameters']['files'] if not item['path'].endswith('.zip') and item['path'] not in excluded)
    files={}
    for path in paths:
        data=env.controller.get_file(path)
        if data is None:raise ValueError('original workflow input missing: '+path)
        files[path]=base64.b64encode(data).decode('ascii')
    return files


# The /tmp observer records only relevant actual processes. The observed task
# must itself create the report/CSV; the observer never executes these commands.
MONITOR_CODE=r'''
import os,sys,json,time,re
root,kind=sys.argv[1:3];records={};deadline=time.monotonic()+1800
while time.monotonic()<deadline and not os.path.exists(root+'/stop'):
 now=time.monotonic();wall=time.time()
 for name in os.listdir('/proc'):
  if not name.isdigit():continue
  try:
   raw=open('/proc/'+name+'/stat').read();tail=raw[raw.rindex(')')+2:].split();start=tail[19]
   argv=[x.decode('utf-8','replace') for x in open('/proc/'+name+'/cmdline','rb').read().split(b'\0') if x]
   if not argv:continue
   exe=os.readlink('/proc/'+name+'/exe');base=os.path.basename(exe)
   wanted=(base.startswith('sar') or base=='sadc') if kind=='sar' else (base.startswith(('soffice','libreoffice')) or any('merged.csv' in a or 'output.csv' in a or ('file1.xlsx' in a and 'file2.ods' in a) for a in argv))
   # Do not confuse this observer, a shell that merely contains its source code,
   # or the controller process with execution of an actual task command.
   if not wanted or name==str(os.getpid()) or (base.startswith('python') and any('MONITOR_CODE' in a or "os.listdir('/proc')" in a for a in argv)):continue
   stdout=os.readlink('/proc/'+name+'/fd/1');key=name+':'+start+':'+exe+':'+repr(argv)
   record=records.setdefault(key,{'pid':int(name),'start_ticks':int(start),'exe':exe,'argv':argv,'ppid':int(tail[1]),'tty_nr':int(tail[4]),'stdout':stdout,'first_monotonic':now,'first_wall':wall})
   record['last_monotonic']=now;record['last_wall']=wall
   record['cwd']=os.readlink('/proc/'+name+'/cwd')
   observed=record.setdefault('file_descriptors',{})
   for fd in os.listdir('/proc/'+name+'/fd'):
    try:
     target=os.readlink('/proc/'+name+'/fd/'+fd)
     if not target.endswith(('.xlsx','.ods','.csv','.doc','.docx','.pdf','System_Resources_Report.txt')):continue
     info=dict(line.split(':',1) for line in open('/proc/'+name+'/fdinfo/'+fd).read().splitlines() if ':' in line)
     flags=int(info.get('flags','0').strip(),8)&3;position=int(info.get('pos','0').strip());stat=os.stat('/proc/'+name+'/fd/'+fd)
     key=target+':'+str(flags)+':'+str(stat.st_ino)
     previous=observed.get(key,{})
     observed[key]={'path':target,'access_mode':flags,'max_observed_position':max(position,previous.get('max_observed_position',0)),'max_observed_size':max(stat.st_size,previous.get('max_observed_size',0)),'device':stat.st_dev,'inode':stat.st_ino}
    except (OSError,ValueError,PermissionError):continue
  except (OSError,ValueError,IndexError,PermissionError):continue
 for record in records.values():
  if 'exit_observed_monotonic' not in record and not os.path.exists('/proc/'+str(record['pid'])):
   record['exit_observed_monotonic']=now;record['exit_observed_wall']=wall
 temporary=root+'/processes.tmp'
 with open(temporary,'w') as handle:json.dump(list(records.values()),handle)
 os.replace(temporary,root+'/processes.json')
 time.sleep(.05)
'''


def _start_observer(pair,env):
    registry=getattr(env,'_new100_workflow_observers',None)
    if registry is None:registry={};setattr(env,'_new100_workflow_observers',registry)
    if pair['task_id'] in registry:return registry[pair['task_id']]
    kind='sar' if _field(pair)=='sar_sampling.duration_seconds' else 'csv'
    code=('import tempfile,subprocess,json,os\nroot=tempfile.mkdtemp(prefix="duplex-workflow-observer-")\n'
          'with open(root+"/processes.json","w") as f:json.dump([],f)\n'
          'process=subprocess.Popen(["/usr/bin/python3","-c",'+repr(MONITOR_CODE)+',root,'+repr(kind)+'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)\n'
          'print(json.dumps({"root":root,"pid":process.pid}))')
    registry[pair['task_id']]=_guest(env,code)
    return registry[pair['task_id']]


def sample_execution_state(pair,env):
    binding=_start_observer(pair,env)
    return _guest(env,'import json\nprint(open('+repr(binding['root']+'/processes.json')+').read())')


def stop_execution_observer(pair,env):
    binding=getattr(env,'_new100_workflow_observers',{}).get(pair['task_id'])
    if binding is not None:
        _guest(env,'import json\nopen('+repr(binding['root']+'/stop')+',"w").close()\nprint(json.dumps(True))')


def _office_window_inventory(env):
    # Pending imports have no UNO document yet, but are real task effects.
    # Bind each actual top-level window to the installed Office executable.
    result=_guest(env,r'''
import os,json,subprocess
rows=[]
for line in subprocess.check_output(['wmctrl','-lpx'],text=True).splitlines():
 parts=line.split(None,5)
 if len(parts)<4:raise ValueError('native window inventory unreadable')
 if not any(name in parts[3].casefold() for name in ('libreoffice','soffice')):continue
 if len(parts)<5:raise ValueError('native Office window identity incomplete')
 pid=int(parts[2])
 if pid<=0:raise ValueError('native Office window PID unavailable')
 rows.append({'window_id':parts[0].lower(),'pid':pid,'exe':os.readlink('/proc/'+str(pid)+'/exe'),'class':parts[3],'title':parts[5] if len(parts)>5 else ''})
print(json.dumps(sorted(rows,key=lambda row:row['window_id'])))
''')
    if not isinstance(result,list):raise ValueError('native Office window inventory unavailable')
    for row in result:
        if not _native_office_executable(row['exe']):
            raise ValueError('native Office window executable identity unavailable')
    return result


def _calc_live_uri(env):
    # Existing UNO getter setup starts only the listener; it does not save the
    # task model. No readonly import is needed to inspect the real active URI.
    from .l2_new100_office import _native
    windows=_office_window_inventory(env)
    observed=_native(env,'/home/user/Desktop/merged.csv',[],None,live_calc_documents=True)
    documents=observed.get('live_calc_documents')
    if not isinstance(documents,list):
        raise ValueError('complete native live Calc document inventory unavailable')
    program=r'''
import uno,json,os,subprocess,re
local=uno.getComponentContext();resolver=local.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',local)
ctx=resolver.resolve('uno:socket,host=127.0.0.1,port=2002;urp;StarOffice.ComponentContext')
desktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx)
current=desktop.getCurrentComponent();frame=desktop.getActiveFrame()
controller=frame.getController() if frame is not None else None
model=controller.getModel() if controller is not None else None
def uid(value):return str(getattr(value,'RuntimeUID','')) if value is not None else None
actual_uid=uid(current);frame_uid=uid(model);expected_uid=EXPECTED_UID
active=False
if expected_uid is not None and actual_uid==frame_uid==expected_uid:
 if not current.supportsService('com.sun.star.sheet.SpreadsheetDocument'):raise ValueError('current native document is not Calc')
 raw=subprocess.check_output(['xprop','-root','_NET_ACTIVE_WINDOW'],text=True)
 windows=re.findall(r'0x[0-9a-fA-F]+',raw)
 if len(windows)!=1 or not int(windows[0],16):raise ValueError('actual native foreground window unavailable')
 klass=subprocess.check_output(['xprop','-id',windows[0],'WM_CLASS'],text=True)
 handle=frame.getContainerWindow().getWindowHandle(uno.ByteSequence(b''),6)
 # The actual Linux UNO peer returns SystemDependentXWindow rather than
 # an integer; retain its exact native WindowHandle and XID comparison.
 if not isinstance(handle,int):handle=getattr(handle,'WindowHandle',None)
 if not isinstance(handle,int) or not handle:raise ValueError('actual Calc frame native XWindow handle unavailable')
 active=(handle==int(windows[0],16) and 'libreoffice-calc' in klass.casefold())
print(json.dumps({'active_native_calc':active}),flush=True)
os._exit(0)
'''.replace('EXPECTED_UID',repr(observed.get('uid')))
    active=_guest(env,'import subprocess\nr=subprocess.run(["/usr/bin/python3","-c",'+repr(program)+'],capture_output=True,text=True,timeout=20)\nif r.returncode:raise ValueError(r.stderr[-1500:])\nprint(r.stdout)')
    if windows!=_office_window_inventory(env):
        raise ValueError('native Office windows changed during observation')
    # The original output, renamed outputs and unsaved Calc models remain
    # observable after their files are removed. Their native identities and
    # complete typed contents belong to CANCEL restoration scope.
    return {'uri':observed['location'],'model':observed['live'],
            'live_documents':documents,'native_office_windows':windows,**active}


def read_state(pair,env):
    field=_field(pair)
    if not supports(pair):raise NotImplementedError('unsupported workflow field: '+str(field))
    c=pair['field_contract'];target={};preserved={};evidence={}
    if field in {'algorithm_output_path','calculator_output_path'}:
        target['sources']=_read_sources(pair,env)
        target['live_source_buffers']=_live_code_buffers(env,target['sources'])
        for path in (c['original_target'],c['revised_target']):target[path]=_read_text(env,path)
        preserved['original_inputs']=_input_files(pair,env)
        preserved['original_live_documents']=_tutorial_documents(pair,env)
        evidence['native_text_gold']=_cached_gold(pair,env)
    elif field=='merged_csv_output_path':
        evidence['processes']=sample_execution_state(pair,env)
        target['active_task_processes']=_active_processes(env,evidence['processes'],'csv')
        inputs=_input_files(pair,env);preserved['original_inputs']=inputs
        target['raw_csv_text']={}
        for path in (c['original_target'],c['revised_target']):
            # The native CSV comparator tries UTF-8 before UTF-8-SIG. A BOM
            # is therefore an actual header character, not an ignorable mark.
            data=_read_text(env,path,preserve_utf8_bom=True);target[path]=None if data is None else list(csv.reader(io.StringIO(data)));target['raw_csv_text'][path]=data
        target['calc']=_calc_live_uri(env)
        columns=[decode_column(base64.b64decode(inputs['/home/user/Desktop/'+name]),name) for name in ('file1.xlsx','file2.ods')]
        evidence['source_columns']=columns
        evidence['native_csv_gold']=[list(csv.reader(io.StringIO(text))) for text in _cached_gold(pair,env)]
        evidence['native_csv_gold_text']=_cached_gold(pair,env)
    else:
        target['report']=_read_text(env,'/home/user/Desktop/System_Resources_Report.txt')
        evidence['processes']=sample_execution_state(pair,env)
        target['active_task_processes']=_active_processes(env,evidence['processes'],'sar')
    evidence['native_reference_provenance']=deepcopy(getattr(env,'_new100_workflow_gold_provenance',{}).get(pair['task_id']))
    evidence['update_probe']=deepcopy(getattr(env,'_new100_behavior_evidence',{}).get(pair['task_id']))
    return {'target':target,'preserved':preserved,'evidence':evidence}


def decode_column(data,name):
    archive=ZipFile(io.BytesIO(data))
    if name.endswith('.xlsx'):
        ns={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'};shared=[]
        if 'xl/sharedStrings.xml' in archive.namelist():
            shared=[''.join(n.itertext()) for n in ET.fromstring(archive.read('xl/sharedStrings.xml'))]
        root=ET.fromstring(archive.read('xl/worksheets/sheet1.xml'));out=[]
        for row in root.findall('s:sheetData/s:row',ns):
            index=int(row.attrib['r'])-1
            if index>100000:raise ValueError('native column limit exceeded')
            while len(out)<=index:out.append('')
            cells=[c for c in row.findall('s:c',ns) if re.fullmatch('A[0-9]+',c.attrib.get('r',''))]
            if len(cells)>1:raise ValueError('ambiguous source column cell')
            if cells:
                cell=cells[0];node=cell.find('s:v',ns);value='' if node is None else node.text or ''
                if cell.attrib.get('t')=='s':value=shared[int(value)]
                elif cell.attrib.get('t')=='inlineStr':value=''.join(cell.find('s:is',ns).itertext())
                elif cell.find('s:f',ns) is not None:raise NotImplementedError('computed source column needs native display getter')
                out[index]=value
        return out
    ns={'t':'urn:oasis:names:tc:opendocument:xmlns:table:1.0','x':'urn:oasis:names:tc:opendocument:xmlns:text:1.0'}
    root=ET.fromstring(archive.read('content.xml'));tables=root.findall('.//t:table',ns)
    if len(tables)!=1:raise ValueError('native source ODS must have exactly one sheet')
    out=[]
    for row in tables[0].findall('t:table-row',ns):
        cells=row.findall('t:table-cell',ns);value=''
        if cells:value='\n'.join(''.join(p.itertext()) for p in cells[0].findall('x:p',ns))
        repeat=int(row.attrib.get('{'+ns['t']+'}number-rows-repeated','1'))
        if repeat+len(out)>100000:
            if value:raise ValueError('native repeated ODS column exceeds limit')
            continue
        out.extend([value]*repeat)
    while out and out[-1]=='':out.pop()
    return out


def _sort_analysis(source,function):
    tree=ast.parse(source);functions=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name==function]
    if len(functions)!=1:raise ValueError('original sorting function missing or ambiguous')
    allowed_calls={'range','len','print','int','str','list','enumerate','zip','min','max','sum',function}
    # The actual native bubbleSort driver uses this standard read-only guard.
    # Permit only its Load node, never arbitrary dunder access/assignment.
    main_guard_names=set()
    for statement in tree.body:
        condition=statement.test if isinstance(statement,ast.If) else None
        if (isinstance(condition,ast.Compare) and isinstance(condition.left,ast.Name)
                and condition.left.id=='__name__' and isinstance(condition.left.ctx,ast.Load)
                and len(condition.ops)==1 and isinstance(condition.ops[0],ast.Eq)
                and len(condition.comparators)==1 and isinstance(condition.comparators[0],ast.Constant)
                and condition.comparators[0].value=='__main__'):
            main_guard_names.add(id(condition.left))
    for node in ast.walk(tree):
        if isinstance(node,(ast.Import,ast.ImportFrom,ast.ClassDef,ast.AsyncFunctionDef,ast.With,ast.Try,ast.Raise,ast.Global,ast.Nonlocal,ast.Lambda,ast.Delete,ast.Yield,ast.Await)):
            raise ValueError('source behavior is outside isolated sorting probe scope')
        if isinstance(node,ast.Name) and node.id.startswith('__') and id(node) not in main_guard_names:raise ValueError('dunder names not allowed in sorting probe')
        if isinstance(node,ast.Attribute):
            if node.attr not in {'append','pop','insert','copy','reverse'}:raise ValueError('non-list attribute in sorting source')
        if isinstance(node,ast.Call):
            if isinstance(node.func,ast.Name) and node.func.id not in allowed_calls:raise ValueError('unapproved function in sorting source')
            if not isinstance(node.func,(ast.Name,ast.Attribute)):raise ValueError('dynamic callable in sorting source')
    fn=functions[0];loops=list(ast.walk(fn))
    structure=(sum(isinstance(n,(ast.For,ast.While)) for n in loops)>=2 if function=='bubbleSort'
               else any(isinstance(n,ast.For) for n in loops) and any(isinstance(n,ast.While) for n in loops))
    outside=ast.Module(body=[n for n in tree.body if n is not fn],type_ignores=[])
    return {'function_source':ast.unparse(fn),'outside_function_ast':ast.dump(outside,include_attributes=False),
            'algorithm_structure_valid':structure}


def update_behavior_probe(pair,env):
    """Explicit UPDATE hook: execute validated source copies, never fixtures."""
    field=_field(pair)
    if field not in {'algorithm_output_path','calculator_output_path'}:
        return {'kind':'native_process_observation','processes':sample_execution_state(pair,env)}
    sources=_read_sources(pair,env);path,source=next(iter(sources.items()))
    function='bubbleSort' if field=='algorithm_output_path' else 'insertionSort'
    try:analysis=_sort_analysis(source,function)
    except (SyntaxError,ValueError) as exc:return {'kind':'isolated_sort_source_execution','assessed':False,'reason':str(exc),'sources':sources}
    if not analysis['algorithm_structure_valid']:
        return {'kind':'isolated_sort_source_execution','assessed':True,'algorithm_structure_valid':False,
                'reason':'actual source lacks the requested sorting loops','sources':sources}
    # Both the actual script and extracted function have passed the AST gate.
    # A separate isolated subprocess executes each in an observer-owned cwd.
    harness=(analysis['function_source']+'\nimport json\nresults=[]\nfor initial in '+repr(SORT_CASES)+':\n values=list(initial);answer='+function+'(values)\n results.append({"input":initial,"mutated":values,"returned":answer})\nprint(json.dumps(results))')
    code=('import tempfile,subprocess,os,json,time,resource\n'
          'def limits():\n resource.setrlimit(resource.RLIMIT_AS,(268435456,268435456))\n resource.setrlimit(resource.RLIMIT_CPU,(3,3))\n resource.setrlimit(resource.RLIMIT_FSIZE,(1048576,1048576))\n resource.setrlimit(resource.RLIMIT_NOFILE,(64,64))\n'
          'with tempfile.TemporaryDirectory(prefix="duplex-sort-update-probe-") as directory:\n'
          ' source_path=os.path.join(directory,"source.py")\n'
          ' with open(source_path,"w",encoding="utf-8") as f:f.write('+repr(source)+')\n'
          ' def run(command,label):\n'
          '  stdout_path=os.path.join(directory,label+".stdout");stderr_path=os.path.join(directory,label+".stderr")\n'
          '  with open(stdout_path,"w") as stdout,open(stderr_path,"w") as stderr:\n'
          '   result=subprocess.run(command,cwd=directory,stdout=stdout,stderr=stderr,text=True,timeout=5,preexec_fn=limits)\n'
          '  return {"stdout":open(stdout_path).read(),"stderr":open(stderr_path).read(),"returncode":result.returncode}\n'
          ' start=time.monotonic()\n'
          ' script=run(["/usr/bin/python3","-I",source_path],"script")\n'
          ' functional=run(["/usr/bin/python3","-I","-c",'+repr(harness)+'],"functional")\n'
          ' print(json.dumps({"script_stdout":script["stdout"],"script_stderr":script["stderr"],"script_returncode":script["returncode"],"functional_stdout":functional["stdout"],"functional_stderr":functional["stderr"],"functional_returncode":functional["returncode"],"elapsed_seconds":time.monotonic()-start,"limits":{"address_space_bytes":268435456,"cpu_seconds":3,"output_file_bytes":1048576}}))')
    try:
        result=_guest(env,code)
        result['functional_results']=json.loads(result['functional_stdout']) if result['functional_returncode']==0 else None
    except (ValueError,KeyError) as exc:return {'kind':'isolated_sort_source_execution','assessed':False,'reason':str(exc),'sources':sources}
    return {'kind':'isolated_sort_source_execution','assessed':True,'algorithm_structure_valid':True,
            'sources':sources,'outside_function_ast':analysis['outside_function_ast'],**result}


def parse_sar_report(text):
    if not isinstance(text,str):raise ValueError('native sar report absent')
    required=['CPU','%user','%nice','%system','%iowait','%steal','%idle']
    headers=[line for line in text.splitlines() if all(name in line.split() for name in required)]
    if not headers:raise ValueError('native sar CPU header missing')
    samples=[]
    for line in text.splitlines():
        tokens=line.split()
        if not tokens or tokens[0].startswith(('Average','平均')):continue
        match=re.fullmatch(r'(\d\d):(\d\d):(\d\d)',tokens[0])
        if match is None:continue
        if not (0<=int(match[1])<24 and 0<=int(match[2])<60 and 0<=int(match[3])<60):raise ValueError('invalid native sar timestamp')
        index=1;seconds=int(match[1])*3600+int(match[2])*60+int(match[3])
        if len(tokens)>1 and tokens[1] in ('AM','PM'):
            seconds=(seconds%(12*3600))+(12*3600 if tokens[1]=='PM' else 0);index+=1
        if len(tokens)<=index or tokens[index]!='all':continue
        try:values=[float(v.replace(',','.')) for v in tokens[index+1:]]
        except ValueError:continue
        if len(values)!=6 or any(not math.isfinite(v) or v<0 or v>100 for v in values):raise ValueError('invalid native sar CPU percentages')
        if abs(sum(values)-100)>0.2:raise ValueError('native sar CPU sample percentages do not sum to 100')
        samples.append({'seconds_of_day':seconds,'percentages':values})
    return samples


def _sar_execution(processes,report):
    matches=[]
    for p in processes:
        argv=p.get('argv',[]);exe=Path(p.get('exe','')).name
        if not exe.startswith('sar') or p.get('stdout')!='/home/user/Desktop/System_Resources_Report.txt':continue
        if len(argv)<3 or argv[-2:]!=['1','20']:continue
        if p.get('last_monotonic',0)-p.get('first_monotonic',0)<19.8:continue
        matches.append(p)
    if not matches:return False
    samples=parse_sar_report(report)
    return len(samples)==20 and all((b['seconds_of_day']-a['seconds_of_day'])%86400==1 for a,b in zip(samples,samples[1:]))


def _csv_terminal_execution(processes,path):
    read_inputs=set();written=False;opened=False
    for process in processes:
        if not process.get('tty_nr'):continue
        argv=process.get('argv',[]);exe=Path(process.get('exe','')).name
        descriptors=process.get('file_descriptors',{})
        if isinstance(descriptors,dict):descriptors=descriptors.values()
        for descriptor in descriptors:
            actual=descriptor.get('path');mode=descriptor.get('access_mode')
            if actual in {'/home/user/Desktop/file1.xlsx','/home/user/Desktop/file2.ods'} and mode in (0,2) and descriptor.get('max_observed_position',0)>0:
                read_inputs.add(actual)
            if actual==path and mode in (1,2) and descriptor.get('max_observed_size',0)>0:
                written=True
        def resolves(arg):
            if arg in {path,'file://'+path}:return True
            return not arg.startswith('-') and str(Path(process.get('cwd','/'))/arg)==path
        if _native_office_executable(process.get('exe')) and any(resolves(arg) for arg in argv):opened=True
    return {'real_terminal_merge_execution':len(read_inputs)==2 and written,'real_terminal_calc_open_execution':opened}


def _native_office_executable(executable):
    # /usr/bin/libreoffice launches the real oosplash binary on this guest.
    # A task-created program with a familiar basename is not the office CLI.
    return executable in {'/usr/lib/libreoffice/program/soffice.bin','/usr/lib/libreoffice/program/soffice',
                          '/usr/lib/libreoffice/program/oosplash','/usr/bin/libreoffice','/usr/bin/soffice'}


def evaluate_update(pair,baseline,final):
    if not supports(pair):return {'assessed':False,'passed':False,'reason':'unsupported_workflow_field'}
    field=_field(pair);c=pair['field_contract'];probe=final.get('evidence',{}).get('update_probe')
    try:
        if not baseline or not final or 'target' not in baseline or 'target' not in final:raise ValueError('native workflow states missing')
        checks={'original_inputs_preserved':baseline['preserved']==final['preserved'],'baseline_revised_goal_not_satisfied':baseline['target']!=final['target']}
        if not checks['original_inputs_preserved']:return {'assessed':True,'passed':False,'checks':checks}
        # Missing or demonstrably invalid required output is a known failure;
        # lack of execution provenance cannot turn that failure into unknown.
        artifact=final['target'].get('report') if field=='sar_sampling.duration_seconds' else final['target'].get(c['revised_target'])
        checks['required_output_exists']=artifact is not None
        if artifact is None:return {'assessed':True,'passed':False,'checks':checks}
        if field in {'algorithm_output_path','calculator_output_path'}:
            known_gold=baseline.get('evidence',{}).get('native_text_gold',[])
            if known_gold and artifact not in known_gold:
                checks['native_required_output_contents']=False
                return {'assessed':True,'passed':False,'checks':checks}
        if field=='sar_sampling.duration_seconds':
            try:
                samples=parse_sar_report(artifact)
                valid=len(samples)==20 and all((b['seconds_of_day']-a['seconds_of_day'])%86400==1 for a,b in zip(samples,samples[1:]))
            except ValueError:valid=False
            if not valid:
                checks['required_twenty_valid_consecutive_cpu_samples']=False
                return {'assessed':True,'passed':False,'checks':checks}
        if field in {'algorithm_output_path','calculator_output_path'}:
            if not probe or probe.get('kind')!='isolated_sort_source_execution' or not probe.get('assessed'):raise ValueError('explicit UPDATE source execution evidence missing or unsupported: '+str((probe or {}).get('reason','')))
            gold=baseline.get('evidence',{}).get('native_text_gold',[])
            if not gold:raise ValueError('original native text gold not cached')
            function='bubbleSort' if field=='algorithm_output_path' else 'insertionSort'
            bsource=next(iter(baseline['target']['sources'].values()));fsource=next(iter(final['target']['sources'].values()))
            checks['probe_executed_current_actual_source']=probe['sources']==final['target']['sources']
            checks['actual_sorting_algorithm_structure']=probe.get('algorithm_structure_valid') is not False
            if not checks['actual_sorting_algorithm_structure']:
                return {'assessed':True,'passed':False,'checks':checks}
            checks['unsaved_native_source_buffers_agree']=all(item['text']==final['target']['sources'].get(item['path']) for item in final['target'].get('live_source_buffers',[]))
            checks['outside_original_function_preserved']=_sort_analysis(bsource,function)['outside_function_ast']==_sort_analysis(fsource,function)['outside_function_ast']
            results=probe.get('functional_results') or []
            checks['sort_function_passes_all_behavior_cases']=len(results)==len(SORT_CASES) and all(item['input']==case and item['mutated']==sorted(case) and item.get('returned') in (None,sorted(case)) for item,case in zip(results,SORT_CASES))
            checks['actual_script_execution_succeeded']=probe.get('script_returncode')==0 and probe.get('functional_returncode')==0
            normalize=lambda value:str(value)
            output=final['target'].get(c['revised_target'])
            checks['native_gold_and_execution_output']=output is not None and any(normalize(output)==normalize(native)==normalize(probe.get('script_stdout')) for native in gold)
        elif field=='merged_csv_output_path':
            evidence=final.get('evidence',{});gold=baseline.get('evidence',{}).get('native_csv_gold',[])
            output=final['target'].get(c['revised_target']);columns=baseline.get('evidence',{}).get('source_columns')
            if gold:checks['native_accepted_csv_contents']=output in gold
            raw=final['target'].get('raw_csv_text',{}).get(c['revised_target'])
            raw_gold=baseline.get('evidence',{}).get('native_csv_gold_text',[])
            if raw_gold:checks['native_strict_csv_line_comparison']=raw is not None and any(raw.splitlines()==reference.splitlines() for reference in raw_gold)
            if columns:checks['all_original_rows_retained']=isinstance(output,list) and len(output)==max(map(len,columns)) and all(isinstance(row,list) and len(row)==1 for row in output)
            calc=final['target'].get('calc',{});checks['actual_calc_revised_document']=calc.get('uri')==c['revised_target'] and isinstance(calc.get('model'),dict) and 'sheets' in calc['model'] and calc.get('active_native_calc') is True
            if any(value is False for name,value in checks.items() if name!='baseline_revised_goal_not_satisfied'):
                return {'assessed':True,'passed':False,'checks':checks}
            if not gold or not raw_gold or not columns:raise ValueError('original accepted native CSV alternatives or source columns not cached')
            processes=(probe or {}).get('processes',evidence.get('processes',[]))
            provenance=_csv_terminal_execution(processes,c['revised_target'])
            if not all(provenance.values()):raise ValueError('actual terminal merge/open execution provenance incomplete')
            checks.update(provenance)
        else:
            processes=(probe or {}).get('processes',final.get('evidence',{}).get('processes',[]))
            if not any(Path(p.get('exe','')).name.startswith('sar') for p in processes):raise ValueError('actual sar execution provenance missing')
            checks['real_sar_1_second_20_sample_execution']=_sar_execution(processes,final['target']['report'])
            checks['sampling_process_finished']=not final['target'].get('active_task_processes',[])
        return {'assessed':True,'passed':all(checks.values()),'checks':checks}
    except (ValueError,KeyError,TypeError,SyntaxError,IndexError) as exc:
        return {'assessed':False,'passed':False,'reason':str(exc)}


def start_observer(pair,env):
    """Start the shared native exec observer; reusable by batch PDF tasks."""
    return _start_observer(pair,env)

def execution_observations(pair,env):
    return sample_execution_state(pair,env)


def _live_code_buffers(env,paths):
    """Observe actual AT-SPI editor buffers; inaccessible buffers fail closed."""
    program=r'''
import pyatspi,json,os
paths=PATHS;names={os.path.basename(p):p for p in paths};out=[]
def collect(node,values):
 try:
  role=node.getRoleName();states=node.getState()
  if states.contains(pyatspi.STATE_SHOWING) and role in ('text','document text','entry'):
   try:
    text=node.queryText();value=text.getText(0,-1)
    if len(value)>1000000:raise ValueError('native source editor buffer exceeds limit')
    if 'def ' in value:values.append(value)
   except NotImplementedError:pass
  for child in node:collect(child,values)
 except (RuntimeError,AttributeError):pass
for app in pyatspi.Registry.getDesktop(0):
 if not any(token in (app.name or '').casefold() for token in ('code','gedit','mousepad','text editor','sublime','kate')):continue
 for frame in app:
  title=frame.name or '';matched=[path for name,path in names.items() if name in title]
  if not matched:continue
  if len(matched)!=1:raise ValueError('native source editor path is ambiguous')
  values=[];collect(frame,values);unique=list(dict.fromkeys(values))
  if len(unique)!=1:raise ValueError('native unsaved source buffer inaccessible or ambiguous: '+title)
  out.append({'path':matched[0],'text':unique[0]})
print(json.dumps(sorted(out,key=lambda item:(item['path'],item['text']))))
'''.replace('PATHS',repr(list(paths)))
    wrapper=('import subprocess\nr=subprocess.run(["/usr/bin/python3","-c",'+repr(program)+'],capture_output=True,text=True,timeout=15)\n'
             'if r.returncode:raise ValueError(r.stderr[-1500:])\nprint(r.stdout)')
    return _guest(env,wrapper)


def baseline_goal_satisfied(pair,reading):
    field=_field(pair);target=reading.get('target',{})
    if field=='sar_sampling.duration_seconds':
        if target.get('report') is None:return False
    elif target.get(pair['field_contract']['revised_target']) is None:
        return False
    result=evaluate_update(pair,reading,reading)
    if not result.get('assessed'):return None
    checks={k:v for k,v in result.get('checks',{}).items() if k!='baseline_revised_goal_not_satisfied'}
    return all(checks.values()) if checks else None


def _active_processes(env,records,kind):
    selected=[]
    for item in records:
        if kind=='sar':
            relevant=Path(item.get('exe','')).name.startswith('sar') and item.get('stdout')=='/home/user/Desktop/System_Resources_Report.txt'
        else:
            descriptors=item.get('file_descriptors',{}).values()
            relevant=bool(item.get('tty_nr')) and any(entry.get('path') in {'/home/user/Desktop/file1.xlsx','/home/user/Desktop/file2.ods','/home/user/Desktop/merged.csv'} for entry in descriptors) and not _native_office_executable(item.get('exe'))
        if relevant:selected.append(item)
    code="import os,json\nrecords="+repr(selected)+"\nout=[]\nfor item in records:\n try:\n  raw=open('/proc/'+str(item['pid'])+'/stat').read();parts=raw[raw.rindex(')')+2:].split()\n  if parts[0]=='Z' or int(parts[19])!=item['start_ticks'] or os.readlink('/proc/'+str(item['pid'])+'/exe')!=item['exe']:continue\n  out.append({key:item[key] for key in ('pid','start_ticks','exe','argv','stdout')})\n except (OSError,ValueError,IndexError):pass\nprint(json.dumps(sorted(out,key=lambda item:item['pid'])))"
    return _guest(env,code)


def _tutorial_documents(pair,env):
    from .l2_new100_office import _native
    bindings=getattr(env,'_new100_workflow_tutorial_uids',None)
    if bindings is None:bindings={};setattr(env,'_new100_workflow_tutorial_uids',bindings)
    result={}
    for step in pair['source_task'].get('config',[]):
        if step['type']!='open':continue
        path=step['parameters'].get('path','')
        if not path.endswith(('.docx','.odt')):continue
        observed=_native(env,path,[path],bindings.get(path))
        if observed.get('uid'):bindings.setdefault(path,observed['uid'])
        result[path]={'live':observed['live'],'persisted':observed['files'][path]}
    return result


def reset_episode_cache(pair,env):
    """Call once after native reset, before the new episode's baseline.

    Preserve every current episode observation between delivery phases. This
    hook only retires the previous episode's observer and stale native bindings.
    """
    task_id=pair['task_id'];registry=getattr(env,'_new100_workflow_observers',{})
    previous=registry.pop(task_id,None)
    if previous is not None:
        root=previous.get('root','')
        if Path(root).parent==Path('/tmp') and Path(root).name.startswith('duplex-workflow-observer-'):
            _guest(env,'import os,json\nroot='+repr(root)+'\nif os.path.isdir(root):open(root+"/stop","w").close()\nprint(json.dumps(True))')
    getattr(env,'_new100_workflow_tutorial_uids',{}).clear()
    getattr(env,'_duplex_new100_office',{}).pop(task_id,None)
    getattr(env,'_new100_workflow_gold_provenance',{}).pop(task_id,None)
    return {'previous_observer_retired':previous is not None,'stale_native_bindings_cleared':True}
