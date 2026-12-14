# Engram size gate (7 KB hard ceiling) — write-time enforcement.
#
# The gate lives in _router_problem's engram branch: a content file (no route
# lines) whose resulting text exceeds ENGRAM_MAX_BYTES is refused, and the
# refusal teaches split-by-aspect / concise-rewrite. Routers are NOT size-gated.
# Matches verify_index.MAX_ENGRAM_CHARS so the gate and the audit agree.

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import plugin  # noqa: E402
from plugin import (  # noqa: E402
    ENGRAM_MAX_BYTES,
    _engram_size_problem,
    _router_problem,
    handle_pre_tool_call,
)


def _engram(body_chars: int) -> str:
    """A pure engram: title + Part-of line + prose, no route lines."""
    return "# Test engram\n\nPart of: test-neuron.md.\n\n" + ("x" * body_chars)


# --- unit: the size predicate -------------------------------------------------

def test_under_ceiling_passes():
    assert _engram_size_problem("/store/foo.md", _engram(1000)) is None


def test_over_ceiling_blocks_and_teaches():
    msg = _engram_size_problem("/store/foo.md", _engram(ENGRAM_MAX_BYTES + 500))
    assert msg is not None
    assert "engram refused" in msg
    assert str(ENGRAM_MAX_BYTES) in msg
    assert "split" in msg.lower()
    assert "concisely" in msg.lower()


def test_ceiling_matches_validator():
    # one number, two surfaces: the gate and verify_index must agree
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "verify_index",
        str(Path(__file__).resolve().parents[2] / "scripts" / "verify_index.py"),
    )
    vi = importlib.util.module_from_spec(spec)
    sys.modules["verify_index"] = vi
    spec.loader.exec_module(vi)
    assert ENGRAM_MAX_BYTES == vi.MAX_ENGRAM_CHARS


# --- unit: _router_problem routes engrams through the gate --------------------

def test_router_problem_oversized_engram():
    prob = _router_problem("/store/foo.md", _engram(ENGRAM_MAX_BYTES + 100))
    assert prob is not None and "engram refused" in prob


def test_router_problem_concise_engram():
    assert _router_problem("/store/foo.md", _engram(500)) is None


def test_router_not_size_gated(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin, "_memory_dir", lambda: tmp_path)
    (tmp_path / "child.md").write_text("# child\n", encoding="utf-8")
    # a routing table well over 7 KB must NOT hit the engram ceiling
    text = "\n".join(f"kw{i} alpha beta gamma delta → child.md" for i in range(400)) + "\n"
    assert len(text.encode("utf-8")) > ENGRAM_MAX_BYTES
    prob = _router_problem(str(tmp_path / "neuron.md"), text)
    assert prob is None or "engram refused" not in prob


# --- end-to-end: the hook refuses the write before it lands -------------------

def test_write_file_oversized_blocked(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin, "_memory_dir", lambda: tmp_path)
    (tmp_path / "MEMORY.md").write_text("# index\n", encoding="utf-8")
    target = tmp_path / "big-engram.md"
    res = handle_pre_tool_call(
        "write_file", {"path": str(target), "content": _engram(ENGRAM_MAX_BYTES + 200)}
    )
    assert res.get("action") == "block"
    assert "engram refused" in res.get("message", "")
    assert not target.exists(), "oversized engram must never land"


def test_write_file_concise_passes(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin, "_memory_dir", lambda: tmp_path)
    (tmp_path / "MEMORY.md").write_text("# index\n", encoding="utf-8")
    target = tmp_path / "small-engram.md"
    res = handle_pre_tool_call(
        "write_file", {"path": str(target), "content": _engram(800)}
    )
    assert res == {}, f"concise engram should pass, got {res}"


def test_patch_growing_over_ceiling_blocked(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin, "_memory_dir", lambda: tmp_path)
    (tmp_path / "MEMORY.md").write_text("# index\n", encoding="utf-8")
    target = tmp_path / "grow.md"
    target.write_text(_engram(ENGRAM_MAX_BYTES - 100), encoding="utf-8")
    res = handle_pre_tool_call(
        "patch",
        {"path": str(target), "old_string": "x" * 50, "new_string": "x" * 50 + "y" * 500},
    )
    assert res.get("action") == "block"
    assert "engram refused" in res.get("message", "")
