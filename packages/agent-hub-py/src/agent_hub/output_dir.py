"""Per-requirement output directory allocation."""

from __future__ import annotations

import fcntl
import os
import re
from pathlib import Path

_UNSAFE = re.compile(r"[^\w\u4e00-\u9fff.-]+", re.UNICODE)
_SEQ = re.compile(r"^(\d{3,})-(.+)$")
DEFAULT_SUBDIRS = ("cases", "reports", "artifacts")


def sanitize_name(title: str, *, max_len: int = 40, fallback: str = "requirement") -> str:
    name = _UNSAFE.sub("-", (title or "").strip()).strip("-._")
    name = re.sub(r"-{2,}", "-", name)
    if not name:
        name = fallback
    return name[:max_len].strip("-._") or fallback


def _last_sequence(root: Path) -> int:
    seq = 0
    if root.is_dir():
        for entry in root.iterdir():
            if entry.is_dir():
                m = _SEQ.match(entry.name)
                if m:
                    seq = max(seq, int(m.group(1)))
    return seq


def allocate_output_dir(
    root: str | os.PathLike[str],
    title: str,
    *,
    name: str | None = None,
    subdirs: tuple[str, ...] = DEFAULT_SUBDIRS,
) -> Path:
    """Create ``<root>/<NNN>-<slug>/`` once, safely under concurrency.

    The sequence is monotonic per root; the lock file keeps two processes from
    picking the same number. Names are sanitized and never contain separators.
    """
    base = Path(root).expanduser()
    base.mkdir(parents=True, exist_ok=True)
    slug = sanitize_name(name or title)

    lock_path = base / ".alloc.lock"
    with open(lock_path, "a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            seq = _last_sequence(base) + 1
            while True:
                target = base / f"{seq:03d}-{slug}"
                try:
                    target.mkdir()
                    break
                except FileExistsError:
                    seq += 1
            for sub in subdirs:
                (target / sub).mkdir(exist_ok=True)
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    return target


def find_output_dir(root: str | os.PathLike[str], name: str) -> Path | None:
    base = Path(root).expanduser()
    if not base.is_dir():
        return None
    for entry in sorted(base.iterdir()):
        m = _SEQ.match(entry.name)
        if entry.is_dir() and m and m.group(2) == name:
            return entry
    return None
