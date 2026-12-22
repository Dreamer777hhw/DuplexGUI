"""Adapt native platform environments and agents to frontend GUI contracts."""
import base64
import json
import os
from pathlib import Path
import select
import subprocess
import threading
import time
import fcntl

from ..contracts import AgentTurn, Observation

ROOT = Path(__file__).resolve().parents[4]


class PlatformSession:
    def __init__(self, episode, output, *, worker_script=None):
        self.episode,self.output=episode,Path(output)
        self.platform=episode['base_task']['platform']
        self.device_lock=None
        if self.platform=='androidworld':
            console=int(os.environ.get('DUPLEXBENCH_ANDROID_CONSOLE_PORT','5654'))
            self.device_lock=open(f'/tmp/duplexbench_frontend_android_{console}.lock','a')
            fcntl.flock(self.device_lock,fcntl.LOCK_EX)
        default='osworld_verified' if self.platform=='osworld' else 'openmobile_androidworld'
        if os.environ.get('DUPLEXBENCH_DIRECT_MODEL', 'qwen') != 'qwen':
            default = 'gui_agent_osworld' if self.platform == 'osworld' else 'gui_agent_android'
        python=os.environ.get('DUPLEXBENCH_PLATFORM_PYTHON','python3')
        self.log=(self.output/'platform_worker.log').open('w')
        env=dict(os.environ);env['PYTHONNOUSERSITE']='1'
        tools_bin=Path(env.get('DUPLEXBENCH_DATA_ROOT','./local'))/'runtime/tools/bin'
        env['PATH']=os.pathsep.join([str(Path(python).parent),str(tools_bin),env.get('PATH','')])
        if self.platform=='osworld':
            # This is the same Docker-host image verified by the native OS
            # runner and the current L5 preflight; it is not mounted locally.
            env.setdefault('OSWORLD_VM_PATH_DOCKER_VERIFIED','1')
        if default == 'gui_agent_android':
            env.setdefault('LD_PRELOAD', '/usr/lib/x86_64-linux-gnu/libsqlite3.so.0')
        for key in ('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','http_proxy','https_proxy','all_proxy'):
            env.pop(key,None)
        env['NO_PROXY']=env['no_proxy']='localhost,127.0.0.1'
        script = worker_script or Path(__file__).resolve().parents[3]/'scripts/frontend_platform_worker.py'
        command=[python,'-u',str(script),'--platform',self.platform,'--output',str(self.output.resolve())]
        if self.platform == 'webarena':
            from .direct_launch import web_command, web_environment
            command = web_command(command)
            env = web_environment(env)
            env.pop('PYTHONNOUSERSITE', None)
        self.process=subprocess.Popen(command,stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,stderr=self.log,env=env)
        self.lock=threading.RLock();self.buffer=bytearray();self.sequence=0;self.rpc_broken=False

    def rpc(self, method, **arguments):
        with self.lock:
            if self.rpc_broken:raise RuntimeError('Platform RPC unavailable after an earlier timeout')
            self.sequence+=1;request_id=self.sequence
            self.process.stdin.write((json.dumps({'id':request_id,'method':method,'arguments':arguments})+'\n').encode())
            self.process.stdin.flush()
            timeout = 600
            if method == 'close':
                # L3/L4 WebArena closes the browser and verifies service fixture
                # rollback. A GitLab rollback subprocess alone can take up to 180s.
                timeout = 240 if self.platform == 'webarena' and self.episode.get('execution_followup') else 30
            deadline = time.monotonic() + timeout
            scan_from=0
            while True:
                while (newline:=self.buffer.find(b'\n',scan_from))>=0:
                    line=bytes(self.buffer[:newline]);del self.buffer[:newline+1];scan_from=0
                    if not line.startswith(b'@@RPC@@'):continue
                    response=json.loads(line[7:])
                    if response['id']!=request_id:raise RuntimeError('Platform RPC response identity mismatch')
                    if 'error' in response:
                        if response.get('error_category')=='native_output_protocol':
                            from .native_output_error import NativeOutputProtocolError
                            raise NativeOutputProtocolError(response['error'])
                        raise RuntimeError(response['error'])
                    return response['result']
                scan_from=len(self.buffer)
                if self.process.poll() is not None:raise RuntimeError(f'Platform worker exited {self.process.returncode}')
                remaining=deadline-time.monotonic()
                if remaining<=0:
                    self.rpc_broken=True
                    raise TimeoutError(f'Platform RPC {method} timed out')
                ready,_,_=select.select([self.process.stdout],[],[],min(remaining,1))
                if ready:
                    data=os.read(self.process.stdout.fileno(),1024*1024)
                    if not data:raise RuntimeError('Platform worker closed its output')
                    self.buffer.extend(data)

    @staticmethod
    def observation(raw):
        return Observation(text=raw['text'],url=raw['url'],screenshot=base64.b64decode(raw['screenshot']),metadata=raw['metadata'])

    def reset(self, task, seed):return self.observation(self.rpc('reset',episode=self.episode,seed=seed))
    def capture(self):return self.observation(self.rpc('observe'))
    def step(self, action):
        raw,done=self.rpc('step',action=action)
        return self.observation(raw),done
    def snapshot(self):return self.rpc('evaluate')
    def close(self):
        try:
            if self.process.poll() is None and not self.rpc_broken:self.rpc('close')
        finally:
            if self.process.poll() is None:self.process.terminate()
            try:self.process.wait(timeout=20)
            except subprocess.TimeoutExpired:self.process.kill();self.process.wait()
            self.log.close()
            if self.device_lock:self.device_lock.close()

    def agent_factory(self):return NativeAgent(self)


class NativeAgent:
    def __init__(self, session):self.session=session
    @property
    def interacts_with_environment(self):return self.session.platform == 'androidworld'
    def start(self, task):self.session.rpc('agent_start',task=task)
    def enable_l1(self, episode):self.session.rpc('configure_l1',episode=episode)
    def query_snapshot(self):return self.session.rpc('query_snapshot')
    def act(self, observation, events):
        result=self.session.rpc('act',events=list(events))
        return AgentTurn(action=result['action'],raw_output=result['raw_output'])
    def close(self):pass


def load_episode(bench, episode_id, episode_file=None):
    path=Path(episode_file) if episode_file else bench/'data/task_template_review/l2_field_pilot_l0_inputs_20261004/webarena_episodes.jsonl'
    episode=next(json.loads(line) for line in path.read_text().splitlines() if json.loads(line)['episode_id']==episode_id)
    episode['base_task'].setdefault('platform','webarena')
    return episode
