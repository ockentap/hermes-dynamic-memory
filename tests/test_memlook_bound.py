# Tests for plugin/memlook — bounded injection and the walk cap.
#
# Copyright 2026 ockentap
# SPDX-License-Identifier: Apache-2.0
# Part of hermes-dynamic-memory.

from __future__ import annotations

import importlib.util
from pathlib import Path

PLUGIN_PATH = Path(__file__).resolve().parents[1] / "plugin" / "memlook" / "__init__.py"


def _load():
    spec = importlib.util.spec_from_file_location("memlook_under_test", PLUGIN_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


ml = _load()


def _store(tmp_path: Path) -> Path:
    store = tmp_path / "memories"
    store.mkdir()
    return store


def test_context_budget_is_bounded_and_skips_whole_files(tmp_path, monkeypatch):
    store = _store(tmp_path)
    (store / "a.md").write_text("A" * 300, encoding="utf-8")
    (store / "b.md").write_text("B" * 300, encoding="utf-8")
    monkeypatch.setattr(ml, "_store", lambda: store)

    text = ml.context_for(["a.md", "b.md"], budget=450)

    assert "### memory: a.md" in text
    assert "### memory: b.md" not in text
    assert "omitted by memlook CONTEXT_BUDGET=450" in text
    assert "b.md" in text
    assert len(text) <= 450


def test_default_budget_is_set():
    assert ml.CONTEXT_BUDGET is not None
    assert ml.CONTEXT_BUDGET > 0
    assert ml.MAX_ENGRAMS >= 1
    assert ml.MAX_QUEUE >= ml.MAX_FILES


def test_walk_stops_at_max_enagrams(tmp_path, monkeypatch):
    store = _store(tmp_path)
    (store / "MEMORY.md").write_text(
        "alpha beta gamma delta epsilon \u2192 hub.md\n", encoding="utf-8"
    )
    (store / "hub.md").write_text(
        "alpha beta gamma delta epsilon \u2192 child0.md\n", encoding="utf-8"
    )
    for i in range(20):
        (store / f"child{i}.md").write_text(f"leaf {i} body\n", encoding="utf-8")
    monkeypatch.setattr(ml, "_store", lambda: store)
    # Every routing call returns the next three leaves as 'children'.
    calls = {"n": 0}

    def fake_call(system, user, max_tokens=1200):
        kids = [f"child{(calls['n'] * 3 + j) % 20}.md" for j in range(3)]
        calls["n"] += 1
        return '{"files": [' + ",".join('"' + k + '"' for k in kids) + "]}"

    def fake_children(store_arg, name):
        if name == "hub.md":
            return ["child0.md"]
        return []

    monkeypatch.setattr(ml, "_call", fake_call)
    monkeypatch.setattr(ml, "children", fake_children)

    res = ml.walk("alpha question", start=["hub.md"])

    assert len(res["files"]) <= ml.MAX_ENGRAMS
    assert calls["n"] <= ml.MAX_QUEUE


def test_walk_never_calls_model_more_than_queue_cap(tmp_path, monkeypatch):
    store = _store(tmp_path)
    names = [f"n{i}.md" for i in range(ml.MAX_QUEUE + 10)]
    for name in names:
        (store / name).write_text(
            "alpha beta gamma delta epsilon \u2192 leaf.md\n", encoding="utf-8"
        )
    monkeypatch.setattr(ml, "_store", lambda: store)
    calls = {"n": 0}

    def fake_call(system, user, max_tokens=1200):
        calls["n"] += 1
        return '{"files": [' + ",".join('"' + n + '"' for n in names[:3]) + "]}"

    monkeypatch.setattr(ml, "_call", fake_call)
    monkeypatch.setattr(ml, "children", lambda store_arg, name: names[:3])

    res = ml.walk("alpha question", start=["n0.md"])

    assert calls["n"] <= ml.MAX_TIER + ml.MAX_QUEUE
    assert len(res["files"]) <= ml.MAX_ENGRAMS
