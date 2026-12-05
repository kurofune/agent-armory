"""`scripts/upstream_paths.py` tells a renamed upstream skill from a deleted one."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

STORE = Path(__file__).resolve().parent.parent
TOOL = STORE / "scripts" / "upstream_paths.py"
REPO = "runpod/runpod-plugins-official"
OLD = "plugins/runpod/skills/pod-deploy/SKILL.md"
NEW = "plugins/runpod/skills/runpod-pod-deploy/SKILL.md"
SHA = "aaefc335babdf8b996772b656d6085d261544974"

FAKE_GH = """#!/usr/bin/env python3
import json, sys
routes = json.load(open({routes!r}))
endpoint = sys.argv[2]
if endpoint not in routes:
    sys.stderr.write("fake gh: no route for " + endpoint + "\\n")
    sys.exit(1)
print(json.dumps(routes[endpoint]))
"""


def fake_gh(tmp_path, head_files, commit_files=None):
    routes = {
        f"repos/{REPO}/git/trees/HEAD?recursive=1": {
            "truncated": False,
            "tree": [{"path": p, "type": "blob", "sha": "0" * 40} for p in head_files],
        },
        f"repos/{REPO}/commits?path=plugins/runpod/skills/pod-deploy&per_page=1": [{"sha": SHA}],
        f"repos/{REPO}/commits/{SHA}": {
            "sha": SHA,
            "commit": {"committer": {"date": "2026-11-05T15:50:46Z"}},
            "files": commit_files or [],
        },
    }
    (tmp_path / "routes.json").write_text(json.dumps(routes))
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text(FAKE_GH.format(routes=str(tmp_path / "routes.json")))
    gh.chmod(0o755)
    return bindir


def bundle_lock(tmp_path):
    lock = tmp_path / "skills-lock.json"
    lock.write_text(json.dumps({"version": 1, "skills": {"pod-deploy": {
        "source": REPO, "sourceType": "github", "skillPath": OLD, "computedHash": "x"}}}))
    return lock


def global_lock(tmp_path):
    lock = tmp_path / ".skill-lock.json"
    lock.write_text(json.dumps({"skills": {
        "pod-deploy": {"source": REPO, "sourceType": "github", "skillPath": OLD,
                       "skillFolderHash": "x"},
        "local-thing": {"source": "/somewhere", "sourceType": "local", "skillPath": "SKILL.md"},
    }}))
    return lock


def check(bindir, *locks):
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}
    return subprocess.run([sys.executable, str(TOOL), *map(str, locks)],
                          env=env, capture_output=True, text=True)


def test_a_path_still_upstream_passes(tmp_path):
    bindir = fake_gh(tmp_path, [OLD])
    result = check(bindir, bundle_lock(tmp_path))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "RENAMED" not in result.stdout and "DELETED" not in result.stdout


def test_a_renamed_skill_dir_fails_and_names_the_new_dir(tmp_path):
    bindir = fake_gh(tmp_path, [NEW], [
        {"filename": NEW, "previous_filename": OLD, "status": "renamed"},
        {"filename": "plugins/runpod/skills/runpod-pod-deploy/ref.md",
         "previous_filename": "plugins/runpod/skills/pod-deploy/ref.md", "status": "renamed"},
    ])
    lock = bundle_lock(tmp_path)
    result = check(bindir, lock)
    assert result.returncode == 1
    assert "RENAMED" in result.stdout
    assert "plugins/runpod/skills/runpod-pod-deploy" in result.stdout
    assert str(lock) in result.stdout


def test_a_deleted_skill_dir_fails_as_deleted(tmp_path):
    bindir = fake_gh(tmp_path, ["README.md"], [{"filename": OLD, "status": "removed"}])
    result = check(bindir, bundle_lock(tmp_path))
    assert result.returncode == 1
    assert "DELETED" in result.stdout
    assert "RENAMED" not in result.stdout


def test_reads_both_lock_formats(tmp_path):
    bindir = fake_gh(tmp_path, [NEW], [{"filename": NEW, "previous_filename": OLD, "status": "renamed"}])
    bundle = bundle_lock(tmp_path)
    glob = global_lock(tmp_path)
    result = check(bindir, glob, bundle)
    assert result.returncode == 1, result.stderr
    assert result.stdout.count("RENAMED") == 2
    assert str(glob) in result.stdout and str(bundle) in result.stdout
