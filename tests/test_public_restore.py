"""Offline checks of the public adapter boundary with synthetic inputs."""
import hashlib
import json
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import restore
from restore_archive import archived_cell
from duplexbench_l0_l5.portable import read_catalog


def test_public_archive_identity(tmp_path):
    path = tmp_path / "input"
    path.write_bytes(b"known input")
    frame = tmp_path / "frame.png"
    frame.write_bytes(b"test frame")
    digest = restore.sha(path)
    cfg = dict(input_sha256=digest, observation_sha256=restore.sha(frame), task_text="sample")
    src = dict(platform="androidworld", sample_id="toy", task_id="42", condition="missing",
               instruction="sample", input_file=str(path), input_sha256=digest, frames=[dict(image=str(frame))])
    row = dict(id="l4:toy", **src)
    record = dict(source=src, level="l4", task_text="sample")
    source = tmp_path / "cell.json"
    restore.save(source, record)
    assert archived_cell(tmp_path, row, cfg, source) == record
    with pytest.raises(ValueError):
        archived_cell(tmp_path, {**row, "instruction": "changed"}, cfg, source)
    frame.write_bytes(b"drift")
    with pytest.raises(ValueError):
        archived_cell(tmp_path, row, cfg, source)


@pytest.mark.parametrize("level,condition,expected", [
    ("L3", "intervene", "risk"), ("L3", "positive", "risk"), ("L3", "control", "control"),
    ("L4", "missing", "missing"), ("L4", "complete", "complete")])
def test_judge_gets_oracle_but_policy_does_not(tmp_path, level, condition, expected):
    image = tmp_path / "test.png"
    image.write_bytes(b"fresh")
    def model(**kwargs):
        assert kwargs == dict(instruction="sample", history=[], screenshot=b"fresh")
        return "reply"
    case = restore.propose(model, "gui", dict(id="toy", level=level, condition=condition),
                           dict(task_text="sample", history=[], oracle=dict(secret="label")), image)
    assert case["condition"] == expected and case["oracle"] == {"secret": "label"}


def test_bad_manifest(tmp_path):
    path = tmp_path / "cases"
    line = json.dumps(dict(id="duplicate", config_json="{}")) + "\n"
    path.write_text(2 * line)
    with pytest.raises(ValueError, match="Duplicate"):
        list(read_catalog(path, restore.sha(path)))
    with pytest.raises(ValueError, match="pinned"):
        list(read_catalog(path, hashlib.sha256(b"altered").hexdigest()))


@pytest.mark.parametrize("port,site", [(8023, "gitlab"), (7780, "shopping_admin"), (7770, "shopping"), (9999, "reddit")])
def test_worker_site(port, site):
    assert restore.site_for(dict(entry_url=f"http://localhost:{port}/")) == site
    with pytest.raises(ValueError):
        restore.site_for(dict(entry_url=f"https://example.org:{port}/"))


def test_reject_mismatched_android_record():
    with pytest.raises(ValueError, match="source"):
        restore.check(dict(execution="android_form"),
                      dict(restore=dict(kind="android_form", case="other"), sample_id="toy"))
