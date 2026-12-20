# Tests for plugin/dynmem/always_read.py — the `!!!` marker injection.
#
# Copyright 2026 ockentap
# SPDX-License-Identifier: Apache-2.0
# Part of hermes-dynamic-memory.

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1] / "plugin" / "dynmem"


def _load():
    spec = importlib.util.spec_from_file_location("dynmem_always_read", PLUGIN_DIR / "always_read.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules["dynmem_always_read"] = module
    spec.loader.exec_module(module)
    return module


ar = _load()


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "memories").mkdir(parents=True)
    return home


def _index(home: Path, lines: str = "") -> None:
    (home / "memories" / "MEMORY.md").write_text(lines, encoding="utf-8")


def _topic(home: Path, name: str, body: str) -> None:
    (home / "memories" / name).write_text(body, encoding="utf-8")


RULE = "!!!rule,standing,every,session,five → rule.md\n"


def test_injects_tagged_file_and_nothing_else(tmp_path):
    home = _home(tmp_path)
    _index(home, RULE + "other,line,keyword,four,five → other.md\n")
    _topic(home, "rule.md", "The standing rule.")
    _topic(home, "other.md", "Ordinary reference.")

    block, injected, skipped = ar.build_block(home)

    assert injected == ["rule.md"]
    assert "The standing rule." in block
    assert "Ordinary reference." not in block
    assert skipped == []


def test_header_names_the_marker(tmp_path):
    home = _home(tmp_path)
    _index(home, RULE)
    _topic(home, "rule.md", "body")

    block, _, _ = ar.build_block(home)

    assert "ALWAYS-READ MEMORY" in block
    assert "!!!" in block


def test_no_tag_means_no_cost(tmp_path):
    home = _home(tmp_path)
    _index(home, "plain,line,keyword,four,five → plain.md\n")
    _topic(home, "plain.md", "body")

    block, injected, _ = ar.build_block(home)

    assert block == ""
    assert injected == []


def test_ascii_arrow_is_skipped(tmp_path):
    home = _home(tmp_path)
    _index(home, "!!!rule,standing,every,session,five -> rule.md\n")
    _topic(home, "rule.md", "body")

    block, injected, skipped = ar.build_block(home)

    assert injected == []
    assert any("ASCII" in reason for reason, _ in skipped)


def test_target_must_be_a_bare_filename(tmp_path):
    home = _home(tmp_path)
    _index(home, "!!!rule,standing,every,session,five → sub/rule.md\n")

    block, injected, skipped = ar.build_block(home)

    assert injected == []
    assert any("bare filename" in reason for reason, _ in skipped)


def test_missing_target_is_named_not_injected(tmp_path):
    home = _home(tmp_path)
    _index(home, RULE + "!!!gone,missing,keyword,four,five → gone.md\n")
    _topic(home, "rule.md", "body")

    block, injected, skipped = ar.build_block(home)

    assert injected == ["rule.md"]
    assert any(target == "gone.md" for _, target in skipped)
    assert "skipped by dynmem always-read" in block


def test_max_files_cap(tmp_path):
    home = _home(tmp_path)
    lines = "".join(
        f"!!!rule{i},standing,every,session,five → rule{i}.md\n" for i in range(3)
    )
    _index(home, lines)
    for i in range(3):
        _topic(home, f"rule{i}.md", "body")

    cfg = dict(ar.DEFAULTS, max_files=2)
    block, injected, skipped = ar.build_block(home, cfg)

    assert injected == ["rule0.md", "rule1.md"]
    assert any("over max_files" in reason for reason, _ in skipped)


def test_max_bytes_skips_oversized_file_and_says_so(tmp_path):
    home = _home(tmp_path)
    _index(home, RULE)
    _topic(home, "rule.md", "x" * 5000)

    cfg = dict(ar.DEFAULTS, max_bytes=1000)
    block, injected, skipped = ar.build_block(home, cfg)

    assert injected == []
    assert any("max_bytes" in reason for reason, _ in skipped)


def test_duplicate_target_injected_once(tmp_path):
    home = _home(tmp_path)
    _index(home, RULE + "!!!rule,again,keyword,four,five → rule.md\n")
    _topic(home, "rule.md", "body")

    _, injected, _ = ar.build_block(home)

    assert injected == ["rule.md"]


def test_hook_ignores_later_turns(tmp_path):
    home = _home(tmp_path)
    _index(home, RULE)
    _topic(home, "rule.md", "body")
    ar._home = lambda: home

    assert ar.pre_llm_call(is_first_turn=False, session_id="s") is None


def test_hook_skips_subagents(tmp_path):
    home = _home(tmp_path)
    _index(home, RULE)
    _topic(home, "rule.md", "body")
    ar._home = lambda: home

    assert ar.pre_llm_call(is_first_turn=True, parent_session_id="p", session_id="c") is None


def test_hook_injects_context_on_first_turn(tmp_path):
    home = _home(tmp_path)
    _index(home, RULE)
    _topic(home, "rule.md", "body")
    ar._home = lambda: home

    result = ar.pre_llm_call(is_first_turn=True, session_id="s", platform="telegram")

    assert result and "body" in result["context"]


def test_standalone_plugin_stands_down(tmp_path, monkeypatch):
    home = _home(tmp_path)
    _index(home, RULE)
    _topic(home, "rule.md", "body")
    ar._home = lambda: home
    (home / "config.yaml").write_text("plugins:\n  enabled: [memory-always-read]\n", encoding="utf-8")
    monkeypatch.setattr(
        ar,
        "_yaml_load",
        lambda path: {"plugins": {"enabled": ["memory-always-read"]}},
    )

    assert ar.pre_llm_call(is_first_turn=True, session_id="s") is None


def test_fail_open(tmp_path, monkeypatch):
    home = _home(tmp_path)
    ar._home = lambda: home
    monkeypatch.setattr(ar, "build_block", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))

    assert ar.pre_llm_call(is_first_turn=True, session_id="s") is None


def test_whole_block_fits_max_bytes_including_skip_note(tmp_path):
    home = _home(tmp_path)
    _index(home, RULE + "!!!gone,missing,keyword,four,five \u2192 gone.md\n")
    _topic(home, "rule.md", "x" * 500)
    cfg = dict(ar.DEFAULTS, max_bytes=1000)

    block, injected, skipped = ar.build_block(home, cfg)

    assert injected == ["rule.md"]
    assert len(block.encode("utf-8")) <= cfg["max_bytes"]
    assert "full text is sent to the model" in block
