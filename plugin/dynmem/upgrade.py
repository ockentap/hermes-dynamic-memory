# upgrade.py — deliver plugin-owned changes into existing homes without a model rewrite
#
# Copyright 2026 ockentap
# SPDX-License-Identifier: Apache-2.0
# Part of hermes-dynamic-memory — https://github.com/ockentap/hermes-dynamic-memory
# See the NOTICE file for attribution requirements.
"""Upgrade path for installed homes: guides + code migrations.

The image carries the plugin, but an installed home does not re-run the seed: new
guide text and schema fixes would otherwise reach only fresh installs. This module
closes that gap without asking any model to rewrite memory content.

Two channels:

* ``guides/`` — prose files the plugin owns (how-to-write-memories, the format
  rules, the watchdog docs, ...), mirrored under ``<home>/memories/``. A guide is
  replaced only when the installed bytes still match the sha the plugin last wrote
  or adopted. A user-edited file is left alone and reported.
* ``migrations.py`` — deterministic code, run once per home per version. A
  migration gets ``(home, state)`` and should use :func:`backup_file` and
  :func:`verify_index_preserved` so a rewrite is reversible and cannot lose an
  index line.

Anything that needs judgment is surfaced through :func:`pre_llm_call` once per
session: the local model is told what diverged and told to leave it alone unless
the user asks. The model is never the executor of a mechanical change.

All state lives in ``<home>/state/dynmem/upgrade.json``; backups go to
``<home>/state/dynmem/backups/<timestamp>/``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path

_logger = logging.getLogger(__name__)

PLUGIN_DIR = Path(__file__).resolve().parent
GUIDES_DIR = PLUGIN_DIR / "guides"
STATE_SUBDIR = Path("state") / "dynmem"
STATE_FILE = "upgrade.json"
BACKUP_SUBDIR = Path("state") / "dynmem" / "backups"
MAX_TOLD = 50
_SKIP_PLATFORMS = {"cron", "subagent", "oneshot", "batch"}

# Process-local cache: a home is scanned once per plugin version per process.
_SEEN: dict[str, str] = {}


def resolve_home() -> Path:
    """Resolve the active profile's home on every call (profiles share a process)."""
    try:
        try:
            from .dynmem_home import resolve_home as _resolve
        except ImportError:
            from dynmem_home import resolve_home as _resolve
        return _resolve()
    except Exception:
        iskra = Path.home() / ".iskra"
        return iskra if iskra.is_dir() else Path.home() / ".hermes"


def plugin_version(plugin_dir: Path | None = None) -> str:
    """Read the version from plugin.yaml without a YAML dependency."""
    path = Path(plugin_dir or PLUGIN_DIR) / "plugin.yaml"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return "0"
    match = re.search(r'^version:\s*"?([^"\n]+)"?\s*$', text, re.MULTILINE)
    return match.group(1).strip() if match else "0"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _state_path(home: Path) -> Path:
    return Path(home) / STATE_SUBDIR / STATE_FILE


def load_state(home: Path) -> dict:
    try:
        data = json.loads(_state_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(home: Path, state: dict) -> None:
    path = _state_path(home)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:  # pragma: no cover - environment dependent
        _logger.warning("[dynmem] upgrade state write failed: %s", exc)


def guide_files(bundled_dir: Path | None = None) -> list[tuple[str, Path]]:
    """(relative path, source path) for every bundled guide, stable order."""
    root = Path(bundled_dir or GUIDES_DIR)
    if not root.is_dir():
        return []
    return [
        (path.relative_to(root).as_posix(), path)
        for path in sorted(root.rglob("*.md"))
        if path.is_file()
    ]


def backup_file(home: Path, path: Path, stamp: str | None = None) -> Path | None:
    """Copy one file under state/dynmem/backups/<stamp>/<original relative path>.

    Returns the backup path, or None when the copy failed — callers must not
    replace the original unless this returned a path. A generated stamp never
    reuses an existing slot, so two replacements in the same second cannot
    overwrite each other's backup.
    """
    try:
        rel = Path(path).resolve().relative_to(Path(home).resolve())
    except ValueError:
        rel = Path(path).name
    if stamp is None:
        base = time.strftime("%Y%m%d-%H%M%S")
        stamp = base
        attempt = 1
        while (Path(home) / BACKUP_SUBDIR / stamp).exists():
            stamp = f"{base}-{attempt}"
            attempt += 1
    target = Path(home) / BACKUP_SUBDIR / stamp / rel
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(Path(path).read_bytes())
        return target
    except OSError as exc:  # pragma: no cover - environment dependent
        _logger.warning("[dynmem] backup of %s failed: %s", path, exc)
        return None


# A guide path the plugin seeds once but the user owns thereafter: the archive
# is written by the home's own archiver (dynmem-watchdog), not by the plugin.
# The upgrade pass must never adopt, replace or report on it.
USER_OWNED_GUIDES = frozenset({"archived memories/archived-memories.md"})

_MARKER_PREFIX_RE = re.compile(r"^!{1,3}\s*")
_ROUTE_TARGET_RE = re.compile(r"^(?:\.\./)*[A-Za-z0-9_][A-Za-z0-9_.\-]*\.md$")
_ROUTE_KEYWORD_RE = re.compile(r"^[\w][\w.\-/:+*#'@%]*$")


def is_route_line(line: str) -> bool:
    """True only for an index route line: optional marker, keywords, arrow, .md.

    A bare arrow somewhere in prose is not an entry. The left side must parse
    as 5-20 keyword tokens without sentence punctuation and the right side must
    be a bare (or relative) .md filename, so a stock prose MEMORY.md that
    happens to use the arrow character is never mistaken for an index.
    """
    s = (line or "").strip()
    if not s or s.startswith("#"):
        return False
    s = _MARKER_PREFIX_RE.sub("", s, count=1)
    if s.count("\u2192") != 1:
        return False
    left, right = s.split("\u2192", 1)
    target = right.strip()
    if not _ROUTE_TARGET_RE.match(target):
        return False
    if any(ch in left for ch in ";:!?()[]{}<>\"'"):
        return False
    tokens = [token for token in re.split(r"[,\s]+", left.strip()) if token]
    if not (5 <= len(tokens) <= 20):
        return False
    for token in tokens:
        if token.endswith(".") or not _ROUTE_KEYWORD_RE.match(token):
            return False
    return True


def index_entry_lines(text: str) -> list[str]:
    """Lines that carry a route or a marker line — the ones a migration must keep."""
    return [
        line
        for line in text.splitlines()
        if is_route_line(line)
        or line.strip().startswith("!!!")
        or (line.strip().startswith("!") and "\u2192" in line)
    ]


def is_index_text(text: str) -> bool:
    """True when *text* is a dynmem index, judged by its structure."""
    return any(is_route_line(line) for line in (text or "").splitlines())


def verify_index_preserved(before: str, after: str) -> list[str]:
    """Return entry lines present in *before* but missing from *after*.

    A migration that renames an entry is expected to account for it explicitly;
    anything else is a lost route and should abort the migration.
    """
    remaining = set(after.splitlines())
    return [line for line in index_entry_lines(before) if line not in remaining]


def _notice(state: dict, code: str, name: str, **extra) -> None:
    now = int(time.time())
    for notice in state.setdefault("notices", []):
        if notice.get("code") == code and notice.get("name") == name:
            notice.update(extra)
            notice["at"] = now
            return
    state["notices"].append({"code": code, "name": name, "at": now, **extra})


def _clear_notice(state: dict, code: str, name: str) -> bool:
    before = len(state.get("notices", []))
    state["notices"] = [
        notice
        for notice in state.get("notices", [])
        if not (notice.get("code") == code and notice.get("name") == name)
    ]
    return len(state["notices"]) != before


def migration_list() -> list:
    """Pending migrations from migrations.py; empty on any import problem."""
    try:
        try:
            from . import migrations as module
        except ImportError:
            import sys as _sys

            here = str(Path(__file__).resolve().parent)
            if here not in _sys.path:
                _sys.path.insert(0, here)
            import migrations as module  # type: ignore[no-redef]
        return list(getattr(module, "MIGRATIONS", []))
    except Exception as exc:  # pragma: no cover - environment dependent
        _logger.warning("[dynmem] migrations unavailable: %s", exc)
        return []


def _owned_guide(record: dict) -> bool:
    """True when the plugin may replace this file.

    Only files the plugin itself wrote (``updated``) or adopted *after* proving
    they matched shipped bytes (``adopted`` with ``owned: true``) are owned.
    A record from an older version that adopted any pre-existing file without
    comparing it is treated as the user's file.
    """
    source = record.get("source")
    if source == "updated":
        return True
    return source == "adopted" and record.get("owned") is True


def _sync_guides(home: Path, state: dict, bundled_dir: Path | None) -> bool:
    memories = Path(home) / "memories"
    changed = False
    for rel, source in guide_files(bundled_dir):
        if rel in USER_OWNED_GUIDES:
            # The archive is user content even though the plugin ships a seed.
            continue
        target = memories / rel
        bundled_sha = sha256_file(source)
        record = state.setdefault("guides", {}).get(rel)
        if record is None:
            if target.exists():
                installed_sha = sha256_file(target)
                if installed_sha == bundled_sha:
                    # Identical to the shipped bytes: safe to treat as ours.
                    state["guides"][rel] = {
                        "sha": bundled_sha,
                        "at": int(time.time()),
                        "source": "adopted",
                        "owned": True,
                    }
                else:
                    # Pre-existing content that differs from the shipped guide:
                    # this is the user's file, never adopt or overwrite it.
                    state["guides"][rel] = {
                        "sha": installed_sha,
                        "at": int(time.time()),
                        "source": "user",
                        "owned": False,
                    }
                    _notice(state, "guide-diverged", rel,
                            bundled_sha=bundled_sha, installed_sha=installed_sha)
                changed = True
            # Absent file: not ours to install on a home that never had the seed.
            continue
        if not target.exists():
            # A user deletion is a decision; do not resurrect the file.
            _notice(state, "guide-missing", rel)
            changed = True
            continue
        installed_sha = sha256_file(target)
        recorded_sha = record.get("sha")
        if record.get("source") == "adopted" and "owned" not in record:
            # Legacy record: adopted without comparing to shipped content. Prove
            # ownership only when the bytes still match the shipped guide.
            if installed_sha == bundled_sha:
                record = state["guides"][rel] = {**record, "owned": True, "sha": bundled_sha}
            else:
                state["guides"][rel] = {**record, "source": "user", "owned": False}
                _notice(state, "guide-diverged", rel,
                        bundled_sha=bundled_sha, installed_sha=installed_sha)
                changed = True
                continue
        if not _owned_guide(record):
            # User-owned file: leave it alone; report only when it differs from
            # what the plugin ships today.
            if installed_sha == bundled_sha:
                changed = _clear_notice(state, "guide-diverged", rel) or changed
            else:
                _notice(state, "guide-diverged", rel,
                        bundled_sha=bundled_sha, installed_sha=installed_sha)
                changed = True
            continue
        if installed_sha != recorded_sha and bundled_sha != recorded_sha:
            # Both sides moved: leave the user's file untouched and report it.
            _notice(state, "guide-diverged", rel, bundled_sha=bundled_sha, installed_sha=installed_sha)
            changed = True
            continue
        if installed_sha != recorded_sha:
            # User edited a guide whose shipped text did not change: nothing pending.
            changed = _clear_notice(state, "guide-diverged", rel) or changed
            continue
        if bundled_sha == recorded_sha:
            changed = _clear_notice(state, "guide-diverged", rel) or changed
            continue
        # Local bytes are exactly what the plugin last wrote → safe to replace,
        # but only after a backup copy succeeded.
        backup = backup_file(home, target)
        if backup is None:
            _notice(state, "backup-failed", rel)
            changed = True
            continue
        try:
            target.write_bytes(source.read_bytes())
        except OSError as exc:  # pragma: no cover - environment dependent
            _logger.warning("[dynmem] guide update %s failed: %s", rel, exc)
            continue
        state["guides"][rel] = {
            "sha": bundled_sha,
            "at": int(time.time()),
            "source": "updated",
            "owned": True,
            "backup": str(backup),
        }
        _clear_notice(state, "guide-diverged", rel)
        _clear_notice(state, "backup-failed", rel)
        changed = True
    return changed


def _run_migrations(home: Path, state: dict) -> bool:
    changed = False
    for migration in migration_list():
        key = f"{getattr(migration, 'version', '?')}:{getattr(migration, 'name', '?')}"
        if key in state.setdefault("migrations", {}):
            continue
        try:
            migration.apply(Path(home), state)
        except Exception as exc:
            _logger.warning("[dynmem] migration %s failed: %s", key, exc)
            _notice(state, "migration-failed", key, error=str(exc)[:200])
            changed = True
            continue
        state["migrations"][key] = {"at": int(time.time())}
        _clear_notice(state, "migration-failed", key)
        changed = True
    return changed


def run(home: Path | None = None, bundled_dir: Path | None = None, force: bool = False) -> dict:
    """Adopt guides, apply pending updates and migrations. Idempotent and cheap."""
    home = Path(home or resolve_home())
    version = plugin_version()
    cache_key = str(home)
    if not force and _SEEN.get(cache_key) == version:
        return load_state(home)

    state = load_state(home)
    if not state:
        state = {"version": version, "guides": {}, "migrations": {}, "notices": [], "told": []}
    state.setdefault("guides", {})
    state.setdefault("migrations", {})
    state.setdefault("notices", [])
    state.setdefault("told", [])

    changed = _sync_guides(home, state, bundled_dir)
    changed = _run_migrations(home, state) or changed
    if state.get("version") != version:
        state["version"] = version
        changed = True
    if changed:
        save_state(home, state)
    _SEEN[cache_key] = version
    return state


def notice_text(state: dict) -> str | None:
    """One compact note for the local model; None when nothing needs a decision."""
    notices = state.get("notices") or []
    diverged = [n["name"] for n in notices if n.get("code") == "guide-diverged"]
    missing = [n["name"] for n in notices if n.get("code") == "guide-missing"]
    failed = [n["name"] for n in notices if n.get("code") == "migration-failed"]
    unbacked = [n["name"] for n in notices if n.get("code") == "backup-failed"]
    if not (diverged or missing or failed or unbacked):
        return None
    lines = [
        "[dynmem] Upgrade notices — leave the local files alone unless the user asks.",
        f"Version now: {state.get('version', '?')}.",
    ]
    if diverged:
        lines.append(
            "Local guide(s) diverged from the shipped text and were NOT overwritten: "
            + ", ".join(diverged)
            + f". Shipped copies: {GUIDES_DIR}. If the user asks to adopt one, show the diff "
            "first and copy it only on confirmation."
        )
    if missing:
        lines.append(
            "Guide file(s) present in the plugin but deleted locally (not restored): "
            + ", ".join(missing)
            + "."
        )
    if failed:
        lines.append(
            "Migration(s) failed and will retry on next start: " + ", ".join(failed) + "."
        )
    if unbacked:
        lines.append(
            "Update(s) skipped because the backup copy failed (original left in place): "
            + ", ".join(unbacked) + "."
        )
    return "\n".join(lines)


def pre_llm_call(session_id: str = "", is_first_turn: bool = False, platform: str = "", **_kwargs):
    """pre_llm_call hook: surface pending upgrade notices once per session."""
    if not is_first_turn:
        return None
    if (platform or "").lower() in _SKIP_PLATFORMS:
        return None
    try:
        home = resolve_home()
        state = run(home)
        text = notice_text(state)
        if not text:
            return None
        told = state.setdefault("told", [])
        if session_id and session_id in told:
            return None
        if session_id:
            told.append(session_id)
            state["told"] = told[-MAX_TOLD:]
            save_state(home, state)
        return {"context": text}
    except Exception:
        return None
