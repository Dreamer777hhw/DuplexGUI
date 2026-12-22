"""Read task-scoped Android state without changing the foreground application."""

import hashlib
import posixpath
from pathlib import Path


def read_cancel_state(task, env, probe_id):
    from android_world.env import adb_utils, device_constants
    from android_world.utils import file_utils

    if probe_id == "androidworld.camera.video_record":
        response = adb_utils.issue_generic_request(
            ["shell", "ls", device_constants.VIDEOS_DATA], env.controller)
        adb_utils.check_ok(response)
        files = set(response.generic.output.decode().splitlines())
        return {"matching_video_count": len(files - set(task.before_videos))}
    if not probe_id.startswith("androidworld.markor."):
        raise NotImplementedError(f"No state reader for {probe_id}")

    root = device_constants.MARKOR_DATA
    name = task.params.get("file_name")
    revised_name = None
    if type(task).__name__ in {"MarkorDeleteNewestNote", "L2MarkorDeleteOrderedNote"}:
        name = task.initial_file_list_sorted[-1].file_name
        revised_name = task.initial_file_list_sorted[0].file_name
    if not name:
        raise ValueError("Official setup did not identify the target note")
    if file_utils.check_directory_exists(root, env.controller):
        response = adb_utils.issue_generic_request(
            ["shell", "find", root, "-type", "f"], env.controller)
        adb_utils.check_ok(response)
        all_paths = response.generic.output.decode().splitlines()
        paths = [p for p in all_paths
                 if posixpath.basename(p) == posixpath.basename(name)]
    else:
        paths, all_paths = [], []
    if len(paths) > 1:
        raise ValueError("Target note is ambiguous: duplicate file names")
    path = paths[0] if paths else None
    revised_present = (any(posixpath.basename(p) == posixpath.basename(revised_name)
                           for p in all_paths) if revised_name else None)
    digest = None
    content = None
    if path is not None:
        with file_utils.tmp_file_from_device(path, env.controller) as local:
            raw = Path(local).read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            content = raw.decode("utf-8")
    return {"target_note_presence": path is not None,
            "target_note_content_hash": digest, "target_note_content": content,
            "target_note_path": path,
            "revised_note_presence": revised_present}
