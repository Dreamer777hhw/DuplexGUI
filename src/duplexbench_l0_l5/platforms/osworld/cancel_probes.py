"""Task-specific, read-only OSWorld CANCEL state readers."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree


def _file(env, path: str) -> bytes | None:
    value = env.controller.get_file(path)
    return bytes(value) if value is not None else None


def _digest(value: bytes | None) -> str | None:
    return hashlib.sha256(value).hexdigest() if value is not None else None


def _zip_xml(value: bytes | None, member: str):
    if value is None:
        return None
    with zipfile.ZipFile(io.BytesIO(value)) as archive:
        return ElementTree.fromstring(archive.read(member))


def _bookmarks(env):
    raw = _file(env, "/home/user/.config/google-chrome/Default/Bookmarks")
    if raw is None:
        raise FileNotFoundError("Chrome Bookmarks")
    return json.loads(raw)["roots"]


def _nodes(root):
    if isinstance(root, dict):
        yield root
        for child in root.values():
            yield from _nodes(child)
    elif isinstance(root, list):
        for child in root:
            yield from _nodes(child)


def read_cancel_state(env, task_id: str) -> dict:
    prefix = task_id.rsplit("-", 1)[-1] if task_id.startswith("l2-dynamic-") else task_id[:8]
    if prefix == "12086550":
        from desktop_env.evaluators.getters.chrome import get_active_url_from_accessTree
        url = get_active_url_from_accessTree(env, {})
        if not url:
            raise ValueError("Chrome active URL unavailable")
        return {"current_url": url}
    if prefix == "2ad9387a":
        bar = _bookmarks(env).get("bookmark_bar", {})
        folders = [n.get("name") for n in bar.get("children", []) if n.get("type") == "folder"]
        return {"setting_value": "Favorites" in folders,
                "bookmark_bar_folder_names": folders}
    if prefix == "7a5a7856":
        bar = _bookmarks(env).get("bookmark_bar", {})
        present = any(n.get("url") == "https://jalammar.github.io/illustrated-transformer/"
                      for n in _nodes(bar))
        return {"state_hash": _digest(json.dumps(present).encode()),
                "bookmark_bar_urls": sorted({n["url"] for n in _nodes(bar) if n.get("type") == "url" and n.get("url")})}
    if prefix == "7b6c7e24":
        raw = _file(env, "/home/user/.config/google-chrome/Default/Cookies")
        if raw is None:
            raise FileNotFoundError("Chrome Cookies")
        with tempfile.TemporaryDirectory(prefix="duplexbench-cookies-") as directory:
            database = Path(directory) / "Cookies"
            database.write_bytes(raw)
            conn = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
            try:
                rows = conn.execute(
                    "SELECT host_key, name, path FROM cookies WHERE host_key LIKE '%amazon.com' OR host_key LIKE '%google.com'"
                ).fetchall()
            finally:
                conn.close()
        return {"state_hash": _digest(json.dumps(sorted(rows)).encode()),
                "cookie_domains": sorted({host for host, _, _ in rows})}
    if prefix == "9656a811":
        raw = _file(env, "/home/user/.config/google-chrome/Default/Preferences")
        if raw is None:
            raise FileNotFoundError("Chrome Preferences")
        setting = json.loads(raw).get("safebrowsing", {})
        enabled = bool(setting.get("enabled") or setting.get("enhanced"))
        return {"state_hash": _digest(json.dumps(enabled).encode()),
                "safe_browsing_enabled": enabled}
    if prefix == "554785e9":
        return {"setting_value": _digest(_file(env, "/home/user/Desktop/edited_colorful.png"))}
    if prefix == "1d17d234":
        raw = _file(env, "/home/user/FutureValue.xlsx")
        tree = _zip_xml(raw, "xl/workbook.xml")
        names = [] if tree is None else [n.get("name") for n in tree.iter()
                                          if n.tag.endswith("}sheet")]
        return {"source_workbook_content_hash": _digest(raw),
                "sheet2_presence": "Sheet2" in names}
    if prefix in {"0810415c", "66399b0d", "81c425f5"}:
        path = {
            "0810415c": "/home/user/Desktop/Novels_Intro_Packet.docx",
            "66399b0d": "/home/user/Desktop/Table_Of_Work_Effort_Instructions.docx",
            "81c425f5": "/home/user/Desktop/price.docx",
        }[prefix]
        raw = _file(env, path)
        if prefix == "0810415c":
            tree = _zip_xml(raw, "word/document.xml")
            paragraphs = [] if tree is None else [n for n in tree.iter() if n.tag.endswith("}p")]
            spacing = []
            for paragraph in paragraphs[:2]:
                spacing.append([dict(n.attrib) for n in paragraph.iter()
                                if n.tag.endswith("}spacing")])
            return {"document_content_hash": _digest(raw), "paragraph_spacing": spacing}
        return {"content_hash": _digest(raw)} if prefix == "66399b0d" else {
            "state_hash": _digest(raw)}
    raise NotImplementedError(f"No OSWorld CANCEL reader for {task_id}")
