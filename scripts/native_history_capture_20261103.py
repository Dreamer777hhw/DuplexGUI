"""Lossless, opt-in native input/output recording; no inference changes."""
import base64
from dataclasses import asdict,is_dataclass
from enum import Enum
import hashlib
import json
import os
from pathlib import Path
import threading
import time


class Capture:
    def __init__(self,root):
        self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True)
        self.assets=self.root/'assets';self.assets.mkdir(exist_ok=True)
        self.lock=threading.Lock();self.index=0

    def blob(self,data,*,kind='bytes',prefix=None):
        sha=hashlib.sha256(data).hexdigest();p=self.assets/sha
        if not p.exists():
            tmp=p.with_name(sha+f'.{os.getpid()}.tmp');tmp.write_bytes(data);tmp.replace(p)
        return dict(__native_asset__=str(p.relative_to(self.root)),sha256=sha,bytes=len(data),kind=kind,prefix=prefix)

    def pack(self,value,key=None,audio_delta=False):
        if is_dataclass(value):value=asdict(value)
        if isinstance(value,Enum):return value.value
        if isinstance(value,bytes):return self.blob(value)
        if isinstance(value,dict):
            event_type=value.get('type')
            audio_delta=audio_delta or (isinstance(event_type,str) and event_type in {'response.audio.delta','response.output_audio.delta'})
            return {k:self.pack(v,k,audio_delta) for k,v in value.items()
                if k.lower() not in {'api_key','authorization','proxy_authorization'}}
        if isinstance(value,(list,tuple)):
            return [self.pack(v,'video_frame' if key=='video_frames' else key,audio_delta) for v in value]
        if isinstance(value,str):
            if value.startswith('data:') and ';base64,' in value:
                prefix,encoded=value.split(',',1)
                return self.blob(base64.b64decode(encoded),kind='data_url',prefix=prefix+',')
            if key in {'audio','video_frame','image'} or audio_delta and key=='delta':
                try:return self.blob(base64.b64decode(value,validate=True),kind='base64')
                except (ValueError,TypeError):pass
        if hasattr(value,'model_dump'):return self.pack(value.model_dump(),key,audio_delta)
        return value

    def record(self,kind,value):
        packed=self.pack(value)
        with self.lock:
            index=self.index;self.index+=1
            path=self.root/f'{os.getpid()}_{index:06d}_{kind}.json'
            path.write_text(json.dumps(dict(kind=kind,pid=os.getpid(),index=index,
                monotonic_ns=time.monotonic_ns(),payload=packed),ensure_ascii=False,indent=2,default=str)+'\n')
        return str(path)

    def complete(self,original,tag):
        def call(*args,**kwargs):
            ref=self.record(tag+'_request',kwargs)
            try:
                response=original(*args,**kwargs)
                self.record(tag+'_response',dict(request_ref=ref,response=response))
                return response
            except BaseException as exc:
                self.record(tag+'_error',dict(request_ref=ref,type=type(exc).__name__,message=str(exc)))
                raise
        return call


def unpack(value,root):
    if isinstance(value,dict) and '__native_asset__' in value:
        path=Path(root)/value['__native_asset__'];data=path.read_bytes()
        if hashlib.sha256(data).hexdigest()!=value['sha256']:raise ValueError('Native captured asset changed')
        if value['kind']=='bytes':return data
        encoded=base64.b64encode(data).decode()
        return (value.get('prefix') or '')+encoded
    if isinstance(value,dict):return {k:unpack(v,root) for k,v in value.items()}
    if isinstance(value,list):return [unpack(v,root) for v in value]
    return value
