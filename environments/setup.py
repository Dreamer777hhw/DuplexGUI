"""Prepare the pinned source trees used by the three GUI workers."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
VERSIONS = json.loads((HERE / "versions.json").read_text())


MODELS = json.loads((HERE / "model_sources.json").read_text())


def run(*args, cwd, env=None):
    subprocess.run(args, cwd=cwd, env=env, check=True)


def patch(directory, name):
    for flags in (["--check"], []):
        run("git", "apply", *flags, str(HERE / name), cwd=directory)


def prepare(spec, root, mirror, *, client=False):
    dest = root / spec["path"]
    if dest.exists():
        raise FileExistsError(f"Use a fresh workspace. Refusing to overwrite {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        path = Path(tmp)
        run("git", "init", "--quiet", cwd=path)
        source = mirror / spec["path"] if mirror else spec["repository"]
        run("git", "fetch", "--quiet", "--depth=1", str(source), spec["commit"], cwd=path)
        # Client code needs no LFS weights, example media or technical reports.
        env = dict(os.environ, GIT_LFS_SKIP_SMUDGE="1") if client else None
        run("git", "checkout", "--quiet", "--detach", spec["commit"], cwd=path, env=env)
        if "patch" in spec:
            patch(path, spec["patch"])
        path.rename(dest)
    print("Prepared", dest, spec["commit"], flush=True)


def overlay(root):
    dest = root / "third_party/openmobile_androidworld_runtime"
    if dest.exists():
        raise FileExistsError(dest)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        work = Path(tmp)
        for source in ("third_party/androidworld_openmobile_base", "vendor/OpenMobile-Code/AndroidWorld"):
            shutil.copytree(root / source, work, dirs_exist_ok=True, symlinks=True,
                            ignore=shutil.ignore_patterns(".git", "__pycache__"))
        patch(work, "androidworld.patch")
        work.rename(dest)
    print("Prepared", dest, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform", choices=[*VERSIONS, "all", "models"])
    parser.add_argument("--model", action="append", choices=sorted(MODELS), help="Model clients to install with 'models'")
    parser.add_argument("--mirror", type=Path, help="Read the pinned commits from existing local repositories")
    parser.add_argument("--root", type=Path, default=HERE.parents[1], help="Workspace containing the DuplexGUI checkout")
    args = parser.parse_args()
    root = args.root.resolve()
    if args.platform == "models":
        sources = {spec["path"]: spec for name in args.model or MODELS for spec in MODELS[name]}
        for spec in sources.values():
            prepare(spec, root, args.mirror.resolve() if args.mirror else None, client=True)
        return
    if args.model:
        parser.error("Use --model with the models subcommand")
    for key in (tuple(VERSIONS) if args.platform == "all" else [args.platform]):
        for spec in VERSIONS[key]:
            prepare(spec, root, args.mirror.resolve() if args.mirror else None)
        if key == "androidworld":
            overlay(root)


if __name__ == "__main__":
    main()
