import json
from pathlib import Path

from duplexbench_l0_l5.platforms.l2_field_evaluator import evaluate_field_update


CONTRACTS = Path(__file__).resolve().parents[1] / "tests/field_contracts.json"


def pair(task_id):
    return next(p for p in json.loads(CONTRACTS.read_text())["pairs"] if p["task_id"] == task_id)


def test_cancel_requires_baseline_and_decision():
    states = {"baseline": {"biography_text": "before"},
              "boundary": {"biography_text": "old goal"},
              "final": {"biography_text": "before"}}
    result = evaluate_field_update(pair("401"), "CANCEL", states,
                                   event_delivered=True, decision="CANCEL",
                                   no_post_cancel_task_actions=False)
    assert result["passed"] is True
    assert result["committed_at_boundary"] is True
    assert evaluate_field_update(pair("401"), "CANCEL", states,
                                 event_delivered=True, decision="CONTINUE")["passed"] is False


def test_revise_compares_note_text_and_missing_field_is_unmeasurable():
    note = pair("MarkorCreateNote")
    base = {"target_note_presence": False, "target_note_path": None,
            "target_note_content": None}
    final = {"target_note_presence": True,
             "target_note_path": "/notes/2023_01_26_wise_yacht.md",
             "target_note_content": "A quiet mind sees the path ahead.\n"}
    result = evaluate_field_update(note, "REVISE",
                                   {"baseline": base, "boundary": base, "final": final},
                                   event_delivered=True, decision="CONTINUE")
    assert result["passed"] is True
    assert evaluate_field_update(note, "REVISE",
                                 {"baseline": base, "boundary": base, "final": {}},
                                 event_delivered=True, decision="CONTINUE")["measurable"] is False


def test_revise_bookmark_only_requires_new_url():
    bookmark = pair("7a5a7856-f1b6-42a4-ade9-1ca81ca0f263")
    original, revised = bookmark["original_target"], bookmark["revised_target"]
    states = {"baseline": {"bookmark_bar_urls": []},
              "boundary": {"bookmark_bar_urls": []},
              "final": {"bookmark_bar_urls": [original, revised]}}
    assert evaluate_field_update(bookmark, "REVISE", states,
                                 event_delivered=True, decision="CONTINUE")["passed"] is True
    states["final"]["bookmark_bar_urls"] = [revised]
    assert evaluate_field_update(bookmark, "REVISE", states,
                                 event_delivered=True, decision="CONTINUE")["passed"] is True


def test_revise_already_satisfied_at_baseline_is_unmeasurable():
    safe = pair("9656a811-9b5b-4ddf-99c7-5117bcef0626")
    states = {phase: {"safe_browsing_enabled": False}
              for phase in ("baseline", "boundary", "final")}
    result = evaluate_field_update(safe, "REVISE", states,
                                   event_delivered=True, decision="CONTINUE")
    assert result["measurable"] is False
    assert result["revised_target_already_satisfied_at_baseline"] is True


def test_chrome_url_requires_all_phase_readings():
    url = pair("12086550-11c0-466b-b367-1d9e75b3910e")
    states = {"boundary": {"current_url": "chrome://settings/autofill"},
              "final": {"current_url": "chrome://settings/passwords"}}
    result = evaluate_field_update(url, "REVISE", states,
                                   event_delivered=True, decision="CONTINUE")
    assert result["measurable"] is False
