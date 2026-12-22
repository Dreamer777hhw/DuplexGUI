"""Assembly glue for the official WebAgentSession and the Qwen GUI port.

No replacement model loop, WebSocket protocol or task scheduler is defined here.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path

from demos.model.client import RemoteOmniServingPort
from demos.deployment import frontend_settings
from demos.server.resources import WebResources, load_tokenizer
from harness.settings import load_setup

from .venus_gui_provider import QwenGuiProvider, build_gui_harness


class GuiResources(WebResources):
    def __init__(self, *, provider, output_dir, **kwargs):
        super().__init__(**kwargs)
        self.provider = provider
        self.output_dir = Path(output_dir)

    async def bind_host(self, host):
        await self.provider.bind_host(host)

    async def close(self):
        try:
            await super().close()
        finally:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            (self.output_dir / 'gui_provider_trace.json').write_text(
                json.dumps(self.provider.events, ensure_ascii=False, indent=2) + '\n')


def create_app():
    """uvicorn factory; all routes/session orchestration come from upstream."""
    from demos.server.app import create_app as official_app
    import httpx

    episode = json.loads(Path(os.environ['VENUS_GUI_EPISODE']).read_text())
    output = Path(os.environ['VENUS_GUI_OUTPUT'])
    settings = Path(os.environ['HARNESS_CONFIG'])
    tokenizer_path = os.environ.get('VENUS_TOKENIZER_PATH',
        str(Path(__file__).resolve().parents[3] / 'models/Realtime-Venus-Omni'))
    model_url = os.environ.get('VENUS_MODEL_URL', 'http://127.0.0.1:8031')
    frontend_config = os.environ.get('VENUS_FRONTEND_CONFIG',
        str(Path(__file__).resolve().parents[3] / 'configs/realtime_venus/gui_frontend.json'))

    def capture(environment):
        # Playwright stays on the environment owner thread. Capture without an
        # environment step, action, synthetic user instruction or evaluator call.
        page = environment.runtime.page
        return replace(environment._observation(environment.last_raw),
                       screenshot=page.screenshot(type='jpeg'), url=page.url)

    async def resources(*, mode, settings_path):
        from .factories import BrowserGymEnvironmentAdapter, QwenAgentAdapter
        if mode != 'omni':
            raise ValueError('GUI screenshot profile requires Venus Omni')
        setup = load_setup(settings_path)
        duplex, model_timeout = frontend_settings(frontend_config)
        provider = QwenGuiProvider(
            agent_factory=QwenAgentAdapter,
            environment_factory=lambda: BrowserGymEnvironmentAdapter(episode, output),
            task=episode['base_task'], seed=int(episode.get('seed', 42)),
            max_steps=int(os.environ.get('VENUS_GUI_MAX_STEPS', '30')), capture=capture)
        try:
            tokenizer = await asyncio.to_thread(load_tokenizer, tokenizer_path)
            return GuiResources(provider=provider, output_dir=output,
                agent=build_gui_harness(setup, provider), tokenizer=tokenizer,
                serving=RemoteOmniServingPort(model_url, timeout_s=model_timeout,
                    length_penalty=duplex.length_penalty))
        except BaseException:
            await provider.aclose()
            raise

    async def ready():
        setup = load_setup(settings)
        if setup.routing.mode != 'general' or setup.harness.delegate.oralization_enabled:
            return False
        gui_url = os.environ.get('DUPLEXBENCH_LOCAL_BASE_URL', 'http://127.0.0.1:8125/v1')
        async with httpx.AsyncClient(timeout=10) as client:
            try:
                model = await client.get(model_url + '/healthz')
                gui = await client.get(gui_url.rstrip('/') + '/models')
                return model.is_success and gui.is_success and model.json().get('ready') is True
            except httpx.HTTPError:
                return False

    return official_app(settings_path=settings, tokenizer_path=tokenizer_path,
        model_server_url=model_url, resource_factory=resources, readiness_check=ready)
