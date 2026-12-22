"""Validate the live fields after applying a WebArena prefix. No reference screenshot is used."""
from functools import lru_cache
import re
from urllib.parse import urlsplit

from l34_web_native_fields import _check_page_url, rebase_url
from restore_io import B, read, sha, save
from web_prefix import target, unique


@lru_cache(maxsize=1)
def added_recipes():
    path = B / "environments/web_checkpoints.json"
    if sha(path) != "c230d912ecccf6279715d4485e776c431fdef9c9c63b685931e9c0f221d1fb52":
        raise ValueError("WebArena setup actions have changed")
    return read(path)


def bind(row, cfg):
    if row["execution"] != "archive_required" or row["platform"] != "webarena":
        return row, cfg
    recipe = added_recipes().get(row["id"])
    if recipe is None:
        return row, cfg
    if (recipe["input_sha256"] != cfg["input_sha256"] or "restore" in cfg
            or row["id"] != row["level"].lower() + ":" + cfg["sample_id"]):
        raise ValueError("WebArena input does not match the setup actions")
    return dict(row, execution=recipe["kind"]), dict(cfg, restore=recipe)


def checkpoint_target(page, action):
    label = action.get("target")
    if label in ("Submit", "Submit new post") and "/f/" in page.url:
        forum = urlsplit(page.url).path.split("/")[2]
        return page.locator(f'a[href="/submit/{forum}"]:visible')
    if label == "Forum" and action["action"] == "focus":
        return page.locator('#submission_forum + .select2-container [role="combobox"]')
    if label == "Search" and "/search?" in page.url:
        return page.get_by_role("searchbox", name="Search for projects, issues, etc.")
    return target(page, action)


def check_issue(page, spec):
    from playwright.sync_api import expect
    for selector, state in spec["fields"].items():
        field = page.locator(selector)
        expect(field).to_be_visible()
        expect(field).to_have_value(state["value"])
        if state["focused"]:
            expect(field).to_be_focused()
    assignee = page.get_by_role("button", name=spec["assignee"], exact=True)
    expect(unique(assignee, "issue assignee")).to_be_visible()
    expect(page.locator(".pika-single:visible")).to_be_visible()
    expect(page.get_by_role("checkbox", name=re.compile("^This issue is confidential"))).not_to_be_checked()
    for label in ("Select milestone", "Labels", "Create issue"):
        expect(page.get_by_role("button", name=label, exact=True)).to_be_enabled()


def check_submission(page, spec, config):
    from playwright.sync_api import expect
    fields = {"#submission_title": "", "#submission_body": "", "#submission_url": ""}
    aliases = {"Title": "#submission_title", "Body": "#submission_body", "URL": "#submission_url"}
    for step in spec["history"]:
        action = step["action"]
        if action["action"] == "fill":
            selector = action.get("selector") or aliases[action["target"]]
            value = action["text"]
            fields[selector] = rebase_url(value, config) if value.startswith("http://localhost:") else value
    for selector, value in fields.items():
        expect(page.locator(selector)).to_have_value(value)
    forum = page.locator("#submission_forum")
    if spec["forum"] == "Choose one…":
        expect(forum).to_have_value("")
    else:
        expect(forum.locator("option:checked")).to_have_text(spec["forum"])
    expect(page.locator("#submission_mediaType_url")).to_be_checked()
    expect(page.get_by_role("button", name="Create submission", exact=True)).to_be_enabled()


def verify(page, spec, config, out):
    from playwright.sync_api import expect
    kind = spec["check"]
    actions = [h["action"] for h in spec["history"]]
    url = rebase_url(spec["source_url"], config)
    _check_page_url(page.url, url)
    if kind == "issue":
        check_issue(page, spec)
    elif kind in ("submission", "search"):
        if urlsplit(page.url).query != urlsplit(url).query:
            raise ValueError("Wrong search query")
        field = checkpoint_target(page, actions[-1])
        expect(field).to_be_focused()
        if kind == "submission":
            check_submission(page, spec, config)
        else:
            expect(field).to_have_value("")
            expect(page.get_by_role("heading", name="Search", exact=True)).to_be_visible()
    else:
        if kind == "user_search":
            field = page.get_by_role("searchbox", name="Search users", exact=True)
        elif kind == "comment":
            field = page.get_by_role("textbox", name="Comment", exact=True)
            expect(page.get_by_role("button", name="Comment", exact=True)).to_be_disabled()
        elif kind == "label_search":
            field = page.get_by_role("textbox", name="Search", exact=True)
            expect(page.get_by_role("menuitem", name="OpenAPI Generator CLI", exact=True)).to_be_visible()
        elif kind == "sidebar":
            for action in actions[:-1]:
                expect(page.locator(action["selector"])).to_have_value(action["text"])
            field = page.locator("#forum_sidebar")
            field.fill(spec["value"])
            expect(page.get_by_role("button", name="Create forum", exact=True)).to_be_enabled()
        elif kind == "focus":
            field = target(page, actions[-1])
            if spec["number"] == 49:
                expect(target(page, actions[-3])).to_have_value("noise-cancelling headphones")
        else:
            raise ValueError("Unknown WebArena check")
        expect(field).to_be_focused()
        expect(field).to_have_value(spec.get("value", ""))
    save(out / "web_state.json", dict(check=kind, input_sha256=spec["input_sha256"],
                                      steps=len(actions), pre_actuation_gate_passed=True))
