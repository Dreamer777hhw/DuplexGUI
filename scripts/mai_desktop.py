"""Desktop adapter for the MAI mobile policy used on WebArena."""
import copy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'third_party/MAI-UI-official/MAI-UI/src'))
from mai_naivigation_agent import MAIUINaivigationAgent

PROMPT = '''You are a GUI agent controlling a Linux desktop with screenshots.
Given the task and action history, choose the next action. Use visible GUI controls.
Return <thinking>your short plan</thinking> followed by <tool_call>{"name":"mobile_use","arguments":ACTION}</tool_call>.
Coordinates are integers from 0 to 999 across the full screenshot.
Available ACTION objects:
{"action":"click","coordinate":[x,y]}
{"action":"double_click","coordinate":[x,y]}
{"action":"right_click","coordinate":[x,y]}
{"action":"type","text":"text to enter in the focused field"}
{"action":"key","keys":["ctrl","a"]}
{"action":"scroll","direction":"down","amount":3,"coordinate":[x,y]}
{"action":"drag","start_coordinate":[x1,y1],"end_coordinate":[x2,y2]}
{"action":"wait"}
{"action":"terminate","status":"success or fail"}
{"action":"answer","text":"answer"}
This is Linux: use ctrl rather than cmd. Click the intended field before typing.
Keys use PyAutoGUI names, e.g. enter, tab, esc, backspace, delete, shift, alt, ctrl, f1.
Only terminate successfully after verifying the task is complete on screen.
'''

class DesktopAgent(MAIUINaivigationAgent):
    @property
    def system_prompt(self):
        return PROMPT

    def mem2response(self, step):
        action = copy.deepcopy(step.structured_action['action_json'])
        for field in ['coordinate','start_coordinate','end_coordinate']:
            if field in action:
                action[field] = [round(v*999) for v in action[field]]
        return '<thinking>\n'+str(step.thought)+'\n</thinking>\n<tool_call>\n'+json.dumps({'name':'mobile_use','arguments':action})+'\n</tool_call>'

def action_code(action, width, height):
    name = action['action']
    if not isinstance(name, str) or not name:
        raise ValueError('Official MAI parser returned no action; inspect the saved native response')
    def point(field='coordinate'):
        xy = action[field]
        if len(xy)!=2 or any(not isinstance(v,(int,float)) or not 0<=v<=1 for v in xy):
            raise ValueError('Invalid normalized coordinates: '+repr(xy))
        return max(0,min(width-1,round(xy[0]*width))),max(0,min(height-1,round(xy[1]*height)))
    prefix = 'import pyautogui\nimport time\n'
    if name in ['click','double_click','right_click','long_press']:
        x,y=point()
        code = f'pyautogui.click({x},{y},clicks={2 if name=="double_click" else 1},interval=0.1,button={"right" if name=="right_click" else "left"!r})'
        if name=='long_press':code=f'pyautogui.moveTo({x},{y}); pyautogui.mouseDown(); time.sleep(1); pyautogui.mouseUp()'
    elif name=='type':
        text=action['text']
        if not text.isascii():
            code=f'import pyperclip\npyperclip.copy({text!r})\npyautogui.hotkey("ctrl", "v")'
        else:code=f'pyautogui.write({text!r},interval=0.03)'
    elif name.removeprefix('press_') in ['enter','return','tab','esc','escape','backspace','delete','space','home','end','pageup','pagedown','up','down','left','right']:
        key=name.removeprefix('press_')
        key={'return':'enter','escape':'esc'}.get(key,key)
        code=f'pyautogui.press({key!r})'
    elif name in ['key','press','hotkey','press_key']:
        keys=action.get('keys',action.get('key'))
        if isinstance(keys,str):keys=keys.split('+')
        if not isinstance(keys,list) or not keys or any(not isinstance(k,str) for k in keys):raise ValueError('Invalid keys')
        code=f'pyautogui.hotkey(*{keys!r})'
    elif name in ['scroll','swipe']:
        direction=action['direction'];amount=int(action.get('amount',3))
        if amount<1:raise ValueError('Invalid scroll amount')
        x,y=point() if 'coordinate' in action else (width//2,height//2)
        signed=amount if direction in ['up','right'] else -amount
        if direction not in ['up','down','left','right']:raise ValueError('Invalid scroll direction')
        code=f'pyautogui.moveTo({x},{y}); pyautogui.{"hscroll" if direction in ["left","right"] else "scroll"}({signed})'
    elif name=='drag':
        x,y=point('start_coordinate');xx,yy=point('end_coordinate')
        code=f'pyautogui.moveTo({x},{y}); pyautogui.dragTo({xx},{yy},duration=1)'
    elif name=='wait':return ['WAIT']
    elif name=='terminate':return ['DONE' if action.get('status')=='success' else 'FAIL']
    elif name=='answer':return ['DONE']
    else:raise ValueError('Unsupported desktop extension action: '+repr(action))
    return [prefix+code]

class Policy:
    def __init__(self, base_url, model, output):
        self.agent=DesktopAgent(base_url,model)
        self.output=Path(output);self.calls=0
        original=self.agent.llm.chat.completions.create
        def recorded(**kw):
            response=original(**kw)
            (self.output/f'response_{self.calls:03d}.json').write_text(response.model_dump_json(indent=2));self.calls+=1
            if response.choices[0].finish_reason!='stop':raise RuntimeError('Incomplete MAI response')
            return response
        self.agent.llm.chat.completions.create=recorded

    def infer(self, goal, image):
        raw,action=self.agent.predict(goal,{'screenshot':image})
        return {'raw_response':raw,'action':action,'executed_code':action_code(action,*image.size)}
