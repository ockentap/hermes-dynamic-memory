"""Tier-aware keyword gate: one keyword, one neuron, per tier.

T1 is MEMORY.md. T2 is the files the index points at, T3 the next hop, and so
on. Keywords may repeat across tiers; they must not repeat inside one tier.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import plugin  # noqa: E402
import tier_gate  # noqa: E402
from plugin import handle_pre_tool_call  # noqa: E402


def _store(tmp_path, index_lines, files):
    for name, body in files.items():
        (tmp_path / name).write_text(body, encoding="utf-8")
    (tmp_path / "MEMORY.md").write_text(
        "# index\n" + "\n".join(index_lines) + "\n", encoding="utf-8")
    return tmp_path


def test_t1_batch_duplicate_keyword_blocks(tmp_path, monkeypatch):
    store = _store(
        tmp_path,
        ["alpha beta gamma delta epsilon → a.md"],
        {"a.md": "# A\n", "c.md": "# C\n", "d.md": "# D\n"},
    )
    monkeypatch.setattr(plugin, "_memory_dir", lambda: store)
    result = handle_pre_tool_call("memory", {"operations": [
        {"action": "add", "content": "q1 q2 q3 q4 q5 → c.md"},
        {"action": "add", "content": "q1 q6 q7 q8 q9 → d.md"},
    ]})
    assert result.get("action") == "block"
    assert "q1" in result["message"]


def test_t1_duplicate_target_blocks(tmp_path, monkeypatch):
    store = _store(
        tmp_path,
        ["alpha beta gamma delta epsilon → a.md"],
        {"a.md": "# A\n", "b.md": "# B\n"},
    )
    monkeypatch.setattr(plugin, "_memory_dir", lambda: store)
    result = handle_pre_tool_call("memory", {"operations": [
        {"action": "add", "content": "zeta eta theta iota kappa → a.md"},
    ]})
    assert result.get("action") == "block"
    assert "already has an index line" in result["message"]


def test_t2_duplicate_across_tables_blocks(tmp_path):
    store = _store(
        tmp_path,
        ["alpha beta gamma delta epsilon → a.md",
         "zeta eta theta iota kappa → b.md"],
        {
            "a.md": "one two three four five → c.md\n",
            "b.md": "six seven eight nine ten → d.md\n",
            "c.md": "# C\n", "d.md": "# D\n",
        },
    )
    problem = tier_gate.check_store_write(
        store, store / "b.md", "one seven eight nine ten → d.md\n")
    assert problem and "tier 2" in problem


def test_same_keyword_in_lower_tier_is_allowed(tmp_path):
    store = _store(
        tmp_path,
        ["alpha beta gamma delta epsilon → a.md"],
        {
            "a.md": "one two three four five → c.md\n",
            "c.md": "one six seven eight nine → e.md\n",
            "e.md": "# E\n",
        },
    )
    # c.md is T3; reusing a T2 word is allowed.
    assert tier_gate.check_store_write(
        store, store / "e.md", "one six seven eight nine\n# E\n") is None


def test_existing_collision_is_grandfathered(tmp_path):
    store = _store(
        tmp_path,
        ["alpha beta gamma delta epsilon → a.md",
         "zeta eta theta iota kappa → b.md"],
        {
            "a.md": "one two three four five → c.md\n",
            "b.md": "one six seven eight nine → d.md\n",
            "c.md": "# C\n", "d.md": "# D\n",
        },
    )
    # b.md already carries the legacy collision; rewriting it with the same word
    # must not be blocked, or the store could never be repaired.
    assert tier_gate.check_store_write(
        store, store / "b.md", "one six seven eight nine → d.md\n") is None


def test_header_collision_at_same_tier_blocks(tmp_path):
    store = _store(
        tmp_path,
        ["alpha beta gamma delta epsilon → a.md",
         "zeta eta theta iota kappa → b.md"],
        {
            "a.md": "keywords: one,two,three,four,five\n# A\n",
            "b.md": "keywords: six,seven,eight,nine,ten\n# B\n",
        },
    )
    problem = tier_gate.check_store_write(
        store, store / "b.md",
        "keywords: one,six,seven,eight,nine\n# B\n")
    assert problem and "tier 2" in problem
