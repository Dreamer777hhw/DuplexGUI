"""Fork a Docker/QEMU RAM snapshot and run native evaluation immediately.

The caller captures before a potential workspace departure and evaluates only
after an actual boundary is confirmed. No task IDs or application save scripts
are used: the clone runs the original official evaluator and postconfig.
"""
import copy
import io
import os
import tempfile
import time
from contextlib import contextmanager
from filelock import FileLock
from .qemu_state import qmp,snapshot,snapshot_job

def enabled():
    return os.getenv('DUPLEXBENCH_OS_ISOLATED_EVAL')=='1'

def capture(env,key):
    tag='duplex_'+key
    devices=snapshot(env.provider.container,tag)
    return {'assessed':False,'success':False,'official_score':None,
            'isolated_snapshot':{'tag':tag,'devices':devices,'task_key':key}}

@contextmanager
def fork(env,state,evaluator=None):
    from desktop_env.providers.docker.provider import DockerProvider
    from desktop_env.controllers.python import PythonController
    from desktop_env.controllers.setup import SetupController
    source=env.provider.container
    provider=DockerProvider(None)
    artifacts=[]
    # A single fork at a time bounds temporary RAM/archive storage across
    # workers. Keep the source paused only while obtaining coherent copies.
    # Contention is admission control, not a failed native evaluation. A batch
    # with many active source VMs can legitimately queue longer than 15 minutes.
    # Keep one clone at a time and wait for its slot; clone boot/readiness still
    # have their own bounded timeouts below. FileLock releases on owner exit.
    with FileLock('/tmp/duplexbench-os-evaluation-fork.lock',timeout=-1):
        source_status=qmp(source,'query-status')['status']
        qmp(source,'stop')
        try:
            for path in ['/boot.qcow2','/storage']:
                stream,_=source.get_archive(path)
                buffer=io.BytesIO()
                for chunk in stream:buffer.write(chunk)
                artifacts.append(buffer)
        finally:
            if source_status=='running':qmp(source,'cont')
        try:
            environment=dict(item.split('=',1) for item in source.attrs['Config']['Env'])
            environment['BOOT']='/boot.qcow2'
            environment['ARGUMENTS']=environment.get('ARGUMENTS','')+' -S'
            if '-invtsc' not in environment.get('CPU_FLAGS',''):
                raise ValueError('Source VM is not configured for migratable CPU state')
            mounts={m['Source']:{'bind':m['Destination'],'mode':'ro'}
                    for m in source.attrs['Mounts'] if m['Destination']=='/System.qcow2'}
            if not mounts:raise ValueError('Source backing image mount is missing')
            with FileLock(str(provider.lock_file),timeout=120):
                provider.vnc_port=provider._get_available_port(8006)
                provider.server_port=provider._get_available_port(5000)
                provider.chromium_port=provider._get_available_port(9222)
                provider.vlc_port=provider._get_available_port(8080)
                provider.container=provider.client.containers.run(
                    'happysixd/osworld-docker',entrypoint='/bin/bash',command=['-c','sleep infinity'],
                    environment=environment,cap_add=['NET_ADMIN'],devices=['/dev/kvm'],volumes=mounts,
                    ports={8006:provider.vnc_port,5000:provider.server_port,9222:provider.chromium_port,8080:provider.vlc_port},
                    labels={'duplexbench.role':'isolated-evaluator'},detach=True)
            for buffer in artifacts:
                buffer.seek(0)
                if not provider.container.put_archive('/',buffer):raise RuntimeError('Clone disk transfer failed')
                buffer.close()
            # The image's normal install script always recreates /boot.qcow2
            # from /System.qcow2. Keep the captured overlay in the clone.
            provider.container.exec_run(['bash','-c',
                "sed -i '/^findBackingFile .*qemu-img create/d' /run/install.sh; exec /usr/bin/tini -s /run/entry.sh"],detach=True)
            deadline=time.monotonic()+120
            while True:
                try:qmp(provider.container,'query-status');break
                except Exception:
                    if time.monotonic()>deadline:raise
                    time.sleep(.2)
            blocks=qmp(provider.container,'query-block')
            devices=[b['inserted']['node-name'] for b in blocks if b.get('inserted',{}).get('drv')=='qcow2'
                     and not b['inserted'].get('ro',False)]
            snapshot_job(provider.container,'snapshot-load',state['tag'],devices)
            qmp(provider.container,'cont')
            provider._wait_for_vm_ready(timeout=120)
            with tempfile.TemporaryDirectory(prefix='duplex-os-eval-') as cache:
                from .rollback_evaluation import seed_expected_cloud_files
                seed_expected_cloud_files(env, evaluator or env.evaluator, cache)
                clone=copy.copy(env)
                clone.provider=provider;clone.vm_ip='localhost'
                for name in ['server_port','chromium_port','vnc_port','vlc_port']:setattr(clone,name,getattr(provider,name))
                clone.controller=PythonController(vm_ip='localhost',server_port=provider.server_port)
                clone.setup_controller=SetupController(vm_ip='localhost',server_port=provider.server_port,
                    chromium_port=provider.chromium_port,vlc_port=provider.vlc_port,cache_dir=cache,
                    client_password=env.client_password,screen_width=env.screen_width,screen_height=env.screen_height)
                clone.cache_dir=cache;clone.cache_dir_base=cache
                clone.action_history=copy.deepcopy(env.action_history)
                yield clone
        finally:
            for buffer in artifacts:buffer.close()
            provider.stop_emulator(None)

def evaluate(env,evaluator,evidence,official_evaluate):
    if os.getenv('DUPLEXBENCH_OS_EVAL_TRANSPORT') == 'rollback':
        from .rollback_evaluation import supports_local_file_evaluator, evaluate as rollback_evaluate
        if supports_local_file_evaluator(evaluator):
            return rollback_evaluate(env, evaluator, evidence, official_evaluate)
    state=evidence['isolated_snapshot']
    with fork(env,state,evaluator) as clone:
        score=official_evaluate(clone,evaluator,run_postconfig=True)
    return {'assessed':True,'success':score==1.0,'official_score':score,
            'evaluation_transport':'immediate_isolated_qemu_snapshot',
            'official_postconfig_executed':True,'snapshot_tag':state['tag']}
