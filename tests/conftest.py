from __future__ import annotations

import io
import os
import subprocess
import tarfile
from pathlib import Path

import pytest


def _git(repo: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env,
                          text=True).stdout.strip()


@pytest.fixture
def source_repo(tmp_path: Path) -> dict:
    """A small repository with a package, one commit, a patch on it and an archive of an extra file."""
    repo = tmp_path / "source"
    pkg = repo / "custom_components" / "demo"
    pkg.mkdir(parents=True)
    (repo / "custom_components" / "__init__.py").write_text("")
    (pkg / "__init__.py").write_text("")
    (pkg / "algo.py").write_text("GAIN = 1.0\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    commit = _git(repo, "rev-parse", "HEAD")
    (pkg / "algo.py").write_text("GAIN = 2.0\n")
    patch_body = _git(repo, "diff", "HEAD") + "\n"
    _git(repo, "checkout", "-q", "--", ".")
    patch = tmp_path / "arm.patch"
    patch.write_text(f"# worktree: somewhere\n# head: {commit} branch: (detached)\n{patch_body}")
    archive = tmp_path / "arm.untracked.tgz"
    with tarfile.open(archive, "w:gz") as tar:
        data = b"EXTRA = True\n"
        info = tarfile.TarInfo("custom_components/demo/extra.py")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return {"repo": repo, "commit": commit, "patch": patch, "archive": archive}
