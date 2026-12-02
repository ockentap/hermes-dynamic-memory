# Dynamic Memory Format — Quick Reference

**Authoritative as of 2026-11-08.** The store is a routing tree: the index and every
neuron are keyword tables, engrams hold the text. Earlier revisions described a separate
`memory-index.md` or a `keywords:` header inside every topic file; neither exists.

## The architecture

| File | Role | Format |
|---|---|---|
| `~/.hermes/memories/MEMORY.md` | Root routing table, injected at session start | header prose, then `kw kw → child.md` lines |
| `~/.hermes/memories/<neuron>.md` | Router: routes to its children | route lines only — no title, no prose |
| `~/.hermes/memories/<engram>.md` | The memory itself | free-form markdown, no keyword line |
| `~/.hermes/memories/USER.md` | Identity facts only | prose, 1,375-char cap |

**`~/.hermes/memory-index.md` DOES NOT EXIST.** `MEMORY.md` **is** the index.

## Route line format

```
keyword keyword keyword → child.md
```

- **Space-delimited.** Commas are no longer a delimiter anywhere in the store.
- Target is a **bare filename** in the same directory (`foo.md`), never a path prefix.
- **Unicode `→` only**, single space either side. ASCII `->` is rejected.
- 5–20 keywords per line; the **first five are the optimizer's locked block** (by position).
- Keywords are **unique inside one table** (the index is one table, each neuron starts
  another) and may repeat in a different table.
- One line per child; a keyword that points at two children in the same table is a collision.

**The template line is the one comma-form line left:** `keyword,keyword,keyword → file.md`
marks the end of the header. It is a placeholder, not an entry — never rewrite or remove it.

## Router vs engram

- A **router** is a file whose non-comment lines are all route lines. Nothing else is
  allowed in it: no title, no intro, no `## Related memories`. The validator treats a file as
  a router when at least half its body lines are route lines.
- An **engram** carries content and **no keyword line**. Its identity is the route line in its
  parent's table. It may open with `Part of: <parent>.md`.
- A retired `keywords: …` first line validates as content, not as a router. Do not write it.

## MEMORY.md header

Short, fixed, and the only prose permitted in the file: what the file is, the search order on
one line, the MCP sentence, the marker legend, one purpose line per dynmem document, then the
template line last. Nothing else before the first route line.

## Violation gallery

### 1. Prose entry (the #1 failure mode)

```
# WRONG
Bosnian,CVE: User is native Bosnian speaker — detects AI Bosnian immediately.
```
```
# RIGHT — one route line; the prose goes in the engram
bosnian bcs draft human review almina translate → bosnian-preference.md
```

Content with no arrow must look like keywords; prose scores below the comma/word ratio the
hook still uses as a fallback. A line shaped like a route line is judged structurally instead.

### 2. Commas as the delimiter (retired)

```
# WRONG — refused by the hook
picker,model,hidden,gemma,ai-studio → hermes-model-picker-hidden.md
# RIGHT
picker model hidden gemma ai-studio → hermes-model-picker-hidden.md
```

### 3. `§` markers

Not content. They are the stock store's entry join, and since 2026-12-01 the store
splits and writes this index newline-delimited, so a correct file has none. Never
add them back; a bare `§` line in an old file is ignored, not an error.

### 4. No arrow

```
# WRONG — routes nowhere
deepseek offpeak swap cron 16-30 00-30 utc gemini fallback
# RIGHT
deepseek off-peak peak hours window utc weekday pricing cron → deepseek-offpeak-swap.md
```

### 5. `memories/` prefix or absolute path in the target

```
# WRONG
memory rules denylist → memories/memory-rules-and-quirks.md
# RIGHT
memory rules pruning denylist quirks → memory-rules-and-quirks.md
```

### 6. Parenthetical explanation inline

```
# WRONG
deepseek off-peak peak → deepseek-offpeak-swap.md (CORRECTED: peak = 01:00-04:00)
# RIGHT — put the correction inside the engram
```

### 7. Duplicate target / phantom target / orphan file

One line per file; every target must exist; every file must be reachable from the index,
directly or through a route. The validator reports `ORPHAN (target … not in memdir)`,
`ANTI-ORPHAN`, and `SHARED ENGRAM` (a warning — two neurons may legitimately share one).

### 8. Prose inside a neuron

```
# WRONG — a neuron is a router, not a note
status working fine as of yesterday
# RIGHT — move the sentence to an engram and keep a route line
openwrt relay router wwan arbiter relayd → openwrt-relay-router.md
```

### 9. Glued slash words

`pkill/setsid/base64/scp-sftp` is four keywords, not one. A slash survives only in a real
path (`etc/init.d/tailscale`, `home/ubuntu/.ssh/pi_backup`, `hermes/scripts/x.sh`).

## Pre-write self-check

1. Is this line `kw kw kw → bare-filename.md` — spaces, no commas, Unicode arrow?
2. 5–20 keywords, none repeated in this same table?
3. Does the target exist? Write the child first, then link it.
4. If this is a neuron, is every line a route line and nothing else?
5. If this is an engram, did you avoid adding a `keywords:` line?

## Post-write verification

```bash
python3 ~/.hermes/skills/memory-integrity-checker/scripts/check_memory.py
python3 <repo>/scripts/verify_index.py <memories>/MEMORY.md --memdir <memories> --tree --keywords
```

Expect `tree: … tier N/5`, `0 collisions`, `N lines OK, 0 bad, 0 orphaned`.

## Writing a new memory, end to end

```
# 1. Detail goes in an engram
write_file <memories>/new-topic.md "# New topic\n<verbose>"
# 2. One route line added by the optimizer/applier where the topic belongs
#    (index, or a neuron's table):  kw kw kw → new-topic.md
# 3. Verify with the two commands above
```

Writes to `MEMORY.md` go through the `memory` tool only — `write_file`/`patch`/`terminal`
are refused by the hook. Neuron and engram writes go through `write_file`, where the hook
validates any file that is (or becomes) a routing table.
