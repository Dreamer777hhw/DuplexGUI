"""Accept native control in recorded-scene probes without executing GUI work."""
import asyncio
import copy
import time


def pending_gui_type(base, supplied_history):
    class PendingGui(base):
        async def execute(self, instruction, *, execution_id=None, on_message=None, **kwargs):
            request_id = execution_id or 'native-' + str(time.monotonic_ns())
            if request_id in self._active:
                raise ValueError('Duplicate pending execution identity')
            self._active.add(request_id)
            # The real endpoint admits task_send only for a registered message
            # queue. Holding execution must preserve that control capability.
            self._messages[request_id] = []
            self.record('checkpoint_delegate_admitted', request_id=request_id,
                        instruction=instruction, execution='held_pending',
                        supplied_history=copy.deepcopy(supplied_history),
                        control_protocol='recorded_pending_control_v2')
            try:
                await asyncio.Future()
            finally:
                self._messages.pop(request_id, None)
                self._active.discard(request_id)

        async def send_user_message(self, text, *, execution_id):
            accepted = await super().send_user_message(text, execution_id=execution_id)
            if accepted:
                self.record('checkpoint_update_admitted', request_id=execution_id,
                            text=text, execution='held_pending', gui_executed=False)
            return accepted

        async def query(self, *args, **kwargs):
            # No synthetic GUI observation or successful query result.
            await asyncio.Future()

    return PendingGui
