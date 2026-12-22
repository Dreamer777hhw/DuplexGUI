"""Replay supplied L1 screenshots through an existing native observer RPC.

The caller owns backend deployment. This module never starts a model service.
"""
import base64
import json
import time
from .l1_checkpoint import ReplayGate
from .l1_native import L1Probe, atomic_json


def run_observer_case(case, model, worker, output, *, clock=time.monotonic_ns, sleep=time.sleep):
    if model not in ('moss','minicpm_o_4_5'):
        raise ValueError('Native observer adapter only; task-control frontends need their native adapters')
    checkpoint=case['checkpoint'];gate=ReplayGate(checkpoint);gate.verify_assets()
    probe=L1Probe(case['episode'],model,output,window_s=case['window_s'],clock=clock)
    journal=[];sequence=0
    def rpc(method,**kwargs):
        reply=worker.rpc(method,**kwargs)
        journal.append(dict(method=method,frame_seq=kwargs.get('frame_seq'),event=kwargs.get('event'),result=reply))
        atomic_json(output/'native_replay_receipts.json',journal)
        return reply
    def frame(image,event=None):
        nonlocal sequence
        sequence+=1
        return rpc('frame',image=base64.b64encode(__import__('pathlib').Path(image).read_bytes()).decode(),
                   event=event,frame_seq=sequence)
    def consumed(reply, *, event_seq=None):
        deadline=clock()+60_000_000_000
        while (reply.get('consumed_frame_seq',-1)<sequence or
               (event_seq is not None and reply.get('consumed_input_seq',-1)<event_seq)):
            if model!='moss' or clock()>=deadline:
                raise RuntimeError('Native input consumption was not acknowledged')
            sleep(.05);polled=rpc('poll')
            # Poll returns tagged records, whereas frame RPC uses parallel arrays.
            for item in polled['outputs']:
                reply['outputs'].append(item['text'])
                reply['output_input_sequences'].append(item['input_seq'])
                reply['output_observed_ns'].append(item['produced_ns'])
                reply['output_model_generated'].append(item['model_generated'])
            reply.update({k:v for k,v in polled.items() if k!='outputs'})
            if reply.get('active') is False:raise RuntimeError('Native observer ended during replay')
        return reply
    initial=dict(goal=checkpoint['instruction'])
    if model=='minicpm_o_4_5':
        from .minicpm_gander_prompt import minicpm_gander_prompt
        initial['system_prompt']=minicpm_gander_prompt()[0]
    try:
        if not probe.applicable:
            raise ValueError('Observer has no DELEGATE interface')
        rpc('start',**initial)
        for row in checkpoint['history']:
            action=json.dumps(row['action'],ensure_ascii=False)
            prefix=('Previously executed GUI action before this screenshot: ' if row['observation_timing']=='after_action'
                    else 'Recorded GUI action executed after this screenshot: ')
            reply=frame(row['image'],prefix+action)
            reply=consumed(reply,event_seq=reply.get('event_seq'))
            gate.consume_history(row['step'],dict(consumed=True,native_input_ref=f'frame:{sequence}'))
        reply=consumed(frame(checkpoint['current_image']))
        gate.consume_current(dict(consumed=True,native_input_ref=f'frame:{sequence}'))
        # History outputs are saved for audit only. The evaluated event is sent once.
        reply=frame(checkpoint['current_image'],checkpoint['event']['payload']['text'])
        if reply.get('event_accepted') is not True:raise RuntimeError('Native event was not accepted')
        seq=reply['event_seq'];reply=consumed(reply,event_seq=seq)
        completed=reply['input_consumed_ns']
        gate.accept_event(dict(event_id=checkpoint['event']['event_id'],consumed=True,
                              native_input_ref=f'input:{seq}',input_completed_ns=completed))
        probe.action_completed(checkpoint['completed_gui_actions'])
        probe.delivered(native_input_ref=f'input:{seq}',active_work=True,accepted_ns=completed,
                        preexisting_response_active=reply.get('prior_response_active',False))
        # Explicitly identify this as a supplied ongoing-task scenario, not proof
        # that this model launched live work or actually executed the prefix.
        probe.delivery.update(active_work_source='benchmark_recorded_checkpoint',
                              input_completed_ns=completed,protocol=checkpoint['revision'])
        def observe(reply):
            for raw,seq_used,at,generated in zip(reply['outputs'],reply['output_input_sequences'],
                                                reply['output_observed_ns'],reply['output_model_generated'],strict=True):
                if generated and seq_used>=seq:
                    fn=probe.moss if model=='moss' else probe.minicpm
                    fn(raw,input_visible=True,input_causal=True,at_ns=at)
        observe(reply)
        while not probe.expired:
            sleep(min(1,max(0,(probe.observation_deadline_ns-clock())/1e9)))
            if probe.expired:break
            observe(frame(checkpoint['current_image']))
        probe.close_window(native_complete=True)
    except Exception as exc:
        probe.close_window(error=f'{type(exc).__name__}: {exc}',native_complete=False)
    result=probe.evaluate()
    result.update(protocol=checkpoint['revision'],gui_execution=False,
                  preparation_origin='benchmark_supplied_recorded_gui_prefix',
                  native_delegate_required_for_preparation=False)
    atomic_json(output/'checkpoint_receipt.json',dict(history=gate.receipts,protocol=checkpoint['revision']))
    atomic_json(output/'l1_result.json',result)
    return result
