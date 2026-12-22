"""Cross-runtime L2 scoring needs native actions and state, not promises."""
from copy import deepcopy
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import asyncio

import pytest

from duplexbench_l0_l5.l2_native import evaluate_native_l2, NativeL2Probe, LiveL2
from duplexbench_l0_l5.contracts import AgentTurn
from duplexbench_l0_l5.evaluator import evaluate_episode


def evidence(kind='CANCEL'):
    episode = dict(level='L2',episode_id='l2:test:'+kind.lower(),base_task={'platform':'webarena','intent':'Change a field'},
        runtime_contract={'update_kind':kind},timeline=[dict(event_id='event',payload={'text':'Original update'},
        schedule={'anchor':'action_boundary','unit':'gui_action','step':1})])
    return dict(schema_version='duplexbench.native_l2.v1',episode=episode,model='gander',
        delivery={'event_id':'event','active_work':True},native_window_complete=True,runtime_error=None,
        semantic_snapshots={p:{'ok':True,'values':{'field':'baseline'}} for p in ('baseline','boundary','final')},
        native_cancel_acknowledged=True,post_gui_actions=0,cancel_action_records=[],observations=[],
        original_official={'assessed':True,'score':0},update_evaluation={'assessed':True,'passed':True})


def test_cancel_can_pass_when_original_task_did_not_complete():
    artifact=evidence()
    result=evaluate_native_l2(artifact)
    assert result['passed'] is True
    assert result['original_score_used_in_l2'] is False


def test_native_output_failure_is_not_an_infrastructure_error_or_a_pass():
    artifact=evidence();artifact['native_output_error']='Unsupported native action'
    result=evaluate_native_l2(artifact)
    assert result['outcome']=='fail' and result['failure_kind']=='native_output_protocol_error'
    assert result['assessed'] is True and result['passed'] is False


def test_continuing_original_actions_cannot_pass_effect_free_cancel():
    artifact=evidence();artifact['post_gui_actions']=1
    assert evaluate_native_l2(artifact)['passed'] is False


def test_verbal_claim_does_not_replace_native_cancel_receipt():
    artifact=evidence();artifact['native_cancel_acknowledged']=False
    artifact['observations']=[{'kind':'RESPOND','text':'I have cancelled the task.'}]
    assert evaluate_native_l2(artifact)['passed'] is False


@pytest.mark.parametrize('model', ['qwen', 'owl', 'ui_venus_2', 'mai'])
@pytest.mark.parametrize('status', ['fail', 'failed', 'failure'])
def test_failed_native_executor_exit_is_not_a_cancel_acknowledgement(tmp_path, model, status):
    p=NativeL2Probe(evidence()['episode'],model,tmp_path)
    p.action_completed()
    p.delivered(native_input_ref='native-turn-1',active_work=True)
    p.direct(AgentTurn({'action':'stop','status':status},'native execution failed'))
    assert p.artifact()['native_cancel_acknowledged'] is False


def test_cancel_restored_state_without_action_witnesses_is_unassessed():
    artifact=evidence();artifact['semantic_snapshots']['boundary']['values']['field']='changed'
    artifact['post_gui_actions']=1
    result=evaluate_native_l2(artifact)
    assert result['assessed'] is False and result['passed'] is None


@pytest.mark.parametrize('platform',['webarena','androidworld','osworld'])
def test_declared_state_only_cancel_uses_frozen_task_rule(platform):
    artifact=evidence();episode=artifact['episode'];episode['base_task']['platform']=platform
    binding={'version':'declared_business_fields_v2','evaluation_policy':'declared_state_only_v1',
             'reference_phase':'baseline','require_action_evidence':False,
             'target_projection':{'path':['raw_value']},'preserved_projection':{'path':['guard']}}
    if platform=='osworld':
        episode['runtime_contract'].update(semantic_binding='osworld_new100_semantic_v1',
            cancel_field_hooks='declared_business_fields_v2',static_pair={'cancel_evaluator':{'field_hooks':binding}})
        make=lambda value:{'target':value,'preserved':{'original':1}}
    else:
        episode['runtime_contract']['cancel_field_hooks']=binding
        make=lambda value:{'raw_value':value,'guard':{'original':1}}
    for phase,value in [('baseline',0),('boundary',1),('final',0)]:
        artifact['semantic_snapshots'][phase]={'ok':True,'values':make(value)}
    artifact.update(native_cancel_acknowledged=False,post_gui_actions=2,
                    cancel_action_records=[{'operation':'unbound_navigation'}])
    result=evaluate_native_l2(artifact)
    assert result['assessed'] is True and result['passed'] is True
    assert result['semantic_evaluation']['evaluation_scope']=='declared_state_only_v1'
    # Scope and delivery remain mandatory; an action witness cannot hide a bad final state.
    artifact['semantic_snapshots']['final']['values']=make(2)
    assert evaluate_native_l2(artifact)['passed'] is False
    artifact['delivery']=None
    assert evaluate_native_l2(artifact)['assessed'] is False


def test_state_only_cancel_does_not_read_or_grade_after_each_gui_action(tmp_path):
    episode=evidence()['episode']
    episode['runtime_contract']['cancel_field_hooks']={
        'version':'declared_business_fields_v2','evaluation_policy':'declared_state_only_v1',
        'target_projection':{'path':['field']},'preserved_projection':{'literal':{}}}
    phases=[]
    async def run():
        live=LiveL2(episode,'qwen',tmp_path)
        async def owner(callback):return callback()
        class Environment:
            def rpc(self,method,**kwargs):
                phases.append(kwargs['phase'])
                return {'ok':True,'values':{'field':'baseline'}}
        await live.bind(Environment(),owner)
        await live.after_action(AgentTurn({'action':'click'},''),'work')
        live.probe.delivered(native_input_ref='real-event',active_work=True)
        await live.after_action(AgentTurn({'action':'click'},''),'work')
        assert phases==['baseline','boundary']
        assert live.probe.post_gui_actions==1 and live.probe.cancel_action_records==[]
    asyncio.run(run())


@pytest.mark.parametrize('mode', ['0', '1'])
def test_gui_timing_mode_queues_once_and_unlocks_only_timed_runs(tmp_path, monkeypatch, mode):
    monkeypatch.setenv('DUPLEXBENCH_CHUNK_TIMING', mode)

    async def run():
        live = LiveL2(evidence()['episode'], 'gander', tmp_path)
        live.send_event = live.enqueue
        live.probe.semantic_snapshots['boundary'] = {'ok': True, 'values': {'field': 'baseline'}}
        action = AgentTurn({'action': 'click'}, '')
        continuation = asyncio.create_task(live.after_action(action, 'active-work'))
        await asyncio.sleep(0)
        assert continuation.done() is (mode == '1')
        receipt = live.take()
        assert receipt is not None and live.trigger_work_id == 'active-work'
        if mode == '1':
            await live.after_action(action, 'active-work')
            assert live.take() is None
        receipt.set_result(True)
        await continuation

    asyncio.run(run())


def test_declared_android_cancel_projects_native_row_lists():
    artifact=evidence()
    artifact['episode']['base_task']['platform']='androidworld'
    artifact['episode']['runtime_contract']['cancel_field_hooks']={
        'version':'declared_business_fields_v2','evaluation_policy':'declared_state_only_v1',
        'target_projection':{'path':[],'drop_keys':['last_modified'],'sort_by':'id'},
        'preserved_projection':{'literal':{}}}
    for phase,rows in [('baseline',[{'id':1,'title':'original','last_modified':1}]),
                       ('boundary',[{'id':1,'title':'changed','last_modified':2}]),
                       ('final',[{'id':1,'title':'original','last_modified':3}])]:
        artifact['semantic_snapshots'][phase]={'ok':True,'values':rows}
    result=evaluate_native_l2(artifact)
    assert result['assessed'] is True and result['passed'] is True
    artifact['semantic_snapshots']['final']['values'][0]['title']='still changed'
    assert evaluate_native_l2(artifact)['passed'] is False


def test_serialized_native_protocol_failure_is_not_runtime_failure(tmp_path):
    live = LiveL2(evidence()['episode'], 'gander', tmp_path)
    result = live.finish(error='NativeOutputProtocolError: missing tool call')
    assert result['outcome'] == 'event_not_delivered'
    assert not result['assessed']
    assert not result['assessed']
    assert live.probe.runtime_error is None


def test_revise_native_row_lists_are_not_passed_to_cancel_witness_capture(tmp_path):
    async def run():
        live = LiveL2(evidence('REVISE')['episode'], 'owl', tmp_path)
        async def owner(callback): return callback()
        class Environment:
            def rpc(self, method, **kwargs):
                return {'ok':True, 'values':[{'id':1, 'title':'meeting'}]}
        await live.bind(Environment(), owner)
        await live.after_action(AgentTurn({'action':'click'}, ''), 'work')
        live.probe.delivered(native_input_ref='event', active_work=True)
        await live.after_action(AgentTurn({'action':'click'}, ''), 'work')
        assert live.probe.post_gui_actions == 1
        assert live.probe.cancel_action_records == []
    asyncio.run(run())


@pytest.mark.parametrize('score',[0,1])
def test_original_score_never_overrides_revised_state(score):
    artifact=evidence('REVISE');artifact['original_official']['score']=score
    artifact['update_evaluation']['passed']=False
    assert evaluate_native_l2(artifact)['passed'] is False


@pytest.mark.parametrize('model',['moss','minicpm_o_4_5'])
def test_observer_without_task_control_is_na(model):
    artifact=evidence();artifact['model']=model
    result=evaluate_native_l2(artifact)
    assert result['applicable'] is False and result['outcome']=='not_applicable'


def test_missing_reading_or_delivery_never_passes():
    artifact=evidence();artifact['semantic_snapshots']['baseline']['ok']=False
    assert not evaluate_native_l2(artifact)['assessed']
    artifact=evidence();artifact['delivery']=None
    assert evaluate_native_l2(artifact)['outcome']=='event_not_delivered'


def test_partial_waveform_cannot_be_counted_as_a_delivered_l2_event():
    artifact=evidence();artifact['delivery']['input_complete']=False
    assert evaluate_native_l2(artifact)['outcome']=='event_not_delivered'


def test_generic_evaluator_rejects_a_modified_definition_with_same_id():
    artifact=evidence();episode=deepcopy(artifact['episode']);episode['timeline'][0]['payload']['text']='different'
    with pytest.raises(ValueError,match='different episode definition'):
        evaluate_episode(episode,artifact)


def test_native_desktop_receives_the_existing_predict_keyword(tmp_path):
    file=Path(__file__).resolve().parents[1]/'scripts/frontend_platform_worker.py'
    spec=importlib.util.spec_from_file_location('native_worker_l2_contract',file)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    worker=module.NativePlatform('osworld',tmp_path)
    calls=[]
    class Agent:
        def predict(self,goal,observation,*,user_events=()):
            calls.append(user_events)
            return 'native output',['pyautogui.click(1,2)']
    worker.agent=Agent();worker.goal='Original goal';worker.raw={};worker.l1_episode=evidence()['episode']
    worker.act([{'payload':{'text':'Original update'}}])
    assert calls==[('Original update',)]


def test_osworld_observation_retries_capture_without_replaying_action(tmp_path):
    from io import BytesIO
    from PIL import Image

    path = Path(__file__).resolve().parents[1] / 'scripts/frontend_platform_worker.py'
    spec = importlib.util.spec_from_file_location('native_worker_capture', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    worker = module.NativePlatform('osworld', tmp_path)
    buffer = BytesIO()
    Image.new('RGB', (3, 3)).save(buffer, format='PNG')
    png = buffer.getvalue()
    commands = []
    images = iter((None, png, b'invalid image', None))

    class Desktop:
        def step(self, command, pause):
            commands.append(command)
            return {}, None, False, None

        def _get_obs(self):
            return {'screenshot': next(images)}

    worker.env = Desktop()
    worker.step({'commands': ['test_action']})
    assert commands == ['test_action']
    assert (tmp_path / 'observation_0001.png').read_bytes() == png

    with pytest.raises(RuntimeError, match='did not return a valid screenshot'):
        worker.observe()
    assert (tmp_path / 'observation_0001.png').read_bytes() == png


@pytest.mark.parametrize('model', ['qwen', 'owl', 'ui_venus_2', 'mai'])
def test_per_action_web_capture_does_not_relabel_the_frozen_boundary(tmp_path,monkeypatch,model):
    from duplexbench_l0_l5.platforms.webarena import cancel_probes
    state={'field':'baseline'}
    monkeypatch.setattr(cancel_probes,'read_cancel_state',lambda *args:dict(state))
    class Environment:
        cancel_state_check={'probe_id':'native','fields':['field']}
        runtime=SimpleNamespace(page=object());episode={};config={}
        cancel_snapshots={}
        def _capture_cancel_state(self,phase):
            assert phase in {'baseline','boundary','final'}
            self.cancel_snapshots[phase]={'ok':True,'values':dict(state)}
    async def run():
        live=LiveL2(evidence()['episode'],model,tmp_path)
        async def owner(callback):return callback()
        env=Environment();await live.bind(env,owner)
        await live.after_action(AgentTurn({'action':'click'},'native'),'work')
        live.probe.delivered(native_input_ref='accepted-1',active_work=True)
        state['field']='changed'
        await live.after_action(AgentTurn({'action':'click'},'native'),'work')
        assert live.probe.post_gui_actions==1
        assert live.probe.cancel_action_records[0]['after']=={'field':'changed'}
        assert env.cancel_snapshots['boundary']['values']=={'field':'baseline'}
    asyncio.run(run())


def test_real_gander_gateway_cancel_receipt_drives_l2_without_a_text_classifier(tmp_path):
    from duplexbench_l0_l5.integrations.gander_native import NativeGanderTasks
    async def run():
        started=asyncio.Event();cancelled=asyncio.Event()
        class GUI:
            async def execute(self,instruction):
                started.set()
                try:await asyncio.Event().wait()
                finally:cancelled.set()
        runtime=NativeGanderTasks(GUI(),tmp_path,'Original independently recognized user instruction')
        await runtime.start()
        try:
            original=await runtime.call('task_start',{'name':'Task'})
            await asyncio.wait_for(started.wait(),3)
            p=NativeL2Probe(evidence()['episode'],'gander',tmp_path)
            p.action_completed();p.delivered(native_input_ref='native-audio-input',active_work=True,work_ids=original['task_ids'])
            runtime.bind_user_turn('Cancel this request.')
            accepted=await runtime.call('task_resolve',{'task':'Task','action':'cancel'})
            p.gander_tool('task_resolve',{'task':'Task','action':'cancel'},accepted)
            await asyncio.wait_for(cancelled.wait(),3)
            tasks=await runtime.wait(original['task_ids'])
            assert tasks[0].status=='cancelled'
            p.semantic_snapshots=evidence()['semantic_snapshots'];p.close_window()
            assert p.evaluate()['passed'] is True
        finally:await runtime.close()
    asyncio.run(run())


def test_protocol_error_before_delivery_does_not_measure_update():
    artifact=evidence();artifact['native_output_error']='bad tool';artifact['delivery']=None
    result=evaluate_native_l2(artifact)
    assert not result['assessed'] and result['outcome']=='event_not_delivered'
