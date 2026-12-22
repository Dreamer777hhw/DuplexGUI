"""Literal-only compatibility for explicit Venus mobile action spellings.

No model reasoning or task text is consulted. The caller retains the raw
response and uses the existing native action executor and task evaluator.
"""
import ast
import math
import re

REVISION='venus_explicit_mobile_syntax_v1'


def canonical_action(text):
    value=text.strip()
    match=re.fullmatch(r'Press-(Back|Home|Enter|Recent)\(\s*\)',value)
    if match:return 'Press'+match[1]+'()',{'revision':REVISION,'rule':'hyphenated_system_key'}
    # One explicit click and one literal point, including the observed missing
    # opening action-parameter tag. Extra fields/actions are not recoverable.
    match=re.fullmatch(r'(?:<parameter=action>\s*)?(click|double_click|long_press)\s*</parameter>\s*'
                      r'<parameter=point>\s*([^<>]*?)\s*</parameter>',value,re.DOTALL)
    if match:
        try:point=ast.literal_eval(match[2])
        except (SyntaxError,ValueError):raise ValueError('Invalid Venus explicit point literal')
        if (not isinstance(point,(tuple,list)) or len(point)!=2 or
            any(type(x) not in {int,float} or not math.isfinite(x) or not 0<=x<=999 for x in point)):
            raise ValueError('Invalid Venus explicit point coordinates')
        name={'click':'Click','double_click':'DoubleClick','long_press':'LongPress'}[match[1]]
        return f'{name}(point={tuple(point)!r})',{'revision':REVISION,'rule':'explicit_parameter_point'}
    if value.startswith('Status('):
        quote_repair=False
        try:node=ast.parse(value,mode='eval').body
        except (SyntaxError,ValueError):
            # The saved output opens its sole content string with a single
            # quote and closes it with a double quote. Preserve that body as
            # literal report text; never evaluate it or extract an action.
            report=re.fullmatch(r'Status\(content=([\'"])(.*)([\'"])\s*\)',value,re.DOTALL)
            if (not report or report[1]==report[3] or
                re.search(r'[\'"]\s*,\s*\w+\s*=',report[2])):
                raise ValueError('Invalid Venus explicit Status call')
            node=ast.parse(f'Status(content={report[2]!r})',mode='eval').body
            quote_repair=True
        if (not isinstance(node,ast.Call) or not isinstance(node.func,ast.Name) or node.func.id!='Status'
            or node.args or any(k.arg not in {'content','status'} for k in node.keywords)
            or len({k.arg for k in node.keywords})!=len(node.keywords)):
            raise ValueError('Invalid Venus explicit Status arguments')
        try:args={k.arg:ast.literal_eval(k.value) for k in node.keywords}
        except (ValueError,TypeError):raise ValueError('Venus Status arguments must be literals')
        if not isinstance(args.get('content'),str):raise ValueError('Venus Status requires literal content')
        status=args.get('status','complete')
        if status not in {'complete','completed','success','fail','failed','failure','infeasible'}:
            raise ValueError('Unsupported Venus explicit Status state')
        return f"Finished(content={args['content']!r})",{
            'revision':REVISION,'rule':'explicit_terminal_report',
            'native_status':'fail' if status in {'fail','failed','failure','infeasible'} else 'success',
            'task_success_inferred':False,'quote_delimiter_repaired':quote_repair}
    return value,None
