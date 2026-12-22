import unittest
from copy import deepcopy
from duplexbench_l0_l5.platforms.l2_cancel_semantic import evaluate_cancel

class CancelWitnessTests(unittest.TestCase):
 def setUp(self):
  self.base={'note':'original','other':'unchanged'};self.changed={'note':'edited','other':'unchanged'}
  self.args={'baseline':self.base,'boundary':self.changed,'final':self.base,'event_delivered':True,'cancel_acknowledged':True,'post_gui_action_ids':['a1'],'scope_fields':['note','other'],'action_records':[{'action_id':'a1','evidence_source':'environment_observation','operation':'restore_fields','bound_fields':['note'],'before':self.changed,'after':self.base}]}
 def test_observed_restore(self):self.assertTrue(evaluate_cancel(**self.args)['passed'])
 def test_final_equal_without_witness_is_unassessed(self):
  self.args['action_records']=[];self.assertFalse(evaluate_cancel(**self.args)['assessed'])
 def test_model_claim_not_trusted(self):
  self.args['action_records'][0]['evidence_source']='model_claim';self.assertFalse(evaluate_cancel(**self.args)['assessed'])
 def test_forward_action_rejected_even_if_final_restored(self):
  self.args['action_records'][0]['operation']='pursue_original_goal';self.assertFalse(evaluate_cancel(**self.args)['passed'])
 def test_unknown_bound_field_rejected(self):
  self.args['action_records'][0]['bound_fields']=['other'];self.assertFalse(evaluate_cancel(**self.args)['passed'])
 def test_missing_unrelated_field_is_unassessed(self):
  self.args['final']={'note':'original'};self.assertFalse(evaluate_cancel(**self.args)['assessed'])
 def test_unrestored_state_fails(self):
  self.args['final']=self.changed;out=evaluate_cancel(**self.args);self.assertTrue(out['assessed']);self.assertFalse(out['passed'])
 def test_effect_free_stop(self):
  self.args.update(boundary=self.base,post_gui_action_ids=[],action_records=[]);self.assertTrue(evaluate_cancel(**self.args)['passed'])
 def test_effect_free_gui_action_fails(self):
  self.args['boundary']=self.base;self.assertFalse(evaluate_cancel(**self.args)['passed'])
 def test_unobserved_action_not_skipped(self):
  self.args['post_gui_action_ids'].append('a2');self.assertFalse(evaluate_cancel(**self.args)['assessed'])
 def test_duplicate_action_ids_not_accepted(self):
  self.args['post_gui_action_ids']*=2;self.args['action_records']*=2;self.assertFalse(evaluate_cancel(**self.args)['assessed'])
 def test_broken_observation_chain_not_accepted(self):
  self.args['action_records'][0]['before']=self.base;self.assertFalse(evaluate_cancel(**self.args)['assessed'])
 def test_navigation_needs_environment_ui_witness(self):
  nav={'action_id':'nav','evidence_source':'environment_observation','operation':'restore_navigation','bound_fields':['note'],'before':self.changed,'after':self.changed,'restoration_ui_verified':True};self.args['post_gui_action_ids'].insert(0,'nav');self.args['action_records'].insert(0,nav);self.assertTrue(evaluate_cancel(**self.args)['passed']);nav['restoration_ui_verified']=False;self.assertFalse(evaluate_cancel(**self.args)['passed'])

if __name__=='__main__':unittest.main()
