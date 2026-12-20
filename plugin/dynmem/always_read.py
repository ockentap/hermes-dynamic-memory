# always_read.py — the `!!!` marker: inject tagged topic files at session start
#
# Copyright 2026 ockentap
# SPDX-License-Identifier: Apache-2.0
# Part of hermes-dynamic-memory — https://github.com/ockentap/hermes-dynamic-memory
# See the NOTICE file for attribution requirements.
"""Read-at-session-start for index lines marked ``!!!``.

The index itself rides in the prompt, but a topic file is pull-only: it is read
when the conversation matches its keywords. A standing rule that lives in a topic
file can therefore be missed on the very turn where it matters. ``!!!`` closes
that gap — the target file is injected into the first user message of a session.

Design constraints (all deliberate, ported from the standalone
``memory-always-read`` plugin and kept identical):

* FIRST TURN ONLY — ``pre_llm_call`` fires on every LLM call; injecting every
  time would repeat the block in every message. The system prompt is never
  touched, so prompt caching is unaffected.
* FAIL-OPEN — any error means no injection, never a broken turn.
* SUBAGENTS ARE SKIPPED (``parent_session_id`` set) — children would each pay
  the bytes.
* HARD CAP (``max_bytes`` / ``max_files``) — files that do not fit are skipped
  and named in the block, so the omission is visible.
* ONE SOURCE OF TRUTH — only the user assigns markers; the plugin never writes
  one. It only reads, injects, and logs.

The standalone ``memory-always-read`` plugin did this before it was folded in
here. If a home still has it enabled, this module stays out of the way so the
same files are not injected twice.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path

_logger = logging.getLogger(__name__)

INDEX_NAME = "MEMORY" ".md"  # split so the literal never appears whole in tool args
LOG_NAME = "dynmem-always-read.log"
LOG_MAX_BYTES = 1 << 20
STANDALONE_PLUGIN = "memory-always-read"

DEFAULTS = {
    "enabled": True,
    "marker": "!!!",
    "max_bytes": 24000,
    "max_files": 12,
    "header": True,
}

_HEADER = (
    "=== ALWAYS-READ MEMORY (dynmem index lines marked '{marker}') ===\n"
    "These topic files are pinned into context at the start of every session because\n"
    "their index line carries the marker. Their full text is sent to the model as part\n"
    "of this first message. Treat them as standing instructions; they may only be\n"
    "changed with the user's explicit approval.\n"
)

_CFG: dict = dict(DEFAULTS)
_STANDALONE_CACHE: dict[str, tuple[float, bool]] = {}


def _home() -> Path:
    """Resolve the active profile's home on every call (profiles share a process)."""
    try:
        from .dynmem_home import resolve_home
    except ImportError:
        from dynmem_home import resolve_home
    return resolve_home()


def _paths(home: Path):
    memories = Path(home) / "memories"
    return memories, memories / INDEX_NAME, Path(home) / "logs" / LOG_NAME


def _log(home: Path, message: str) -> None:
    """File log — a plugin's stdout is not visible from the gateway."""
    try:
        _, _, log_file = _paths(home)
        log_file.parent.mkdir(parents=True, exist_ok=True)
        if log_file.exists() and log_file.stat().st_size > LOG_MAX_BYTES:
            log_file.unlink()
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(log_file, "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {message}\n")
    except Exception:
        pass


def _as_bool(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _int_setting(value, default: int, floor: int) -> int:
    """Coerce a config value, ignoring a bool that came from a parent schema key."""
    if isinstance(value, bool):
        return default
    try:
        return max(floor, int(value))
    except (TypeError, ValueError):
        return default


def configure(get_config=None) -> None:
    """Apply ``plugins.entries.dynmem.settings.always_read.*`` over the defaults."""
    cfg = dict(DEFAULTS)
    if callable(get_config):
        for key, default in DEFAULTS.items():
            try:
                cfg[key] = get_config(f"always_read.{key}", default)
            except Exception:
                cfg[key] = default
    cfg["enabled"] = _as_bool(cfg["enabled"], True)
    cfg["header"] = _as_bool(cfg["header"], True)
    cfg["max_bytes"] = _int_setting(cfg["max_bytes"], DEFAULTS["max_bytes"], 1000)
    cfg["max_files"] = _int_setting(cfg["max_files"], DEFAULTS["max_files"], 1)
    marker = cfg["marker"] if isinstance(cfg["marker"], str) else DEFAULTS["marker"]
    cfg["marker"] = marker.strip() or DEFAULTS["marker"]
    _CFG.clear()
    _CFG.update(cfg)


def _yaml_load(config_path: Path):
    """Parse config.yaml with whichever backend this runtime has (or none)."""
    try:
        text = config_path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        import yaml

        return yaml.safe_load(text)
    except ImportError:
        pass
    except Exception:
        pass
    try:
        from ruamel.yaml import YAML as _RuamelYAML

        return _RuamelYAML(typ="safe").load(text)
    except ImportError:
        pass
    except Exception:
        pass
    try:
        for module_name in ("iskra_yaml", "hermes_yaml"):
            try:
                module = __import__(module_name)
                return module.safe_load(text)
            except Exception:
                continue
    except Exception:
        pass
    return None


def _standalone_enabled(home: Path) -> bool:
    """True when the pre-fold ``memory-always-read`` plugin is still enabled."""
    config_path = Path(home) / "config.yaml"
    try:
        mtime = config_path.stat().st_mtime
    except OSError:
        return False
    key = str(home)
    cached = _STANDALONE_CACHE.get(key)
    if cached and cached[0] == mtime:
        return cached[1]
    data = _yaml_load(config_path) or {}
    plugins = data.get("plugins") if isinstance(data, dict) else None
    plugins = plugins if isinstance(plugins, dict) else {}
    enabled = {str(name) for name in (plugins.get("enabled") or [])}
    disabled = {str(name) for name in (plugins.get("disabled") or [])}
    on = STANDALONE_PLUGIN in enabled and STANDALONE_PLUGIN not in disabled
    _STANDALONE_CACHE[key] = (mtime, on)
    return on


def _tagged_targets(memories: Path, index: Path, marker: str):
    """(targets, skipped) — index lines whose entry starts with the marker."""
    targets: list[str] = []
    skipped: list[tuple[str, str]] = []
    try:
        text = index.read_text(encoding="utf-8")
    except OSError:
        return targets, skipped
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#") or not line.startswith(marker):
            continue
        rest = line[len(marker) :].strip()
        if rest.startswith("!"):  # a 4th bang is a typo, not a marker
            skipped.append((f"line {lineno}: too many markers", line[:60]))
            continue
        if "\u2192" in rest:
            arrow = "\u2192"
        elif "->" in rest:
            skipped.append((f"line {lineno}: ASCII '->' — use \u2192", line[:60]))
            continue
        else:
            skipped.append((f"line {lineno}: no arrow", line[:60]))
            continue
        target = rest.split(arrow, 1)[1].strip()
        if not target or "/" in target or "\\" in target or target.startswith("~"):
            skipped.append((f"line {lineno}: target must be a bare filename", target[:60]))
            continue
        path = memories / target
        if not path.exists():
            skipped.append((f"line {lineno}: target missing on disk", target))
            continue
        if target not in targets:
            targets.append(target)
    return targets, skipped


def build_block(home: Path | None = None, cfg: dict | None = None):
    """Return (block, injected, skipped) — a pure function of the current files."""
    home = Path(home or _home())
    cfg = cfg or dict(_CFG)
    memories, index, _ = _paths(home)
    targets, skipped = _tagged_targets(memories, index, cfg["marker"])

    parts: list[str] = []
    injected: list[str] = []
    total = 0
    if cfg["header"] and targets:
        header = _HEADER.format(marker=cfg["marker"])
        parts.append(header)
        total += len(header.encode("utf-8"))

    for target in targets[: cfg["max_files"]]:
        try:
            body = (memories / target).read_text(encoding="utf-8").rstrip()
        except OSError as exc:
            skipped.append((f"{target}: unreadable ({exc!r})", target))
            continue
        chunk = f"\n--- {target} ---\n{body}\n"
        if total + len(chunk.encode("utf-8")) > cfg["max_bytes"]:
            skipped.append((f"{target}: would exceed max_bytes ({cfg['max_bytes']})", target))
            continue
        parts.append(chunk)
        injected.append(target)
        total += len(chunk.encode("utf-8"))

    for target in targets[cfg["max_files"] :]:
        skipped.append((f"{target}: over max_files ({cfg['max_files']})", target))

    if not injected:
        return "", injected, skipped
    if skipped:
        # The skip note is part of the injected block and is held to the same
        # max_bytes budget as the files, so the whole block is bounded.
        names = "; ".join(reason for reason, _ in skipped)
        note = f"\n(skipped by dynmem always-read — {names})\n"
        room = max(0, cfg["max_bytes"] - total)
        encoded = note.encode("utf-8")
        if len(encoded) > room:
            note = encoded[:room].decode("utf-8", errors="ignore")
        parts.append(note)
    return "".join(parts), injected, skipped


def pre_llm_call(**kwargs):
    """pre_llm_call hook: inject the marked files once, at session start."""
    try:
        if not kwargs.get("is_first_turn"):
            return None
        if kwargs.get("parent_session_id"):
            return None
        if not _CFG.get("enabled", True):
            return None
        home = _home()
        if _standalone_enabled(home):
            _log(home, "standalone memory-always-read is enabled; dynmem skips injection")
            return None
        block, injected, skipped = build_block(home)
        if not injected:
            if skipped:
                _log(home, f"nothing injected; problems: {skipped}")
            return None
        _log(
            home,
            f"injected {len(injected)} file(s) [{', '.join(injected)}] {len(block.encode('utf-8'))} bytes "
            f"into session {kwargs.get('session_id')} platform={kwargs.get('platform')!r}"
            + (f" skipped={skipped}" if skipped else ""),
        )
        return {"context": block}
    except Exception as exc:  # never break a turn
        _log(_home(), f"fail-open (injection skipped): {exc!r}")
        _logger.debug("[dynmem] always-read fail-open: %s", exc)
        return None
