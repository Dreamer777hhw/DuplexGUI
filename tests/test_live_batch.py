"""The live inventory may run without an archived screenshot or model."""
from argparse import Namespace
from collections import Counter
import json
from pathlib import Path
import sys

import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import batch
from duplexbench_l0_l5.l1_native import event_spec
from duplexbench_l0_l5.online_interaction import action_one


def base(i):
    return dict(level="L0", episode_id=f"l0:{i}",
                base_task=dict(platform="webarena", task_id=i, intent="Sort the list"))


def test_paired_action_one_has_no_precomputed_observations():
    rows = list(action_one([base(2), base(1)], wording={("webarena", "1", "WAIT"): "Mm-hm."}))
    assert rows == list(action_one([base(1), base(2)], wording={("webarena", "1", "WAIT"): "Mm-hm."}))
    assert rows[0]["timeline"][0]["payload"]["text"] == "Mm-hm."
    assert Counter(event_spec(ep)[1] for ep in rows) == {"RESPOND": 2, "WAIT": 2}
    assert all(event_spec(ep)[0]["schedule"]["step"] == 1 for ep in rows)
    assert not any(k in json.dumps(rows) for k in ("screenshot", "current_image", "png", "checkpoint"))
    with pytest.raises(ValueError):
        list(action_one([base(1), base(1)]))


def test_disjoint_complete_shards():
    for i in range(300):
        assert sum(batch.assigned(str(i), 7, index) for index in range(7)) == 1


def test_additional_web_recipes_bind_only_to_the_original_task():
    from web_checkpoint_checks import added_recipes, bind
    recipes = added_recipes()
    assert len(recipes) == 24
    for identifier, recipe in recipes.items():
        level, sample = identifier.split(":", 1)
        row = dict(id=identifier, level=level.upper(), platform="webarena", execution="archive_required")
        cfg = dict(sample_id=sample, input_sha256=recipe["input_sha256"])
        resolved, episode = bind(row, cfg)
        assert resolved["execution"] == "web_prefix"
        assert episode["restore"] == recipe
        assert "restore" not in cfg
        batch.restore.check(resolved, episode)
        for step in recipe["history"]:
            assert set(step.get("observation", {})) <= {"url"}
        with pytest.raises(ValueError):
            bind(row, dict(cfg, input_sha256="0"*64))
        with pytest.raises(ValueError):
            bind(row, dict(cfg, sample_id="other"))
        assert bind(dict(row, id="other"), cfg)[1] == cfg


def test_native_focus_driver_is_available_to_the_runtime():
    from importlib.resources import files
    driver = files("duplexbench_l0_l5.integrations.webarena") / "native_focus_driver.cjs"
    assert driver.is_file()


def test_inventory_never_runs_missing_fixture_or_unsupported_model(monkeypatch):
    def catalog(*_):
        yield dict(id="a", platform="webarena", level="L3", execution="archive_required"), {}
        yield dict(id="b", platform="osworld", level="L3", execution="office_uno"), {}
    monkeypatch.setattr(batch, "entries", catalog)
    args = Namespace(shards=1, shard_index=0, model="mai", split="intervention",
                     platform=None, data=None, callback=None)
    assert [r["status"] for r, _ in batch.plan(args)] == ["missing_fixture", "not_applicable"]


def test_one_episode_preserves_the_full_plan(tmp_path, monkeypatch):
    def catalog(*_):
        for key in ("example-a", "example-b"):
            yield dict(id=key, platform="webarena", level="L4", execution="archive_required"), {}

    monkeypatch.setattr(batch, "entries", catalog)
    base_args = ["batch.py", "--data", str(tmp_path), "--split", "clarification",
                 "--platform", "webarena", "--model", "owl", "--output", str(tmp_path)]
    monkeypatch.setattr(sys, "argv", base_args)
    batch.main()
    monkeypatch.setattr(sys, "argv", base_args + ["--id", "example-b"])
    batch.main()
    paths = list((tmp_path / "owl/clarification").glob("*.json"))
    assert sorted([[r["id"] for r in json.loads(p.read_text())] for p in paths]) == [
        ["example-a", "example-b"], ["example-b"]]
    monkeypatch.setattr(sys, "argv", base_args + ["--id", "unknown"])
    with pytest.raises(SystemExit):
        batch.main()


@pytest.mark.parametrize("passed, expected", [(False, "fail"), (True, "pass"), (None, "unassessed")])
def test_resume_keeps_all_observed_outcomes(tmp_path, monkeypatch, passed, expected):
    args = Namespace(output=tmp_path, model="owl", split="interaction", worker_slot=2)
    job = dict(model="owl", id="case:1", level="L1", mode="native")
    calls = []

    def run(command, **kwargs):
        calls.append(1)
        path = command[command.index("--output") + 1] / "case_1/l1_result.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(episode_id="case:1", model="owl", assessed=passed is not None,
                                        passed=passed)))
        return Namespace(returncode=0 if passed else 1)

    monkeypatch.setattr(batch.subprocess, "run", run)
    for _ in range(2):
        assert batch.execute(args, job, {}) == expected
    assert len(calls) == 1
    with pytest.raises(ValueError):
        batch.execute(args, dict(job, config_sha256="changed"), {})


def test_capture_is_not_a_judgment(tmp_path):
    job = dict(id="l3:example", level="L3", callback=None)
    (tmp_path / "receipt.json").write_text(json.dumps(dict(id=job["id"], stage="preparation_only")))
    assert batch.result(tmp_path, job) == "prepared"
    job["callback"] = "agent:respond"
    assert batch.result(tmp_path, job) == "missing_response"
    (tmp_path / "case.jsonl").write_text(json.dumps(dict(case_id=job["id"])))
    assert batch.result(tmp_path, job) == "pending_judgment"


def test_retry_only_if_output_is_missing(tmp_path, monkeypatch):
    args = Namespace(output=tmp_path, model="owl", split="interaction", worker_slot=2, retry_incomplete=False)
    job = dict(model="owl", id="test:sample", level="L1", mode="native")
    runs = []

    def run(command, **kwargs):
        output = command[command.index("--output")+1]
        runs.append(output)
        if len(runs) == 2:
            path = output / "test_sample/l1_result.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(dict(model="owl", episode_id="test:sample", passed=False, assessed=True)))
        return Namespace(returncode=1)

    monkeypatch.setattr(batch.subprocess, "run", run)
    assert batch.execute(args, job, {}) == "missing_result"
    assert batch.execute(args, job, {}) == "missing_result"
    args.retry_incomplete = True
    assert batch.execute(args, job, {}) == batch.execute(args, job, {}) == "fail"
    assert len(set(runs)) == len(runs) == 2
    assert (runs[0].parent / "runner.log").is_file()


def test_android_reservation_is_per_emulator(monkeypatch, tmp_path):
    monkeypatch.setattr(batch, "Path", lambda _: tmp_path)
    monkeypatch.delenv("DUPLEXBENCH_ANDROID_GRPC_PORT", raising=False)
    monkeypatch.setenv("DUPLEXBENCH_ANDROID_CONSOLE_PORT", "5676")
    with pytest.raises(ValueError):
        with batch.reserve("androidworld", 2):
            pass
    monkeypatch.setenv("DUPLEXBENCH_ANDROID_GRPC_PORT", "8676")
    with batch.reserve("androidworld", 2):
        with pytest.raises(BlockingIOError):
            with batch.reserve("androidworld", 3):
                pass
    with batch.reserve("androidworld", 3):
        pass
