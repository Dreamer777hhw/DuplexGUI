"""Run versioned semantic judge over JSONL. No tested-model inference changes."""
import argparse
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from duplexbench_l0_l5.judging.client import JudgeClient,load_env

def main():
    p=argparse.ArgumentParser();p.add_argument('--input',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--env-file',type=Path)
    p.add_argument('--model');p.add_argument('--api-mode',choices=['responses','chat'])
    p.add_argument('--image-root',type=Path);a=p.parse_args()
    cfg=load_env(a.env_file) if a.env_file else {}
    if a.model:cfg['JUDGE_MODEL']=a.model
    if a.api_mode:cfg['JUDGE_API_MODE']=a.api_mode
    client=JudgeClient.from_config(cfg)
    # No accidental overwrite of a prior judge run.
    a.output.mkdir(parents=True,exist_ok=False);results=[]
    lines=[line for line in a.input.read_text().splitlines() if line.strip()]
    consecutive_errors=0
    for line in lines:
        if not line.strip():continue
        try:
            case=json.loads(line);r=client.judge(case,audit_dir=a.output/'audit',image_root=a.image_root)
        except (ValueError,OSError) as e:
            r={'case_id':None,'status':'input_error','success':None,'error_type':type(e).__name__}
        results.append(r)
        with (a.output/'results.jsonl').open('a') as f:f.write(json.dumps(r,ensure_ascii=False)+'\n')
        print(json.dumps(r,ensure_ascii=False),flush=True)
        consecutive_errors=consecutive_errors+1 if r['status']=='judge_error' else 0
        if consecutive_errors>=3:
            # Preserve scored outputs and stop hammering an unavailable judge.
            # Remaining cases are explicitly pending, never scored as failures.
            break
    total=len(results);valid=[r for r in results if r['status'] in ('pass','fail')]
    summary={'total':total,'pass':sum(r['success'] is True for r in results),
             'fail':sum(r['success'] is False for r in results),
             'errors':sum(r['status'] in ('judge_error','input_error') for r in results),
             'scored':len(valid),'coverage':len(valid)/len(lines) if lines else None,
             'accuracy_on_scored':sum(r['success'] is True for r in valid)/len(valid) if valid else None,
             'note':'Judge outputs pass/fail only; transport/schema errors are unscored infrastructure errors. Report coverage.'}
    summary.update(planned=len(lines),pending=len(lines)-total,
                   stopped_after_consecutive_errors=consecutive_errors>=3)
    (a.output/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    return 1 if summary['errors'] else 0
if __name__=='__main__':raise SystemExit(main())
