# Environment and model setup

Start with the [catalog download](../README.md#quick-start). Run these commands from the DuplexGUI repository root with the driver virtual environment active.

## Prepare the source trees

Choose one setup path. If you have already run `python environments/setup.py all` in the [main guide](../README.md#live-environments), skip the checkout and verification commands below.

```bash
python environments/setup.py all
python run.py verify --data "$CATALOG"
python restore.py --data "$CATALOG" --all --dry-run
```

The first command checks out pinned revisions beside the repository and applies the local patches. Use a fresh parent directory. The script stops if a destination already exists. For a single platform, replace `all` with `webarena`, `osworld` or `androidworld`. Also prepare `androidworld-direct` for the MobileAgent worker and Android restoration. The two full-catalog checks resolve desktop files from the OSWorld checkout.

Install the upstream runtime dependencies and provision the corresponding sites, VM snapshots or emulator images locally. The repository pins the source revisions in [versions.json](versions.json). It does not distribute machine images, model weights, user sessions or site credentials. Use isolated benchmark instances with synthetic accounts, since the workers modify the guest state.

Before a live run on any platform, create a local configuration. This command preserves an existing file. Keep credentials in that local file or in the environment.

```bash
cp -n configs/config.example.json configs/config.json
```

## WebArena

Use [WebArena-Verified](https://github.com/ServiceNow/webarena-verified) to start the local sites. Install Xvfb and xclip on the host. The web worker can start its own display. Set `DUPLEXBENCH_XVFB` if the executable is outside your PATH.

```bash
python -m pip install -e '.[webarena]'
python -m playwright install chromium
python3.11 -m venv .venv-eval
.venv-eval/bin/python -m pip install -e ../webarena-verified
export DUPLEXBENCH_EVAL_PYTHON="$PWD/.venv-eval/bin/python"
```

Edit `configs/config.json` with the URLs and test accounts for your local sites. The [evaluator wrapper](../scripts/webarena_verified_cli.sh) uses the separate Python 3.11 environment.

## AndroidWorld

Set up the [AndroidWorld](https://github.com/google-research/android_world) AVD and its apps. The Qwen L1/L2 runtime overlays the [OpenMobile AndroidWorld files](https://github.com/njucckevin/OpenMobile-Code) on a pinned AndroidWorld checkout before applying our patch. The direct worker uses the [MobileAgent](https://github.com/X-PLUG/MobileAgent) tree for the other path, including the released Android restoration recipes. Point `DUPLEXBENCH_ANDROID_CONSOLE_PORT` and `DUPLEXBENCH_ANDROID_GRPC_PORT` to your dedicated emulator.

## OSWorld

Prepare the [OSWorld](https://github.com/xlang-ai/OSWorld) desktop VM and client. Set `OSWORLD_VM_PATH` and `OSWORLD_CLIENT_PASSWORD` locally. The loader resolves upstream task files by ID and SHA-256. Office checkpoints may also need their original document assets.

## Model clients

For the optional model clients, run `python environments/setup.py models` in the checkout. To fetch only a subset, use flags such as `--model ui_venus_2 --model mai`. The script checks out the [pinned client sources](model_sources.json) and applies the MAI-UI adapter patch. Install the dependencies for each selected model in its own environment and provide its weights or model endpoint separately.

For the Gander and Realtime-Venus clients, install `python -m pip install -e '.[webarena,frontends]'` in the driver environment. Set `GANDER_MODEL` to the served model name and `GANDER_REF_AUDIO` to the checkpoint's reference WAV. Set `VENUS_TOKENIZER_PATH` to the local Realtime-Venus-Omni tokenizer directory. These clients connect to separately deployed servers. Give the Android worker its own Python environment when its tokenizer version differs from the client's.

Set `DUPLEXBENCH_PLATFORM_PYTHON` to the interpreter for the current environment. The direct GUI clients read `DUPLEXBENCH_DIRECT_BASE_URL` and use `DUPLEXBENCH_WEB_PYTHON` for WebArena. The Qwen worker uses `DUPLEXBENCH_LOCAL_BASE_URL` and `DUPLEXBENCH_LOCAL_MODEL`. For Android, set `ANDROIDWORLD_L0_MODEL_BASE_URL` to the corresponding server.

| Client | `--model` | Additional inputs for `batch.py` |
|---|---|---|
| Qwen3.5, GUI-Owl, UI-Venus-2, MAI-UI | `qwen`, `owl`, `ui_venus_2`, `mai` | Configure the corresponding model endpoint and worker interpreter. |
| Gander, Realtime-Venus | `gander`, `venus` | For L1 and L2, pass `--model-url` and `--speech-map`. |
| MOSS-VL, MiniCPM-o | `moss`, `minicpm_o_4_5` | For L1, pass `--observer-python` and `--checkpoint` alongside the GUI backend. |

The speech map is a JSON object keyed by episode ID. Each entry needs local `base_audio` and `event_audio` paths. Gander also needs `base_asr` and `event_asr` transcript paths. For L3 and L4, provide your own [decision callback](../README.md#intervention-and-clarification).

## Run a single episode

Once your WebArena sites and Qwen endpoint are ready, use a fresh directory for each output.

```bash
export DUPLEXBENCH_LOCAL_BASE_URL=http://127.0.0.1:8125/v1
export DUPLEXBENCH_LOCAL_MODEL=Qwen3.5-9B
export DUPLEXBENCH_PLATFORM_PYTHON="$PWD/.venv/bin/python"
python run.py run --data "$CATALOG" --split interaction --id webarena:l1:466:wait \
  --model qwen --output outputs/interaction
python run.py run --data "$CATALOG" --split adaptation --id webarena:l2:399:cancel \
  --model qwen --output outputs/adaptation
```

Use the platform's own interpreter for mobile or desktop. For raw Qwen transport, point `DUPLEXBENCH_OPENAI_RAW_TOKENIZER` or `DUPLEXBENCH_ANDROID_RAW_TOKENIZER` at the matching local tokenizer.

## Check restoration coverage

The runtime resolves **256 of the 688 public L3/L4 records** to restoration recipes. The catalog embeds 232 recipes. For another 24 records marked `archive_required`, the loader verifies the task ID and input hash against [WebArena setup actions](web_checkpoints.json) before replay. The following counts describe recipe coverage. Each recipe still needs a working installation and its upstream assets.

| Environment | L3 recipes / records | L4 recipes / records | Still need fixtures |
|---|---:|---:|---:|
| WebArena | 26 / 60 | 77 / 150 | 107 |
| AndroidWorld | 12 / 82 | 102 / 146 | 114 |
| OSWorld | 19 / 94 | 20 / 156 | 211 |

The remaining 432 records retain task history and evaluation criteria. Exact replay requires additional initial state, such as an app database, a populated site or a source document. The batch runner lists these as `missing_fixture` and skips them. An archive owner can pass `--archive-root` to `restore.py` with a trusted original research checkout.

To check a single recipe offline, append `--dry-run` to one of these live commands. The desktop recipes check window and document state through native APIs.

```bash
python restore.py --data "$CATALOG" --id l3:webarena_34_control --worker-slot 1 \
  --output outputs/web-checkpoint
python restore.py --data "$CATALOG" --id l4:androidworld_22_missing \
  --output outputs/mobile-checkpoint
python restore.py --data "$CATALOG" --id l4:osworld_02_complete \
  --output outputs/desktop-checkpoint
```

For the callback and scoring commands, see [Intervention and clarification](../README.md#intervention-and-clarification).
