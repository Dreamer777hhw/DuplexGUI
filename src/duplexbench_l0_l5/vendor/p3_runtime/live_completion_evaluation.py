"""Read-only official WebArena evidence snapshots while the browser is alive."""
import base64
import json
from pathlib import Path
from urllib.parse import parse_qsl
from evaluation_utils import official_eval_with_response
from evaluate_p3_concurrent_v1 import task_site_origins, url_origin


class LiveNetworkEvidence:
    def __init__(self, context):
        self.entries = []
        self.errors = []
        context.on('requestfinished', self.capture)
        context.on('requestfailed', self.failed)

    def failed(self, request):
        self.errors.append({'url':request.url,'error':str(request.failure)})

    def capture(self, request):
        try:
            response = request.response()
            if response is None:
                raise ValueError('Completed request has no response')
            headers = request.all_headers()
            content_type = headers.get('content-type','')
            req = {'method':request.method,'url':request.url,'httpVersion':'HTTP/1.1',
                   'headers':[{'name':k,'value':v} for k,v in headers.items()],
                   'cookies':[], 'queryString':[{'name':k,'value':v} for k,v in parse_qsl(request.url.partition('?')[2],keep_blank_values=True)],
                   'headersSize':-1,'bodySize':-1}
            post = request.post_data
            if post is not None:
                req['postData'] = {'mimeType':content_type,'text':post}
                if 'application/x-www-form-urlencoded' in content_type:
                    req['postData']['params'] = [{'name':k,'value':v} for k,v in parse_qsl(post,keep_blank_values=True)]
            rh = response.all_headers()
            # Preserve response bodies/cookies for evaluators that inspect them.
            try:
                body = response.body()
                content = {'size':len(body),'mimeType':rh.get('content-type',''),
                           'text':base64.b64encode(body).decode(),'encoding':'base64'}
            except Exception as exc:
                content = {'size':0,'mimeType':rh.get('content-type','')}
                if response.status not in {301,302,303,304,307,308}:
                    self.errors.append({'url':request.url,'error':'response_body: '+str(exc)})
            self.entries.append({'startedDateTime':'1970-01-01T00:00:00Z','time':0,
                'request':req,'response':{'status':response.status,'statusText':response.status_text,
                'httpVersion':'HTTP/1.1','headers':[{'name':k,'value':v} for k,v in rh.items()],
                'cookies':[], 'content':content,'redirectURL':rh.get('location',''),'headersSize':-1,'bodySize':content['size']},
                'cache':{},'timings':{'send':0,'wait':0,'receive':0}})
        except Exception as exc:
            self.errors.append({'url':request.url,'error':str(exc)})

    def evaluate(self, episode, key, config_path, directory, step):
        from duplexbench_l0_l5.platforms.l5_boundary import enabled
        operation = episode['tasks'][key]['operation'].upper()
        if enabled() and operation in {'RETRIEVE','RETRIEVAL'}:
            return {'assessed':False, 'success':False, 'official_score':None,
                    'error':'Automatic retrieval evaluation needs an actual model answer'}
        config = json.loads(Path(config_path).read_text())
        origins = task_site_origins(episode['tasks'][key], config)
        entries = [x for x in self.entries if url_origin(x['request']['url']) in origins]
        directory = Path(directory); directory.mkdir(parents=True,exist_ok=True)
        path = directory / f'completion_{step}_{key}.har'
        path.write_text(json.dumps({'log':{'version':'1.2','creator':{'name':'duplexbench_live','version':'1'},'entries':entries,'pages':[]}}))
        (directory/f'completion_{step}_{key}_capture_errors.json').write_text(json.dumps(self.errors))
        try:
            result = official_eval_with_response(directory, episode['tasks'][key]['task_id'], config_path,
                {'task_type':episode['tasks'][key]['operation'].upper(),'status':'SUCCESS','retrieved_data':None,'error_details':None},
                result_filename=f'completion_{step}_{key}_official.json',network_har_path=path)
            return {'assessed':result['status'] not in {'error'},'success':result['status']=='success' and result['score']==1,
                    'official_score':result['score'],'official_status':result['status'],
                    'response_source':'runtime_state_assertion' if enabled() else 'model_completion',
                    'network_har':str(path),'entry_count':len(entries),'capture_error_count':len(self.errors)}
        except Exception as exc:
            return {'assessed':False,'success':False,'official_score':None,'error':str(exc),'network_har':str(path)}
