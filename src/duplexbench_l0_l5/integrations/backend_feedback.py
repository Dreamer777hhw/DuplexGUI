"""Project explicit backend replies without exposing private reasoning as results."""
import ast
import re

def explicit_backend_feedback(text):
    if not isinstance(text,str):return text
    if '<think>' not in text and '<action>' not in text:return text
    # Preserve every character of the explicit answer, including long answers.
    # Never derive an answer from a thought, a goal, or observed task state.
    visible=re.sub(r'<think>.*?</think>','',text,flags=re.S).strip()
    if '<think>'in visible:
        visible=visible.split('<think>',1)[0].strip()
    action=re.fullmatch(r'<action>\s*(.*?)\s*</action>',visible,re.S)
    if action:
        try:
            call=ast.parse(action.group(1),mode='eval').body
            if isinstance(call,ast.Call)and isinstance(call.func,ast.Name)and call.func.id in {'Finished','Answer','Respond'}:
                for arg in call.keywords:
                    if arg.arg in {'content','text','message'}:
                        value=ast.literal_eval(arg.value)
                        if isinstance(value,str):return value
        except (ValueError,SyntaxError,TypeError):
            pass
    return visible
