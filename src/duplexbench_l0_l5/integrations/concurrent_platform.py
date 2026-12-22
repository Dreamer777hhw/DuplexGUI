"""Native platform L5 state persists across real frontend delegations."""
from pathlib import Path
from .frontend_platform import PlatformSession, NativeAgent, ROOT


class ConcurrentPlatformEnvironment(PlatformSession):
    def __init__(self, episode, output, live):
        super().__init__(episode,output,worker_script=Path(__file__).resolve().parents[3]/'scripts/frontend_l5_platform_worker.py')
        self.live=live
        self.final_result=None
        live.environment=self
        self.rpc('configure_l5',episode=episode)

    def arrive(self):return self.rpc('arrive')

    def sync_delivery(self):
        receipt=self.live.probe.delivery
        self.rpc('mark_delivery',delivered=bool(receipt and receipt.get('input_complete',True)))

    def snapshot(self):
        self.sync_delivery()
        self.final_result=self.rpc('evaluate')
        return self.final_result

    def finish_after_reply(self):
        self.sync_delivery()
        return self.rpc('finish_after_reply')

    def step(self, action):
        self.sync_delivery()
        return super().step(action)

    def agent_factory(self):return ConcurrentNativeAgent(self)


class ConcurrentNativeAgent(NativeAgent):
    def act(self, observation, events):
        self.session.sync_delivery()
        return super().act(observation,events)
