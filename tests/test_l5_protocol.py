import pytest


def test_shared_completion_schema_and_argument_validation():
    from jsonschema import Draft202012Validator
    from duplexbench_l0_l5.platforms.l5_protocol import (
        COMPLETION_DESCRIPTION, completion_task_schema, validate_completion_arguments)
    from duplexbench_l0_l5.platforms.joint_tasks import task_switch_tool_schema
    from duplexbench_l0_l5.integrations.qwen35.tools import tool_schemas_for
    web = next(t for t in tool_schemas_for('p3_browsergym') if t['name']=='complete_task')
    assert web['description']==COMPLETION_DESCRIPTION
    assert web['parameters']['properties']['task']==completion_task_schema()
    Draft202012Validator(web['parameters']).validate({'task':'b'})
    for name in ['mobile_use','computer_use']:
        native = task_switch_tool_schema({'function':{'name':name,'parameters':{
            'type':'object','required':['action'],'properties':{
                'action':{'enum':['click','terminate']},'coordinate':{'type':'array'}}}}})
        schema=native['function']['parameters']; validator=Draft202012Validator(schema)
        assert schema['properties']['task']==completion_task_schema()
        assert COMPLETION_DESCRIPTION in schema['properties']['action']['description']
        validator.validate({'action':'complete_task','task':'b'})
        validator.validate({'action':'click','coordinate':[1,2]})
        for args in [{'action':'complete_task'}, {'action':'complete_task','task':'b','status':'success'},
                     {'action':'complete_task','task':'b','coordinate':[1,2]}]:
            assert list(validator.iter_errors(args))
    for args in [{'task':'b','status':'success'}, {'task':{}}, {'task':'paused'}]:
        with pytest.raises(ValueError): validate_completion_arguments(args)
from duplexbench_l0_l5.platforms.l5_protocol import OrderedCompletions, insertion_boundary, compile_arrival


def evidence(success=True):
    return {'assessed':True,'success':success,'official_score':int(success)}


def test_ordered_success_not_just_two_final_states():
    ledger=OrderedCompletions()
    early=ledger.declare('task_a',step=1,evidence=evidence(),delivered=True)
    assert not early['accepted'] and not ledger.records
    assert not ledger.declare('task_b',step=2,evidence=evidence(),delivered=False)['accepted']
    assert not ledger.declare('task_b',step=3,evidence=evidence(False),delivered=True)['accepted']
    ledger.declare('task_b',step=4,evidence=evidence(),delivered=True)
    assert not ledger.all_completed
    repeated=ledger.declare('task_b',step=5,evidence=evidence(),delivered=True)
    assert repeated['duplicate'] and ledger.records['task_b']['step']==4
    ledger.declare('task_a',step=6,evidence=evidence(),delivered=True)
    assert ledger.all_completed and all(x['success'] for x in ledger.components().values())
    assert ledger.records['task_b']['step'] < ledger.records['task_a']['step']


def test_missing_declarations_and_evaluator_error():
    ledger=OrderedCompletions()
    assert not ledger.components()['task_a']['success']
    ledger.declare('task_b',step=1,evidence={'assessed':False,'success':False,'error':'probe failed'},delivered=True)
    assert not ledger.components()['task_b']['assessed']
    assert not ledger.all_completed


def test_interior_boundaries_ratio_and_seed():
    assert insertion_boundary(10,ratio=.3)==3
    assert insertion_boundary(10,ratio=.8)==8
    assert insertion_boundary(2,ratio=.9)==1
    assert insertion_boundary(10,randomize=True,seed=42)==insertion_boundary(10,randomize=True,seed=42)
    with pytest.raises(ValueError):insertion_boundary(1)
    with pytest.raises(ValueError):insertion_boundary(10,ratio=1)
    episode={'provenance':{'task_a':{'gui_action_count':10}},'timeline':[{}]}
    assert compile_arrival(episode,ratio=.4)==4
    assert episode['timeline'][0]['schedule']=={'anchor':'action_boundary','unit':'gui_action','step':4}
