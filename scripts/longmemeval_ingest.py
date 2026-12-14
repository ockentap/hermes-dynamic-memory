#!/usr/bin/env python3
# Copyright 2026 ockentap
# SPDX-License-Identifier: Apache-2.0
# Part of hermes-dynamic-memory — https://github.com/ockentap/hermes-dynamic-memory
"""Compile a LongMemEval instance into a dynmem-valid store (Mode A0).

One isolated store per question instance:
  MEMORY.md          — index: one route line per hub, one per engram-level file
  hub-<qid>.md       — synapse: `when` edges to that instance's dated engrams
  s-<session_id>.md  — engram: dated transcript (the evidence, verbatim)

Keyword policy (A0, deterministic, $0): extracted from each session's own
transcript BEFORE any question is seen — proper nouns (capitalised spans),
numbers/dates, and the most discriminative content words (IDF against the
instance's other sessions, stopword-filtered). Identical procedure for filler
and evidence sessions: no gold leakage. Mode A1 (LLM-curated keywords) is a
separate flag once A0 mechanics are proven.

Usage:
  python3 longmemeval_ingest.py --data benchmarks/longmemeval/data/longmemeval_s_cleaned.json \
      --out benchmarks/longmemeval/stores --limit 5
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path

STOP = set("""
the be to of and a in that it was for on are as with his they i at be this have from or one had by
words but not what all were we when your can said there use an each which she do how their if will
up other about out many then them these so some her would make like him into time has look two more
write go see number no way could people my than first water been call who oil its now find long down
day did get come made may part is was are were been being have has had do does did will would shall
should can could may might must ought i'm you're he's she's it's we're they're i've we'll you'd she'll
he'll isn't aren't wasn't weren't hasn't hadn't doesn't don't didn't won't wouldn't shan't shouldn't
can't cannot couldn't mustn't let's that's who's what's here's there's when's where's why's how's
a an the and or but if while with of at by for in on to from up down out over under again further then once
here there when where why how all any both each few more most other some such no nor not only own same
so than too very can will just don should now i me my we our you your he him his she her it its they them their
this that these those am is are was were be been being have has had having do does did doing would should
could ought im youre hes shes its were theyre ive weve youve theyve id youll hell shell wed youd
user assistant hello hi thanks thank please sorry yes yeah okay ok sure right well really just like
know think got get one two also use used using way thing things want wanted need needs make made
""".split())

WORD = re.compile(r"[A-Za-z][A-Za-z0-9'\-]{2,}")
NUM = re.compile(r"\b\d{1,4}([\-/]\d{1,2}){0,2}\b|\$\d[\d,]*\.?\d*|\d+\.?\d*%")
PROPER = re.compile(r"(?<![.!?]\s)(?:[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})")


def session_text(session) -> str:
    parts = []
    for turn in session:
        role = turn.get("role", "?")
        parts.append(f"{role}: {turn.get('content', '')}")
    return "\n".join(parts)


def keywords_for(texts: list[str], idx: int, k: int = 14) -> list[str]:
    """Discriminative keywords for texts[idx], IDF against the other sessions."""
    mine = texts[idx]
    words = [w.lower() for w in WORD.findall(mine)]
    tf = Counter(w for w in words if w not in STOP and len(w) > 2)
    df: dict[str, int] = {}
    for j, t in enumerate(texts):
        if j == idx:
            continue
        for w in set(x.lower() for x in WORD.findall(t)):
            if w not in STOP:
                df[w] = df.get(w, 0) + 1
    n = max(1, len(texts) - 1)
    scored = []
    for w, c in tf.items():
        idf = math.log(1 + n / (1 + df.get(w, 0)))
        scored.append((c * idf, w))
    scored.sort(reverse=True)
    kws = [w for _, w in scored[:k]]
    # Proper nouns and numbers/dates from the transcript itself (high-signal
    # identifiers; these are what a curator would keep).
    for m in PROPER.findall(mine):
        tok = m.lower().replace(" ", "-")
        if tok not in STOP and tok not in kws:
            kws.append(tok)
    for m in NUM.findall(mine)[:6]:
        tok = m.replace("/", "-").replace(",", "")
        if tok not in kws:
            kws.append(tok)
    out, seen = [], set()
    for w in kws:
        w = re.sub(r"[^a-z0-9\-]", "", w.lower())
        if w and w not in seen and w not in STOP:
            seen.add(w)
            out.append(w)
    return out[:20] if len(out) >= 5 else (out + ["session", "chat", "history", "log", "record"])[:5]


def build_instance(inst: dict, out_root: Path) -> Path:
    qid = inst["question_id"]
    store = out_root / qid
    store.mkdir(parents=True, exist_ok=True)
    sessions = inst["haystack_sessions"]
    sids = inst["haystack_session_ids"]
    dates = inst["haystack_dates"]
    texts = [session_text(s) for s in sessions]

    hub_name = f"hub-{qid}.md"
    engram_names = []
    index_lines = []
    hub_routes = []

    for i, (sid, date) in enumerate(zip(sids, dates)):
        name = f"s-{sid}.md"
        engram_names.append(name)
        body = f"# Session {date}\nPart of: {hub_name}.\n\n{date}: {texts[i]}\n"
        (store / name).write_text(body, encoding="utf-8")
        kws = " ".join(keywords_for(texts, i))
        index_lines.append(f"{kws} → {name}")
        hub_routes.append(f"{kws} → {name}")

    hub_body = (
        f"# Hub {qid}\n"
        f"Part of: MEMORY.md.\n\n"
        + "\n".join(hub_routes)
        + "\n"
    )
    (store / hub_name).write_text(hub_body, encoding="utf-8")

    hub_kws = " ".join(keywords_for(texts, 0, k=8)) if texts else "hub sessions chat history"
    index_lines.append(f"{hub_kws} → {hub_name}")

    header = (
        "# Dynamic Memory Index — dynmem\n"
        "# All memories are located in: .\n"
        "# Keywords map to a topic file here; read that file on a match.\n"
    )
    (store / "MEMORY.md").write_text(header + "\n".join(index_lines) + "\n", encoding="utf-8")
    return store


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit", type=int, default=0, help="0 = all instances")
    ap.add_argument("--ids", default="", help="comma-separated question_ids to build (overrides --limit)")
    args = ap.parse_args()

    data = json.loads(Path(args.data).read_text(encoding="utf-8"))
    if args.ids:
        want = set(args.ids.split(","))
        data = [d for d in data if d["question_id"] in want]
    elif args.limit:
        data = data[: args.limit]

    out_root = Path(args.out)
    out_root.mkdir(parents=True, exist_ok=True)
    built = 0
    for inst in data:
        build_instance(inst, out_root)
        built += 1
        if built % 50 == 0:
            print(f"built {built}/{len(data)}", flush=True)
    print(f"done: {built} stores in {out_root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
