# migrations.py — deterministic, versioned fixes for installed homes
#
# Copyright 2026 ockentap
# SPDX-License-Identifier: Apache-2.0
# Part of hermes-dynamic-memory — https://github.com/ockentap/hermes-dynamic-memory
"""Code migrations for the dynmem store.

Rules for adding one:

* A migration is a *mechanical* fix that must produce the same result on every
  home: renaming a field, normalising a known-bad line shape, backfilling a state
  marker. If it needs judgment about content, it is not a migration — ship a
  guide update or surface a notice for the local model instead.
* The function receives ``(home, state)`` and must be idempotent: a crash after
  a partial write is retried on the next start.
* Call ``upgrade.backup_file(home, path)`` before rewriting anything and treat a
  ``None`` return as a failed backup (raise; never replace without one), and
  ``upgrade.verify_index_preserved(before, after)`` before replacing the index. A
  migration that would drop an entry line must raise instead of writing.
* Record what it did in ``state`` only through the runner: the runner writes the
  receipt (``version:name``) after the function returns without raising.

Example:

    from . import upgrade

    def _example(home, state):
        index = home / "memories" / "MEMORY.md"
        before = index.read_text(encoding="utf-8")
        after = before.replace("\u2013", "\u2192")  # en dash → arrow, one bad shape
        if after == before:
            return
        missing = upgrade.verify_index_preserved(before, after)
        if missing:
            raise RuntimeError(f"would drop {len(missing)} entry line(s)")
        if upgrade.backup_file(home, index) is None:
            raise RuntimeError("backup failed; index not rewritten")
        index.write_text(after, encoding="utf-8")

    MIGRATIONS = [Migration("1.14.0", "example", _example)]
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass(frozen=True)
class Migration:
    """One versioned, deterministic fix."""

    version: str
    name: str
    apply: Callable[[Path, dict], None]


# The canonical dynmem preamble, identical to examples/MEMORY.template.md and the
# image seed. A home that predates the marker legend (or was created by the stock
# store and then converted) keeps its entries but never learns the format;
# this migration gives it the same header every fresh home gets.
INDEX_HEADER: tuple[str, ...] = (
    "# Dynamic Memory Index — dynmem",
    "# All memories are located in: {memories_dir}",
    "A keyword routing table, not the knowledge base: keywords map to a topic file here; read that file on a match.",
    "Absence from this index is not absence of knowledge.",
    "Search order: 1) match keywords 2) grep the live files 3) archived index (archived memories/archived-memories.md) 4) grep the archive 5) MCP helper 6) old conversations 7) skills and plugins 8) further out.",
    "Say what you searched before saying you don't have it.",
    "If the user installs an MCP, add it by name to 5 — e.g. mempalace.",
    "Markers: !!! standing rule — read it and follow it; never edit or move without asking · !! never edit or move without asking · ! never prune · none normal.",
    "Working on this index itself — these files are reached from here, not from their own entries:",
    "how-to-write-memories.md — what to save and skip, entry shape, keyword bounds, cap handling. Read before creating a memory.",
    "dynamic-memory-format-rules.md — arrow, delimiter, keyword and plugin rules. Read before editing an entry or this header.",
    "memory-rules-and-quirks.md — how the memory tool behaves: replace, patch, remove, denylist, pruning, quirks. Read when a write is refused.",
    "hook-false-positives.md — plugin hook blocks that hit innocent commands, and their workarounds.",
    "memory-retrieval-order.md — the search order and the file-grep command. Read when a search goes past this index.",
    "dynmem-watchdog.md — daily tally, eviction, archive, restore. Read before touching the archive.",
    "memory-consolidation-cron.md — the monthly index-clean job. Read before the monthly consolidation.",
    "memory-benchmark-methodology.md — how the memory benchmark is run and scored.",
)

_ANCHOR_PREFIX = "keyword,keyword,keyword"
_PATH_PREFIX = "# All memories are located in:"


def _norm(line: str) -> str:
    """Compare header lines without caring about spacing or the absolute path.

    The path line and the marker line are matched by their role, not their
    text: an older header carries a stale path and a briefer legend without
    the `!!!` entry, and both must be replaced by the canonical line.
    """
    text = " ".join(line.split())
    if text.startswith(_PATH_PREFIX):
        return "<PATH LINE>"
    if text.startswith("Markers:"):
        return "<MARKERS LINE>"
    return text


def _is_entry(line: str, upgrade_module=None) -> bool:
    """A template anchor or a route-shaped line — never just an arrow in prose."""
    stripped = line.strip()
    if stripped.startswith(_ANCHOR_PREFIX):
        return True
    try:
        if upgrade_module is None:
            try:
                from . import upgrade as upgrade_module
            except ImportError:  # loaded as a top-level module (tests, scripted checks)
                import upgrade as upgrade_module  # type: ignore[no-redef]
        return bool(upgrade_module.is_route_line(stripped))
    except Exception:
        return False


def _add_index_header(home: Path, state: dict) -> None:
    """Give a dynmem index that predates the marker legend its canonical header.

    Nothing is removed: the existing preamble is merged into the canonical one
    (an existing line wins verbatim), and any extra user note stays after it.
    A stock-store or prose MEMORY.md — no route line, no template anchor — is
    never touched.
    """
    try:
        from . import upgrade
    except ImportError:  # loaded as a top-level module (tests, scripted checks)
        import upgrade  # type: ignore[no-redef]

    index = Path(home) / "memories" / "MEMORY.md"
    try:
        before = index.read_text(encoding="utf-8")
    except OSError:
        return
    lines = before.splitlines()
    markers = next(
        (line for line in lines if line.strip().startswith("Markers:")), ""
    )
    if "!!!" in markers and "standing rule" in markers:
        return
    if not any(_is_entry(line) for line in lines):
        return

    cut = next(i for i, line in enumerate(lines) if _is_entry(line))
    header, body = lines[:cut], lines[cut:]

    canonical = [
        line.format(memories_dir=str(index.parent.resolve())) for line in INDEX_HEADER
    ]
    existing = {_norm(line): line for line in header if line.strip()}
    canonical_norms = {_norm(line) for line in canonical}
    # The path line is always the canonical one: an old home carries a stale
    # absolute path (or a profile that has since moved).
    merged = [
        line
        if _norm(line) in ("<PATH LINE>", "<MARKERS LINE>")
        else existing.get(_norm(line), line)
        for line in canonical
    ]
    extras = [line for line in header if line.strip() and _norm(line) not in canonical_norms]

    after = "\n".join(merged + extras + body).rstrip("\n") + "\n"
    if after == before:
        return

    missing = upgrade.verify_index_preserved(before, after)
    if missing:
        raise RuntimeError(f"would drop {len(missing)} entry line(s): {missing[:2]}")

    if upgrade.backup_file(Path(home), index) is None:
        raise RuntimeError("backup failed; index not rewritten")
    fd, tmp = tempfile.mkstemp(dir=str(index.parent), prefix=".mem_header_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(after)
        os.chmod(tmp, 0o600)
        os.replace(tmp, index)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


MIGRATIONS: list[Migration] = [
    Migration("1.15.2", "index-header-marker-legend", _add_index_header),
]
