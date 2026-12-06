"""Content hashes used by snapshots and freezes."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

SKIPPED_DIR_NAMES = frozenset({"__pycache__"})
CHUNK_BYTES = 1 << 20


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_json(value: Any) -> str:
    """JSON text with sorted keys and no spacing: equal values give equal text."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_json(value: Any) -> str:
    return sha256_bytes(canonical_json(value).encode("ascii"))


def iter_tree_files(root: Path, excluded_names: frozenset[str] = frozenset()):
    """Regular files under root, sorted by relative POSIX path, without bytecode caches."""
    files = []
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if any(part in SKIPPED_DIR_NAMES for part in rel.parts):
            continue
        if rel.name in excluded_names or not path.is_file():
            continue
        files.append((rel.as_posix(), path))
    files.sort()
    return files


def tree_digest(root: Path, excluded_names: frozenset[str] = frozenset(),
                include=None) -> tuple[str, int]:
    """sha256 over the sorted (relative path, file sha256) pairs of a tree; returns (digest, file count).

    ``include``: optional predicate on the relative POSIX path; files it refuses are left out."""
    digest = hashlib.sha256()
    count = 0
    for rel, path in iter_tree_files(root, excluded_names):
        if include is not None and not include(rel):
            continue
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(sha256_file(path).encode("ascii"))
        digest.update(b"\n")
        count += 1
    return digest.hexdigest(), count
