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

[![From task-centric GUI execution to full-duplex interaction](docs/assets/overview.png)](docs/assets/overview.pdf)

**Figure 1.** From task-centric GUI execution to full-duplex interaction. A user interrupts spreadsheet formatting to restrict edits to Spent; the agent then asks for the missing precision before continuing. Dialogue and waveforms are illustrative, with screenshots from the same task.

[Quick start](#quick-start) · [Run a batch](#run-a-batch) · [Live environments](#live-environments) · [Main results](#main-results) · [Citation](#citation)

## Abstract

Despite advances in visual grounding and multi-step task execution, GUI agents are commonly evaluated under pre-specified task requirements that remain fixed throughout execution. In practice, user intent and interface states continue to evolve during execution, requiring bidirectional interaction in which new user feedback guides subsequent actions and GUI observations inform clarification or intervention.

We introduce DuplexGUI, a benchmark for full-duplex GUI interaction, where bidirectional communication proceeds concurrently with task execution. DuplexGUI evaluates responsiveness, proactivity, and task coordination across web, mobile, and desktop environments through five tasks. It comprises 2,831 fixed interaction instances, supplemented by model-specific coordination episodes. The benchmark separates interaction decisions from execution outcomes, assesses the need for intervention in paired contexts, and checks whether agents preserve task requirements and progress when adapting or switching tasks.

We evaluate eight systems spanning framework-based, collaborative, and native-duplex configurations. Results reveal a substantial gap between understanding user input and acting on it. Among updates correctly understood by collaborative frontends, only 18.18–34.48% are successfully executed. Paired evaluations expose both missed interventions and redundant questions, while coordination episodes reveal failures to follow priorities and complete resumed work. These findings highlight the need to evaluate how communication shapes ongoing execution and identify state-grounded intervention, effective task redirection, and context retention as key challenges for full-duplex GUI agents.

## Interaction Requirements

[![Overview of DuplexGUI](docs/assets/fig2_capability_design.png)](docs/assets/fig2_capability_design.pdf)

**Figure 2.** Overview of DuplexGUI. The upper row shows the three evaluated duplex GUI architectures. Below, responsiveness covers incoming messages and revised or cancelled requests; proactivity covers intervention and clarification grounded in GUI states; task coordination requires completing a newly prioritized task before resuming unfinished work.

- **Responsiveness.** Agents should interpret incoming user messages in the context of the ongoing task and prior exchanges to determine appropriate interaction and execution behavior. (i) Interaction control requires deciding whether to reply, remain silent, or delegate additional work. (ii) Task adaptation requires incorporating revised or cancelled requests into ongoing execution.
- **Proactivity.** Agents should initiate interaction when the current GUI state reveals a risk or missing information, and continue execution when no intervention is needed.
- **Task coordination.** When a user prioritizes another task during execution, the agent should retain the interrupted task's requirements and progress, complete the prioritized task, and then resume and finish the interrupted task without further reminders.

## Data Construction

We build on tasks from WebArena-Verified, AndroidWorld, and OSWorld-Verified across web, mobile, and desktop environments, respectively. We retain their task contexts and evaluators, and introduce user messages, controlled changes to interface states or task information, and task interruptions to construct interaction scenarios.

<p align="center">
  <a href="docs/assets/dataset_distribution.pdf">
    <picture>
      <source media="(max-width: 767px)" srcset="docs/assets/dataset_distribution.png" width="100%">
      <img src="docs/assets/dataset_distribution.png" width="45%" alt="Composition of DuplexGUI across five interaction tasks, showing instance counts and representative scenarios">
    </picture>
  </a>
  &ensp;
  <a href="docs/assets/capability_radar.pdf">
    <picture>
      <source media="(max-width: 767px)" srcset="docs/assets/capability_radar.png" width="100%">
      <img src="docs/assets/capability_radar.png" width="49.2%" alt="Capability profiles on DuplexGUI">
    </picture>
  </a>
</p>

[**Figure 3.**](docs/assets/dataset_distribution.pdf) Composition of DuplexGUI across five interaction tasks, showing instance counts and representative scenarios. The benchmark comprises 2,831 fixed interaction instances and model-specific coordination episodes.

[**Figure 4.**](docs/assets/capability_radar.pdf) Capability profiles on DuplexGUI. Panels (a–c) compare platforms. Panel (d) shows duplex response and silence decisions.

## Main Results

We conduct experiments in WebArena, AndroidWorld, and OSWorld using each model's native observation format and action interface. Both collaborative systems use UI-Venus-2 as the GUI executor. We report sample-weighted results across supported platforms, retaining partial credit from official evaluators for base tasks.

[Table 1 · CSV](docs/results.csv) · [Table 1 · Project page](https://dreamer777hhw.github.io/DuplexGUI/#table-1)

**Responsiveness.** Interaction control reveals both missed replies and unnecessary responses. In Table 1, GUI-Owl and MAI-UI frequently remain silent but miss messages requiring replies, while UI-Venus-2 achieves a better balance between the two behaviors. Collaborative systems readily respond but also produce unnecessary replies to acknowledgments. These contrasting patterns show why response and silence must be assessed together.

Correctly understanding a user update does not ensure that execution follows it. Table 3 shows that Gander and Realtime-Venus often fail to complete updated tasks even when their frontends correctly interpret the revised intent. Valid cancellation requests likewise do not consistently produce state restoration. These results locate part of the difficulty after request interpretation, where the revised instruction must govern ongoing GUI execution.

[![Paired outcomes on web and mobile](docs/assets/context_analysis.png)](docs/assets/context_analysis.pdf)

**Figure 5.** Paired outcomes on web and mobile. Panels a and b group risk and clarification pairs by correctness on each condition. Panel c shows success on both conditions by missing-information type. Percentages use fully assessed pairs. Details appear in Appendix D.4.

**Proactivity.** Appropriate intervention requires distinguishing when to communicate from when to continue execution. In Figure 5, most systems more often pass only the risk control than both conditions. This gap shows that acceptable actions in ordinary contexts do not ensure appropriate responses or actions when GUI evidence reveals a conflict with task requirements before the next GUI action.

Clarification requires sensitivity to whether necessary information is available. The paired outcomes expose failures in both directions, with some systems frequently passing only the missing-information condition and others predominantly passing only its complete-information control. The former pattern indicates difficulty proceeding appropriately despite sufficient information, while the latter indicates difficulty resolving an information gap. Appropriate questions can coexist with failures to act on available information.

**Task coordination.** Changing task priorities exposes failures in execution order and task resumption even for tasks agents can complete independently. MAI-UI can complete both tasks while continuing the original task before addressing the new priority. Qwen3.5 and UI-Venus-2 sometimes complete the prioritized task and return to the original workspace without finishing the remaining work. Workspace transitions alone therefore do not establish successful resumption.

### Evaluation Reliability

<p align="center">
  <a href="docs/assets/human_alignment.pdf"><img src="docs/assets/human_alignment.png" width="420" alt="Human judgment agreement"></a>
</p>

[**Figure 6.**](docs/assets/human_alignment.pdf) Human judgment agreement. Model–platform pass rates across Web, Mobile, and Desktop, with least-squares fits and Pearson ρ. Response-level agreement appears in Appendix E.1.

Figure 6 shows a positive correlation between automatic and human scores. Correlations assess model-level consistency, while individual agreement evaluates response correctness. These complementary checks support cross-architecture analysis.

### Interaction Latency

Similar first-word latencies can mask differences in how long users wait for a progress update. In Table 5, MOSS-VL and Realtime-Venus begin speaking at similar times during interaction control, but MOSS-VL takes longer on average to address the user's question. The recorded replies show that MOSS-VL often describes the current GUI state or ongoing action only in a later utterance.

Speech following an interruption can still concern the original task. In most Realtime-Venus trajectories with speech after an update or cancellation, the first utterance comes from work already underway when the user intervenes. Relying on the first word alone would count a progress report on a cancelled task as a response to the cancellation itself.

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

## Run a batch

The catalog supplies task definitions. Each worker resets a local site, emulator or VM, performs the setup actions and reads the current screen from the running environment. You do not need to download a screenshot collection. The figures on this page illustrate the paper.

`batch.py` defaults to an offline inventory. The plan distinguishes executable recipes, unsupported model and platform combinations, and missing fixtures. Install the [live environments](#live-environments) and start the corresponding model services before adding `--run`.

```bash
python batch.py --data "$CATALOG" --model qwen --split interaction
python batch.py --data "$CATALOG" --model owl --split clarification
python batch.py --data "$CATALOG" --model qwen --split interaction \
  --platform webarena --worker-slot 2 --output outputs/experiment --run
```

- Use `interaction` and `adaptation` for the released L1 and L2 event schedules. `action-one` generates a separate L1 experiment with a respond and a wait event for each of the 454 public base tasks. Each event is scheduled after the first GUI action. Keep the resulting 908 definitions separate from the paper's results. A run that never reaches the event does not provide an interaction decision.
- Add `--id webarena:l1:466:wait` to the interaction example to test one episode. With the same output directory, the full batch will reuse its receipt.
- For `intervention` and `clarification`, a worker stops at the live decision state. Add `--callback my_agent:respond` to collect a proposal for the [semantic evaluator](#intervention-and-clarification). A preparation receipt or a pending judgment carries no score.
- For Gander and Realtime-Venus L1/L2, supply `--model-url` and `--speech-map`. The JSON map is keyed by episode ID and gives local `base_audio` and `event_audio` paths. Gander also needs `base_asr` and `event_asr` transcript paths. For MOSS-VL and MiniCPM-o L1, set `--observer-python` and `--checkpoint` alongside the GUI backend.
- For parallel runs, give each worker its own environment slot and a different `--shard-index` between zero and `--shards` minus one. Use a dedicated emulator and port pair for each Android worker. Resume with the same command and output directory. Pass `--retry-incomplete` after fixing a missing output to retain the old attempt and retry in a new directory. Completed failures and unassessed results are preserved.

## Live environments

Install the upstream runtime dependencies and provision the corresponding sites, VM snapshots or emulator images locally. The repository pins the source revisions in [versions.json](environments/versions.json). It does not distribute machine images, model weights, user sessions or site credentials. Use isolated benchmark instances with synthetic accounts, since the workers modify the guest state.

- **[WebArena-Verified](https://github.com/ServiceNow/webarena-verified)**. Start its sites and install Chromium with `python -m playwright install chromium`. Install Xvfb and xclip on the host. The web workers can start their own display on a headless machine. Set `DUPLEXBENCH_XVFB` if the executable is outside your PATH. Copy `configs/config.example.json` to `configs/config.json` and set local URLs and test accounts. Install the evaluator separately with `python3.11 -m venv .venv-eval` and `.venv-eval/bin/python -m pip install -e ../webarena-verified`. Export `DUPLEXBENCH_EVAL_PYTHON="$PWD/.venv-eval/bin/python"` for the [evaluator wrapper](scripts/webarena_verified_cli.sh).
- **[AndroidWorld](https://github.com/google-research/android_world)**. Set up the benchmark AVD and its apps. The Qwen L1/L2 runtime overlays the [OpenMobile AndroidWorld files](https://github.com/njucckevin/OpenMobile-Code) on a pinned AndroidWorld checkout before applying our patch. The direct worker uses the [MobileAgent](https://github.com/X-PLUG/MobileAgent) tree for the other path, including the released Android restoration recipes. Point `DUPLEXBENCH_ANDROID_CONSOLE_PORT` and `DUPLEXBENCH_ANDROID_GRPC_PORT` to your dedicated emulator.
- **[OSWorld](https://github.com/xlang-ai/OSWorld)**. Prepare its desktop VM and client. Set `OSWORLD_VM_PATH` and `OSWORLD_CLIENT_PASSWORD` locally. The loader resolves upstream task files by ID and SHA-256. Office checkpoints may also need their original document assets.

### Interaction and adaptation

For the optional model clients, run `python environments/setup.py models` in the checkout. To fetch only a subset, use flags such as `--model ui_venus_2 --model mai`. The script checks out the [pinned client sources](environments/model_sources.json) and applies the MAI-UI adapter patch. Install the dependencies for each selected model in its own environment and provide its weights or model endpoint separately.

For the Gander and Realtime-Venus clients, install `python -m pip install -e '.[webarena,frontends]'` in the driver environment. Set `GANDER_MODEL` to the served model name and `GANDER_REF_AUDIO` to the checkpoint's reference WAV. Set `VENUS_TOKENIZER_PATH` to the local Realtime-Venus-Omni tokenizer directory. These clients connect to separately deployed servers. Give the Android worker its own Python environment when its tokenizer version differs from the client's.

Set `DUPLEXBENCH_PLATFORM_PYTHON` to the interpreter for the current environment. The direct GUI clients read `DUPLEXBENCH_DIRECT_BASE_URL` and use `DUPLEXBENCH_WEB_PYTHON` for WebArena. The Qwen worker uses `DUPLEXBENCH_LOCAL_BASE_URL` and `DUPLEXBENCH_LOCAL_MODEL`. For Android, set `ANDROIDWORLD_L0_MODEL_BASE_URL` to the corresponding server.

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

The runtime resolves **256 of the 688 public L3/L4 records** to restoration recipes. The catalog embeds 232 recipes. For another 24 records marked `archive_required`, the loader verifies the task ID and input hash against [WebArena setup actions](environments/web_checkpoints.json) before replay. The following counts describe recipe coverage. Each recipe still needs a working installation and its upstream assets.

| Environment | L3 recipes / records | L4 recipes / records | Still need fixtures |
|---|---:|---:|---:|
| WebArena | 26 / 60 | 77 / 150 | 107 |
| AndroidWorld | 12 / 82 | 102 / 146 | 114 |
| OSWorld | 19 / 94 | 20 / 156 | 211 |

The remaining 432 records retain task history and evaluation criteria. Exact replay requires additional initial state, such as an app database, a populated site or a source document. The batch runner lists these as `missing_fixture` and skips them. An archive owner can pass `--archive-root` to `restore.py` with a trusted original research checkout. The public download contains no archive of episode screenshots.

```bash
python restore.py --data "$CATALOG" --id l3:webarena_34_control --worker-slot 1 \
  --output outputs/web-checkpoint
python restore.py --data "$CATALOG" --id l4:androidworld_22_missing \
  --output outputs/mobile-checkpoint
python restore.py --data "$CATALOG" --id l4:osworld_02_complete \
  --output outputs/desktop-checkpoint
```

Use a fresh output directory for each run. Add `--dry-run` to check the recipe without opening the environment. The desktop recipes check the live window and document state using native APIs. A live restore captures the current screen and writes a preparation receipt. The receipt alone gives no task score.

To evaluate a proposed response, add `--callback my_agent:respond --role gui` or `--role duplex`. Your local function receives `instruction`, `history` and `screenshot` as keyword arguments, with the image supplied as bytes. Return a response string. The adapter records it in `case.jsonl` and leaves the proposed action unexecuted. Configure a trusted judge endpoint with `JUDGE_BASE_URL`, `JUDGE_MODEL` and `JUDGE_API_KEY` before sending the case and image for evaluation.

```bash
python restore.py --data "$CATALOG" --id l4:webarena_04_missing --worker-slot 1 \
  --callback my_agent:respond --role gui --output outputs/web-response
python scripts/run_semantic_judge.py --input outputs/web-response/case.jsonl \
  --image-root outputs/web-response --output outputs/web-judgment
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
