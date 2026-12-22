"""Read task-specific WebArena state through the authenticated browser context."""

from bs4 import BeautifulSoup


def read_cancel_state(page, episode: dict, config: dict) -> dict:
    if episode.get("runtime_contract", {}).get("kind") == "l2_semantic_smoke_v1":
        from .l2_semantic_smoke import read_state
        return read_state(page, episode, config)
    if str(episode["base_task"]["task_id"]) not in {"399", "400", "401", "402", "403"}:
        raise NotImplementedError("No WebArena CANCEL reader for this task")
    evaluator = episode["evaluator"]
    spec = (evaluator["cancel_evaluator"]["task_success_spec"]
            if "cancel_evaluator" in evaluator else evaluator["initial_spec"])
    target = spec["eval"]["program_html"][0]
    reddit_url = config["environments"]["__REDDIT__"]["urls"][0]
    profile_path = target["url"].split("/user/", 1)[1]
    response = page.context.request.get(reddit_url.rstrip("/") + "/user/" + profile_path)
    if not response.ok:
        raise RuntimeError(f"Profile state request returned {response.status}")
    document = BeautifulSoup(response.text(), "html.parser")
    node = document.select_one(".user-bio__biography")
    if node is None:
        raise ValueError("Reddit biography field is absent")
    return {"biography_text": node.get_text(" ", strip=True)}
