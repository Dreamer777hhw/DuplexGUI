"""Exercise real executor boundaries and frontend ingress with native-shaped doubles."""
import asyncio
import threading

from duplexbench_l0_l5.contracts import AgentTurn, Observation
from duplexbench_l0_l5.integrations.joyvl_gui_endpoint import GuiEndpoint
from duplexbench_l0_l5.l1_execution import LiveL1


def spec():
    return dict(episode_id='l1:399:respond',level='L1',
        base_task={'platform':'webarena','task_id':399,'intent':'Original GUI task'},
        oracle={'route':'RESPOND'},timeline=[dict(event_id='question',modality='text',
            payload={'text':'What are you working on right now?'},
            schedule={'anchor':'action_boundary','unit':'gui_action','step':2})])


class Environment:
    def __init__(self):
        self.actions=[]
        self.owner=threading.get_ident()
    def reset(self,*args):return Observation('',screenshot=b'image')
    def step(self,action):
        assert self.owner==threading.get_ident()
        self.actions.append(action)
        return Observation('',screenshot=b'image'),False
    def close(self):pass


def test_desktop_batch_uses_each_real_dispatch_boundary_and_wait_is_not_gui(tmp_path):
    async def scenario():
        environments=[]
        def environment():
            env=Environment();environments.append(env);return env
        class Agent:
            def start(self,task):self.n=0
            def act(self,*args):
                self.n+=1
                return (AgentTurn({'action':'native','commands':['WAIT','pyautogui.click(1,2)','pyautogui.click(3,4)']},'native batch')
                        if self.n==1 else AgentTurn({'action':'stop'},'done'))
            def close(self):pass
        live=LiveL1(spec(),'joyai',tmp_path)
        live.send_event=live.enqueue
        gui=GuiEndpoint(environment_factory=environment,agent_factory=Agent,task=spec()['base_task'],after_action=live.after_action)
        job=asyncio.create_task(gui.execute('Original GUI task'))
        try:
            pending=await asyncio.wait_for(live.pending.get(),2)
            assert live.probe.actions==2
            assert len(environments[0].actions)==3
            assert not job.done()
            live.probe.delivered(native_input_ref='actual-http-input-3',active_work=True,work_ids=['base-work'])
            live.probe.joyai({'action':'respond','text':'I am doing the original GUI task.'})
            pending.set_result(True)
            assert await asyncio.wait_for(job,2)=='done'
            assert live.finish()['passed'] is True
        finally:
            if not job.done():job.cancel()
            await asyncio.gather(job,return_exceptions=True)
            await gui.aclose()
    asyncio.run(scenario())


def test_android_native_effects_are_not_dispatched_a_second_time(tmp_path):
    async def scenario():
        environments=[]
        def environment():
            env=Environment();environments.append(env);return env
        class NativeAgent:
            interacts_with_environment=True
            def start(self,task):self.n=0
            def act(self,*args):
                self.n+=1
                if self.n<=2:
                    environments[0].actions.append({'native_execution':self.n})
                    return AgentTurn({'action_type':'click'},'native Android XML')
                return AgentTurn({'action':'stop'},'native completion')
            def close(self):pass
        live=LiveL1(spec(),'gander',tmp_path)
        live.send_event=live.enqueue
        gui=GuiEndpoint(environment_factory=environment,agent_factory=NativeAgent,task=spec()['base_task'],after_action=live.after_action)
        job=asyncio.create_task(gui.execute('Original GUI task'))
        try:
            pending=await asyncio.wait_for(live.pending.get(),2)
            assert environments[0].actions==[{'native_execution':1},{'native_execution':2}]
            live.probe.delivered(native_input_ref='native-audio-append',active_work=True)
            live.probe.observe('RESPOND',raw={'type':'response.output_audio_transcript.delta'},text='I am working on your task.')
            pending.set_result(True)
            await asyncio.wait_for(job,2)
            assert live.finish()['passed'] is True
        finally:
            if not job.done():job.cancel()
            await asyncio.gather(job,return_exceptions=True)
            await gui.aclose()
    asyncio.run(scenario())


def test_backend_messages_are_delivered_once_without_becoming_gui_actions(tmp_path):
    async def scenario():
        first=asyncio.Event();resume=asyncio.Event();received=[];spoken=[];envs=[]
        def factory():
            env=Environment();envs.append(env);return env
        class Agent:
            def start(self,task):self.n=0
            def act(self,obs,events):
                received.extend(events);self.n+=1
                if events:return AgentTurn({'action':'message_user','text':'Native backend answer'},'answer')
                return AgentTurn({'action':'click'},'click') if self.n<4 else AgentTurn({'action':'stop'},'done')
            def close(self):pass
        async def after(turn,work):
            if not first.is_set():first.set();await resume.wait()
        async def message(text):spoken.append(text)
        gui=GuiEndpoint(environment_factory=factory,agent_factory=Agent,task=spec()['base_task'],
            max_steps=5,after_action=after)
        job=asyncio.create_task(gui.execute('Original objective',execution_id='real-run',on_message=message))
        try:
            await asyncio.wait_for(first.wait(),2)
            assert await gui.send_user_message('Arbitrary new user instruction',execution_id='real-run')
            resume.set();assert await asyncio.wait_for(job,2)=='done'
            assert len(received)==1 and received[0]['text']=='Arbitrary new user instruction'
            assert spoken==['Native backend answer']
            assert all(a['action']=='click' for a in envs[0].actions)
            assert gui.gui_actions_count==2
        finally:
            resume.set()
            if not job.done():job.cancel()
            await asyncio.gather(job,return_exceptions=True);await gui.aclose()
    asyncio.run(scenario())
