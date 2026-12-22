"""L2-only environment bindings around the unchanged native frontend transports."""
import os
from pathlib import Path

from .integrations.frontend_platform import PlatformSession, NativeAgent, ROOT
from .integrations.joyvl_gui_endpoint import GuiEndpoint


class NativeL2Session(PlatformSession):
    def __init__(self, episode, output):
        params = episode['base_task'].get('params_pickle_file')
        if params:
            os.environ['DUPLEXBENCH_FROZEN_PARAMS_ROOT'] = str(Path(params).resolve().parent)
        super().__init__(episode, output, worker_script=Path(__file__).resolve().parents[2]/'scripts/frontend_l2_platform_worker.py')
        self.rpc('configure_l2', episode=episode)

    def agent_factory(self):
        return NativeL2Agent(self)


class NativeL2Agent(NativeAgent):
    def enable_l2(self, episode):
        self.session.rpc('configure_l2', episode=episode, interaction=True)


class NativeL2Gui(GuiEndpoint):
    async def initialize(self):
        await super().initialize()
        if self.after_action:
            live = self.after_action.__self__
            await live.bind(self.environment, self.gui_call)


def venus_provider_class():
    from .integrations.venus_gui_provider import QwenGuiProvider
    class NativeL2Provider(QwenGuiProvider):
        async def initialize(self):
            value = await super().initialize()
            if self.after_action:
                live = self.after_action.__self__
                await live.bind(self._environment, self._environment_call)
            return value
    return NativeL2Provider
