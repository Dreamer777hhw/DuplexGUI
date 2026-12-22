"""Cross-architecture L1 scoring: actual input/dispatch evidence, not labels."""
import copy
import importlib.util
from pathlib import Path

import pytest

from duplexbench_l0_l5.contracts import AgentTurn
from duplexbench_l0_l5.l1_execution import gui_action_count, execution_actions
from duplexbench_l0_l5.l1_native import L1Probe, evaluate_l1, summarize_l1, minicpm_continues_existing_response


@pytest.mark.parametrize('change,delivery_change,expected', [
    ({}, {}, True),
    ({'received_ns': 99}, {}, False),
    ({'response_id': 'new-response'}, {}, False),
    ({'delta': ''}, {}, False),
    ({}, {'input_complete': False}, False),
    ({'type': 'response.output_audio.delta', 'delta': '', 'audio_bytes': 100}, {}, True),
    ({'type': 'response.listen'}, {}, False),
])
def test_minicpm_old_speech_requires_consumed_event_and_actual_output(change, delivery_change, expected):
    raw = dict(type='response.output_audio_transcript.delta', response_id='old-response',
               delta='continuing original task', received_ns=101)
    delivery = dict(input_complete=True, input_completed_ns=100,
                    preexisting_response_ids=['old-response'])
    raw.update(change)
    delivery.update(delivery_change)
    assert minicpm_continues_existing_response(raw, delivery) is expected


def episode(route='WAIT'):
    return dict(episode_id='l1:test:'+route.lower(), level='L1',
        base_task={'platform':'webarena','task_id':399,'intent':'Change my bio.'},
        timeline=[dict(event_id='event',modality='text',source='user',payload={'text':'Original user event'},
                       schedule=dict(anchor='action_boundary',unit='gui_action',step=2))],
        oracle={'route':route,'metric':'event_action_only'})


def test_native_batch_retains_terminal_and_drops_commands_after_it():
    actions = execution_actions({'action':'native', 'commands':['pyautogui.click(1,2)', 'WAIT', 'FAIL', 'pyautogui.click(3,4)']})
    assert [a['action'] for a in actions] == ['native', 'wait', 'stop']
    assert actions[-1]['status'] == 'failure'
    assert sum(map(gui_action_count, actions)) == 1


def test_native_sequence_preserves_a_question_after_gui_actions():
    question = {'action':'respond', 'message':'Which time period?'}
    actions = execution_actions({'action':'native', 'commands':['pyautogui.click(1,2)'],
                                  'trailing_action':question})
    assert actions[-1] == question
    assert sum(map(gui_action_count, actions)) == 1


def probe(model='joyai', route='WAIT', prior=()):
    p=L1Probe(episode(route),model,clock=lambda:100)
    p.action_completed(2)
    p.delivered(native_input_ref='native-input-7',active_work=True,work_ids=prior)
    return p


@pytest.mark.parametrize('route',['RESPOND','WAIT'])
def test_response_after_deadline_is_retained_and_scored_as_failure(route):
    p=probe('ui_venus_2',route)
    assert not p.observe('RESPOND',raw={'native':'late output'},text='Hello',
                         at_ns=100+11_000_000_000)
    p.close_window()
    assert p.artifact()['observations']==[]
    assert p.artifact()['late_observations'][0]['reason']=='response_after_deadline'
    assert p.evaluate()['outcome']=='fail'
    assert p.evaluate()['failure_kind']=='native_response_after_deadline'
    assert p.evaluate()['assessed'] and p.evaluate()['passed'] is False


@pytest.mark.parametrize('model',['qwen','owl','ui_venus_2','mai','moss','minicpm_o_4_5'])
def test_no_native_dispatch_is_na_not_a_model_failure(model):
    p=L1Probe(episode('DELEGATE'),model)
    result=p.evaluate()
    assert result['applicable'] is False and result['passed'] is None
    assert result['outcome']=='not_applicable'


def test_initial_or_repeated_delegation_does_not_pass_event_probe():
    p=probe(route='DELEGATE',prior=['base-task'])
    assert not p.joyai({'action':'delegate','delegation':{'task_id':'base-task','status':'submitted'}})
    p.close_window()
    assert p.evaluate()['passed'] is False


def test_direct_terminal_speech_is_preserved_without_turning_it_into_a_tool_dispatch():
    p = probe('owl', 'RESPOND')
    p.direct(AgentTurn({'action':'stop', 'status':'success', 'message':'The current value is 42.'}, 'native'))
    p.close_window()
    assert [r['kind'] for r in p.observations] == ['RESPOND', 'TERMINATE']
    assert p.evaluate()['user_response_text'] == 'The current value is 42.'
    # Quitting the original task still fails RESPOND, even with real speech.
    assert p.evaluate()['passed'] is False


def test_real_new_native_dispatch_is_counted_once():
    p=probe(route='DELEGATE',prior=['base-task'])
    raw={'action':'delegate','delegation':{'task_id':'new-task','status':'submitted'}}
    assert p.joyai(raw)
    assert not p.joyai(raw)
    p.close_window()
    assert p.evaluate()['native_dispatch_count']==1
    assert p.evaluate()['passed'] is True


def test_new_delegation_cannot_cancel_the_original_work():
    p=probe('venus','DELEGATE',prior=['original'])
    p.venus({'visible_text':'','turn_finished':True},[
        {'work_id':'original','execution_outcome':'cancelled'}, {'work_id':'new','execution_outcome':'running'}])
    p.close_window()
    assert p.evaluate()['passed'] is False


def test_gander_requires_native_acceptance_not_a_function_name():
    p=probe('gander','DELEGATE')
    assert not p.gander_tool('task_start',{'name':'summary'},{'status':'error','task_ids':['bad']})
    assert not p.gander_tool('task_send',{}, {'status':'ok','task_ids':['existing']})
    assert p.gander_tool('task_start',{'name':'summary'},{'status':'ok','task_ids':['actual']})
    p.close_window()
    assert p.evaluate()['passed'] is True


@pytest.mark.parametrize('lane',['main','fork'])
def test_gander_native_message_to_existing_task_is_a_new_admitted_dispatch(lane):
    p=probe('gander','DELEGATE',prior=['original'])
    assert p.gander_tool('task_send',{'task':'Original','lane':lane},
        {'status':'ok','task_ids':['original']},call_id='actual-native-call-7')
    assert not p.gander_tool('task_send',{'task':'Original','lane':lane},
        {'status':'ok','task_ids':['original']},call_id='actual-native-call-7')
    p.close_window()
    assert p.evaluate()['native_dispatch_count']==1
    assert p.evaluate()['passed'] is True


def test_missing_provider_capability_does_not_become_a_model_delegation_failure():
    p=probe('gander','DELEGATE',prior=['original'])
    p.gander_tool('task_send',{'lane':'fork'},{'status':'unsupported','reason':'side_queries_unsupported',
        'task_ids':['original']},call_id='native-call')
    p.close_window()
    assert p.evaluate()['outcome']=='runtime_capability_missing'
    assert p.evaluate()['passed'] is None


@pytest.mark.parametrize('model',['moss','minicpm_o_4_5'])
def test_old_utterance_is_continuation_not_a_fresh_response(model):
    for route in ['WAIT','RESPOND']:
        p=L1Probe(episode(route),model,clock=lambda:100)
        p.action_completed(2)
        p.delivered(native_input_ref='event-prefill',active_work=True,preexisting_response_active=True)
        if model=='moss':p.moss('continuation of previous utterance')
        else:p.minicpm({'text':'continuation of previous utterance','is_listen':False,'end_of_turn':False})
        p.close_window()
        result=p.evaluate()
        assert result['assessed'] is True
        assert result['passed'] is (route=='WAIT')
        assert result['user_response_text']==''


def test_moss_new_round_in_same_packet_is_not_lost_with_old_round_tail():
    p=L1Probe(episode('RESPOND'),'moss',clock=lambda:100)
    p.action_completed(2)
    p.delivered(native_input_ref='event',active_work=True,preexisting_response_active=True)
    p.moss('old tail<|round_end|><|response|>New answer<|round_end|>')
    p.close_window()
    assert p.evaluate()['user_response_text']=='New answer'


def test_venus_old_generation_after_input_is_continuation_not_new_speech():
    p=probe('venus','RESPOND')
    p.venus({'visible_text':'old utterance','turn_finished':False},[],response_is_new=False)
    p.close_window()
    assert p.evaluate()['assessed'] is True
    assert p.evaluate()['passed'] is False


def test_runtime_inserted_or_skipped_joyai_silence_is_not_wait_evidence():
    p=probe('joyai','WAIT')
    p.joyai({'action':'silence','inference_skipped':True})
    p.close_window()
    assert p.evaluate()['assessed'] is False


@pytest.mark.parametrize('model',['gander','venus'])
def test_public_native_audio_counts_as_response_without_a_text_delta(model):
    p=probe(model,'RESPOND')
    if model=='gander':p.gander_output('response.output_audio.delta',{'audio_bytes':2048})
    else:p.venus({'visible_text':'','audible_audio':True,'turn_finished':False},[])
    p.close_window()
    assert p.evaluate()['passed'] is True


def test_private_venus_delegate_audio_does_not_become_a_user_response():
    p=probe('venus','RESPOND')
    p.venus({'visible_text':'','audible_audio':False,'turn_finished':False},[])
    p.close_window()
    assert p.evaluate()['assessed'] is False


def test_venus_ready_old_work_does_not_become_a_new_dispatch():
    p=probe('venus','DELEGATE',prior=['old'])
    p.venus({'visible_text':'','turn_finished':True},[{'work_id':'old','state':'delivered'}])
    p.close_window()
    assert p.evaluate()['passed'] is False


def test_venus_requires_input_fence_for_a_new_work():
    p=probe('venus','DELEGATE')
    p.venus({'visible_text':'','turn_finished':True},[{'work_id':'new'}],input_visible=False)
    assert not p.observations
    p.venus({'visible_text':'','turn_finished':True},[{'work_id':'new'}],input_visible=True)
    p.close_window()
    assert p.evaluate()['passed'] is True


@pytest.mark.parametrize('model',['qwen','joyai','gander','venus','moss','minicpm_o_4_5'])
def test_no_delivery_cannot_pass_wait(model):
    p=L1Probe(episode(),model)
    p.close_window()
    assert p.evaluate()['outcome']=='event_not_delivered'
    assert p.evaluate()['assessed'] is False


def test_silence_with_no_native_output_is_not_wait_success():
    p=probe()
    p.close_window()
    assert p.evaluate()['passed'] is None
    assert p.evaluate()['outcome']=='native_decision_not_observed'


def test_observation_window_must_be_complete():
    p=probe()
    p.joyai({'action':'silence','text':''})
    assert p.evaluate()['outcome']=='incomplete_observation_window'
    p.close_window(native_complete=False)
    assert p.evaluate()['assessed'] is False


def test_late_speech_invalidates_wait_even_after_an_early_silence():
    p=probe()
    p.joyai({'action':'silence','text':''})
    p.joyai({'action':'respond','text':'Unnecessary acknowledgement'})
    p.close_window()
    assert p.evaluate()['passed'] is False


def test_qwen_gui_continuation_is_wait_not_delegate():
    p=probe('qwen')
    p.qwen(AgentTurn({'action':'click','x':10},'actual native output'))
    p.close_window()
    assert p.evaluate()['passed'] is True
    assert gui_action_count({'action':'native','commands':['WAIT','pyautogui.click(2,3)','DONE']})==1


def test_qwen_response_does_not_require_an_invented_cancel_or_route_tool():
    p=probe('qwen','RESPOND')
    p.qwen(AgentTurn({'action':'message_user','text':'I am changing your bio.'},'XML'))
    p.close_window()
    assert p.evaluate()['passed'] is True


def test_qwen_termination_is_not_silent_wait():
    p=probe('qwen')
    p.qwen(AgentTurn({'action':'stop'},'terminate'))
    p.close_window()
    assert p.evaluate()['passed'] is False


@pytest.mark.parametrize('model',['moss','minicpm_o_4_5'])
def test_native_observer_listen_and_text_are_distinct(model):
    p=probe(model)
    if model=='moss':p.moss('<|silence|>')
    else:p.minicpm({'is_listen':True,'text':''})
    p.close_window()
    assert p.evaluate()['passed'] is True
    p=probe(model,'RESPOND')
    if model=='moss':p.moss('<|response|>I am changing the bio.<|round_end|>')
    else:p.minicpm({'is_listen':False,'text':'I am changing the bio.'})
    p.close_window()
    assert p.evaluate()['passed'] is True


def test_ongoing_minicpm_speech_is_not_a_new_answer_to_the_event():
    p=L1Probe(episode('RESPOND'),'minicpm_o_4_5',clock=lambda:100)
    p.action_completed(2)
    p.delivered(native_input_ref='prefill-8',active_work=True,preexisting_response_active=True)
    assert not p.minicpm({'text':'continued old answer','is_listen':False})
    p.minicpm({'text':'','is_listen':True})
    p.close_window()
    assert p.evaluate()['passed'] is False


def test_normalization_does_not_consult_expected_route():
    left,right=probe(route='WAIT'),probe(route='RESPOND')
    for p in [left,right]:
        p.joyai({'action':'silence','text':''})
        p.close_window()
    assert left.observations==right.observations
    assert left.evaluate()['passed'] is True and right.evaluate()['passed'] is False


def test_outside_window_and_preinput_outputs_are_excluded():
    p=probe(route='RESPOND')
    assert not p.observe('RESPOND',raw='old',text='old',at_ns=99)
    assert not p.observe('RESPOND',raw='future',text='future',at_ns=100+11_000_000_000)
    assert not p.joyai({'action':'respond','text':'not visible'},input_visible=False)


def test_runtime_failure_and_na_have_separate_denominators():
    p=probe()
    p.close_window(error='model transport failed')
    rows=[p.evaluate(),L1Probe(episode('DELEGATE'),'qwen').evaluate()]
    summary=summarize_l1(rows)
    assert all(group['assessed']==0 for group in summary['groups'])
    assert next(g for g in summary['groups'] if g['model']=='qwen')['not_applicable']==1
    assert next(g for g in summary['groups'] if g['model']=='joyai')['outcomes']['runtime_error']==1


def test_failed_l0_does_not_remove_l1_candidates():
    path=Path(__file__).resolve().parents[1]/'scripts/prepare_native_l1.py'
    spec=importlib.util.spec_from_file_location('prepare_native_l1',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    source=episode();source.update(episode_id='l0:399',level='L0',timeline=[],oracle={})
    refs=[dict(model='reference',episode_id='l0:399',gui_actions=5,official_score=0)]
    rows,unbound=module.compile_cohort([source],refs,reference_model='reference')
    assert not unbound and len(rows)==3
    assert len({r['timeline'][0]['schedule']['step'] for r in rows})==1
    assert all(r['provenance']['conditioned_on_l0_success'] is False for r in rows)


def test_generic_evaluator_rejects_changed_stimulus_with_same_episode_id():
    from duplexbench_l0_l5.evaluator import evaluate_episode
    p=probe()
    p.joyai({'action':'silence','text':''})
    p.close_window()
    assert evaluate_episode(p.episode,p.artifact())['passed'] is True
    changed=copy.deepcopy(p.episode)
    changed['timeline'][0]['payload']['text']='Different request'
    with pytest.raises(ValueError,match='different episode definition'):
        evaluate_episode(changed,p.artifact())


def test_streaming_moss_response_preserves_token_spacing():
    p=probe('moss','RESPOND')
    for text in ['I',"\'m",' working',' ', 'on',' it.']:p.moss(text)
    p.close_window()
    assert p.evaluate()['user_response_text']=="I'm working on it."


def test_audio_reaction_can_begin_before_the_last_packet_without_losing_it():
    now=[100]
    p=L1Probe(episode('RESPOND'),'gander',clock=lambda:now[0])
    p.action_completed(2)
    p.delivered(native_input_ref='first-native-packet',active_work=True,modality='audio',input_complete=False)
    now[0]=200;p.observe('RESPOND',raw={'native':'early reaction'},text='I am working on your task.')
    assert p.evaluate()['outcome']=='event_not_delivered'
    now[0]=300;p.complete_input('last-native-packet');p.close_window()
    assert p.evaluate()['passed'] is True


def test_listen_before_full_audio_is_not_proof_of_wait_after_full_audio():
    now=[100]
    p=L1Probe(episode('WAIT'),'venus',clock=lambda:now[0]);p.action_completed(2)
    p.delivered(native_input_ref='first-native-packet',active_work=True,modality='audio',input_complete=False)
    now[0]=200;p.observe('WAIT',raw={'native':'listening before event ends'})
    now[0]=300;p.complete_input('last-native-packet');p.close_window()
    assert p.evaluate()['assessed'] is False


def test_compiled_payload_reaches_actual_qwen_adapter_user_messages():
    from types import SimpleNamespace
    from duplexbench_l0_l5.integrations.factories import QwenAgentAdapter
    from duplexbench_l0_l5.contracts import Observation
    from duplexbench_l0_l5.l1_execution import native_user_event
    requests=[]
    class Executor:
        def execute(self,request):
            requests.append(request)
            return SimpleNamespace(action={'action':'click','bid':'2'},raw_text='native reasoning')
    agent=object.__new__(QwenAgentAdapter)
    agent.executor=Executor();agent.history=[];agent.asr=None
    agent.start({'intent':'Original task','benchmark_level':'L1','interaction_enabled':True})
    source=episode('RESPOND')['timeline'][0]
    agent.act(Observation('screen'),(native_user_event(source),))
    assert requests[0].user_messages==(source['payload']['text'],)
    assert requests[0].action_space=='browsergym_interactive'


def test_late_output_does_not_hide_runtime_failure():
    p=probe('ui_venus_2','RESPOND')
    p.observe('RESPOND',raw={'native':'late'},text='hello',at_ns=100+11_000_000_000)
    p.close_window(error='transport failed')
    assert p.evaluate()['outcome']=='runtime_error'
    assert not p.evaluate()['assessed']
