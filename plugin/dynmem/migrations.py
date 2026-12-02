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
* Call ``upgrade.backup_file(home, path)`` before rewriting anything, and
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
        upgrade.backup_file(home, index)
        index.write_text(after, encoding="utf-8")

    MIGRATIONS = [Migration("1.14.0", "example", _example)]
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass(frozen=True)
class Migration:
    """One versioned, deterministic fix."""

    version: str
    name: str
    apply: Callable[[Path, dict], None]


# No pending migrations. Add entries in ascending version order.
MIGRATIONS: list[Migration] = []
