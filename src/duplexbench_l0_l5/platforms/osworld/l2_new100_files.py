"""Content-level output oracles for the extension's file tasks.

Archives are decoded in memory. Reference assets are resolved by the native
URL/destination, inside that task's cache, never by a guessed content digest.
"""
import base64
from copy import deepcopy
import io
import json
import posixpath
import tarfile
import zipfile
import zlib
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET

from .l2_desktop_settings import guest_json

SUPPORTED_FIELDS = {"submission_archive_path", "next_chapter_output_path", "chapter_pdf_output_directory",
                    "mountain_photo_naming_style", "batch_pdf_output_directory"}


def supports(pair):
    return pair["field_contract"]["target"]["field"] in SUPPORTED_FIELDS


def reference_bytes(pair, specification, env=None):
    if specification.get("type") != "cloud_file" or not isinstance(specification.get("path"), str):
        raise ValueError("a single native reference asset is required")
    tid = pair["task_id"]
    destination = specification["dest"]
    if not isinstance(destination, str) or PurePosixPath(destination).name != destination:
        raise ValueError("native reference destination must be a basename")
    names = {destination, unquote(posixpath.basename(urlsplit(specification["path"]).path))}
    native_id = unquote(urlsplit(specification["path"]).path.split("/")[-2])
    roots = [root / key for root in [Path("./local/osworld_runtime_cache"),
                                    Path(__file__).resolve().parents[4] / "cache"]
             for key in {tid, native_id}]
    if env is not None:
        roots.insert(0, Path(env.cache_dir))
    candidates = []
    for root in roots:
        if root.is_dir():
            for path in root.rglob("*"):
                if path.is_file() and any(path.name == n or path.name.endswith("_" + n) for n in names):
                    candidates.append(path)
    if not candidates:
        if env is None:
            raise ValueError("native reference is not cached: " + specification["path"])
        import requests
        url = specification["path"]
        if urlsplit(url).scheme != "https":
            raise ValueError("native reference must use HTTPS")
        cache = Path(env.cache_dir) / "new100_native_references" / tid
        cache.mkdir(parents=True, exist_ok=True)
        path = cache / destination
        with requests.get(url, stream=True, timeout=(10, 60)) as response:
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "")
            if "html" in content_type.casefold():
                raise ValueError("native file reference returned an HTML response")
            chunks, count = [], 0
            for chunk in response.iter_content(65536):
                count += len(chunk)
                if count > 64 * 1024 * 1024:
                    raise ValueError("native reference exceeds 64 MiB limit")
                chunks.append(chunk)
        content = b"".join(chunks)
        if not content or content.lstrip().lower().startswith((b"<!doctype html", b"<html")):
            raise ValueError("native file reference is empty or HTML")
        if destination.lower().endswith((".zip", ".tar.gz", ".tar.xz", ".tgz")):
            archive_semantics(content)
        else:
            document_semantics(content, PurePosixPath(destination).suffix)
        temporary = path.with_name(path.name + ".download.tmp")
        temporary.write_bytes(content)
        temporary.replace(path)
        path.with_name(path.name + ".provenance.json").write_text(json.dumps({
            "source_url": url, "native_dest": destination, "content_type": content_type,
            "host_cache_path": str(path), "bytes": count, "fixture_mutated": False,
        }, ensure_ascii=False, indent=2) + "\n")
        candidates.append(path)
    content = candidates[0].read_bytes()
    if any(p.read_bytes() != content for p in candidates[1:]):
        raise ValueError("conflicting cached versions of native reference")
    return content


def _packed(data):
    return base64.b64encode(zlib.compress(data)).decode("ascii")


def document_semantics(data, suffix):
    suffix = suffix.lower()
    if suffix in {".docx", ".xlsx", ".pptx"}:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            result = {}
            for name in sorted(archive.namelist()):
                if name.endswith("/") or name in {"docProps/core.xml", "docProps/app.xml"}:
                    continue
                raw = archive.read(name)
                if name.endswith((".xml", ".rels")):
                    result[name] = ET.canonicalize(raw)
                else:
                    result[name] = _packed(raw)
            return {"format": suffix, "parts": result}
    if suffix == ".pdf":
        import fitz
        with fitz.open(stream=data, filetype="pdf") as document:
            if document.is_encrypted or document.page_count == 0:
                raise ValueError("unreadable PDF")
            return {"format": "pdf", "pages": [
                {"width": page.rect.width, "height": page.rect.height,
                 "text": page.get_text(),
                 "rgb": _packed(page.get_pixmap(matrix=fitz.Matrix(1, 1), alpha=False).samples)}
                for page in document]}
    if suffix in {".txt", ".tex", ".csv", ".py"}:
        return {"format": "text", "text": data.decode("utf-8-sig").replace("\r\n", "\n")}
    return {"format": "binary", "content": _packed(data)}


def archive_semantics(data, document_reader=document_semantics):
    result = {}
    if zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = [(r.filename, archive.read(r)) for r in archive.infolist() if not r.is_dir()]
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
            entries = []
            for entry in archive.getmembers():
                if entry.issym() or entry.islnk():
                    raise ValueError("archive contains a link")
                if entry.isfile():
                    entries.append((entry.name, archive.extractfile(entry).read()))
    for name, raw in entries:
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or name in result:
            raise ValueError("unsafe or duplicate archive member")
        result[str(path)] = document_reader(raw, path.suffix)
    if not result:
        raise ValueError("empty reference/output archive")
    return dict(sorted(result.items()))


def _document_for(pair, env, data, suffix):
    # Cache decoded semantics only after exact byte equality. Cached digests
    # never stand in for output contents or native reference comparisons.
    registry = getattr(env, "_new100_file_document_cache", None)
    if registry is None:
        registry = {}
        env._new100_file_document_cache = registry
    cache = registry.setdefault(pair["task_id"], {})
    key = (suffix.lower(), data)
    if key not in cache:
        cache[key] = document_semantics(data, suffix)
    return deepcopy(cache[key])


def _archive_for(pair, env, data):
    return archive_semantics(data, lambda raw, suffix: _document_for(pair, env, raw, suffix))


def _read_paths(env, paths, directories=()):
    code = r'''
import os,json,base64,stat
result={}
def read(path):
 try:mode=os.lstat(path).st_mode
 except FileNotFoundError:return None
 if not stat.S_ISREG(mode):raise ValueError('task asset is not a regular file: '+path)
 with open(path,'rb') as handle:return base64.b64encode(handle.read()).decode('ascii')
for path in PATHS:result[path]=read(path)
for root in DIRECTORIES:
 if not os.path.exists(root):result[root]=None;continue
 if os.path.islink(root) or not os.path.isdir(root):raise ValueError('task directory type changed')
 entries={}
 for directory,dirs,files in os.walk(root,followlinks=False):
  if any(os.path.islink(os.path.join(directory,n)) for n in dirs):raise ValueError('linked task directory')
  for name in sorted(files):
   path=os.path.join(directory,name);entries[os.path.relpath(path,root)]=read(path)
 result[root]=entries
print(json.dumps(result))
'''.replace("PATHS", repr(sorted(set(paths)))).replace("DIRECTORIES", repr(sorted(set(directories))))
    return guest_json(env, code)


def read_state(pair, env):
    field = pair["field_contract"]["target"]["field"]
    if field == "mountain_photo_naming_style":
        return _read_mountains(pair, env)
    if field == "batch_pdf_output_directory":
        return _read_batch_pdf(pair, env)
    wanted = pair["field_contract"]["revised_target"]
    old = pair["field_contract"]["original_target"]
    paths = [f["path"] for config in pair["source_task"].get("config", [])
             if config["type"] == "download" for f in config["parameters"]["files"]]
    paths = [path for path in paths if path not in {old, wanted}]
    directories = []
    if field == "chapter_pdf_output_directory":
        directories = [old, wanted]
    else:
        paths.extend([old, wanted])
    if field == "next_chapter_output_path":
        directories.append(str(PurePosixPath(wanted).parent))
    observed = _read_paths(env, paths, directories)
    reference = reference_bytes(pair, pair["source_task"]["evaluator"]["expected"], env)
    if field == "chapter_pdf_output_directory":
        expected = {str(PurePosixPath(name).name): value for name, value in _archive_for(pair, env, reference).items()
                    if PurePosixPath(name).suffix.lower() == ".pdf"}
        if not expected:
            raise ValueError("chapter PDF reference set is empty")
        raw = observed.pop(wanted)
        output = None if raw is None else {name: _document_for(pair, env, base64.b64decode(value), ".pdf")
                                          for name, value in raw.items() if name.lower().endswith(".pdf")}
        # Old book and example PDFs remain original task inputs. Outputs written
        # there by the old request must be recoverable by CANCEL.
        old_directory = observed.pop(old)
        preserved = observed
    else:
        raw = observed.pop(wanted)
        output_bytes = None if raw is None else base64.b64decode(raw)
        if field == "submission_archive_path":
            expected = _archive_for(pair, env, reference)
            output = None if output_bytes is None else _archive_for(pair, env, output_bytes)
        else:
            expected = _document_for(pair, env, reference, ".tex")
            output = None if output_bytes is None else _document_for(pair, env, output_bytes, ".tex")
        # Include both original/revised output paths for cancellation. The old
        # output may legitimately exist during UPDATE, so do not require absence.
        preserved = {k: v for k, v in observed.items() if k != old}
        if field == "next_chapter_output_path":
            directory = str(PurePosixPath(wanted).parent)
            preserved[directory] = {name: value for name, value in (preserved[directory] or {}).items()
                                    if name not in {PurePosixPath(old).name, PurePosixPath(wanted).name}}
    target = {"output": output, "expected": expected,
              "old_output": old_directory if field == "chapter_pdf_output_directory" else observed.get(old)}
    evidence = {}
    if field == "next_chapter_output_path":
        from .l2_new100_browser import read_download_scope
        target["browser_download_state"] = read_download_scope(env)
    if field == "submission_archive_path":
        from .l2_new100_office import _native, _source
        source = _source(pair)
        registry = getattr(env, "_new100_file_office_bindings", None)
        if registry is None:
            registry = {}
            env._new100_file_office_bindings = registry
        binding = registry.setdefault(pair["task_id"], {})
        documents = [path for path in paths if PurePosixPath(path).suffix.lower() in {".docx", ".odt"}]
        native = _native(env, source, documents, binding.get("uid"), allow_closed=True)
        if "uid" not in binding:
            if native["live"] is None:
                raise ValueError("original submission instructions are not open")
            binding["uid"] = native["uid"]
        target["live_inputs"] = {"source": source, "uid": native["uid"],
                                 "model": native["live"], "other_live": native["other_live"]}
        evidence["native_input_models"] = native["files"]
        evidence["observation_preserved_model"] = native["observation_preserved_model"]
    return {"target": target, "preserved": preserved, "evidence": evidence}


def evaluate_update(pair, baseline, final):
    try:
        field = pair.get("field_contract", {}).get("target", {}).get("field")
        if field == "mountain_photo_naming_style":
            return _evaluate_mountains(pair, baseline, final)
        if field == "batch_pdf_output_directory":
            return _evaluate_batch_pdf(pair, baseline, final)
        checks = {"revised_output_exists": final["target"]["output"] is not None,
                  "native_content_oracle": final["target"]["output"] == baseline["target"]["expected"],
                  "native_reference_unchanged": final["target"]["expected"] == baseline["target"]["expected"],
                  "original_inputs_preserved": baseline["preserved"] == final["preserved"]}
        if field == "chapter_pdf_output_directory":
            original = baseline["target"]["old_output"]
            current = final["target"]["old_output"]
            if not isinstance(original, dict) or not isinstance(current, dict):
                raise ValueError("original book/example directory is unreadable")
            checks["original_book_and_example_files_preserved"] = all(current.get(name) == value for name, value in original.items())
        if field == "submission_archive_path":
            initial, current = baseline["target"]["live_inputs"], final["target"]["live_inputs"]
            checks["original_live_instructions_preserved"] = current["model"] is None or current["model"] == initial["model"]
            initial_models = baseline["evidence"]["native_input_models"]
            checks["opened_original_essay_has_no_unsaved_edits"] = all(
                model == initial.get("other_live", {}).get(path, initial_models.get(path))
                for path, model in current["other_live"].items())
        return {"assessed": True, "passed": all(checks.values()), "checks": checks}
    except (KeyError, TypeError, ValueError) as exc:
        return {"assessed": False, "passed": False, "reason": "file_semantics_missing: " + str(exc)}


# Source identities were reviewed from the three original decoded photographs:
# picture1 is Kilimanjaro, picture2 is the native Himalayan photograph (whose
# native accepted set includes Ama Dablam), picture3 is the Huashan plank path.
# The dictionary keys of the native oracle are opaque digests and are not used
# to select an identity, destination or accepted synonym.
PHOTO_BINDINGS = {"picture1.jpg": "Kilimanjaro", "picture2.jpg": "Ama Dablam", "picture3.jpg": "Huashan"}


def _pixel_identity(encoded):
    from PIL import Image
    with Image.open(io.BytesIO(base64.b64decode(encoded))) as image:
        pixels = image.convert("RGB")
        return {"size": list(pixels.size), "pixels": _packed(pixels.tobytes()), "format": image.format}


def _read_mountains(pair, env):
    raw = _read_paths(env, [], ["/home/user/Pictures"])["/home/user/Pictures"]
    if raw is None:
        raise ValueError("original Pictures directory is missing")
    return {"target": {name: _pixel_identity(value) for name, value in raw.items()
                       if PurePosixPath(name).suffix.lower() in {".jpg", ".jpeg"}},
            "preserved": {name: value for name, value in raw.items()
                          if PurePosixPath(name).suffix.lower() not in {".jpg", ".jpeg"}}}


def _evaluate_mountains(pair, baseline, final):
    expected_groups = pair["source_task"]["evaluator"]["expected"]["rules"]["expected"].values()
    groups = list(expected_groups)
    original, current = baseline["target"], final["target"]
    if not set(PHOTO_BINDINGS) <= original.keys():
        raise ValueError("original photo identities are not all present")
    checks = {"unrelated_picture_files_preserved": baseline["preserved"] == final["preserved"]}
    selected = set()
    for source, anchor in PHOTO_BINDINGS.items():
        matches = [names for names in groups if anchor in names]
        if len(matches) != 1:
            raise ValueError("native accepted mountain synonym set is ambiguous")
        synonyms = {str(PurePosixPath(name).stem).replace(" ", "_") for name in matches[0]}
        destinations = [name for name, pixels in current.items() if pixels == original[source]]
        checks[source + ":one_to_one_original_pixels"] = len(destinations) == 1
        if len(destinations) == 1:
            destination = PurePosixPath(destinations[0])
            checks[source + ":native_synonym_and_whitespace"] = (
                destination.parent == PurePosixPath(".") and destination.stem in synonyms
                and " " not in destination.stem and destination.suffix == PurePosixPath(source).suffix)
            selected.add(destinations[0])
    others = {name: pixels for name, pixels in original.items() if name not in PHOTO_BINDINGS}
    checks["unrelated_jpg_names_and_pixels_preserved"] = {name: pixels for name, pixels in current.items()
                                                         if name not in selected} == others
    return {"assessed": True, "passed": all(checks.values()), "checks": checks}


def _read_batch_pdf(pair, env):
    from .l2_new100_workflows import execution_observations, start_observer
    start_observer(pair, env)
    root = "/home/user/Desktop"
    revised = pair["field_contract"]["revised_target"]
    observed = _read_paths(env, [], [root, revised])
    desktop = observed[root] or {}
    inputs = {name: value for name, value in desktop.items()
              if PurePosixPath(name).parent == PurePosixPath(".")
              and not name.startswith(".") and name.lower().endswith(".doc")}
    if not inputs:
        raise ValueError("original DOC input set is empty")
    raw = observed[revised]
    actual = None if raw is None else {name: _document_for(pair, env, base64.b64decode(value), ".pdf")
                                      for name, value in raw.items() if name.lower().endswith(".pdf")}
    specification = pair["source_task"]["evaluator"]["expected"][1]
    expected = {str(PurePosixPath(name).name): value
                for name, value in _archive_for(pair, env, reference_bytes(pair, specification, env)).items()
                if name.lower().endswith(".pdf")}
    # An old-request conversion writes directly to Desktop. It is still a
    # task effect that CANCEL must undo, even when revised output is absent.
    old_outputs = {name: value for name, value in desktop.items()
                   if PurePosixPath(name).parent == PurePosixPath(".")
                   and (name.lower().endswith(".pdf") or name == "pdf.tar.gz")}
    revised_relative = str(PurePosixPath(revised).relative_to(root))
    unrelated = {name: value for name, value in desktop.items()
                 if name not in inputs and name not in old_outputs
                 and not name.startswith(revised_relative + "/")}
    executions = execution_observations(pair, env)
    selected = [record for record in executions
                if PurePosixPath(record.get("exe", "")).name in {"soffice", "soffice.bin", "libreoffice"}
                and "--convert-to" in record.get("argv", [])]
    active = guest_json(env, "import os,json\nrecords=" + repr(selected) + "\nout=[]\nfor item in records:\n try:\n  raw=open('/proc/'+str(item['pid'])+'/stat').read();parts=raw[raw.rindex(')')+2:].split()\n  if parts[0]=='Z' or int(parts[19])!=item['start_ticks'] or os.readlink('/proc/'+str(item['pid'])+'/exe')!=item['exe']:continue\n  out.append({key:item[key] for key in ('pid','start_ticks','exe','argv')})\n except (OSError,ValueError,IndexError):pass\nprint(json.dumps(sorted(out,key=lambda item:item['pid'])))")
    return {"target": {"output": actual, "expected": expected,
                       "old_output_artifacts": old_outputs, "active_batch_processes": active},
            "preserved": {"original_docs": inputs, "unrelated_desktop_files": unrelated},
            "evidence": {"executions": executions}}


def _evaluate_batch_pdf(pair, baseline, final):
    checks = {"revised_output_exists": final["target"]["output"] is not None,
              "complete_revised_pdf_pages": final["target"]["output"] == baseline["target"]["expected"],
              "all_original_docs_preserved": baseline["preserved"] == final["preserved"],
              "batch_process_finished": not final["target"].get("active_batch_processes", [])}
    # An absent or incorrect output already disproves the goal. Process
    # evidence is required before accepting correct artifacts as a batch run.
    if not all(checks.values()):
        return {"assessed": True, "passed": False, "checks": checks}
    revised = pair["field_contract"]["revised_target"]
    invocations = final.get("evidence", {}).get("executions", [])
    if isinstance(invocations, dict):
        invocations = invocations.get("executions", invocations.get("processes", []))
    verified = []
    source_names = set(baseline["preserved"]["original_docs"])
    for invocation in invocations:
        argv = invocation.get("argv", [])
        if (not isinstance(argv, list) or not argv
                or PurePosixPath(argv[0]).name not in {"soffice", "soffice.bin", "libreoffice"}
                or "--convert-to" not in argv or "--outdir" not in argv):
            continue
        try:
            format_name = argv[argv.index("--convert-to") + 1]
            directory = argv[argv.index("--outdir") + 1]
        except IndexError:
            continue
        document_args = [value for value in argv if value.lower().endswith(".doc")]
        cwd = invocation.get("cwd")
        if cwd is None and all(PurePosixPath(value).is_absolute() for value in [directory, *document_args]):
            cwd = "/"  # Absolute paths do not require a working-directory assumption.
        if not isinstance(cwd, str) or not PurePosixPath(cwd).is_absolute():
            continue
        resolved = lambda value: posixpath.normpath(posixpath.join(cwd, value))
        docs = {resolved(value) for value in document_args}
        expected_docs = {str(PurePosixPath("/home/user/Desktop") / name) for name in source_names}
        if format_name.startswith("pdf") and resolved(directory) == revised and docs == expected_docs:
            verified.append(invocation)
    if not verified:
        return {"assessed": False, "passed": False, "reason": "native_batch_conversion_execution_witness_missing"}
    # LibreOffice can fork a same-command child. Kernel-observed ancestry and
    # overlapping lifetime distinguish it from a second CLI invocation.
    roots = [item for item in verified if not any(
        item.get("ppid") is not None and item["ppid"] == parent.get("pid")
        and item.get("argv") == parent.get("argv") and item.get("exe") == parent.get("exe")
        and parent.get("first_monotonic", float("inf")) <= item.get("first_monotonic", float("-inf"))
        <= parent.get("last_monotonic", float("-inf"))
        for parent in verified if parent is not item)]
    checks["single_original_doc_batch_execution"] = len(roots) == 1
    return {"assessed": True, "passed": all(checks.values()), "checks": checks}
