from duplexbench_l0_l5.l1_scheduling import l1_schedule_plan
from duplexbench_l0_l5.platforms.duplex_events import DuplexEventController


def test_interior_plan_is_order_independent_and_spans_later_boundaries():
    controls = [{'task_id':str(i), 'gui_action_count':10} for i in range(20)]
    controls += [{'task_id':'short', 'gui_action_count':1}]
    a=l1_schedule_plan(controls)
    assert a == l1_schedule_plan(list(reversed(controls)))
    assert 'short' not in a
    assert all(1 <= row['step'] < 10 for row in a.values())
    assert any(row['step'] > 1 for row in a.values())


def test_event_uses_completed_actions_and_is_not_consumed_by_boundary_check():
    controller=DuplexEventController({'base_instruction':'Do the task', 'timeline':[
        {'event_id':'e', 'schedule':{'anchor':'action_boundary','unit':'gui_action','step':2},
         'payload':{'text':'Mm-hm.'}}]})
    assert not controller.prepare_turn(10)[1]  # ten turns are not two GUI actions
    controller.record_executed_gui_action()
    assert not controller.gui_boundary_event_due()
    controller.record_executed_gui_action()
    assert controller.gui_boundary_event_due()
    assert len(controller.pending)==1
    assert len(controller.prepare_turn(11)[1])==1
    assert not controller.gui_boundary_event_due()


def test_web_scheduler_does_not_count_response_turns_as_gui_actions():
    from duplexbench_l0_l5.events import EventScheduler
    scheduler = EventScheduler([{'event_id':'e', 'schedule':{
        'anchor':'action_boundary', 'unit':'gui_action', 'step':2}}])
    assert not scheduler.due(anchor='action_boundary',step=9,elapsed_ms=0,gui_action_count=1)
    assert len(scheduler.due(anchor='action_boundary',step=10,elapsed_ms=0,gui_action_count=2))==1


def test_undelivered_l1_is_unassessed():
    controller=DuplexEventController({'level':'L1','base_instruction':'Do the task',
        'timeline':[{'event_id':'e','schedule':{'anchor':'action_boundary','unit':'gui_action','step':2},'payload':{'text':'Mm-hm.'}}],
        'oracle':{'event_decisions':[{'event_id':'e','decision':'WAIT'}]}})
    assert controller.evaluation()['assessed'] is False
    assert controller.evaluation()['invalid_reason']=='event_not_delivered'
