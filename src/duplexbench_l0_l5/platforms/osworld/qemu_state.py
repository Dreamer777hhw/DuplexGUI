"""QEMU state primitives used by isolated native evaluator probes."""
import json
import shlex
import time

def qmp(container, command, arguments=None):
    request=json.dumps({'execute':command,'arguments':arguments or {}})
    # QMP is container-local; it is never published on a host port.
    script='''exec 3<>/dev/tcp/127.0.0.1/7101
IFS= read -r -t 30 greeting <&3 || exit 71
printf '%s\\n' '{"execute":"qmp_capabilities"}' >&3
while IFS= read -r -t 90 line <&3; do
  [[ "$line" == *'"return"'* || "$line" == *'"error"'* ]] && break
done
printf '%s\\n' REQUEST >&3
while IFS= read -r -t 90 line <&3; do
  if [[ "$line" == *'"return"'* || "$line" == *'"error"'* ]]; then
    printf '%s\\n' "$line"; exit 0
  fi
done
exit 72
'''.replace('REQUEST',shlex.quote(request))
    result=container.exec_run(['bash','-c',script])
    if result.exit_code:
        raise RuntimeError('QMP transport failed: '+result.output.decode(errors='replace'))
    response=json.loads(result.output)
    if 'error' in response:raise RuntimeError('QMP '+command+': '+str(response['error']))
    return response['return']

def snapshot(container, tag):
    blocks=qmp(container,'query-block')
    devices=[b['inserted']['node-name'] for b in blocks if b.get('inserted',{}).get('drv')=='qcow2'
             and not b['inserted'].get('ro',False)]
    if not devices:raise RuntimeError('No writable qcow2 device for RAM snapshot')
    previous=getattr(container,'_duplex_snapshot_tags',set())
    if tag in previous:
        snapshot_job(container,'snapshot-delete',tag,devices)
    snapshot_job(container,'snapshot-save',tag,devices)
    container._duplex_snapshot_tags=previous|{tag}
    return devices

def snapshot_job(container, command, tag, devices):
    job='duplex_snapshot'
    arguments={'job-id':job,'tag':tag,'devices':devices}
    if command!='snapshot-delete':arguments['vmstate']=devices[0]
    qmp(container,command,arguments)
    deadline=time.monotonic()+120
    try:
        while time.monotonic()<deadline:
            jobs=qmp(container,'query-jobs')
            row=next((x for x in jobs if x['id']==job),None)
            if row and row['status']=='concluded':
                if row.get('error'):raise RuntimeError(row['error'])
                return
            time.sleep(.1)
        raise TimeoutError('QEMU '+command+' did not conclude')
    finally:
        jobs=qmp(container,'query-jobs')
        if any(x['id']==job and x['status']=='concluded' for x in jobs):
            qmp(container,'job-dismiss',{'id':job})
