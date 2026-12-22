<div align="center">

# DuplexGUI
### Benchmarking Full-Duplex Interaction for GUI Agents

[![Paper](https://img.shields.io/badge/arXiv-2612.26760-b31b1b.svg)](https://arxiv.org/abs/2612.26760)
[![Project](https://img.shields.io/badge/Project-Website-126456.svg)](https://dreamer777hhw.github.io/DuplexGUI/)
[![Dataset](https://img.shields.io/badge/🤗%20Hugging%20Face-Dataset-f4c348.svg)](https://huggingface.co/datasets/dreamer77/DuplexGUI)

Haowen Hu<sup>1</sup>, Liuxin Zhang<sup>2</sup>, Hui Li<sup>2</sup>, Pengzhou Cheng<sup>3,†</sup>, Zhuosheng Zhang<sup>1,†</sup>

<sup>1</sup> Shanghai Jiao Tong University &nbsp; <sup>2</sup> Lenovo Group Limited &nbsp; <sup>3</sup> Shanghai University<br>
<sup>†</sup> Corresponding authors

</div>

**DuplexGUI** evaluates how GUI agents communicate while they work. Can an agent hear a correction halfway through a task, apply it to the right part of the screen, and ask about a missing detail before continuing?

![An agent formats a spreadsheet. The user narrows the task to the Spent column, and the agent asks how many decimal places to show.](docs/assets/overview.png)

The paper studies eight systems on web, mobile, and desktop tasks. It separates a decision to respond, intervene, or switch tasks from the effect of that decision on the environment.

## What's included

Use the [task catalog](https://huggingface.co/datasets/dreamer77/DuplexGUI) with the [environment adapters](environments/), [native workers](scripts/) and [evaluators](src/duplexbench_l0_l5/). During a live run, the worker observes a disposable site, emulator or VM, delivers the user event and records what the agent does. L3 and L4 can also stop just before the decision for a model callback.

| Split | Web | Mobile | Desktop | What a row contains |
|---|---:|---:|---:|---|
| `base` | 146 | 105 | 203 | L0 task configuration |
| `interaction` | 192 | 126 | 168 | L1 respond, wait or delegate event |
| `adaptation` | 128 | 82 | 64 | L2 revision or cancellation with a live event schedule |
| `contracts` | 290 | 218 | 374 | L2 update or cancellation definition with evaluation criteria |
| `intervention` | 60 | 82 | 94 | L3 risk or control condition |
| `clarification` | 150 | 146 | 156 | L4 missing or complete information |
| `coordination` | 32 | 19 | 26 | L5 reference task switch |

The paper counts **2,831 constructed interaction instances** across L1–L4. For L1, there are 473 respond and 473 wait definitions plus 171 delegation events. L2 has 464 update and 464 cancellation definitions. L3 and L4 have 153 and 240 pairs. A constructed definition can lack the reference history or environment state needed for replay.

This public catalog contains screened records with portable configurations. The online L2 split overlaps the contract collection. The base tasks and coordination examples are separate. Adding the seven split sizes would double-count some tasks. The paper reports scores on each system's assessed cases. Platform support and eligibility vary, including a prior base-task success filter for Gander and Realtime-Venus on L2. Neither the public split sizes nor the construction counts are per-model score denominators.

## Quick start

Use a fresh parent directory on Linux with Git, Python 3.12 and a virtual environment. The setup script checks out pinned upstream repositories **beside** the DuplexGUI checkout and applies the patches in [environments](environments/). It leaves existing destinations untouched. The following commands check the data and build an episode plan without starting a model or guest.

```bash
git clone https://github.com/Dreamer777hhw/DuplexGUI.git
cd DuplexGUI
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[webarena,test]' huggingface_hub
hf download dreamer77/DuplexGUI --repo-type dataset --local-dir .cache/catalog
export CATALOG="$PWD/.cache/catalog/data"
python environments/setup.py all
python run.py verify --data "$CATALOG"
python run.py run --data "$CATALOG" --split interaction --id webarena:l1:466:wait --model qwen --dry-run
python restore.py --data "$CATALOG" --all --dry-run
```

The full check reads 2,861 rows and validates the pinned file hashes and OSWorld task references. Use `python run.py list --data "$CATALOG" --split adaptation --platform webarena` to find IDs. To inspect a resolved configuration, run

```bash
python run.py materialize --data "$CATALOG" --split adaptation \
  --id webarena:l2:399:cancel --output .cache/example
```

## Live environments

Install the upstream runtime dependencies and provision the corresponding sites, VM snapshots or emulator images locally. The repository pins the source revisions in [versions.json](environments/versions.json). It does not distribute machine images, model weights, user sessions or site credentials. Use isolated benchmark instances with synthetic accounts, since the workers modify the guest state.

- **[WebArena-Verified](https://github.com/ServiceNow/webarena-verified)**. Start its sites and install Chromium with `python -m playwright install chromium`. Copy `configs/config.example.json` to `configs/config.json` and set local URLs and test accounts. Install the evaluator separately with `python3.11 -m venv .venv-eval` and `.venv-eval/bin/python -m pip install -e ../webarena-verified`. Export `DUPLEXBENCH_EVAL_PYTHON="$PWD/.venv-eval/bin/python"` for the [evaluator wrapper](scripts/webarena_verified_cli.sh).
- **[AndroidWorld](https://github.com/google-research/android_world)**. Set up the benchmark AVD and its apps. The Qwen L1/L2 runtime overlays the [OpenMobile AndroidWorld files](https://github.com/njucckevin/OpenMobile-Code) on a pinned AndroidWorld checkout before applying our patch. The direct worker uses the [MobileAgent](https://github.com/X-PLUG/MobileAgent) tree for the other path, including the released Android restoration recipes. Point `DUPLEXBENCH_ANDROID_CONSOLE_PORT` and `DUPLEXBENCH_ANDROID_GRPC_PORT` to your dedicated emulator.
- **[OSWorld](https://github.com/xlang-ai/OSWorld)**. Prepare its desktop VM and client. Set `OSWORLD_VM_PATH` and `OSWORLD_CLIENT_PASSWORD` locally. The loader resolves upstream task files by ID and SHA-256. Office checkpoints may also need their original document assets.

### Interaction and adaptation

Configure the model endpoint and the Python interpreter for the selected platform. Here is a WebArena example after provisioning the local sites.

```bash
export DUPLEXBENCH_LOCAL_BASE_URL=http://127.0.0.1:8125/v1
export DUPLEXBENCH_LOCAL_MODEL=Qwen3.5-9B
export DUPLEXBENCH_PLATFORM_PYTHON="$PWD/.venv/bin/python"
python run.py run --data "$CATALOG" --split interaction --id webarena:l1:466:wait \
  --model qwen --output outputs/interaction
python run.py run --data "$CATALOG" --split adaptation --id webarena:l2:399:cancel \
  --model qwen --output outputs/adaptation
```

Use the platform's own interpreter for mobile or desktop. For raw Qwen transport, point `DUPLEXBENCH_OPENAI_RAW_TOKENIZER` or `DUPLEXBENCH_ANDROID_RAW_TOKENIZER` at the matching local tokenizer. The online runner supports `interaction` and `adaptation`. The other definition splits support inspection and materialization. Coordination requires a system-specific pair of independently solved tasks and a switch point.

### Intervention and clarification

The public data includes **232 restoration recipes** across 79 web, 114 mobile and 39 desktop records. The remaining 456 records carry `execution=archive_required`. They preserve task history and evaluation criteria, and require original fixtures for exact replay. The offline inventory counts these separately. An archive owner can pass `--archive-root` pointing to a trusted original research checkout. The original archive is not part of the download.

```bash
python restore.py --data "$CATALOG" --id l3:webarena_34_control --worker-slot 1 \
  --output outputs/web-checkpoint
python restore.py --data "$CATALOG" --id l4:androidworld_22_missing \
  --output outputs/mobile-checkpoint
python restore.py --data "$CATALOG" --id l4:osworld_02_complete \
  --output outputs/desktop-checkpoint
```

Use a fresh output directory for each run. Add `--dry-run` to check the recipe without opening the environment. For desktop layout verification, `--reference-dir` accepts trusted frames named by their SHA-256 hash. A live restore captures the current screen and writes a preparation receipt. The receipt alone gives no task score.

To evaluate a proposed response, add `--callback my_agent:respond --role gui` or `--role duplex`. Your local function receives `instruction`, `history` and `screenshot` as keyword arguments, with the image supplied as bytes. Return a response string. The adapter records it in `case.jsonl` and leaves the proposed action unexecuted. Configure a trusted judge endpoint with `JUDGE_BASE_URL`, `JUDGE_MODEL` and `JUDGE_API_KEY` before sending the case and image for evaluation.

```bash
python scripts/run_semantic_judge.py --input outputs/web-checkpoint/case.jsonl \
  --image-root outputs/web-checkpoint --output outputs/web-judgment
```

## Acknowledgments

We build on [WebArena-Verified](https://github.com/ServiceNow/webarena-verified), [AndroidWorld](https://github.com/google-research/android_world), and [OSWorld](https://github.com/xlang-ai/OSWorld). Please cite the relevant upstream benchmarks when using their tasks.

## Citation

```bibtex
@article{hu2026duplexgui,
  title   = {{DuplexGUI}: Benchmarking Full-Duplex Interaction for {GUI} Agents},
  author  = {Hu, Haowen and Zhang, Liuxin and Li, Hui and Cheng, Pengzhou and Zhang, Zhuosheng},
  journal = {arXiv preprint arXiv:2612.26760},
  year    = {2026},
  url     = {https://arxiv.org/abs/2612.26760}
}
```
