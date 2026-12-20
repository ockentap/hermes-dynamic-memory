# Tests for plugin/dynmem/upgrade.py — guide sync, migrations, notices.
#
# Copyright 2026 ockentap
# SPDX-License-Identifier: Apache-2.0
# Part of hermes-dynamic-memory.

from __future__ import annotations

import importlib.util
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1] / "plugin" / "dynmem"


def _load():
    spec = importlib.util.spec_from_file_location("dynmem_upgrade", PLUGIN_DIR / "upgrade.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


up = _load()
GUIDE = "how-to-write-memories.md"


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "memories").mkdir(parents=True)
    return home


def _bundle(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def test_first_run_adopts_existing_guide_without_writing(tmp_path):
    home = _home(tmp_path)
    target = home / "memories" / GUIDE
    target.write_text("local v1", encoding="utf-8")
    bundle = _bundle(tmp_path / "b1", {GUIDE: "local v1"})

    state = up.run(home, bundled_dir=bundle)

    assert target.read_text(encoding="utf-8") == "local v1"
    record = state["guides"][GUIDE]
    assert record["source"] == "adopted"
    assert record["sha"] == up.sha256_file(target)


def test_clean_update_replaces_and_backs_up(tmp_path):
    home = _home(tmp_path)
    target = home / "memories" / GUIDE
    target.write_text("v1", encoding="utf-8")
    up.run(home, bundled_dir=_bundle(tmp_path / "b1", {GUIDE: "v1"}))

    state = up.run(home, bundled_dir=_bundle(tmp_path / "b2", {GUIDE: "v2"}), force=True)

    assert target.read_text(encoding="utf-8") == "v2"
    assert state["guides"][GUIDE]["source"] == "updated"
    backups = list((home / "state" / "dynmem" / "backups").rglob(GUIDE))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "v1"


def test_user_edit_is_left_alone_and_reported(tmp_path):
    home = _home(tmp_path)
    target = home / "memories" / GUIDE
    target.write_text("v1", encoding="utf-8")
    up.run(home, bundled_dir=_bundle(tmp_path / "b1", {GUIDE: "v1"}))
    target.write_text("my own words", encoding="utf-8")

    state = up.run(home, bundled_dir=_bundle(tmp_path / "b2", {GUIDE: "v2"}), force=True)

    assert target.read_text(encoding="utf-8") == "my own words"
    assert any(n["code"] == "guide-diverged" and n["name"] == GUIDE for n in state["notices"])
    # The recorded sha still points at the last version the plugin wrote, so a
    # retry cannot silently overwrite the edit either.
    assert state["guides"][GUIDE]["sha"] == up.sha256_file(_bundle(tmp_path / "b1", {GUIDE: "v1"}) / GUIDE)


def test_deleted_guide_is_not_resurrected(tmp_path):
    home = _home(tmp_path)
    target = home / "memories" / GUIDE
    target.write_text("v1", encoding="utf-8")
    up.run(home, bundled_dir=_bundle(tmp_path / "b1", {GUIDE: "v1"}))
    target.unlink()

    state = up.run(home, bundled_dir=_bundle(tmp_path / "b2", {GUIDE: "v2"}), force=True)

    assert not target.exists()
    assert any(n["code"] == "guide-missing" for n in state["notices"])


def test_absent_guide_on_first_run_is_not_installed(tmp_path):
    home = _home(tmp_path)
    state = up.run(home, bundled_dir=_bundle(tmp_path / "b1", {GUIDE: "v1"}))

    assert not (home / "memories" / GUIDE).exists()
    assert GUIDE not in state["guides"]


def test_migration_runs_once_per_home(tmp_path):
    home = _home(tmp_path)

    class Fake:
        version = "1.14.0"
        name = "fake"
        calls = 0

        def apply(self, home, state):
            Fake.calls += 1
            (Path(home) / "migrated.txt").write_text("x", encoding="utf-8")

    original = up.migration_list
    up.migration_list = lambda: [Fake()]
    try:
        up.run(home, bundled_dir=tmp_path / "none", force=True)
        up.run(home, bundled_dir=tmp_path / "none", force=True)
    finally:
        up.migration_list = original

    assert Fake.calls == 1
    assert (home / "migrated.txt").read_text(encoding="utf-8") == "x"


def test_failed_migration_is_reported_and_retried(tmp_path):
    home = _home(tmp_path)

    class Boom:
        version = "1.14.0"
        name = "boom"
        calls = 0

        def apply(self, home, state):
            Boom.calls += 1
            raise RuntimeError("nope")

    original = up.migration_list
    up.migration_list = lambda: [Boom()]
    try:
        state = up.run(home, bundled_dir=tmp_path / "none", force=True)
        assert any(n["code"] == "migration-failed" for n in state["notices"])
        up.run(home, bundled_dir=tmp_path / "none", force=True)
    finally:
        up.migration_list = original

    assert Boom.calls == 2  # not recorded as done, so the next start retries


def test_verify_index_preserved_catches_a_dropped_route():
    before = "# index\nfoo bar baz qux corge \u2192 a.md\n!! standing rule \u2192 b.md\n"
    after = "# index\nfoo bar baz qux corge \u2192 a.md\n"

    assert up.verify_index_preserved(before, after) == ["!! standing rule \u2192 b.md"]
    assert up.verify_index_preserved(before, before) == []


def test_notice_is_injected_once_per_session(tmp_path, monkeypatch):
    home = _home(tmp_path)
    target = home / "memories" / GUIDE
    target.write_text("v1", encoding="utf-8")
    up.run(home, bundled_dir=_bundle(tmp_path / "b1", {GUIDE: "v1"}))
    target.write_text("mine", encoding="utf-8")
    up.run(home, bundled_dir=_bundle(tmp_path / "b2", {GUIDE: "v2"}), force=True)

    monkeypatch.setattr(up, "resolve_home", lambda: home)

    first = up.pre_llm_call(session_id="s1", is_first_turn=True)
    assert first and GUIDE in first["context"]
    assert up.pre_llm_call(session_id="s1", is_first_turn=True) is None


def test_bundled_guides_match_the_repo_examples():
    examples = Path(__file__).resolve().parents[1] / "examples" / "memories"
    guides = up.guide_files()
    assert guides, "plugin/dynmem/guides is empty"
    for rel, source in guides:
        reference = examples / rel
        assert reference.exists(), f"{rel} has no examples/memories counterpart"
        assert source.read_bytes() == reference.read_bytes(), f"{rel} drifted from examples/memories"


def test_first_run_existing_file_that_differs_from_shipped_is_user_owned(tmp_path):
    home = _home(tmp_path)
    target = home / "memories" / GUIDE
    target.write_text("my own edition", encoding="utf-8")
    bundle = _bundle(tmp_path / "b1", {GUIDE: "shipped v1"})

    state = up.run(home, bundled_dir=bundle, force=True)

    assert target.read_text(encoding="utf-8") == "my own edition"
    record = state["guides"][GUIDE]
    assert record["source"] == "user"
    assert record["owned"] is False
    assert any(n["code"] == "guide-diverged" for n in state["notices"])

    # A later shipped change still never overwrites the user's file.
    up.run(home, bundled_dir=_bundle(tmp_path / "b2", {GUIDE: "shipped v2"}), force=True)
    assert target.read_text(encoding="utf-8") == "my own edition"


def test_legacy_adopted_record_is_not_trusted(tmp_path):
    """Older state adopted any existing file without comparing to shipped bytes."""
    home = _home(tmp_path)
    target = home / "memories" / GUIDE
    target.write_text("my own edition", encoding="utf-8")
    state_file = home / "state" / "dynmem" / "upgrade.json"
    state_file.parent.mkdir(parents=True)
    state_file.write_text(
        '{"version": "1.15.5", "guides": {"%s": {"sha": "%s", "source": "adopted"}}}'
        % (GUIDE, up.sha256_file(target)),
        encoding="utf-8",
    )

    state = up.run(home, bundled_dir=_bundle(tmp_path / "b2", {GUIDE: "shipped v2"}), force=True)

    assert target.read_text(encoding="utf-8") == "my own edition"
    assert state["guides"][GUIDE]["source"] == "user"
    assert any(n["code"] == "guide-diverged" for n in state["notices"])


def test_user_archive_is_never_synced(tmp_path):
    archive = "archived memories/archived-memories.md"
    home = _home(tmp_path)
    target = home / "memories" / archive
    target.parent.mkdir(parents=True)
    target.write_text("my archive\none entry\n", encoding="utf-8")
    bundle = _bundle(tmp_path / "b1", {archive: "shipped archive template"})

    state = up.run(home, bundled_dir=bundle, force=True)

    assert target.read_text(encoding="utf-8") == "my archive\none entry\n"
    assert archive not in state.get("guides", {})
    assert not state.get("notices")


def test_backup_failure_blocks_replacement(tmp_path, monkeypatch):
    home = _home(tmp_path)
    target = home / "memories" / GUIDE
    target.write_text("v1", encoding="utf-8")
    up.run(home, bundled_dir=_bundle(tmp_path / "b1", {GUIDE: "v1"}))
    monkeypatch.setattr(up, "backup_file", lambda *a, **k: None)

    state = up.run(home, bundled_dir=_bundle(tmp_path / "b2", {GUIDE: "v2"}), force=True)

    assert target.read_text(encoding="utf-8") == "v1"
    assert any(n["code"] == "backup-failed" and n["name"] == GUIDE for n in state["notices"])


def test_route_line_structure_not_any_arrow():
    assert up.is_route_line("alpha beta gamma delta epsilon \u2192 topic.md")
    assert up.is_route_line("!!! alpha beta gamma delta epsilon \u2192 topic.md")
    assert not up.is_route_line("The flow goes here \u2192 topic.md")
    assert not up.is_route_line("Step one: open files \u2192 notes.md")
    assert not up.is_route_line("alpha beta gamma \u2192 topic.md")
    assert not up.is_route_line("alpha beta gamma delta epsilon \u2192 notes.txt")
    assert not up.is_index_text("a prose note about arrows\nwe use x \u2192 y here\n")
    assert up.is_index_text("# index\nalpha beta gamma delta epsilon \u2192 topic.md\n")


def test_legacy_comma_route_still_counts():
    assert up.is_route_line("alpha,beta,gamma,delta,epsilon \u2192 one.md")
