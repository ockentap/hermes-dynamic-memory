"""Tier-aware keyword gate for dynmem.

The documented rule is: keywords are unique within a tier and may repeat across
tiers (T1 = index lines, T2 = the neurons those lines point at, and so on).
The validator historically checked only within one table; the plugin checked
only MEMORY.md and one synapse at a time. This module supplies the missing
check: one keyword, one neuron, per tier.

Pure stdlib. Importable from the dynmem plugin and from a CLI.
"""
from __future__ import annotations

import re
from pathlib import Path

ROUTE_RE = re.compile(
    r"^(?P<kw>.+?)\s*(?:\u2192|->)\s*(?P<t>[A-Za-z0-9_.\-]+\.md)\s*$"
)
KEYWORD_LINE_RE = re.compile(r"^keywords\s*:\s*(?P<list>\S.*)$", re.IGNORECASE)
SELF = {"MEMORY.MD", "USER.MD", "ARCHIVED-MEMORIES.MD", "ARCHIVED-MEMORY.MD"}


def _route(line: str):
    """(keywords, target) for a route line, else None."""
    m = ROUTE_RE.match(line.strip())
    if not m:
        return None
    kws = [k for k in re.split(r"[,\s]+", m.group("kw").strip()) if k]
    if not kws:
        return None
    return kws, m.group("t")


def _header(text: str):
    """Keywords from a leading `keywords:` line, else None."""
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        m = KEYWORD_LINE_RE.match(s)
        return [k for k in re.split(r"[,\s]+", m.group("list")) if k] if m else None
    return None


def _body_lines(text: str) -> list[str]:
    return [l.strip() for l in text.splitlines()
            if l.strip() and not l.strip().startswith("#")]


def _is_router_text(text: str) -> bool:
    body = _body_lines(text)
    return bool(body) and all(_route(l) for l in body)


def _files(memdir: Path) -> set[str]:
    try:
        return {p.name for p in memdir.glob("*.md")}
    except OSError:
        return set()


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _memory_routes(memdir: Path):
    """MEMORY.md route lines, excluding the structural template."""
    out = []
    for line in _read(memdir / "MEMORY.md").splitlines():
        parts = _route(line)
        if not parts:
            continue
        kws, target = parts
        if target == "file.md" or line.strip().startswith("keyword,keyword"):
            continue
        out.append((kws, target))
    return out


def _tables(memdir: Path):
    """name -> (tier, keywords, targets) for MEMORY.md and every router file.

    A table is a file whose non-comment lines are all route lines. Engram
    `keywords:` headers are not tables; they are collected separately.
    """
    files = _files(memdir)
    routers: dict[str, list[tuple[list[str], str]]] = {}
    for name in sorted(files):
        if name.upper() in SELF:
            continue
        text = _read(memdir / name)
        if _is_router_text(text):
            routes = [p for l in _body_lines(text) if (p := _route(l)) is not None]
            routers[name] = [(k, t) for k, t in routes if t in files]

    edges = {name: {t for _k, t in routes} for name, routes in routers.items()}
    roots = {t for _k, t in _memory_routes(memdir) if t in files}
    depth: dict[str, int] = {r: 1 for r in roots}
    changed = True
    while changed:
        changed = False
        for src, targets in edges.items():
            if src not in depth:
                continue
            d = depth[src] + 1
            for t in targets:
                if t not in depth or d < depth[t]:
                    depth[t] = d
                    changed = True

    tables: dict[str, tuple[int, dict[str, set[str]], set[str]]] = {}
    # T1 is the index itself.
    idx_kw: dict[str, set[str]] = {}
    for kws, target in _memory_routes(memdir):
        for kw in kws:
            idx_kw.setdefault(kw, set()).add(target)
    if idx_kw:
        tables["MEMORY.md"] = (1, idx_kw, {t for _k, t in _memory_routes(memdir)})

    for name, routes in routers.items():
        if name not in depth:
            continue
        tier = depth[name] + 1
        kwmap: dict[str, set[str]] = {}
        targets: set[str] = set()
        for kws, target in routes:
            targets.add(target)
            for kw in kws:
                kwmap.setdefault(kw, set()).add(target)
        tables[name] = (tier, kwmap, targets)
    return tables, depth, routers, files


def _file_tier(name: str, tables, depth, routers, files) -> int | None:
    """The tier a neuron's own keyword line belongs to (T2 for an indexed file)."""
    if name in depth:
        return depth[name] + 1
    # A new file that is already pointed at by an existing table: infer from parent.
    for _table, (tier, _kw, targets) in tables.items():
        if name in targets:
            return tier + 1
    return None


def _by_tier(tables):
    """tier -> keyword -> set of owners (table names)."""
    out: dict[int, dict[str, set[str]]] = {}
    for name, (tier, kwmap, _targets) in tables.items():
        for kw in kwmap:
            out.setdefault(tier, {}).setdefault(kw, set()).add(name)
    return out


def collisions(memdir: str | Path):
    """All same-tier keyword collisions, as dicts.

    Two kinds:
      - tier: one keyword on two different neurons in the same tier
      - table: one keyword routing to two children inside one table
    """
    memdir = Path(memdir)
    tables, depth, routers, files = _tables(memdir)
    by_tier = _by_tier(tables)
    out = []
    for tier, kwmap in sorted(by_tier.items()):
        for kw, owners in sorted(kwmap.items()):
            if len(owners) > 1:
                out.append({"kind": "tier", "tier": tier, "keyword": kw,
                            "owners": sorted(owners)})
    for name, (tier, kwmap, _targets) in sorted(tables.items()):
        for kw, targets in sorted(kwmap.items()):
            if len(targets) > 1:
                out.append({"kind": "table", "tier": tier, "keyword": kw,
                            "table": name, "targets": sorted(targets)})
    return out


def _existing_keyword_owner(memdir: Path, keyword: str, tier: int,
                            skip: str | None = None) -> str | None:
    tables, _depth, _routers, _file_set = _tables(memdir)
    for name, (t, kwmap, _targets) in tables.items():
        if t == tier and name != skip and keyword in kwmap:
            return name
    # Engram keyword headers at the same tier count too.
    for name, (t, _kwmap, _targets) in tables.items():
        if t != tier or name == skip:
            continue
        text = _read(memdir / name)
        hdr = _header(text)
        if hdr and keyword in hdr:
            return name
    for name in _files(memdir):
        if name.upper() in SELF or name in tables or name == skip:
            continue
        t = _file_tier(name, tables, _depth, _routers, _file_set)
        if t != tier:
            continue
        hdr = _header(_read(memdir / name))
        if hdr and keyword in hdr:
            return name
    return None


def check_index_line(memdir: str | Path, content: str,
                     exclude_line: str | None = None,
                     pending_lines: tuple[str, ...] | list[str] = ()) -> str | None:
    """Block a duplicate keyword or duplicate target in MEMORY.md (T1)."""
    memdir = Path(memdir)
    parts = _route(content)
    if not parts:
        return None
    kws, target = parts
    if not (memdir / target).exists():
        return (f"[dynmem] target {target!r} does not exist in {memdir}. "
                "Write the topic file first, then add its index line.")

    existing = {}
    targets = {}
    skip = exclude_line.strip() if exclude_line else None
    lines = [l.strip() for l in _read(memdir / "MEMORY.md").splitlines()]
    lines += [l.strip() for l in pending_lines]
    for line in lines:
        if skip is not None and line == skip:
            continue
        p = _route(line)
        if not p:
            continue
        _k, t = p
        if t == "file.md":
            continue
        targets.setdefault(t, line)
        for kw in _k:
            existing.setdefault(kw, t)
    if target in targets:
        return (f"[dynmem] {target} already has an index line:\n  {targets[target]}\n"
                "One line per topic file. Edit that line instead of adding a second route.")
    for kw in kws:
        if kw in existing and existing[kw] != target:
            return (f"[dynmem] keyword {kw!r} already routes to {existing[kw]!r} at tier 1. "
                    "Keywords are unique per tier: pick a free word or move the memory "
                    "under the neuron that already owns it.")
    return None


def _own_keywords(text: str) -> set[str]:
    """Keywords already present on this neuron's own line(s)."""
    if not text:
        return set()
    body = _body_lines(text)
    if body and all(_route(l) for l in body):
        out = set()
        for line in body:
            parts = _route(line)
            if parts:
                out.update(parts[0])
        return out
    hdr = _header(text)
    return set(hdr or ())


def check_store_write(memdir: str | Path, path: str | Path, text: str) -> str | None:
    """Block a synapse/engram write whose keywords collide at its tier.

    MEMORY.md is handled by check_index_line; this covers T2 and below.
    A new file with no parent yet cannot be placed in a tier, so it passes;
    once linked, the next write is checked.

    Existing keywords on the same file are grandfathered: a rewrite is blocked
    only when it introduces a word that another neuron already owns at this
    tier. That lets an operator clean a store without the gate refusing every
    edit to a table that still carries a legacy collision.
    """
    memdir = Path(memdir)
    path = Path(path)
    if path.parent.resolve() != memdir.resolve() or path.suffix != ".md":
        return None
    name = path.name
    if name.upper() in SELF:
        return None

    tables, depth, routers, files = _tables(memdir)
    tier = _file_tier(name, tables, depth, routers, files)
    if tier is None:
        return None

    old_kws = _own_keywords(_read(path))
    body = _body_lines(text)
    if body and all(_route(l) for l in body):
        for line in body:
            parts = _route(line)
            if not parts:
                continue
            kws, _target = parts
            for kw in kws:
                if kw in old_kws:
                    continue
                owner = _existing_keyword_owner(memdir, kw, tier, skip=name)
                if owner:
                    return (f"[dynmem] keyword {kw!r} already belongs to {owner} at tier "
                            f"{tier}. Keywords are unique per tier: rename this word or "
                            "route the memory through the neuron that owns it.")
        return None

    hdr = _header(text)
    if hdr:
        for kw in hdr:
            if kw in old_kws:
                continue
            owner = _existing_keyword_owner(memdir, kw, tier, skip=name)
            if owner:
                return (f"[dynmem] keyword {kw!r} already belongs to {owner} at tier "
                        f"{tier}. Keywords are unique per tier: rename this word or "
                        "move the memory under the neuron that owns it.")
    return None


def format_collisions(items) -> str:
    lines = []
    for c in items:
        if c["kind"] == "tier":
            lines.append(f"tier {c['tier']}: {c['keyword']!r} -> "
                         + ", ".join(c["owners"]))
        else:
            lines.append(f"table {c['table']} (tier {c['tier']}): {c['keyword']!r} -> "
                         + ", ".join(c["targets"]))
    return "\n".join(lines)
