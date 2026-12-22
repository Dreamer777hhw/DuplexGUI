"""Record Gander's trusted-turn tool semantics independently of backend success."""
import copy
import json
import time


def recorded_gander_tasks_type(base, output):
    class RecordedTasks(base):
        async def call(self, name, arguments, *, turn=None):
            validated = self.handler.validate_native_tool_call({'name': name, 'arguments': arguments})
            source_turn = turn or self.turn
            record = dict(binding_protocol='gander_native_trusted_turn_v1',
                          call_observed_ns=time.monotonic_ns(),
                          name=validated['name'], arguments=copy.deepcopy(validated['arguments']),
                          bound_user_turn=source_turn.final_asr,
                          source_turn_id=source_turn.turn_id, task_slate=self.slate,
                          schema_valid=True)
            with output.open('a') as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + '\n')
            return await super().call(name, arguments, turn=turn)
    return RecordedTasks
