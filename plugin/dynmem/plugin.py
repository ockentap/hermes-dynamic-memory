# dynmem plugin
#
# Copyright 2026 ockentap
# SPDX-License-Identifier: Apache-2.0
# Part of hermes-dynamic-memory — https://github.com/ockentap/hermes-dynamic-memory
# See the NOTICE file for attribution requirements.
#
# Enforces the two-tier dynamic-memory architecture by intercepting the `memory`
# tool and BLOCKING verbose writes to MEMORY.md. Forces the agent to write
# verbose content to ~/.hermes/memories/<slug>.md and add a one-line pointer
# via a separate, narrow memory() call.
#
# Why this exists:
#   The dynamic-memory skill (system-administration/dynamic-memory) has repeatedly
#   been ignored at runtime. The `memory` tool's natural behaviour is to append
#   verbose multi-line prose to MEMORY.md, which mixes the lookup layer with the
#   detail layer. No amount of skill re-reading fixes the behaviour. So we
#   enforce it at the hook layer instead.
#
# Contract:
#   The `pre_tool_call` hook returns dicts that follow the existing plugin
#   protocol (see hermes_cli/plugins.py:get_pre_tool_call_block_message):
#       {"action": "block", "message": "..."}  → blocks the tool call
#       {}  / None  / anything else             → passthrough
#
# Routing rules:
#   1. memory(target='user', any action)       → passthrough (USER.md is fine)
#   2. memory(action='remove', any target)     → passthrough (deletes are safe)
#   3. memory(action in {add, replace}, target='memory', content matches
#      the keyword arrow format)             → passthrough
#      (MEMORY.md IS the index; ~/.hermes/memory-index.md does not exist)
#   4. memory(action in {add, replace}, target='memory', verbose content):
#      → BLOCK with a routing hint that says: write verbose content to
#        ~/.hermes/memories/<slug>.md (use terminal + write_file), then add a
#        ONE-LINE pointer to MEMORY.md via a follow-up, narrow memory() call.
#   5. memory(action in {add, replace}, target='memory', content is a valid
#      one-line keyword index entry):       → passthrough (good behaviour)

from __future__ import annotations
import json
import os
import re
from pathlib import Path

PLUGIN_ID = "dynmem"

try:
    from . import tier_gate
except ImportError:
    import tier_gate

def _home() -> Path:
    """Resolve the active profile's home on EVERY call.

    A process can serve several profiles; os.environ read at import time is
    frozen to the launch profile and silently leaks the wrong memories dir
    (teknium1 review 2026-10-29). dynmem_home.resolve_home() reads the Iskra
    module first, then the upstream Hermes module, then ISKRA_HOME/HERMES_HOME.
    """
    try:
        try:
            from .dynmem_home import resolve_home
        except ImportError:
            from dynmem_home import resolve_home
        return resolve_home()
    except Exception:
        return Path.home() / ".iskra"


def _memory_dir() -> Path:
    return _home() / "memories"


def _memory_md() -> Path:
    return _memory_dir() / "MEMORY.md"


# Module-level fallbacks exist only for import-time message strings; all
# decision paths resolve through the functions above.
ISKRA_HOME = Path(os.environ.get("ISKRA_HOME", str(Path.home() / ".iskra")))
MEMORY_DIR = ISKRA_HOME / "memories"
MEMORY_MD = MEMORY_DIR / "MEMORY.md"
# NOTE: ~/.hermes/memory-index.md was a short-lived experiment and was REMOVED.
# MEMORY.md is the single source of truth for the keyword index. Do not
# reintroduce or reference a separate index file.

VERBOSE_THRESHOLD = 140  # chars; anything above this is "verbose"

# Comma-to-word ratio heuristic (added 2026-09-15):
# Index entries are keyword lists separated by spaces. Human-language text has
# many spaces and few commas. If the ratio of commas / (whitespace-separated
# tokens) falls below MIN_COMMA_WORD_RATIO, the entry is human-language text,
# not a keyword pointer — block it.
#
# Empirical ratio from migrated MEMORY.md (clean state): every line had
# ratio >= 2.0 (e.g. 8 commas / 3 words = 2.67). Old verbose entries had
# ratios like 0.01-0.10. Threshold 0.5 is a safe floor.
MIN_COMMA_WORD_RATIO = 0.5
# The index format the docs, the error messages and dynmem's own tooling all state:
# 5-20 keywords per entry. _validate_arrow_target accepted 1-25, so a 21-keyword line
# (or a single-word one) passed every check while the message promised otherwise.
MIN_KEYWORDS = 5
MAX_KEYWORDS = 20

# Engram hard ceiling (bytes). Matches verify_index.MAX_ENGRAM_CHARS so the
# write-time gate and the post-hoc audit agree on one number. An engram is ONE
# subject, 2-6 KB target; over the ceiling the write is refused and the agent is
# sent back to split by aspect or rewrite concisely (docs/engrams.md). This is a
# hard block, not a warning: the oversized write never lands.
ENGRAM_MAX_BYTES = 7000

# `keywords → path` line shape (one keyword arrow entry).
# Fix: [a-z0-9,\s-]+ to allow digits and hyphens inside keywords (e.g. dates, slugs)
#
# 2026-09-16: ASCII arrow was accepted here because it was bypassing the block.
# 2026-09-17: user ruled Unicode-arrow-ONLY. ASCII `->` is now rejected; the
#             rule file (memory-arrow-and-delimiter-rules.md) carries the "why".
#             ASCII_ARROW_LINE_RE exists solely to fail with a *specific* message
#             ("use → not ->") instead of a generic format complaint.
ARROW_LINE_RE = re.compile(
    r"^[a-z0-9,\s./:_-]+\s*→\s+~?/?[\w./~%-]+\.md\s*$",
    re.IGNORECASE,
)
ASCII_ARROW_LINE_RE = re.compile(
    r"^[a-z0-9,\s./:_-]+\s*->\s+~?/?[\w./~%-]+\.md\s*$",
    re.IGNORECASE,
)


def _comma_word_ratio(text: str) -> float:
    """Return commas / word_count. Word = whitespace-separated token.
    Returns float('inf') if zero words (header-only)."""
    words = text.split()
    if not words:
        return float('inf')
    return text.count(',') / len(words)


def _looks_like_keywords(text: str) -> bool:
    """True if content is a keyword pointer line.

    Space-delimited pointers are the format now, so an arrow line that passes
    the structural check counts. Anything else still has to look like keywords
    rather than prose."""
    text = text.strip()
    if not text:
        return True  # empty: caller handles it
    if text.startswith('#'):
        # A header line is never a valid memory() add; only an approved
        # wholesale rewrite may put one in MEMORY.md.
        return _rewrite_approved()
    if _validate_arrow_target(text):
        return True
    return _comma_word_ratio(text) >= MIN_COMMA_WORD_RATIO


def _is_arrow_line(text: str) -> bool:
    return bool(ARROW_LINE_RE.match(text.strip()))


# Hermes' built-in memory store (tools/memory_tool_store.py) joins entries with
# ENTRY_DELIMITER = "\n§\n". The dynamic-memory format is NEWLINE-delimited: a
# newline means a new entry, so no separator token is required or wanted. These
# lines are therefore runtime artifacts rather than content. We cannot stop the
# store emitting them, so we recognise and ignore them everywhere we reason
# about entry boundaries (replace-guard, entry counts).
SEPARATOR_CHARS = {"\u00a7", "\u2550", "="}


def _is_separator_line(text: str) -> bool:
    """True for a bare separator/ruler line emitted by the memory store.

    Covers the single "§" between entries and the "═"*46 ruler the tool renders
    in its human-readable output, but not an index line that merely contains a
    § character somewhere in its content.
    """
    s = (text or "").strip()
    if not s:
        return False
    if s in SEPARATOR_CHARS:
        return True
    return len(s) >= 3 and set(s) <= SEPARATOR_CHARS


# A legal index-line target: bare filename, OR a relative path that stays
# inside the .hermes tree (e.g. ../../reports/REPORTS.md for the reports dir).
ARROW_TARGET_RE = re.compile(
    r"^(?:[\w.-]+\.md|(?:\.\./)+[\w./-]+\.md)$",
    re.IGNORECASE,
)


def _validate_arrow_target(text: str) -> bool:
    """Validate an index line: keyword list + legal target.

    Returns True if the line is well-formed and its target is acceptable.
    Arrow lines are the sanctioned content of MEMORY.md, so a valid one
    must PASS (not be blocked). Only malformed lines are refused.
    """
    line = text.strip()
    # Unicode arrow ONLY (user ruling 2026-09-17). ASCII `->` is rejected here
    # as well as in ARROW_LINE_RE — this function has its own inline parse, so
    # leaving the alternation in would let ASCII slip through validation.
    m = re.match(r"^(.+?)\s*→\s*(\S+)\s*$", line)
    if not m:
        return False
    keywords, target = m.group(1), m.group(2)

    # Target: bare filename or relative path inside the .hermes tree.
    if not ARROW_TARGET_RE.match(target):
        return False
    # No absolute paths — they break portability and hide the real file.
    if target.startswith(("/", "~")):
        return False

    # Keywords are SPACE-separated (2026-11-08). Commas are no longer a
    # delimiter; a line that still carries them is rejected so the store keeps
    # one format.
    if "," in keywords:
        return False
    kws = keywords.split()
    if not kws:
        return False
    if not (MIN_KEYWORDS <= len(kws) <= MAX_KEYWORDS):
        return False
    return True


def _keyword_band_error(text: str) -> str | None:
    """A specific message when an index line's keyword count is out of band.

    `_validate_arrow_target` can only say yes/no; on a 21-keyword line the generic
    "malformed index line" message sends the agent hunting through format rules for
    a fault that is simply "too many words". The 20 ceiling is the safeguard the
    user asked for, so it gets its own message, on every write path.
    """
    m = re.match(r"^(.+?)\s*→\s*(\S+)\s*$", (text or "").strip())
    if not m:
        return None
    kws = [k for k in re.split(r"[,\s]+", m.group(1).strip()) if k]
    if MIN_KEYWORDS <= len(kws) <= MAX_KEYWORDS:
        return None
    if len(kws) > MAX_KEYWORDS:
        return (
            f"[dynmem] {len(kws)} keywords: an index line carries at most "
            f"{MAX_KEYWORDS}. Five of them are the locked automatic keywords; the "
            "rest are the model's own (5-15). A line already at "
            f"{MAX_KEYWORDS} accepts nothing until a human removes a keyword."
        )
    return (
        f"[dynmem] {len(kws)} keywords: an index line carries at least "
        f"{MIN_KEYWORDS}. Propose edits, do not strip a line below the floor."
    )


# ---------------------------------------------------------------------------
# Synapse (routing neuron) enforcement — added 2026-11-08.
#
# A synapse is a table of route lines and nothing else:
#     keyword keyword keyword → child.md
# The hook validates the *resulting* text of a write_file/patch that targets a
# .md file in the store, so a malformed synapse never reaches disk.
# ---------------------------------------------------------------------------
ROUTE_LINE_RE = re.compile(r"^(?P<kw>[^\s].*?)\s*→\s*(?P<t>[A-Za-z0-9_.\-]+\.md)\s*$")


def _store_files() -> set[str]:
    try:
        return {p.name for p in _memory_dir().glob("*.md")}
    except OSError:
        return set()


def _route_parts(line: str) -> tuple[list[str], str] | None:
    """(keywords, target) for a route line, or None. Accepts space or comma keywords."""
    if "\u2192" not in line:
        return None
    kw, target = line.split("\u2192", 1)
    kws = [k for k in re.split(r"[,\s]+", kw.strip()) if k]
    target = target.strip()
    if not kws or not target:
        return None
    return kws, target


def _index_line_for(target: str, exclude_line: str | None = None) -> str | None:
    """The existing index line routing to `target`, if any."""
    try:
        text = _memory_md().read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    skip = exclude_line.strip() if exclude_line else None
    for line in text.splitlines():
        s = line.strip()
        if skip is not None and s == skip:
            continue
        parts = _route_parts(s)
        if parts and parts[1] == target:
            return s
    return None


def _other_parent(target: str, skip: str) -> str | None:
    """A synapse other than `skip` that already routes to `target`.

    Only pure routing tables count as parents. An engram may legitimately contain
    a route-shaped line (a documented example, a quoted index line); treating that
    as a parent edge would block a lawful write. Same definition the validator and
    `_router_problem` use: every non-comment line is a route.
    """
    memdir = _memory_dir()
    for name in sorted(_store_files()):
        if name in {"MEMORY.md", skip, target}:
            continue
        try:
            body = (memdir / name).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = [l.strip() for l in body.splitlines() if l.strip() and not l.strip().startswith("#")]
        if not lines or not all(ROUTE_LINE_RE.match(l) for l in lines):
            continue
        for line in lines:
            parts = _route_parts(line)
            if parts and parts[1] == target:
                return name
    return None


def _index_line_semantics(content: str, exclude_line: str | None = None,
                          pending_lines: tuple[str, ...] | list[str] = ()) -> str | None:
    """Cross-line invariants for a proposed index line.

    The format checks are line-local; these need the whole store. Every one of
    them used to be caught only by the offline validator, so duplicate targets,
    reused keywords and double-homed children accumulated in live stores while
    each individual write looked perfectly legal.

    `pending_lines` lets a batch (`operations[]`) validate each proposed entry
    against the ones before it in the same call, not only against disk.
    """
    parts = _route_parts(content.strip())
    if not parts:
        return None
    kws, target = parts
    memdir = _memory_dir()
    if not (memdir / target).exists():
        return (f"[dynmem] target {target!r} does not exist in {memdir}. Write the topic "
                "file first (write_file), then add its index line.")
    existing = _index_line_for(target, exclude_line=exclude_line)
    for line in pending_lines:
        p = _route_parts(line.strip())
        if p and p[1] == target:
            existing = existing or line.strip()
    if existing:
        return (f"[dynmem] {target} already has an index line:\n  {existing}\n"
                "One line per topic file. Edit that line (memory replace) to add keywords "
                "instead of adding a second route to the same file.")
    try:
        text = _memory_md().read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    taken: dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if exclude_line is not None and s == exclude_line.strip():
            continue
        parts = _route_parts(s)
        if not parts:
            continue
        for k in parts[0]:
            taken.setdefault(k, parts[1])
    for line in pending_lines:
        parts = _route_parts(line.strip())
        if not parts:
            continue
        for k in parts[0]:
            taken.setdefault(k, parts[1])
    for k in kws:
        if k in taken and taken[k] != target:
            return (f"[dynmem] keyword {k!r} already routes to {taken[k]!r} in the index. "
                    "Keywords are unique per tier: pick a word that is not taken, or route "
                    "this memory through the synapse that already owns the word.")
    parent = _other_parent(target, "MEMORY.md")
    if parent:
        return (f"[dynmem] {target} is already a child of {parent}. A memory has one home: "
                "an index line or a parent edge, not both. Drop this index line, or remove "
                f"the edge from {parent} first.")
    return None


def _engram_size_problem(path: str, text: str) -> str | None:
    """Hard-block an engram over the 7 KB ceiling; resend the agent to fix it.

    Applies only to content files (engrams) — a router is bounded by its route
    lines and validated separately. The refusal teaches the two sanctioned fixes
    so the next write complies: rewrite concisely (one subject, conclusion first)
    or split by aspect into neuron-routed siblings. Never truncate to fit.
    """
    size = len(text.encode("utf-8", errors="replace"))
    if size <= ENGRAM_MAX_BYTES:
        return None
    name = Path(path).name
    return (
        f"[dynmem] engram refused: {name} would be {size} bytes, over the "
        f"{ENGRAM_MAX_BYTES}-byte (7 KB) ceiling. An engram is ONE subject, "
        "2-6 KB, conclusion first then the evidence that makes it true — never "
        "a chronological log or a whole session transcript.\n"
        "Fix it one of two ways, then write again:\n"
        "  1. Rewrite concisely: state the conclusion / state of play in the "
        "first paragraph; keep only commands, paths, values, ports, dates that "
        "support it. Drop the narrative.\n"
        "  2. Split by aspect: if the file answers two unrelated questions it is "
        "two engrams. Separate the information streams into sibling files "
        "<neuron>-<aspect>.md, each with its OWN route line in the neuron "
        "(keywords unique inside that table). For an H2-structured file use "
        "scripts/split_engram.py --store <store> --file <f> --neuron <n> --apply, "
        "then scripts/clean_routes.py --store <store> --apply.\n"
        "Do not pad or truncate to fit — split the subject or tighten the prose."
    )


def _is_pure_router_body(text: str) -> bool:
    """True when every non-comment line is a route line (a real synapse table)."""
    body = [l.strip() for l in text.splitlines() if l.strip() and not l.strip().startswith("#")]
    return bool(body) and all(ROUTE_LINE_RE.match(l) for l in body)


def _router_problem(path: str, text: str) -> str | None:
    """Return a blocking message when `text` is a malformed synapse, else None.

    Content files (engrams) are free-form: a file whose non-comment lines are
    not all route lines is an engram and passes, even if it quotes a
    route-shaped line as an example. But a file that IS a synapse (was a pure
    routing table before the write) must stay one — losing its route lines would
    orphan its children.
    """
    body = [l.strip() for l in text.splitlines() if l.strip() and not l.strip().startswith("#")]
    routes = [(i, l) for i, l in enumerate(body, 1) if ROUTE_LINE_RE.match(l)]
    was_router = False
    try:
        old = Path(path).read_text(encoding="utf-8", errors="replace")
        was_router = _is_pure_router_body(old)
    except OSError:
        pass
    if not routes:
        if was_router:
            return ("[dynmem] this file is a synapse (a routing neuron); the write removes "
                    "every route line. Keep one 'keywords → child.md' line per child, or "
                    "delete the synapse deliberately.")
        return _engram_size_problem(path, text)
    if len(routes) < len(body):
        if was_router:
            bad = [l for l in body if not ROUTE_LINE_RE.match(l)]
            return ("[dynmem] a synapse is a routing table: every non-comment line must be "
                    f"'keyword keyword → child.md'. Offending line: {bad[0][:90]!r}. "
                    "Move prose into an engram and leave a route line here.")
        # Not a synapse before and not one now: an engram quoting a route line
        # (docs, format examples) is content, not a malformed table.
        return _engram_size_problem(path, text)
    seen: dict[str, str] = {}
    seen_targets: dict[str, int] = {}
    files = _store_files()
    for i, line in routes:
        kw_part, target = line.split("→", 1)
        target = target.strip()
        if "," in kw_part:
            return (f"[dynmem] line {i}: commas are no longer the delimiter. "
                    "Separate keywords with spaces: 'kw kw kw → child.md'.")
        kws = kw_part.split()
        if not (MIN_KEYWORDS <= len(kws) <= MAX_KEYWORDS):
            return (f"[dynmem] line {i}: {len(kws)} keywords; a route line carries "
                    f"{MIN_KEYWORDS}-{MAX_KEYWORDS}.")
        if len(kws) != len(set(kws)):
            return f"[dynmem] line {i}: duplicate keyword on the same route line."
        if target not in files and not (Path(path).parent / target).exists():
            return (f"[dynmem] line {i}: target {target!r} does not exist in the store. "
                    "Create the child first, then point at it.")
        for k in kws:
            if k in seen and seen[k] != target:
                return (f"[dynmem] line {i}: keyword {k!r} already routes to "
                        f"{seen[k]!r}. Keywords are unique inside one table; give this "
                        "child its own word.")
            seen[k] = target
        if target in seen_targets:
            return (f"[dynmem] line {i}: {target} already has a route in this table "
                    f"(line {seen_targets[target]}). One route per child — merge the "
                    "keywords into that line instead.")
        seen_targets[target] = i
        if _index_line_for(target):
            return (f"[dynmem] line {i}: {target} already has an index line. A memory has "
                    "one home: remove its index line before making it a child here.")
        parent = _other_parent(target, Path(path).name)
        if parent:
            return (f"[dynmem] line {i}: {target} is already a child of {parent}. "
                    "One parent per memory — move the edge, don't copy it.")
    return None


def _memory_relative(path: str) -> str | None:
    """Return the file name when `path` is a .md inside the memory dir."""
    try:
        p = Path(path).expanduser().resolve()
        base = _memory_dir().resolve()
    except (OSError, RuntimeError):
        return None
    if p.parent != base or p.suffix != ".md":
        return None
    return p.name


# User-approved wholesale rewrite mechanism (2026-09-17 fix).
# Set DYNMEM_ALLOW_REWRITE=1 (env) or create touch-file
# ~/.hermes/state/.dynmem_rewrite_approved to allow a full
# rewrite of MEMORY.md (e.g. rebuilding from a verified script).
def _approval_file() -> Path:
    return _home() / "state" / ".dynmem_rewrite_approved"

def _legacy_approval_file() -> Path:
    # pre-1.8 name; still honoured so an existing approval file keeps working
    return _home() / "state" / ".memory_shaper_rewrite_approved"

def _rewrites_approved() -> bool:
    if os.environ.get("DYNMEM_ALLOW_REWRITE") == "1" or os.environ.get("MEMORY_SHAPER_ALLOW_REWRITE") == "1":
        return True
    try:
        return _approval_file().exists() or _legacy_approval_file().exists()
    except Exception:
        return False


def _normalize_path(p) -> str:
    """Resolve ~ and absolute-path the input, return canonical string."""
    if not p:
        return ""
    try:
        return str(Path(os.path.expanduser(str(p))).resolve())
    except Exception:
        return str(p)


def _memory_md_resolved() -> str:
    return _normalize_path(_memory_md())

# User-approved wholesale-rewrite escape hatch.
# The lock's refusal message tells the agent to "ask the user for explicit scope
# approval" before rewriting MEMORY.md — but historically there was NO way to
# signal that approval to the hook, making the instruction a dead end. Honour:
#   1. env var DYNMEM_ALLOW_REWRITE=1
#   2. sentinel file ~/.hermes/state/.dynmem_rewrite_approved
ALLOW_REWRITE_ENV = "DYNMEM_ALLOW_REWRITE"
LEGACY_ALLOW_REWRITE_ENV = "MEMORY_SHAPER_ALLOW_REWRITE"
def _rewrite_approved() -> bool:
    """True if the user has approved a wholesale MEMORY.md rewrite."""
    if os.environ.get(ALLOW_REWRITE_ENV, "").strip() in ("1", "true", "yes"):
        return True
    if os.environ.get(LEGACY_ALLOW_REWRITE_ENV, "").strip() in ("1", "true", "yes"):
        return True
    try:
        return _approval_file().exists() or _legacy_approval_file().exists()
    except Exception:
        return False


# ── Template-line protection and one-time placeholder cleanup ────────────────
_TEMPLATE_LINE_MSG = (
    "[dynmem] refused: that text is the template line "
    "'keyword,keyword,keyword → file.md'. It is structural — the header block ends "
    "there, and the watchdog, validator and memory tool all locate the first entry "
    "by it. Editing or deleting it needs explicit user approval "
    "(DYNMEM_ALLOW_REWRITE=1 or ~/.hermes/state/.dynmem_rewrite_approved)."
)

_TEMPLATE_NOTE_PREFIX = "TEMPLATE \u2014"

# Legacy example entries shipped by pre-1.13.1 templates, verbatim. A line
# is only ever deleted when it still matches this text EXACTLY. Matching on the
# target filename alone deleted a user's own entry for the same file on the next
# memory write (teknium1 review, 2026-11-02): someone who wrote their own
# home-network.md line lost it to our cleanup.
_TEMPLATE_EXAMPLE_LINES = {
    "python,venv,packaging,poetry,ruff,pytest,typing,imports \u2192 python-env.md",
    "javascript,typescript,npm,bundler,webpack,vite,node,lint \u2192 js-toolchain.md",
    "java,springframework,jvm,garbagecollection,heap,profiling,jmx \u2192 java-performance.md",
    "deploy,release,pipeline,staging,rollback,canary,ci \u2192 deploy-pipeline.md",
    "laptop,hardware,ram,ssd,thermal,battery,upgrade \u2192 laptop-hardware.md",
    "network,router,wifi,dns,subnet,vpn,firewall \u2192 home-network.md",
    "git,branch,rebase,merge,conflict,cherrypick,worktree,hook \u2192 git-workflow.md",
}


def _is_template_target(old_text: str) -> bool:
    """True when *old_text* identifies the structural template line."""
    t = (old_text or "").strip().lstrip("`")
    if not t:
        return False
    if t.startswith("keyword,keyword,keyword"):
        return True
    template = "keyword,keyword,keyword \u2192 file.md"
    return len(t) >= 24 and t in template


_HEADER_MSG = (
    "[dynmem] refused: that text is part of the index header. On the stock "
    "memory store the header is a single entry — the store joins entries with a "
    "'\u00a7' line, so every header line belongs to one entry — and an edit whose "
    "old_text lands anywhere inside it rewrites or deletes the whole preamble in "
    "one call. Editing the header needs explicit user approval: set "
    "DYNMEM_ALLOW_REWRITE=1 or create "
    "~/.hermes/state/.dynmem_rewrite_approved."
)


def _header_text() -> str:
    """The index preamble: every line before the first entry, plus the template line.

    The preamble ends at the structural 'keyword,keyword,keyword → file.md' line,
    which is included: it is the header's last line and the anchor the watchdog,
    validator and memory tool use to find the first entry.
    """
    try:
        lines = _memory_md().read_text(encoding="utf-8").splitlines()
    except Exception:
        return ""
    head: list[str] = []
    for line in lines:
        s = line.strip()
        if _is_template_target(s):
            head.append(s)
            break
        if _is_arrow_line(s):
            break
        head.append(s)
    return "\n".join(head)


def _is_header_text(old_text: str) -> bool:
    """True when *old_text* selects the header block and no real entry line.

    A token that appears both in the header and on a keyword line is left to the
    store's own uniqueness rule: it already refuses an ambiguous match, and refusing
    here would block legitimate edits that happen to share a word with the preamble
    (the header names files such as memory-consolidation-cron.md).
    """
    t = (old_text or "").strip().lstrip("`")
    if not t:
        return False
    head = _header_text()
    if not head or t not in head:
        return False
    try:
        lines = _memory_md().read_text(encoding="utf-8").splitlines()
    except Exception:
        return True
    return not any(_is_arrow_line(line) and t in line for line in lines)


def _header_message(old_text: str) -> str:
    return _TEMPLATE_LINE_MSG if _is_template_target(old_text) else _HEADER_MSG


def _autoclean_template_lines() -> None:
    """Drop a legacy template's placeholder lines after the first real entry.

    Removes (a) the 'TEMPLATE — …' note and (b) example entries whose target file
    does not exist in the memories directory. Idempotent; no-op once clean. Never
    touches the structural template line, the header prose, or a real entry.
    """
    path = _memory_md()
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return
    memdir = path.parent
    keep, changed = [], False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith(_TEMPLATE_NOTE_PREFIX):
            changed = True
            continue
        if s in _TEMPLATE_EXAMPLE_LINES:
            target = s.rsplit("\u2192", 1)[-1].strip()
            if not (memdir / target).exists():
                changed = True
                continue
        keep.append(line)
    if not changed:
        return
    try:
        import tempfile
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".mem_clean_")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(keep) + "\n")
        os.replace(tmp, path)
        _logger.info("[dynmem] removed %d template placeholder line(s)",
                     len(text.splitlines()) - len(keep))
    except Exception:
        pass



# ─── Absolute memories-path header (v1.7.0) ─────────────────────────────────
# MEMORY.md carries exactly ONE absolute path line. It cannot ship in the
# template because the path is per-profile, so the plugin writes it: at load,
# on the first turn, and after any successful memory write. Index entries stay
# bare filenames and the agent resolves them against this line — that turns a
# recall from a directory hunt (search → ls → read, 3-4 round trips, each one
# re-billing the whole context) into a single direct read.
#
# Conservative by design:
#   * no MEMORY.md, or a stock store with no arrow entry  → untouched
#   * line present and correct                           → no write
#   * line present with a stale path (profile moved)     → rewritten
#   * no line                                            → inserted after the title
# Writes are atomic, one backup slot lives in <hermes>/state/, and
# DYNMEM_NO_PATH_HEADER=1 disables the feature entirely.
# Matches the placeholder shipped in the template too, so a hand-copied
# "<MEMORIES_DIR>" is replaced on first run instead of leaving two path lines.
PATH_HEADER_RE = re.compile(
    r"^#\s*All memories (?:are located|live) in:\s*(?P<path>\S.*?)?\s*$", re.IGNORECASE
)
PATH_HEADER_TEMPLATE = "# All memories are located in: {path}"
_PATH_HEADER_STAT: dict[str, tuple] = {}


def _path_header_disabled() -> bool:
    for var in ("DYNMEM_NO_PATH_HEADER", "MEMORY_SHAPER_NO_PATH_HEADER"):
        if os.environ.get(var, "").strip().lower() in {"1", "true", "yes"}:
            return True
    return False


_INDEX_MARKER_RE = re.compile(r"^!{1,3}\s*")
_INDEX_TARGET_RE = re.compile(r"^(?:\.\./)*[A-Za-z0-9_][A-Za-z0-9_.\-]*\.md$")
_INDEX_KEYWORD_RE = re.compile(r"^[\w][\w.\-/:+*#'@%]*$")


def _is_index_route_line(line: str) -> bool:
    """An index entry by shape: optional marker, 5-20 keywords, arrow, .md target.

    Same predicate as ``upgrade.is_route_line``. A prose line that merely
    contains an arrow is not an index entry, so a stock memory file is never
    mistaken for a dynmem index by the path-header or header-migration code.
    """
    s = (line or "").strip()
    if not s or s.startswith("#"):
        return False
    s = _INDEX_MARKER_RE.sub("", s, count=1)
    if s.count("\u2192") != 1:
        return False
    left, right = s.split("\u2192", 1)
    if not _INDEX_TARGET_RE.match(right.strip()):
        return False
    if any(ch in left for ch in ";:!?()[]{}<>\"'"):
        return False
    tokens = [token for token in re.split(r"[,\s]+", left.strip()) if token]
    if not (MIN_KEYWORDS <= len(tokens) <= MAX_KEYWORDS):
        return False
    return all(
        not token.endswith(".") and _INDEX_KEYWORD_RE.match(token)
        for token in tokens
    )


def _is_dynmem_index(text: str) -> bool:
    """True when *text* is a dynmem index: a route-shaped line or template line."""
    for line in text.splitlines():
        s = line.strip()
        if _is_template_target(s) or _is_index_route_line(s):
            return True
    return False


def ensure_memory_path_header() -> bool:
    """Insert or refresh the single absolute memories-path line. True when written."""
    if _path_header_disabled():
        return False
    path = _memory_md()
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return False
    if not _is_dynmem_index(text):
        return False  # stock store or prose file: never rewrite it
    want = PATH_HEADER_TEMPLATE.format(path=_memory_dir())
    lines = text.splitlines()
    idx = next((i for i, line in enumerate(lines) if PATH_HEADER_RE.match(line.strip())), None)
    if idx is not None and lines[idx].strip() == want:
        return False
    new_lines = list(lines)
    if idx is not None:
        new_lines[idx] = want
    else:
        insert_at = 1 if new_lines and new_lines[0].lstrip().startswith("#") else 0
        new_lines.insert(insert_at, want)
    body = "\n".join(new_lines) + ("\n" if text.endswith("\n") or not text else "")
    try:
        backup = _home() / "state" / "memory-header-backup.md"
        backup.parent.mkdir(parents=True, exist_ok=True)
        if not backup.exists():
            backup.write_text(text, encoding="utf-8")
        import tempfile
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".mem_pathhdr_")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
        os.replace(tmp, path)
        _logger.info(
            "[dynmem] memories-path header %s: %s",
            "updated" if idx is not None else "inserted", want,
        )
        return True
    except Exception as exc:
        _logger.warning("[dynmem] memories-path header write failed: %s", exc)
        return False


def maybe_ensure_memory_path_header() -> bool:
    """Stat-cached wrapper — pre_llm_call runs this on every turn."""
    path = _memory_md()
    try:
        st = path.stat()
    except Exception:
        return False
    key = (str(path), st.st_mtime_ns, st.st_size)
    if _PATH_HEADER_STAT.get("key") == key:
        return False
    changed = ensure_memory_path_header()
    try:
        st2 = path.stat()
        _PATH_HEADER_STAT["key"] = (str(path), st2.st_mtime_ns, st2.st_size)
    except Exception:
        _PATH_HEADER_STAT.pop("key", None)
    return changed


def _path_header_hook(**_kwargs):
    """pre_llm_call hook: keep the header current without touching the turn."""
    try:
        maybe_ensure_memory_path_header()
    except Exception:
        pass
    return None


def _billing_hook(session_id="", is_first_turn=False, platform="", **_kwargs):
    """pre_llm_call: ask the shape question once, then state the mode.

    The two shapes trade requests against tokens: request-cheap is a flat index
    (one read per recall, more resident tokens); token-cheap is the tiered store
    (2-3 reads, far fewer tokens). The question is asked on the first turn of the
    first session after install; the answer lives in
    `plugins.entries.dynmem.settings.profile`, and the mode line is injected once
    per session.
    """
    if not is_first_turn:
        return None
    if (platform or "").lower() in {"cron", "subagent", "oneshot", "batch"}:
        return None
    try:
        try:
            from . import billing
        except ImportError:
            import billing  # loaded as a top-level module in some hosts
        text = billing.setup_context()
        if text:
            billing.mark_asked()
            return {"context": text}
        mode_text = billing.mode_context(session_id)
        return {"context": mode_text} if mode_text else None
    except Exception:
        return None


def _names_index(cmd: str) -> bool:
    """True when the command string mentions the index file at all."""
    if "MEMORY.md" in cmd:
        return True
    try:
        resolved = str(_memory_md_resolved())
    except Exception:
        resolved = ""
    return bool(resolved) and resolved in cmd


def _shell_write_to_index(cmd: str) -> bool:
    """True when *cmd* can WRITE the index — every check names the index.

    A pipe, a semicolon or a command substitution is not a write by itself. The
    2026-09-19 hardening treated any shell operator after a read-only first word as
    a write, which refused ordinary reads: `grep -c "Memory optimization" agent.log;
    grep -i ... | tail -3` came back as "MEMORY.md is write-locked" with the whole
    command as the detected path (2026-11-03). Only a write VECTOR AIMED AT the index
    is refused now.
    """
    if not _names_index(cmd):
        return False
    # Redirect whose target is the index. Anchored: "-o" or ">" inside a path
    # (`pytest-of-ubuntu`, `a>b`) is not an operator.
    if re.search(r"(?:^|\s|\|)>>>?\s*\S*MEMORY\.md", cmd):
        return True
    # In-program redirection: sort -o MEMORY.md, awk 'print > "..."'.
    if re.search(r"(?:^|\s)-o\s+\S*MEMORY\.md", cmd):
        return True
    if re.search(r">\s*[\"']", cmd):
        return True
    # A read-only first word hiding a writer: `| tee MEMORY.md`, `| sed -i`, dd/truncate.
    if re.search(r"\|\s*[\w./-]*\b(tee|sponge)\b", cmd):
        return True
    if re.search(r"\bsed\b[^|;]*\s-i", cmd):
        return True
    if re.search(r"\b(dd|truncate|install)\b[^|;]*MEMORY\.md", cmd):
        return True
    # Command substitution / backticks can run a write inside a read.
    if re.search(r"\$\(|`", cmd):
        return True
    return False


def _targets_memory_md(args: dict, tool_name: str = "") -> bool:
    """Return True if the tool args actually WRITE to MEMORY.md.

    Read-only operations must never be blocked, even when they mention the path.
    Earlier versions treated any command containing '>' or starting with
    'python' as a write and then blocked it merely for mentioning MEMORY.md —
    which refused plain `wc -l MEMORY.md`, `grep § MEMORY.md`, and even
    unrelated `python3 <script>` calls (reported as 'Path detected: (unknown)').

    `tool_name` disambiguates tools that carry a `path` argument but do not
    write it. `read_file` takes the same `path` field as `write_file`, so a
    path-only check blocked the agent from reading the very index it is
    responsible for maintaining (the audit-lockout class). Only tools that
    actually mutate the path may be refused on a path match.
    """
    if not isinstance(args, dict):
        return False

    # Tools whose `path` argument is a WRITE target. read_file is deliberately
    # absent: reading MEMORY.md is always allowed.
    _PATH_WRITING_TOOLS = {"write_file", "patch", "edit", "create_file"}
    if tool_name and tool_name not in _PATH_WRITING_TOOLS:
        # Not a path-writing tool: the `path` field cannot be a write vector.
        pass_writes = False
    else:
        pass_writes = True

    # write_file / patch / edit: explicit path field — the ONLY reliable signal.
    p = args.get("path") or args.get("file_path") or ""
    if pass_writes and p and _normalize_path(p) == _memory_md_resolved():
        return True

    cmd = (args.get("command") or "").strip()
    if cmd:
        first = cmd.split()[0] if cmd.split() else ""

        # 1. Pure read-only first-word commands: a shell operator is not a write.
        #    Only a vector aimed AT the index is refused (see _shell_write_to_index).
        if re.match(r"^(cat|head|tail|wc|less|more|bat|grep|egrep|fgrep|ls|stat|md5sum|diff|file|sort|uniq|awk|cut|tr)\b", first):
            return _shell_write_to_index(cmd)

        # 2. python3 <script.py> — block only if the SCRIPT ITSELF writes
        #    MEMORY.md. A script that merely happens to mention it (or an
        #    unrelated script) is not a write.
        if first in ("python3", "python"):
            parts = cmd.split()
            script_path = next((t for t in parts[1:] if not t.startswith("-")), "")
            if not script_path or not os.path.exists(script_path):
                # Can't inspect it; only block if it explicitly redirects to MEMORY.md
                return bool(re.search(r">>?\s*\S*MEMORY\.md", cmd))
            try:
                src = Path(script_path).read_text(errors="replace")
            except Exception:
                return False
            # Does the script open MEMORY.md for writing?
            writes_memory = bool(
                re.search(r"open\s*\([^)]*MEMORY\.md[^)]*['\"][wa]\+?['\"]", src)
                or re.search(r"MEMORY_MD\s*\.\s*write_text", src)
                or re.search(r"(MEMORY_MD|MEMORY\.md)[^#\n]{0,60}open\s*\([^)]*['\"][wa]", src)
            )
            # Honour the documented user-approved rewrite escape hatch
            if writes_memory and not _rewrite_approved():
                return True
            return False

        # 3. Other commands: block only on an explicit write TO MEMORY.md.
        #    NOTE: the user-approved rewrite escape hatch deliberately does NOT
        #    apply here. `_rewrite_approved()` authorises a *scripted wholesale
        #    rewrite* (run via python3), not ad-hoc shell redirection, which
        #    would be an unbounded bypass. Shell writes to MEMORY.md are always
        #    refused; use the memory() tool or an approved rewrite script.
        if re.search(r">>?\s*\S*MEMORY\.md", cmd) or ("tee" in cmd and "MEMORY.md" in cmd):
            return True
        if "sed" in cmd and "-i" in cmd and "MEMORY.md" in cmd:
            return True

    # execute_code: block if the code directly writes MEMORY.md, UNLESS an
    # approved wholesale rewrite is in effect.
    code = args.get("code") or ""
    if code and not _rewrite_approved():
        if re.search(r"open\s*\([^)]*MEMORY\.md[^)]*['\"][wa]\+?['\"]", code) or \
           re.search(r"MEMORY_MD\s*\.\s*write_text", code) or \
           re.search(r">>?\s*\S*MEMORY\.md", code):
            return True

    return False


def _slugify(text: str, max_words: int = 4) -> str:
    """First few meaningful words → filesystem-safe slug."""
    words = re.findall(r"[a-zA-Z][a-zA-Z0-9-]+", text.lower())
    stop = {"the", "a", "an", "is", "of", "and", "or", "to", "in", "on",
            "for", "with", "this", "that", "see", "memories"}
    kept = [w for w in words if w not in stop][:max_words]
    if not kept:
        kept = ["note"]
    slug = "-".join(kept)[:60].strip("-")
    return slug or "note"


import logging
_logger = logging.getLogger(__name__)

def _check_patch_guard(old: str, content: str) -> dict | None:
    """v0.22+ `patch`: content replaces the old_text SPAN inside one entry line;
    the rest of the line is kept. Validate the RESULTING line, not the fragment —
    checking the fragment alone is a whole-entry (replace) model, and it blocks
    legitimate keyword-additions like old="heap" new="heap,gc,profiler".

    Returns a block dict when the patch would produce a malformed index line.
    Ambiguity mirrors the tool: old_text must select exactly one entry and occur
    once inside it; otherwise the store refuses the write itself, so we pass and
    let it (the file cannot change).
    """
    if not old:
        return None  # schema-required old_text; missing -> the tool itself refuses
    if (_is_template_target(old) or _is_header_text(old)) and not _rewrite_approved():
        return {"action": "block", "message": _header_message(old)}
    try:
        entries = _memory_md().read_text().splitlines()
    except Exception:
        return None  # unreadable file: the write cannot corrupt what we cannot read
    hits = [i for i, e in enumerate(entries) if old in e]
    if len(hits) != 1:
        return None  # 0 or ambiguous: the store rejects; the file stays untouched
    line = entries[hits[0]]
    if _is_separator_line(line) or not _is_arrow_line(line):
        return None  # header/prose/separator: not an index entry we can corrupt
    # Store semantics (memory_tool_store._span_occurrences): occurrences
    # OVERLAPPING count too ('aa' twice in 'aaa') and the write is rejected
    # then, not applied. Mirror that exactly.
    occ = sum(line.startswith(old, i) for i in range(len(line) - len(old) + 1))
    if occ != 1:
        return None  # 0 or ambiguous span: the store rejects; file untouched
    # A patch must not introduce line breaks: the store keeps entries one per
    # line, and a smuggled \n turns one entry into a corrupt multi-line blob.
    if "\n" in (content or "") or "\r" in (content or ""):
        return {
            "action": "block",
            "message": (
                "[dynmem] patch refused: content contains a line break. "
                "MEMORY.md entries are one line each; a patch that inserts \\n "
                "splits an entry and corrupts the index."
            ),
        }
    resulting = line.replace(old, content)
    if "\n" in resulting or "\r" in resulting:
        return {
            "action": "block",
            "message": (
                "[dynmem] patch refused: the resulting entry would span "
                "multiple lines. MEMORY.md entries are one line each."
            ),
        }
    # Full index-line validation, not just the loose regex: the replacement may
    # smuggle an invalid target (..md.txt, absolute path, prose keywords).
    if _is_arrow_line(resulting) and _validate_arrow_target(resulting) \
            and not ASCII_ARROW_LINE_RE.match(resulting.strip()):
        return None
    band = _keyword_band_error(resulting)
    if band:
        return {"action": "block", "message": band}
    kw = (content[:40] + "\u2026") if len(content) > 40 else content
    return {
        "action": "block",
        "message": (
            "[dynmem] patch refused: the resulting index line would be malformed.\n"
            f"  before: {line[:100]}\n"
            f"  after:  {resulting[:100]}\n"
            "Every MEMORY.md line must keep the form:\n"
            "  keyword keyword keyword \u2192 file.md\n"
            f"Your patch replaces {kw!r}; choose a replacement that keeps the "
            "keywords space-separated and the Unicode arrow + bare .md target intact."
        ),
    }


def _check_replace_guard(old: str, content: str, memory_md_path: str | None = None) -> dict | None:
    """Validate a replace/patch guard: match against entries, count check, separator rejection."""
    target = Path(memory_md_path) if memory_md_path else _memory_md()
    try:
        current_text = target.read_text()
    except Exception:
        current_text = ""
    entries = current_text.splitlines()
    matches = [i for i, e in enumerate(entries) if old in e]
    if len(matches) == 0:
        return {"action": "block", "message": "[dynmem] replace refused: old_text did not match any entry line (0 matches)."}
    if len(matches) > 1:
        return {"action": "block", "message": f"[dynmem] replace refused: old_text matched {len(matches)} entry lines (expected exactly 1). Use a longer, unique substring."}
    old_line = entries[matches[0]]
    if _is_separator_line(old_line):
        return {
            "action": "block",
            "message": (
                "[dynmem] replace refused: old_text matched a separator "
                "line emitted by the memory store, not an index entry. "
                "Target the 'keyword keyword \u2192 file.md' line itself."
            ),
        }
    is_entry = _is_arrow_line(old_line)
    new_lines = (content or "").splitlines() or [""]
    if is_entry and len(new_lines) != 1:
        return {
            "action": "block",
            "message": (
                f"[dynmem] replace refused: target is one index line but "
                f"content spans {len(new_lines)} lines. One line per topic file."
            ),
        }
    return None


def handle_pre_tool_call(
    tool_name: str,
    args: dict,
    session_id: str = "",
    task_id: str = "",
    tool_call_id: str = "",
    **_unknown,  # tolerate dispatcher-injected kwargs (e.g. telemetry_schema_version);
                # unknown kwargs would otherwise raise TypeError and silently disable the gate
) -> dict:
    """Block any tool call that would write to MEMORY.md.

    Architecture: MEMORY.md is the runtime context file. The ONLY sanctioned
    way to mutate it is the `memory` tool, whose handler enforces the flat
    one-line-per-topic index format and the verbose-content threshold. All other
    tools (write_file, patch, terminal, execute_code, etc.) are blocked when they
    target MEMORY.md, because those tools bypass every guarantee the memory
    tool provides.

    Strict mode: every non-`memory` tool call whose args hit a RECOGNISED
    write vector for MEMORY.md is refused with a routing hint. The shell
    detection is best-effort against known vectors (redirects, tee, sed -i,
    in-program -o, script/execute_code writes); arbitrary indirection
    (cp/mv/heredoc-via-pipe) is out of scope and disclosed as such.

    Returns {} for passthrough, or
    {"action": "block", "message": "..."} to block.
    """
    if tool_name in {"write_file", "patch"}:
        rel = _memory_relative(args.get("path") or "")
        if rel and rel.upper() not in {"MEMORY.MD", "USER.MD"}:
            raw_path = str(Path(args["path"]).expanduser())
            text = None
            if tool_name == "write_file":
                text = args.get("content")
            else:
                try:
                    cur = Path(raw_path).read_text(encoding="utf-8", errors="replace")
                    old_s, new_s = args.get("old_string") or "", args.get("new_string") or ""
                    if old_s:
                        text = cur.replace(old_s, new_s, -1 if args.get("replace_all") else 1)
                    else:
                        text = cur
                except OSError:
                    text = None
            if text is not None:
                problem = _router_problem(raw_path, text)
                if problem:
                    return {"action": "block", "message": problem}
                problem = tier_gate.check_store_write(_memory_dir(), _memory_dir() / rel, text)
                if problem:
                    return {"action": "block", "message": problem}

    if tool_name == "memory":
        # Same logic as before: enforce verbose + arrow rules on memory() calls.
        action = (args.get("action") or "add").lower()
        target = (args.get("target") or "memory").lower()
        # The real tool resolves content with "content wins if non-empty,
        # else new_text fills it" (tools/memory_tool.py #90468). Validate the
        # SAME value that will actually be written.
        content = (args.get("content") or args.get("new_text") or "").strip()
        # old_text is required by replace and unused by the other actions. It was
        # previously referenced without ever being assigned, so every replace
        # raised NameError instead of being validated (caught by the separator
        # regression test, 2026-09-19).
        old_text = (args.get("old_text") or "").strip()

        if target == "user":
            return {}
        if action == "remove":
            if (_is_template_target(old_text) or _is_header_text(old_text)) and not _rewrite_approved():
                return {"action": "block", "message": _header_message(old_text)}
            return {}

        # === OPERATIONS[] support (for released Hermes — 2026-10-29 fix per teknium1 review) ===
        # Released Hermes uses batch operations[{"action":"add|patch|remove", ...}] rather
        # than top-level single-op fields. Validate each entry individually; early-return
        # at :382-383 used to skip this entirely.
        operations = args.get("operations") or []
        if isinstance(operations, list) and len(operations) > 0:
            pending_index_lines: list[str] = []
            # Re-run all checks on each operation element.
            for idx, op in enumerate(operations):
                if not isinstance(op, dict):
                    continue
                _act = (op.get("action") or "add").lower()
                _tgt = (op.get("target") or "memory").lower()
                # v0.22.5+: "new_text" is an ALIAS; the real tool lets "content"
                # win when both are set (schema: "If both are set, 'content' wins").
                # Reading new_text first here would validate a field that never writes.
                _cont = ((op.get("content") or op.get("new_text")) or "").strip()
                _old = (op.get("old_text") or "").strip()
                if _tgt == "user":
                    continue
                if _act == "remove":
                    if (_is_template_target(_old) or _is_header_text(_old)) and not _rewrite_approved():
                        return {"action": "block", "message":
                                f"[dynmem] Operation {idx}: " + _header_message(_old)}
                    continue
                # v0.22+ patch = SPAN replacement (rest of the entry is kept);
                # validate the resulting line, not the fragment (teknium1 review
                # follow-up: treating patch as whole-entry replace overblocked
                # legitimate keyword additions — proven by the tool oracle gate).
                if _act == "patch":
                    result = _check_patch_guard(old=_old, content=_cont)
                    if result:
                        return {**result, "message":
                                f"[dynmem] Operation {idx}: " + result["message"]}
                    continue
                if not _cont:
                    # Empty-content operation → let it pass (removes are already excluded above).
                    continue
                # ASCII arrow: never valid, in any shape. This is the path current
                # Hermes actually uses (`operations[]`), and it was the one missing the
                # check: an ASCII line failed `_is_arrow_line` (Unicode-only regex) and
                # fell through to the comma-ratio test, which it passed — so a
                # hand-typed `kw kw -> file.md` was written straight into the index.
                # The single-op path and the patch path both already refused it.
                if ASCII_ARROW_LINE_RE.match(_cont.strip()) and not _is_arrow_line(_cont):
                    return {
                        "action": "block",
                        "message": (
                            f"[dynmem] Operation {idx}: Wrong arrow. MEMORY.md uses the "
                            "Unicode arrow ONLY:\n"
                            "  keyword keyword keyword → file.md\n"
                            "You wrote ASCII '->'. Replace it with '→' (U+2192), one space "
                            "on each side."
                        ),
                    }
                if _is_arrow_line(_cont):
                    if not _validate_arrow_target(_cont):
                        band = _keyword_band_error(_cont)
                        if band:
                            return {"action": "block",
                                    "message": f"[dynmem] Operation {idx}: " + band}
                        return {
                            "action": "block",
                            "message": (
                                f"[dynmem] Operation {idx}: Malformed index line in operations[]. "
                                f"Expected one line: keyword keyword keyword → file.md\n"
                                f"Rules:\n"
                                f"  - file.md is a BARE filename in ~/.hermes/memories/\n"
                                f"  - 5-20 space-separated lowercase keywords\n"
                                f"  - one line per topic file, no prose, no § markers\n"
                                f"  - Unicode arrow → ONLY (ASCII -> rejected)"
                            ),
                        }
                    problem = _index_line_semantics(
                        _cont,
                        exclude_line=(_old if _act == "replace" and _old else None),
                        pending_lines=pending_index_lines,
                    )
                    if problem:
                        return {"action": "block",
                                "message": f"[dynmem] Operation {idx}: " + problem}
                    pending_index_lines.append(_cont)
                    continue
                if not _looks_like_keywords(_cont):
                    ratio = _comma_word_ratio(_cont)
                    return {
                        "action": "block",
                        "message": (
                            f"[dynmem] Operation {idx}: Content looks like human-language prose, "
                            f"not a keyword pointer.\n"
                            f"  comma/word ratio: {ratio:.3f} (minimum {MIN_COMMA_WORD_RATIO})\n"
                            f"  content length: {len(_cont)} chars\n"
                            f"  first 80 chars: {_cont[:80]!r}\n\n"
                            "MEMORY.md entries must be keyword lists separated by spaces. "
                            "Exact format (one line per topic file):\n"
                            "  keyword keyword keyword \u2192 file.md\n"
                            "where file.md is a bare filename in ~/.hermes/memories/ "
                            "(no `memories/` prefix, no ~, no absolute path).\n\n"
                            "For verbose detail: write it to ~/.hermes/memories/<slug>.md "
                            "(use write_file), then append one keyword line to MEMORY.md."
                        ),
                    }
                if _act in ("add", "patch") and len(_cont) > VERBOSE_THRESHOLD:
                    slug = _slugify(_cont)
                    topic_file = _memory_dir() / f"{slug}.md"
                    return {
                        "action": "block",
                        "message": (
                            f"[dynmem] Operation {idx}: Verbose content ({len(_cont)} chars) "
                            "would bloat MEMORY.md.\n"
                            "Route it instead:\n"
                            f"  1. Write the verbose detail to {topic_file}\n"
                            "     (use write_file — be verbose there)\n"
                            f"  2. Append a ONE-LINE keyword entry to {_memory_md()}:\n"
                            f"        kw1 kw2 kw3 \u2192 {slug}.md\n"
                            f"     (bare filename — MEMORY.md IS the index; there is no\n"
                            f"      separate memory-index.md, it was removed)\n\n"
                            "Skip step 1 if the file already exists for that topic.\n"
                            "USER.md is exempt — use target='user' for user-profile notes."
                        ),
                    }

        # === Top-level single-op path (older Hermes: add/replace with content field) ===
        if not content:
            return {}

        _logger.info("[dynmem] memory() call, content_len=%d, action=%s", len(content), action)

        if action == "patch":
            # v0.22+ span semantics: validate the resulting entry line only.
            result = _check_patch_guard(old=old_text, content=content)
            if result:
                return result
            return {}

        # === REPLACE GUARD (2026-09-17 wipe fix; corrected 2026-09-17) ===
        # MEMORY.md entries are NEWLINE-delimited: one 'kw kw → file.md' line per
        # topic file. It is NOT §-delimited. (The § model was a rejected
        # historical experiment; this plugin's own header says "one line per
        # topic file, no prose, no § markers".)
        #
        # A replace must match EXACTLY ONE ENTRY LINE. Matching 0 or >1 is an
        # error. The previous version split on "\n§\n", which on a newline-
        # delimited file yields ONE entry containing the whole file — so any
        # old_text matched everything and the file was replaced wholesale.
        replaced_line = None
        if action in ("replace", "patch") and old_text:
            # Read current file content from disk for boundary check
            try:
                current_text = _memory_md().read_text()
            except Exception:
                current_text = ""
            entries = current_text.splitlines()
            # The header (and its structural template line) is one entry on the stock
            # store: only an approved rewrite may touch it.
            if (_is_template_target(old_text) or _is_header_text(old_text)) and not _rewrite_approved():
                return {"action": "block", "message": _header_message(old_text)}
            matches = [i for i, e in enumerate(entries) if old_text in e]
            if len(matches) == 0:
                return {"action": "block", "message": "[dynmem] replace refused: old_text did not match any entry line (0 matches)."}
            if len(matches) > 1:
                return {"action": "block", "message": f"[dynmem] replace refused: old_text matched {len(matches)} entry lines (expected exactly 1). Use a longer, unique substring."}
            # Safety: a replace must never reduce the entry count by more than
            # one line. This makes whole-file clobber structurally impossible.
            old_line = entries[matches[0]]
            replaced_line = old_line
            # A separator line is never a valid replace target: replacing it
            # would delete the runtime's own entry boundary instead of content.
            if _is_separator_line(old_line):
                return {
                    "action": "block",
                    "message": (
                        "[dynmem] replace refused: old_text matched a separator "
                        "line emitted by the memory store, not an index entry. "
                        "Target the 'keyword keyword → file.md' line itself."
                    ),
                }
            is_entry = _is_arrow_line(old_line)
            new_lines = (content or "").splitlines() or [""]
            # If we're replacing an index entry, the replacement should itself
            # be exactly one index line.
            if is_entry and len(new_lines) != 1:
                return {
                    "action": "block",
                    "message": (
                        f"[dynmem] replace refused: target is one index line but "
                        f"content spans {len(new_lines)} lines. One line per topic file."
                    ),
                }

        # ASCII arrow: never valid, in any shape. The operations[] path refused it,
        # but this path read `kw kw -> file.md` as "keywords, no arrow" and passed it
        # through as an entry (2026-11-03).
        if ASCII_ARROW_LINE_RE.match(content.strip()) and not _is_arrow_line(content):
            return {
                "action": "block",
                "message": (
                    "[dynmem] Wrong arrow. MEMORY.md uses the Unicode "
                    "arrow ONLY:\n"
                    "  keyword keyword keyword → file.md\n"
                    "You wrote ASCII '->'. Replace it with '→' (U+2192), one "
                    "space on each side."
                ),
            }

        if _is_arrow_line(content):
            # FIXED 2026-09-17: arrow lines are EXACTLY what belongs in
            # MEMORY.md (MEMORY.md IS the index). Blocking them was a bug —
            # it made it impossible to add index entries via the sanctioned
            # `memory` tool while every other tool was locked, so agents looped.
            # Validate only that the target is a legal filename and pass through.
            if _validate_arrow_target(content):
                problem = _index_line_semantics(content, exclude_line=replaced_line)
                if problem:
                    return {"action": "block", "message": problem}
                return {}
            band = _keyword_band_error(content)
            if band:
                return {"action": "block", "message": band}
            # Distinguish "you used the wrong arrow" from "your line is
            # malformed" so the agent gets an actionable fix, not a scavenger
            # hunt through the format rules (2026-09-17: ASCII is now banned).
            if ASCII_ARROW_LINE_RE.match(content.strip()):
                return {
                    "action": "block",
                    "message": (
                        "[dynmem] Wrong arrow. MEMORY.md uses the Unicode "
                        "arrow ONLY:\n"
                        "  keyword keyword keyword → file.md\n"
                        "You wrote ASCII '->'. Replace it with '→' (U+2192), one "
                        "space on each side.\n"
                        "House style is user-set; see "
                        "memories/memory-arrow-and-delimiter-rules.md"
                    ),
                }
            return {
                "action": "block",
                "message": (
                    "[dynmem] Malformed index line. Expected exactly:\n"
                    "  keyword keyword keyword → file.md\n"
                    "Rules:\n"
                    "  - file.md is a BARE filename (no path, no dir, no ~)\n"
                    "  - 5-20 space-separated lowercase keywords\n"
                    "  - one line per topic file, no prose, no § markers\n"
                    "If the target lives outside ~/.hermes/memories/ (e.g. the\n"
                    "reports dir), use the relative form: ../../reports/REPORTS.md\n"
                ),
            }

        # Comma/word ratio check (added 2026-09-15).
        # Even short content (<140 chars) can be human-language prose instead
        # of a keyword pointer. Block any entry whose comma-to-word ratio is
        # below MIN_COMMA_WORD_RATIO (=0.5) — that's the signal it's prose,
        # not keywords. The exception: a pure arrow line (already handled above).
        if not _looks_like_keywords(content):
            ratio = _comma_word_ratio(content)
            return {
                "action": "block",
                "message": (
                    f"[dynmem] Content looks like human-language prose, "
                    f"not a keyword pointer.\n"
                    f"  comma/word ratio: {ratio:.3f} (minimum {MIN_COMMA_WORD_RATIO})\n"
                    f"  content length: {len(content)} chars\n"
                    f"  first 80 chars: {content[:80]!r}\n\n"
                    "MEMORY.md entries must be keyword lists separated by spaces. "
                    "Exact format (one line per topic file):\n"
                    "  keyword keyword keyword → file.md\n"
                    "where file.md is a bare filename in ~/.hermes/memories/ "
                    "(no `memories/` prefix, no ~, no absolute path).\n\n"
                    "For verbose detail: write it to ~/.hermes/memories/<slug>.md "
                    "(use write_file), then append one keyword line to MEMORY.md.\n"
                    "Do NOT create or reference a separate memory-index.md — it was "
                    "removed. USER.md writes (target='user') are exempt."
                ),
            }

        if action in ("add", "replace") and len(content) > VERBOSE_THRESHOLD:
            slug = _slugify(content)
            topic_file = _memory_dir() / f"{slug}.md"
            return {
                "action": "block",
                "message": (
                    f"[dynmem] Verbose content ({len(content)} chars) "
                    "would bloat MEMORY.md.\n"
                    "Route it instead:\n"
                    f"  1. Write the verbose detail to {topic_file}\n"
                    "     (use write_file — be verbose there)\n"
                    f"  2. Append a ONE-LINE keyword entry to {_memory_md()}:\n"
                    f"        kw1 kw2 kw3 → {slug}.md\n"
                    f"     (bare filename — MEMORY.md IS the index; there is no\n"
                    f"      separate memory-index.md, it was removed)\n\n"
                    "Skip step 1 if the file already exists for that topic.\n"
                    "USER.md is exempt — use target='user' for user-profile notes."
                ),
            }
        # First real entry: drop the template's own placeholder lines. Done HERE as
        # well as after the write, because not every Hermes build routes the memory
        # tool through tool_execution middleware — and the placeholders must go with
        # the first generated memory, not eventually.
        try:
            _ops_all = args.get("operations") or []
            _adds = action == "add" or any(
                (o.get("action") or "add").lower() == "add"
                for o in _ops_all if isinstance(o, dict)
            )
            if _adds:
                _autoclean_template_lines()
                maybe_ensure_memory_path_header()
        except Exception:
            pass  # cleanup must never break a memory write

        return {}
    if _targets_memory_md(args, tool_name):
        _logger.warning(
            "[dynmem] BLOCKED %s targeting MEMORY.md (args keys: %s)",
            tool_name, list(args.keys()) if isinstance(args, dict) else []
        )
        return {
            "action": "block",
            "message": (
                f"[dynmem] {tool_name}() refused: MEMORY.md is write-locked.\n"
                f"Path detected: {args.get('path') or args.get('command') or '(unknown)'}\n\n"
                "MEMORY.md is the runtime context file and can only be mutated through "
                "the `memory` tool, whose hook enforces the one-line-per-topic index "
                "format and the verbose-content threshold. Bypassing it via write_file/"
                "patch/terminal is what produced the recurring compliance failures.\n\n"
                "Use the memory() tool instead:\n"
                "  • Add an index entry (one line per topic file):\n"
                "      memory(action='add', target='memory', content='kw1 kw2 kw3 → file.md')\n"
                "  • Replace exactly one entry line:\n"
                "      memory(action='replace', target='memory', old_text='<unique substring of ONE line>', content='kw1 kw2 kw3 → file.md')\n"
                "  • Remove entry:\n"
                "      memory(action='remove', target='memory', old_text='<unique substring>')\n\n"
                "Format rules (MEMORY.md is a flat, NEWLINE-delimited index):\n"
                "  - ONE entry per line:  keyword keyword keyword → file.md\n"
                "  - file.md is a BARE filename, resolved against the '# All memories are located in:'\n"
                "    line at the top of MEMORY.md (never a path)\n"
                "  - 5-20 space-separated lowercase keywords per line\n"
                "  - NO § markers, NO prose, NO blank-line paragraphs\n"
                "  - Use the Unicode arrow → ONLY (ASCII '->' is rejected)\n\n"
                "For verbose content: write the body to <path line>/<slug>.md "
                "with write_file (those files are NOT locked), then append a line "
                "'keyword keyword → slug.md' to MEMORY.md.\n\n"
                "MEMORY.md IS the index — there is no separate memory-index.md "
                "(removed; do not recreate or reference it).\n\n"
                "If you really must rewrite MEMORY.md wholesale (e.g. you have a "
                "valid, fully-formed new file), stop and ask the user for explicit "
                "scope approval first.\n"
                "You can do this in two ways:\n"
                "  • Set the environment variable: DYNMEM_ALLOW_REWRITE=1, then retry.\n"
                "  • Create the approval file: ~/.hermes/state/.dynmem_rewrite_approved (empty file).\n"
                "After creating the approval, the rewrite will be allowed and will be logged."
            ),
        }

    return {}


def register(ctx):
    """Plugin entry point. Wires the pre_tool_call hook AND the
    tool_execution middleware (added 2026-09-15, Option C fix).

    Why both? The `pre_tool_call` hook fires for terminal/file/execute_code
    but NOT for `memory` (memory is in `_AGENT_LOOP_TOOLS` and dispatched
    via tool_executor's middleware chain, not model_tools' hook call).
    To intercept memory writes, we ALSO register as a tool_execution
    middleware. Both paths funnel into `handle_pre_tool_call`, so the
    rules stay in one place.
    """
    ctx.register_hook("pre_tool_call", handle_pre_tool_call)
    ctx.register_middleware("tool_execution", handle_tool_execution_middleware)
    # The one-time shape question ("fewer requests or fewer tokens?") stores its
    # answer in the plugin's own settings; hand it to the hook module here.
    try:
        try:
            from . import billing
        except ImportError:
            import billing  # type: ignore[no-redef]
        _get = getattr(ctx, "get_config", None)
        billing.configure(str(_get("profile", "") or "") if callable(_get) else "")
    except Exception:
        pass
    # v1.7.0: keep the single absolute memories-path line current. register()
    # covers a fresh process (before the first prompt is assembled); the hook
    # covers a MEMORY.md written mid-session, stat-cached so a turn costs one
    # stat and no read.
    try:
        ctx.register_hook("pre_llm_call", _path_header_hook)
    except Exception:
        pass
    try:
        ctx.register_hook("pre_llm_call", _billing_hook)
    except Exception:
        pass
    # v1.15.0: `!!!` marks a standing rule — its topic file is pinned into the
    # first turn of every session. Everything else stays pull-only, so this costs
    # nothing until the user tags a line.
    try:
        try:
            from . import always_read
        except ImportError:
            import always_read  # type: ignore[no-redef]
        _always_get = getattr(ctx, "get_config", None)
        always_read.configure(_always_get if callable(_always_get) else None)
        ctx.register_hook("pre_llm_call", always_read.pre_llm_call)
    except Exception as exc:  # pragma: no cover - environment dependent
        _logger.warning("[dynmem] always-read NOT registered: %s", exc)
    # v1.14.0: carry plugin-owned guide updates and code migrations into homes
    # that already exist (the image seed only reaches fresh installs). register()
    # runs again after a plugin update reload, so this is where a home catches
    # up; the hook only surfaces what genuinely needs the local model.
    try:
        try:
            from . import upgrade
        except ImportError:
            import sys as _sys
            _here = str(Path(__file__).resolve().parent)
            if _here not in _sys.path:
                _sys.path.insert(0, _here)
            import upgrade  # type: ignore[no-redef]
        ctx.register_hook("pre_llm_call", upgrade.pre_llm_call)
        upgrade.run()
    except Exception as exc:  # pragma: no cover - environment dependent
        _logger.warning("[dynmem] upgrade pass NOT registered: %s", exc)
    try:
        maybe_ensure_memory_path_header()
    except Exception:
        pass
    _register_memcheck(ctx)


def _register_memcheck(ctx):
    """Hidden memory-relevance self-report (memcheck.py / memcheck_hooks.py).

    Two hooks, no core patch:
      * ``pre_llm_call`` returns ``{"context": …}`` — the host appends it to the
        API-bound copy of the user message only (agent/turn_context.py), so the
        tag never reaches SQLite.
      * ``transform_llm_output`` strips it before the assistant row is first
        persisted (agent/turn_finalizer.py, #44239), so what the user sees is
        what the next turn replays. Registered with ``hold_stream=True`` when the
        feature is on — otherwise the tag streams to the user ahead of the
        rewrite — and without it on Hermes builds that predate the kwarg.

    Opt-in: OFF unless ``plugins.entries.dynmem.settings.memcheck.enabled`` is
    true. On-by-default changed every reply and spent output tokens collecting
    routing evidence, which is not a default a memory plugin gets to choose.

    Registration is fail-open: a missing or broken memcheck module must leave
    the format guard — the reason this plugin exists — fully working.
    """
    try:
        try:
            from . import memcheck_hooks  # loaded as hermes_plugins.<slug>.*
        except ImportError:
            import sys as _sys
            _here = str(Path(__file__).resolve().parent)
            if _here not in _sys.path:
                _sys.path.insert(0, _here)
            import memcheck_hooks  # type: ignore[no-redef]

        get_config = getattr(ctx, "get_config", None)
        enabled = bool(get_config("memcheck.enabled", False)) if callable(get_config) else False
        memcheck_hooks.configure(enabled)

        ctx.register_hook("pre_llm_call", memcheck_hooks.pre_llm_call)
        # hold_stream only when on: holding every reply's stream for a disabled
        # monitor would cost streaming for nothing.
        if enabled:
            try:
                ctx.register_hook("transform_llm_output", memcheck_hooks.transform_llm_output,
                                  hold_stream=True)
            except TypeError:  # Hermes build predates the kwarg
                ctx.register_hook("transform_llm_output", memcheck_hooks.transform_llm_output)
        else:
            ctx.register_hook("transform_llm_output", memcheck_hooks.transform_llm_output)
        _logger.info("[dynmem] memcheck hooks registered (enabled=%s, hold_stream=%s)",
                     enabled, enabled)
    except Exception as exc:  # pragma: no cover - environment dependent
        _logger.warning("[dynmem] memcheck hooks NOT registered: %s", exc)


def handle_tool_execution_middleware(**kwargs):
    """tool_execution middleware entry point (added 2026-09-15).

    Kwargs (per hermes_cli.middleware:run_tool_execution_middleware contract):
      - tool_name (str): the tool name (e.g. "memory")
      - args (dict): the args dict passed to the tool
      - next_call (callable): invoke the actual tool. Single-use per frame.
      - original_args (dict): the unmodified args before any middleware rewrite
      - session_id, task_id, tool_call_id, turn_id, api_request_id: ids

    Returns: whatever the tool would have returned, OR a JSON error dict
    to short-circuit the call. To BLOCK: return a JSON-encoded error
    WITHOUT calling next_call(args).
    """
    tool_name = kwargs.get("tool_name")
    if tool_name != "memory":
        # We only care about memory calls. Everything else: passthrough.
        next_call = kwargs.get("next_call")
        if callable(next_call):
            return next_call(kwargs.get("args") or {})
        return kwargs.get("args")

    # Build the same args structure that pre_tool_call would receive
    raw_args = kwargs.get("args") or {}
    # The memory tool expects: action, target, content, old_text, operations
    # Re-dispatch through handle_pre_tool_call to reuse the existing logic.
    decision = handle_pre_tool_call("memory", raw_args)

    if isinstance(decision, dict) and decision.get("action") == "block":
        msg = decision.get("message", "dynmem blocked this call")
        _logger.warning(
            "[dynmem] middleware BLOCKED memory(): %s",
            (raw_args.get("content", "") or "")[:80],
        )
        # Return a JSON error so the model sees a tool failure.
        # Use the same envelope model_tools.py produces for hook blocks.
        import json
        return json.dumps({"success": False, "error": msg}, ensure_ascii=False)

    # Passthrough — actually run the memory tool
    next_call = kwargs.get("next_call")
    if callable(next_call):
        result = next_call(raw_args)
        try:
            _act = (raw_args.get("action") or "").lower()
            _ops = raw_args.get("operations") or []
            did_add = _act == "add" or any(
                (o.get("action") or "add").lower() == "add"
                for o in _ops if isinstance(o, dict)
            )
            if did_add and '"success": false' not in str(result):
                _autoclean_template_lines()
                maybe_ensure_memory_path_header()
        except Exception:
            pass  # placeholder cleanup must never break a memory write
        return result
    return raw_args
