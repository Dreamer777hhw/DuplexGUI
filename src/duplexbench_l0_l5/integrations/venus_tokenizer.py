"""Load the checkpoint's exact native tokenizer without importing GPU model code."""
from pathlib import Path
import importlib.util,json,sys

def load_native_tokenizer(path):
    path=Path(path)
    config=json.loads((path/'tokenizer_config.json').read_text())
    reference=config['auto_map']['AutoTokenizer'][0]
    module_name,class_name=reference.rsplit('.',1)
    source=path/(module_name+'.py')
    spec=importlib.util.spec_from_file_location('_duplexbench_'+module_name,source)
    module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module
    spec.loader.exec_module(module)
    return getattr(module,class_name).from_pretrained(str(path),local_files_only=True)
