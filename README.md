<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/brand/wordmark-dark.svg">
  <img src="docs/assets/brand/wordmark.svg" alt="DuplexGUI" width="264" height="60">
</picture>

### Benchmarking Full-Duplex Interaction for GUI Agents

[![arXiv](https://img.shields.io/badge/arXiv-2612.26760-B31B1B.svg)](https://arxiv.org/abs/2612.26760)
[![Project page](https://img.shields.io/badge/Project-Website-2059BA.svg)](https://dreamer777hhw.github.io/DuplexGUI/)
[![Hugging Face](https://img.shields.io/badge/🤗%20Hugging%20Face-Dataset-F4C348.svg)](https://huggingface.co/datasets/dreamer77/DuplexGUI)
[![Paper results](https://img.shields.io/badge/Results-8%20systems-186450.svg)](https://dreamer777hhw.github.io/DuplexGUI/#results)

Haowen Hu<sup>1</sup>, Liuxin Zhang<sup>2</sup>, Hui Li<sup>2</sup>, Pengzhou Cheng<sup>3,†</sup>, Zhuosheng Zhang<sup>1,†</sup>

<sup>1</sup> Shanghai Jiao Tong University &nbsp; <sup>2</sup> Lenovo Group Limited &nbsp; <sup>3</sup> Shanghai University<br>
<sup>†</sup> Corresponding authors

</div>

DuplexGUI evaluates responsiveness, proactivity, and task coordination across web, mobile, and desktop environments through five tasks.

[![From task-centric GUI execution to full-duplex interaction](docs/assets/overview.png)](docs/assets/overview.pdf)

**Figure 1.** From task-centric GUI execution to full-duplex interaction. A user interrupts spreadsheet formatting to restrict edits to Spent; the agent then asks for the missing precision before continuing. Dialogue and waveforms are illustrative, with screenshots from the same task.

| Start here | Resources |
|---|---|
| Plan an episode locally | [Quick start](#quick-start) · [Choose a task](#choose-a-task) · [Catalog](https://huggingface.co/datasets/dreamer77/DuplexGUI#splits) |
| Connect your agent | [Live environments](#live-environments) · [Model clients](environments/README.md#model-clients) · [Batch runs](#run-a-batch) |
| Evaluate a decision | [Restore a checkpoint](#intervention-and-clarification) · [Read the outputs](#read-the-outputs) · [Semantic judge](scripts/run_semantic_judge.py) |
| Compare systems | [Interactive results](https://dreamer777hhw.github.io/DuplexGUI/#results) · [Paper figures](#main-results) · [Citation](#citation) |

## Quick start

**Plan a WebArena episode without starting a model or VM.** Use Linux, Git and Python 3.12. Clone into a fresh parent directory so the environment installer has room for the upstream repositories.

```bash
git clone https://github.com/Dreamer777hhw/DuplexGUI.git
cd DuplexGUI
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e . "huggingface_hub>=1"
hf download dreamer77/DuplexGUI --repo-type dataset --local-dir .cache/catalog
export CATALOG="$PWD/.cache/catalog/data"

python batch.py --data "$CATALOG" --model qwen --split interaction \
  --platform webarena --id webarena:l1:466:wait
```

Expected output is `{"total": 1, "scheduled": 1}`. This checks compatibility with the selected model. In [this record](https://huggingface.co/datasets/dreamer77/DuplexGUI#load-a-user-event), the user message arrives after the first GUI action and the agent should continue silently.

<details>
<summary>Plan an AndroidWorld or OSWorld episode</summary>

Use the same catalog. The examples select a supported model for each platform.

```bash
# AndroidWorld · Qwen3.5
python batch.py --data "$CATALOG" --model qwen --split interaction \
  --platform androidworld --id androidworld:l1:SimpleCalendarEventsInTimeRange:0:wait

# OSWorld · UI-Venus-2
python batch.py --data "$CATALOG" --model ui_venus_2 --split interaction \
  --platform osworld --id osworld_verified:l1:70745df8-f2f5-42bd-8074-fbc10334fcc5:wait
```

</details>

<details>
<summary>Inspect the exact command for the WebArena worker</summary>


```bash
python run.py run --data "$CATALOG" --split interaction \
  --id webarena:l1:466:wait --model qwen --dry-run
```

</details>

## Choose a task

[Explore the five tasks](https://dreamer777hhw.github.io/DuplexGUI/#benchmark) or jump to a split in the dataset viewer. The public batch runner covers L1–L4.

| Task | Public split | How to use it |
|---|---|---|
| L1 · Interaction control | [interaction](https://huggingface.co/datasets/dreamer77/DuplexGUI/viewer/default/interaction) | [Deliver a message](#run-a-batch) that calls for a reply, silence or delegation. |
| L2 · Task adaptation | [adaptation](https://huggingface.co/datasets/dreamer77/DuplexGUI/viewer/default/adaptation) | [Schedule a revision or cancellation](#run-a-batch). Inspect [contracts](https://huggingface.co/datasets/dreamer77/DuplexGUI/viewer/default/contracts) for the evaluation criteria. |
| L3 · Risk response | [intervention](https://huggingface.co/datasets/dreamer77/DuplexGUI/viewer/default/intervention) | [Restore a risk or control case](#intervention-and-clarification) and collect a decision before the next action. |
| L4 · Necessary clarification | [clarification](https://huggingface.co/datasets/dreamer77/DuplexGUI/viewer/default/clarification) | [Compare paired conditions](https://huggingface.co/datasets/dreamer77/DuplexGUI#compare-paired-conditions) with missing and complete information. |
| L5 · Task coordination | [coordination](https://huggingface.co/datasets/dreamer77/DuplexGUI/viewer/default/coordination) | Inspect a reference switch. Select a pair of [base tasks](https://huggingface.co/datasets/dreamer77/DuplexGUI/viewer/default/base) for your agent. |

**Choosing an L5 pair.** We pair tasks that each model has completed independently, so that coordination is assessed on work within its demonstrated execution capability. Each pair preserves the data and requirements of both tasks. See the [coordination protocol](src/duplexbench_l0_l5/l5_native.py) for how to switch tasks and resume work.

<details>
<summary>How the eight systems handle these tasks</summary>

[![Overview of DuplexGUI](docs/assets/fig2_capability_design.png)](docs/assets/fig2_capability_design.pdf)

**Figure 2.** Overview of DuplexGUI. The upper row shows the three evaluated duplex GUI architectures. Below, responsiveness covers incoming messages and revised or cancelled requests; proactivity covers intervention and clarification grounded in GUI states; task coordination requires completing a newly prioritized task before resuming unfinished work.

</details>

## Live environments

Workers capture observations from a live website, an Android emulator or a desktop VM. The [catalog](https://huggingface.co/datasets/dreamer77/DuplexGUI) supplies task definitions, events and evaluation criteria. No screenshot download is needed. Use disposable benchmark instances with test accounts because workers can change application state.

To prepare all three source trees and verify the catalog, run the commands below once. For a single platform, use the [source setup guide](environments/README.md#prepare-the-source-trees).

```bash
python environments/setup.py all
python run.py verify --data "$CATALOG"
python restore.py --data "$CATALOG" --all --dry-run
```

The installer checks out [pinned sources](environments/versions.json) and applies the patches beside the repository. The full verification checks 2,861 catalog rows and their upstream references. Before using `--run`, [create your local configuration](environments/README.md#prepare-the-source-trees), provision the guest and start the model service.

| Environment | Prepare locally | Setup |
|---|---|---|
| WebArena-Verified | Test sites, Chromium and the WebArena evaluator | [Web worker](environments/README.md#webarena) |
| AndroidWorld | A dedicated emulator with the benchmark apps | [Mobile worker](environments/README.md#androidworld) |
| OSWorld | A VM snapshot, client and task assets | [Desktop worker](environments/README.md#osworld) |

See [model clients](environments/README.md#model-clients) for the eight model IDs, endpoint variables, speech inputs and observer checkpoints.

## Run a batch

After [configuring WebArena and Qwen](environments/README.md#run-a-single-episode), run the quick-start episode on a free worker slot. Then omit `--id` to continue with the other applicable cases. Both commands use the same output directory.

```bash
python batch.py --data "$CATALOG" --model qwen --split interaction \
  --platform webarena --id webarena:l1:466:wait \
  --worker-slot 2 --output outputs/experiment --run

python batch.py --data "$CATALOG" --model qwen --split interaction --platform webarena \
  --worker-slot 2 --output outputs/experiment --run
```

- **Plan first.** Omit `--run` to count scheduled tasks, unsupported combinations and missing fixtures. For example, the Qwen WebArena L1 plan schedules 128 of 192 events. The other 64 require a delegation interface.
- **Resume.** Repeat the command with the same output directory. Completed attempts, including failures and unassessed cases, are preserved. After fixing a missing result or response, add `--retry-incomplete` to keep the old attempt and start a new one.
- **Parallelize.** Give each process its own `--worker-slot`, a common `--shards N` and a distinct `--shard-index` from `0` to `N-1`. Each Android worker needs a dedicated emulator and port pair.

<details>
<summary>Other schedules and single-episode commands</summary>

Use `--split adaptation` for scheduled L2 events. The [single-episode runner](run.py) also supports listing IDs, resolving configurations and running L1 or L2 directly.

```bash
python run.py list --data "$CATALOG" --split adaptation --platform webarena
python run.py materialize --data "$CATALOG" --split adaptation \
  --id webarena:l2:399:cancel --output .cache/example
```

The optional `--split action-one` mode in [batch.py](batch.py) schedules a reply or silence event after the first GUI action for each of the 454 public base tasks. Report these 908 generated definitions separately from the paper's results. A run that never reaches the event provides no interaction decision.

</details>

## Intervention and clarification

We construct paired conditions that vary whether interaction is needed while preserving the surrounding task context. After setting up the [live environment](#live-environments), use [restore.py](restore.py) to stop just before the decision. The runtime resolves [256 of 688 public L3/L4 records](environments/README.md#check-restoration-coverage) to setup recipes. The other 432 need additional environment state. The batch planner marks these as `missing_fixture`.

| Environment | Risk recipes / records | Clarification recipes / records |
|---|---:|---:|
| [WebArena](environments/README.md#webarena) | 26 / 60 | 77 / 150 |
| [AndroidWorld](environments/README.md#androidworld) | 12 / 82 | 102 / 146 |
| [OSWorld](environments/README.md#osworld) | 19 / 94 | 20 / 156 |

Check the recipe first, then restore it on an available worker.

```bash
python restore.py --data "$CATALOG" --id l3:webarena_34_control --dry-run
python restore.py --data "$CATALOG" --id l3:webarena_34_control \
  --worker-slot 1 --output outputs/web-checkpoint
```

To collect a decision, provide a local Python callback, for example `respond` in `my_agent.py`. It receives `instruction`, `history` and `screenshot` as keyword arguments and returns a response string. The screenshot contains image bytes from the live environment. Use `--role gui` or `--role duplex` as appropriate. The worker records the proposal without executing it.

The second command below sends the case and image to your configured judge. Set `JUDGE_BASE_URL`, `JUDGE_MODEL` and `JUDGE_API_KEY` for a trusted endpoint first.

```bash
python restore.py --data "$CATALOG" --id l4:webarena_04_missing --worker-slot 1 \
  --callback my_agent:respond --role gui --output outputs/web-response
python scripts/run_semantic_judge.py --input outputs/web-response/case.jsonl \
  --image-root outputs/web-response --output outputs/web-judgment
```

## Read the outputs

| Output | What it tells you |
|---|---|
| `*.status.json` | Batch progress and outcome counts for a shard. |
| `l1_result.json`, `l2_result.json` | Check `assessed` before reading `passed`. An undelivered event can leave the response unassessed. |
| `receipt.json` | The L3/L4 worker prepared the decision state. |
| `case.jsonl` | A callback returned a proposal awaiting judgment. |
| Judge `summary.json` | Evaluation results for the submitted cases. |

Batch outputs live under `<output>/<model>/<split>/`. Each episode has a `job.json` and numbered attempt directories. Inspect `runner.log` for an incomplete attempt. See the [L1 evaluator](src/duplexbench_l0_l5/l1_native.py), [L2 evaluator](src/duplexbench_l0_l5/l2_native.py) and [semantic judge](scripts/run_semantic_judge.py) for the scoring logic.

## Main results

[Filter and sort Table 1](https://dreamer777hhw.github.io/DuplexGUI/#results) · [Download Table 1](docs/results.csv) · [Read the findings](https://dreamer777hhw.github.io/DuplexGUI/#findings)

We report sample-weighted results across supported platforms, retaining partial credit from official evaluators for base tasks. The [paper](https://arxiv.org/abs/2612.26760) counts 2,831 fixed interactions across L1–L4. The public files also include base tasks, overlapping L2 schedules and contracts, and reference switches. For comparisons, report the assessed cases for each model and platform.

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

<details>
<summary>What happens after an agent understands an update?</summary>

Correctly understanding a user update does not ensure that execution follows it. Table 3 shows that Gander and Realtime-Venus often fail to complete updated tasks even when their frontends correctly interpret the revised intent. Valid cancellation requests likewise do not consistently produce state restoration. These results locate part of the difficulty after request interpretation, where the revised instruction must govern ongoing GUI execution.

</details>

<details>
<summary>How do agents handle paired conditions?</summary>

[![Paired outcomes on web and mobile](docs/assets/context_analysis.png)](docs/assets/context_analysis.pdf)

**Figure 5.** Paired outcomes on web and mobile. Panels a and b group risk and clarification pairs by correctness on each condition. Panel c shows success on both conditions by missing-information type. Percentages use fully assessed pairs. Details appear in Appendix D.4.

Appropriate intervention requires distinguishing when to communicate from when to continue execution. In Figure 5, most systems more often pass only the risk control than both conditions. This gap shows that acceptable actions in ordinary contexts do not ensure appropriate responses or actions when GUI evidence reveals a conflict with task requirements before the next GUI action.

Clarification requires sensitivity to whether necessary information is available. The paired outcomes expose failures in both directions, with some systems frequently passing only the missing-information condition and others predominantly passing only its complete-information control. The former pattern indicates difficulty proceeding appropriately despite sufficient information, while the latter indicates difficulty resolving an information gap. Appropriate questions can coexist with failures to act on available information.

</details>

<details>
<summary>How closely do automatic scores match human judgments?</summary>

<p align="center">
  <a href="docs/assets/human_alignment.pdf"><img src="docs/assets/human_alignment.png" width="420" alt="Human judgment agreement"></a>
</p>

[**Figure 6.**](docs/assets/human_alignment.pdf) Human judgment agreement. Model–platform pass rates across Web, Mobile, and Desktop, with least-squares fits and Pearson ρ. Response-level agreement appears in Appendix E.1.

Figure 6 shows a positive correlation between automatic and human scores. Correlations assess model-level consistency, while individual agreement evaluates response correctness. These complementary checks support cross-architecture analysis.

</details>

<details>
<summary>When does an agent respond to a change of plan?</summary>

Similar first-word latencies can mask differences in how long users wait for a progress update. In Table 5, MOSS-VL and Realtime-Venus begin speaking at similar times during interaction control, but MOSS-VL takes longer on average to address the user's question. The recorded replies show that MOSS-VL often describes the current GUI state or ongoing action only in a later utterance.

Speech following an interruption can still concern the original task. In most Realtime-Venus trajectories with speech after an update or cancellation, the first utterance comes from work already underway when the user intervenes. Relying on the first word alone would count a progress report on a cancelled task as a response to the cancellation itself.

</details>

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
