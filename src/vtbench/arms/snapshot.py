"""Immutable snapshots of source trees (arms and their dependencies).

A snapshot is the tree of a repository at a commit, with an optional patch applied and an optional archive of extra
files extracted on top. It is built once into the cache, under a directory named after its content key, and never
changed afterwards: two benches asking for the same commit, patch and archive share it.

Building: ``git archive`` of the commit (tracked symbolic links that point outside the tree are left out and listed in
the manifest), ``git apply`` of the patch, extraction of the archive, compilation of the Python files, then an atomic
rename into place. The manifest written beside the files records the key material and a digest of every file, so that
a freeze can prove the tree has not changed.
"""

from __future__ import annotations

import compileall
import datetime as _dt
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ..hashing import sha256_file, sha256_json, tree_digest

MANIFEST_NAME = ".vtbench_snapshot.json"
PATCH_BASE_PATTERN = re.compile(r"^# head: ([0-9a-f]{40})\b", re.MULTILINE)


class SnapshotError(Exception):
    pass


@dataclass(frozen=True)
class SnapshotRequest:
    source: str          # repository name of the machine configuration
    repository: Path     # its local clone
    ref: str
    patch: Path | None = None
    untracked: Path | None = None


@dataclass(frozen=True)
class Snapshot:
    key: str             # sha256 of the key material
    root: Path
    source: str
    commit: str
    patch_sha256: str | None
    untracked_sha256: str | None
    tree_sha256: str
    file_count: int

    def as_record(self) -> dict:
        return {
            "key": self.key,
            "source": self.source,
            "commit": self.commit,
            "patch_sha256": self.patch_sha256,
            "untracked_sha256": self.untracked_sha256,
            "tree_sha256": self.tree_sha256,
            "file_count": self.file_count,
        }


def _git(repository: Path, *args: str, stdout=subprocess.PIPE) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(["git", "-C", str(repository), *args], stdout=stdout, stderr=subprocess.PIPE,
                          env=env, check=False)


def resolve_commit(repository: Path, ref: str) -> str:
    result = _git(repository, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    if result.returncode != 0:
        raise SnapshotError(f"{repository}: ref '{ref}' is not a commit")
    return result.stdout.decode().strip()


def patch_base_commit(patch: Path) -> str | None:
    """Base commit written in the header of an archived worktree patch (``# head: <sha>``), if any."""
    match = PATCH_BASE_PATTERN.search(patch.read_text(encoding="utf-8", errors="replace")[:4096])
    return match.group(1) if match else None


def key_material(source: str, commit: str, patch_sha256: str | None, untracked_sha256: str | None) -> dict:
    return {"source": source, "commit": commit, "patch_sha256": patch_sha256, "untracked_sha256": untracked_sha256}


def snapshot_dir_name(source: str, commit: str, key: str) -> str:
    return f"{source}-{commit[:10]}-{key[:12]}"


def _extract_commit(repository: Path, commit: str, dest: Path) -> list[str]:
    """Extract the tree of ``commit`` into ``dest``; return the symbolic links that were left out.

    A tracked symbolic link that points outside the tree (an absolute path, or ``..`` beyond the root) is not
    extracted: it would make the snapshot depend on the machine, and code imported through it would escape the
    isolation check. Every other member goes through the ``data`` extraction filter of ``tarfile``.
    """
    result = _git(repository, "archive", "--format=tar", commit)
    if result.returncode != 0:
        raise SnapshotError(f"git archive {commit} failed: {result.stderr.decode().strip()}")
    skipped: list[str] = []

    def keep_inside(member: tarfile.TarInfo, path: str):
        try:
            return tarfile.data_filter(member, path)
        except (tarfile.AbsoluteLinkError, tarfile.LinkOutsideDestinationError):
            skipped.append(member.name)
            return None

    with tarfile.open(fileobj=io.BytesIO(result.stdout), mode="r:") as archive:
        archive.extractall(dest, filter=keep_inside)
    return sorted(skipped)


def _apply_patch(patch: Path, dest: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    # Run outside any repository: git apply then patches the plain directory given as working directory.
    env["GIT_CEILING_DIRECTORIES"] = str(dest.parent)
    result = subprocess.run(["git", "apply", "--whitespace=nowarn", str(patch.resolve())], cwd=dest,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, check=False)
    if result.returncode != 0:
        raise SnapshotError(f"git apply {patch} failed: {result.stderr.decode().strip()}")


def _extract_untracked(archive_path: Path, dest: Path) -> None:
    with tarfile.open(archive_path, mode="r:*") as archive:
        archive.extractall(dest, filter="data")


def _make_read_only(root: Path) -> None:
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            mode = path.stat().st_mode
            path.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def _load_manifest(root: Path) -> dict:
    return json.loads((root / MANIFEST_NAME).read_text(encoding="utf-8"))


def _from_manifest(root: Path, manifest: dict) -> Snapshot:
    return Snapshot(
        key=manifest["key"], root=root, source=manifest["source"], commit=manifest["commit"],
        patch_sha256=manifest["patch_sha256"], untracked_sha256=manifest["untracked_sha256"],
        tree_sha256=manifest["tree_sha256"], file_count=manifest["file_count"],
    )


def ensure_snapshot(request: SnapshotRequest, cache_dir: Path) -> tuple[Snapshot, bool]:
    """Return the snapshot of the request, building it when absent; the flag tells whether it was built now."""
    commit = resolve_commit(request.repository, request.ref)
    patch_sha = sha256_file(request.patch) if request.patch else None
    untracked_sha = sha256_file(request.untracked) if request.untracked else None
    if request.patch:
        base = patch_base_commit(request.patch)
        if base is not None and base != commit:
            raise SnapshotError(f"{request.patch}: patch made on {base[:10]}, arm ref resolves to {commit[:10]}")
    key = sha256_json(key_material(request.source, commit, patch_sha, untracked_sha))
    final = cache_dir / snapshot_dir_name(request.source, commit, key)
    if (final / MANIFEST_NAME).is_file():
        return _from_manifest(final, _load_manifest(final)), False

    cache_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".building-", dir=cache_dir))
    try:
        tree = work / "tree"
        tree.mkdir()
        skipped_links = _extract_commit(request.repository, commit, tree)
        if request.patch:
            _apply_patch(request.patch, tree)
        if request.untracked:
            _extract_untracked(request.untracked, tree)
        digest, count = tree_digest(tree)
        manifest = {
            **key_material(request.source, commit, patch_sha, untracked_sha),
            "key": key,
            "ref": request.ref,
            "tree_sha256": digest,
            "file_count": count,
            "skipped_links": skipped_links,
            "built_at": _dt.datetime.now(_dt.UTC).isoformat(timespec="seconds"),
        }
        compileall.compile_dir(str(tree), quiet=1, workers=1)
        _make_read_only(tree)
        (tree / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        try:
            tree.rename(final)
        except OSError:
            if not (final / MANIFEST_NAME).is_file():
                raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return _from_manifest(final, _load_manifest(final)), True


def verify_snapshot(snapshot: Snapshot) -> str | None:
    """Recompute the file digest; return None when unchanged, else a description of the difference."""
    if not (snapshot.root / MANIFEST_NAME).is_file():
        return f"{snapshot.root}: snapshot missing"
    digest, count = tree_digest(snapshot.root, excluded_names=frozenset({MANIFEST_NAME}))
    if digest != snapshot.tree_sha256 or count != snapshot.file_count:
        return f"{snapshot.root}: files changed ({count} files, digest {digest[:12]} != {snapshot.tree_sha256[:12]})"
    return None
