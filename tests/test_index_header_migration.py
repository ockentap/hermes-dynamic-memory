# Tests for the index-header migration (the `!!!` legend on existing homes).
#
# Copyright 2026 ockentap
# SPDX-License-Identifier: Apache-2.0
# Part of hermes-dynamic-memory.

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1] / "plugin" / "dynmem"
EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "MEMORY.template.md"

if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, PLUGIN_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


up = _load("upgrade")
mig = _load("migrations")
MIGRATION = mig.MIGRATIONS[0]


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "memories").mkdir(parents=True)
    return home


def _write(home: Path, text: str) -> Path:
    path = home / "memories" / "MEMORY.md"
    path.write_text(text, encoding="utf-8")
    return path


OLD = (
    "# All memories are located in: /old/profile/memories\n"
    "keyword,keyword,keyword → file.md\n"
    "one two three four five → topic.md\n"
)


def test_old_index_gains_the_marker_legend(tmp_path):
    home = _home(tmp_path)
    path = _write(home, OLD)

    MIGRATION.apply(home, {})

    text = path.read_text(encoding="utf-8")
    assert "Markers: !!! standing rule" in text
    assert "Search order:" in text
    assert "# Dynamic Memory Index — dynmem" in text
    assert "one two three four five → topic.md" in text
    assert text.startswith("# Dynamic Memory Index")


def test_path_line_is_rewritten_to_this_home_once(tmp_path):
    home = _home(tmp_path)
    path = _write(home, OLD)

    MIGRATION.apply(home, {})

    text = path.read_text(encoding="utf-8")
    assert text.count("# All memories are located in:") == 1
    assert str((home / "memories").resolve()) in text
    assert "/old/profile/memories" not in text


def test_backup_is_kept(tmp_path):
    home = _home(tmp_path)
    _write(home, OLD)

    MIGRATION.apply(home, {})

    backups = list((home / "state" / "dynmem" / "backups").rglob("MEMORY.md"))
    assert backups, "migration must back up the index before rewriting it"
    assert backups[0].read_text(encoding="utf-8") == OLD


def test_idempotent(tmp_path):
    home = _home(tmp_path)
    path = _write(home, OLD)

    MIGRATION.apply(home, {})
    once = path.read_text(encoding="utf-8")
    before = path.stat().st_mtime_ns
    MIGRATION.apply(home, {})
    twice = path.read_text(encoding="utf-8")

    assert once == twice
    assert path.stat().st_mtime_ns == before


OLD_MARKERS = (
    "# All memories are located in: /opt/data/memories\n"
    "Search order: 1) match keywords 2) grep the live files\n"
    "Markers: !! never edit or move without asking · ! never prune · none normal.\n"
    "keyword,keyword,keyword → file.md\n"
    "one two three four five → topic.md\n"
)


def test_old_markers_line_is_replaced_not_duplicated(tmp_path):
    """Headers written before the `!!!` marker existed carry a briefer legend."""
    home = _home(tmp_path)
    path = _write(home, OLD_MARKERS)

    MIGRATION.apply(home, {})

    text = path.read_text(encoding="utf-8")
    assert text.count("Markers:") == 1
    assert "Markers: !!! standing rule" in text
    assert "Markers: !! never edit" not in text
    assert "one two three four five → topic.md" in text


def test_already_complete_header_is_untouched(tmp_path):
    home = _home(tmp_path)
    full = (EXAMPLES.read_text(encoding="utf-8")
            .replace("<MEMORIES_DIR>", str((home / "memories").resolve())))
    path = _write(home, full)

    MIGRATION.apply(home, {})

    assert path.read_text(encoding="utf-8") == full


def test_prose_index_is_never_touched(tmp_path):
    home = _home(tmp_path)
    prose = "# My notes\n\nToday I fixed the printer.\n"
    path = _write(home, prose)

    MIGRATION.apply(home, {})

    assert path.read_text(encoding="utf-8") == prose


def test_custom_note_survives(tmp_path):
    home = _home(tmp_path)
    note = "My own note above the entries.\n"
    path = _write(home, note + "one two three four five → topic.md\n")

    MIGRATION.apply(home, {})

    text = path.read_text(encoding="utf-8")
    assert note in text
    assert "Markers: !!! standing rule" in text


def test_header_matches_the_shipped_template():
    """migrations.INDEX_HEADER must not drift from examples/MEMORY.template.md."""
    template = EXAMPLES.read_text(encoding="utf-8").splitlines()
    anchor = next(i for i, line in enumerate(template) if line.strip().startswith("keyword,keyword,keyword"))
    expected = [line.replace("<MEMORIES_DIR>", "{memories_dir}") for line in template[:anchor] if not line.startswith("# Template line:")]
    assert list(mig.INDEX_HEADER) == expected


def test_prose_with_arrow_is_not_an_index(tmp_path):
    home = _home(tmp_path)
    prose = "# My notes\n\nThe flow goes here \u2192 notes.md and stops.\n"
    path = _write(home, prose)

    MIGRATION.apply(home, {})

    assert path.read_text(encoding="utf-8") == prose
