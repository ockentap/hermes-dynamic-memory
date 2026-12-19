# memcheck_hooks — the two hook adapters for memcheck
#
# Copyright 2026 ockentap
# SPDX-License-Identifier: Apache-2.0
# Part of hermes-dynamic-memory — https://github.com/ockentap/hermes-dynamic-memory
#
# `pre_llm_call` appends the tag to the wire copy of the user message only
# (agent/turn_context.py::build_api_messages — `messages` is untouched, so the
# tag never reaches SQLite). `transform_llm_output` runs BEFORE the assistant
# row is first persisted (agent/turn_finalizer.py::apply_llm_output_transform,
# #44239), so the stripped text is both what the user sees and what the next
# turn replays — the tag cannot leak into the corpus the keyword miner reads.
#
# Everything here is fail-open and silent: a broken monitor must never cost a
# reply.

from __future__ import annotations

import os
import time
from pathlib import Path

try:  # loaded as a package (hermes_plugins.<slug>.memcheck_hooks)
    from . import memcheck
except ImportError:  # path-based loader / pytest (see __init__.py)
    import memcheck  # type: ignore[no-redef]

PLUGIN_ID = "dynmem"
_MAX_BODY_BYTES = 200_000


def _home() -> Path:
    try:
        try:
            from .dynmem_home import resolve_home
        except ImportError:
            from dynmem_home import resolve_home
        return resolve_home()
    except Exception:
        return Path(os.environ.get("HERMES_HOME", str(Path.home() / ".hermes")))


# Back-compat alias: earlier call sites and tests reference _home; keep the old
# name resolvable so nothing that imported _hermes_home breaks.
_hermes_home = _home


# Opt-in, default OFF. `register()` calls configure() with the plugin's own
# setting (`plugins.entries.dynmem.settings.memcheck.enabled`); every enabled
# session pays output tokens for the self-report, so nobody gets it by accident.
# MEMCHECK_DISABLED stays as a one-process kill switch, not an enable switch.
_enabled_flag = False


def configure(enabled: bool | None = None) -> None:
    """Set the opt-in switch (called once from ``plugin.register()``)."""
    global _enabled_flag
    if enabled is not None:
        _enabled_flag = bool(enabled)


def enabled() -> bool:
    """Effective switch: config opt-in AND not killed by the environment."""
    return _enabled()


def _enabled() -> bool:
    if os.environ.get("MEMCHECK_DISABLED", "").strip().lower() in {"1", "true", "yes"}:
        return False
    return _enabled_flag


def _load_index(home: Path) -> tuple[dict[str, list[str]], list[str]]:
    index = home / "memories" / memcheck.INDEX_NAME
    try:
        text = index.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return {}, []
    return memcheck.parse_index(text), text.splitlines()


def _body(home: Path, name: str) -> str:
    p = home / "memories" / os.path.basename(name)
    try:
        if p.stat().st_size > _MAX_BODY_BYTES:
            with p.open("r", encoding="utf-8", errors="replace") as fh:
                return fh.read(_MAX_BODY_BYTES)
        return p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""


def pre_llm_call(session_id: str = "", user_message: str = "", conversation_history=None,
                 is_first_turn: bool = False, platform: str = "", model: str = "",
                 turn_id: str = "", **_kw):
    """Return {"context": tag} for the turns that should carry one, else None."""
    if not _enabled():
        return None
    if (platform or "").lower() in memcheck.SKIP_PLATFORMS:
        return None
    try:
        home = _home()
        message = user_message if isinstance(user_message, str) else ""
        turn = memcheck.human_turn(conversation_history, is_first_turn, message)
        state = memcheck.load_state(home)
        sess = memcheck.session_state(state, session_id or "default")
        memcheck.remember_message(sess, message)

        kind = memcheck.injection_for_turn(turn, sess)
        if kind == "1" and not memcheck.has_substance(message):
            kind = None
        if not kind:
            memcheck.save_state(home, {**state, session_id or "default": sess})
            return None

        sess["last_asked_turn"] = turn
        sess["asked_kind"] = kind
        existing = sess.get("asks")
        asks: dict = existing if isinstance(existing, dict) else {}
        asks[kind] = int(asks.get(kind) or 0) + 1
        sess["asks"] = asks
        memcheck.save_state(home, {**state, session_id or "default": sess})
        return {"context": memcheck.build_context(kind)}
    except Exception:
        return None


def transform_llm_output(response_text: str = "", session_id: str = "", platform: str = "",
                         model: str = "", turn_id: str = "", **_kw):
    """Strip the tag, validate its claims, log one sample. Returns None when absent."""
    if not _enabled():
        return None
    if (platform or "").lower() in memcheck.SKIP_PLATFORMS:
        return None
    if not isinstance(response_text, str) or "<mc" not in response_text.lower():
        # No tag came back. If this turn carried an ask, that silence is itself
        # evidence: log the miss (``note_missing``) so the compliance counter
        # in memcheck_report sees it, and arm one bounded re-ask. A reply to a
        # turn that was never asked stays a plain pass-through.
        try:
            _sess = memcheck.session_state(memcheck.load_state(_home()),
                                           session_id or "default")
        except Exception:
            _sess = {}
        if int(_sess.get("last_asked_turn") or 0) > 0:
            note_missing(session_id=session_id, model=model, platform=platform,
                         turn_id=turn_id)
        return None
    try:
        visible, raw_tag, misplaced = memcheck.split_tag(response_text)
        sample = memcheck.parse_tag(raw_tag or "")

        home = _home()
        key = session_id or "default"
        state = memcheck.load_state(home)
        sess = memcheck.session_state(state, key)

        entries, _lines = _load_index(home)
        known = memcheck.memory_files(home) | set(entries)
        user_messages = list(sess.get("msgs") or [])
        used_files = (memcheck.split_targets(sess.get("last_opened"))
                      or memcheck.split_targets(sample.get("right")))
        # Keep only real memory files: a skill or doc the turn happened to read
        # is not a routing target and must not become a promotion candidate.
        used_files = [f for f in used_files if os.path.basename(f) in known]
        sample["used_files"] = used_files

        bodies: dict[str, str] = {}
        for name in (memcheck.split_targets(sample.get("opened"))
                     + memcheck.split_targets(sample.get("rejected"))
                     + memcheck.split_targets(sample.get("wrong"))
                     + memcheck.split_targets(sample.get("right"))
                     + used_files):
            base = os.path.basename(name)
            if base in known and base not in bodies:
                bodies[base] = _body(home, base)

        problems = memcheck.validate(sample, entries, bodies, user_messages, known=known)
        if misplaced:
            problems.append("text_after_tag")
        # A blamed word that also sits on the correct line is a collision, not a
        # bad keyword: it still has to be recorded, and must never be demoted.
        sample["hook_shared"] = memcheck.hook_shared(
            sample.get("hook"), memcheck.split_targets(sample.get("wrong")),
            memcheck.split_targets(sample.get("right")), entries, user_messages)

        terms_source = user_messages[-1] if sample.get("verdict") == "wrong" and user_messages else (
            user_messages[-2] if len(user_messages) > 1 else (user_messages[-1] if user_messages else ""))
        target_for_terms = (memcheck.split_targets(sample.get("right")) or used_files
                            or memcheck.split_targets(sample.get("opened")) or [None])[0]
        terms = memcheck.prompt_terms(terms_source, entries, target=target_for_terms)

        record = {
            "ts": int(time.time()),
            "session": key,
            "turn_id": turn_id,
            "model": model,
            "platform": platform,
            "t": sample.get("t"),
            "opened": sample.get("opened"),
            "rejected": sample.get("rejected"),
            "verdict": sample.get("verdict"),
            "wrong": sample.get("wrong"),
            "right": sample.get("right"),
            "hook": sample.get("hook"),
            "fact": sample.get("fact"),
            "used_files": used_files,
            "terms": terms,
            "hook_shared": bool(sample.get("hook_shared")),
            "problems": problems,
            "user_tail": (user_messages[-1] if user_messages else "")[:400],
            "raw": (raw_tag or "")[:600],
        }
        memcheck.append_sample(home, record)

        if sample.get("t") == "1":
            sess["last_opened"] = sample.get("opened")
        if sample.get("t") == "2":
            sess["last_verdict"] = sample.get("verdict")
            sess["last_asked_turn"] = 0
        # A tag came back: the miss streak is over, so the bounded re-ask
        # budget resets for the rest of the session.
        sess["missing_reports"] = 0
        sess["reask_pending"] = False
        memcheck.save_state(home, {**state, key: sess})
        return visible
    except Exception:
        # Never leave the tag in front of the user because we failed to parse.
        try:
            visible, _raw, _m = memcheck.split_tag(response_text)
            return visible if visible != response_text else None
        except Exception:
            return None


def note_missing(session_id: str = "", model: str = "", platform: str = "", turn_id: str = ""):
    """Record one missing-report event and return whether to re-ask next turn.

    Called by ``plugin._dynmem_transform_llm_output`` when the model never
    returned the ``<mc>`` tag on a turn that carried an ask. Before this, a
    missing tag left no trace at all — the compliance number in
    ``memcheck_report`` (asked vs answered) is what makes a silent failure
    visible, so the miss is logged as a ``{"missing": true}`` sample and one
    bounded re-ask is armed. Re-asking stops after
    ``memcheck.MISSING_REASK_MAX`` consecutive misses, so a model that never
    reports still costs no more than the cap.

    State lives where ``pre_llm_call`` already keeps it (``state.json``), so the
    ask counter and the miss counter share one session record; the armed re-ask
    is consumed by ``injection_for_turn`` on the next user turn.

    Fail-open like every other hook: any error returns ``False`` and nothing is
    raised.
    """
    if not _enabled():
        return False
    if (platform or "").lower() in memcheck.SKIP_PLATFORMS:
        return False
    try:
        home = _home()
        key = session_id or "default"
        state = memcheck.load_state(home)
        sess = memcheck.session_state(state, key)
        misses = int(sess.get("missing_reports") or 0) + 1
        sess["missing_reports"] = misses

        record = {
            "ts": int(time.time()),
            "session": key,
            "turn_id": turn_id,
            "model": model,
            "platform": platform,
            "t": None,
            "missing": True,
            "miss_number": misses,
            "user_tail": (list(sess.get("msgs") or []) or [""])[-1][:400],
        }
        memcheck.append_sample(home, record)

        # Arm one bounded re-ask: the next user turn is offered the tag again.
        # `last_asked_turn` keeps it inside the first-four window; the counter
        # above bounds the total cost.
        reask = misses <= int(getattr(memcheck, "MISSING_REASK_MAX", 2))
        sess["reask_pending"] = bool(reask)
        if reask:
            sess["last_asked_turn"] = int(sess.get("last_asked_turn") or 0)
        memcheck.save_state(home, {**state, key: sess})
        return bool(reask)
    except Exception:
        return False
