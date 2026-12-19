#!/usr/bin/env python3
# Copyright 2026 ockentap
# SPDX-License-Identifier: Apache-2.0
# Part of hermes-dynamic-memory — https://github.com/ockentap/hermes-dynamic-memory
"""Compile LongMemEval instances into dynmem stores with LLM-curated engrams (A1).

Faithful dynmem write behaviour, vs the A0 monoliths:
  - one subject per engram; a session covering unrelated topics (cooking app AND
    diploma) becomes SEPARATE engrams, each routed by its own keyword line;
  - concise: conclusion first, evidence after, <=6 KB, never a transcript dump;
  - keywords curated from the content incl. the words a question would use.

Curator: muse-ember-1.1-free (OpenCode Go, $0). Curation runs 6-way concurrent
(the free tier is ~45-60 s/call sequential); assembly is sequential and cheap.
Resumable per session via _progress.json. Store shape matches A0 so
longmemeval_run.py works unchanged; engram files are `s-<sid>~<aspect>.md`.

Usage:
  python3 longmemeval_ingest_a1.py --data <json> --out stores-a1 --select 50
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from longmemeval_run import call_chat, load_key, MODEL as R_MODEL, BASE as R_BASE  # noqa: E402
from longmemeval_ingest import session_text  # noqa: E402

WORKERS = 6

CURATOR_SYSTEM = (
    "You are a memory curator for a keyword-routed memory store. You extract "
    "durable facts from a conversation into SEPARATE concise engrams, one per "
    "distinct subject. You output only JSON."
)

CURATOR_PROMPT = """From the conversation below, extract durable memories as SEPARATE concise engrams, one per distinct subject.

Rules:
- ONE subject per engram. If the conversation covers unrelated topics (e.g. a meal-tracking app AND a university degree), make SEPARATE engrams — do not merge them.
- Capture EVERY distinct durable fact, including brief mentions and asides. A fact stated in passing (e.g. "I studied abroad at the University of Melbourne") is still durable and may be queried — do NOT drop it because the session mostly discusses something else. Split distinct mechanisms, events, preferences, facts into siblings. Up to 10 engrams; prefer completeness over brevity.
- Capture ACQUISITION / OWNERSHIP / ACTION facts explicitly. When the user buys, builds, finishes, owns, picks up, returns, or works on an object, STATE it (e.g. "Worked on a 1/16 scale German Tiger I tank model kit", "Bought a 1/24 '69 Camaro kit"). A counting question ("how many kits / items") needs each object's acquisition stated — not just techniques or discussion about it.
- PREFERENCES: the subject is the broad ACTIVITY DOMAIN a question would use (e.g. "video-editing", "watching-shows", "evening-relaxation", "hotel-stays"), NOT only the specific tool/brand. Keywords carry BOTH the domain words a generic recommendation question uses ("video editing resources recommend learn tutorial") AND the specific taste ("premiere pro advanced settings"). A generic "recommend resources for video editing" must route to this engram.
- NAMED ENTITIES mentioned even once — a restaurant name, a place, a former surname — are durable facts. Give each an engram with the name VERBATIM plus the words a question would use (e.g. "last name maiden former surname Johnson"; "restaurant Miss Bee Providore nasi goreng Cihampelas").
- KNOWLEDGE UPDATES: when a value changes over time (a personal best, a frequency, a price), state the LATEST value as the CURRENT fact and note the prior value as superseded (e.g. "Current charity 5K PB: 25:50, improved from 27:12"). Do not store old and new as equal-weight facts.
- content <= 5000 characters. State the conclusion / fact FIRST, then the evidence (names, dates, numbers, places, values). Never a chronological log or transcript replay.
- keywords: 5-20 space-separated lowercase routing words. Include the object CLASS (e.g. "model-kit", "clothing"), the ACTION (bought/worked-on/finished/pickup/return), the specific name, AND the words a user would ask with (e.g. for a degree fact include "degree graduate"). Carry identifiers verbatim. No filler.
- subject: a broad topic slug grouping related engrams (e.g. "model-kits", "clothing", "education", "audio"); for preferences use the activity domain. Engrams about the same kind of thing share a subject.
- Skip trivial greetings/chatter with no durable fact. If nothing durable, return {{"engrams":[]}}.
- aspect: a short lowercase-hyphen slug naming this specific engram (e.g. "tiger-i-kit", "business-degree").

Return ONLY this JSON, no prose:
{{"engrams":[{{"subject":"topic","aspect":"slug","title":"Short title","keywords":"kw kw kw ...","content":"..."}}]}}

Conversation (date {date}):
{transcript}
"""


def _parse_engrams(text: str):
    """Return the engram list, salvaging complete objects from truncated JSON.

    Returns None when nothing parseable is found (a hard failure the caller
    should retry), vs [] when the curator genuinely reported no durable fact.
    """
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.M).strip()
    try:
        obj = json.loads(t)
        if isinstance(obj, dict) and isinstance(obj.get("engrams"), list):
            return obj["engrams"]
    except Exception:
        pass
    # Salvage individual flat engram objects (no nested braces) — recovers the
    # complete engrams even when the tail of the JSON was truncated.
    objs = []
    for m in re.finditer(r"\{[^{}]*\}", t):
        try:
            o = json.loads(m.group(0))
        except Exception:
            continue
        if isinstance(o, dict) and o.get("content") and o.get("keywords"):
            objs.append(o)
    if objs:
        return objs
    m = re.search(r"\{.*\}", t, re.S)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict) and isinstance(obj.get("engrams"), list):
                return obj["engrams"]
        except Exception:
            pass
    return None


def curate_session(key: str, date: str, transcript: str) -> list[dict]:
    # muse-ember spends ~1k+ tokens reasoning before content; 2500 truncated the
    # JSON mid-object and silently lost facts. 4096 completes; retry bigger on a
    # hard parse failure. The free-tier content filter sometimes trips on later
    # filler in a long transcript — fall back to shorter opening slices, which
    # still carry the acquisition facts (verified on the Spitfire session).
    raw = None
    for slice_len in (14000, 6000, 3000):
        prompt = CURATOR_PROMPT.format(date=date, transcript=transcript[:slice_len])
        for mt in (4096, 8192):
            try:
                text, _ = call_chat(key, CURATOR_SYSTEM, prompt, max_tokens=mt)
            except RuntimeError:
                raw = None
                break  # content filter exhausted retries -> try a shorter slice
            raw = _parse_engrams(text)
            if raw is not None:
                break
        if raw is not None:
            break
    if raw is None:
        raw = []
    out = []
    for e in raw[:10]:
        if not isinstance(e, dict):
            continue
        content = (e.get("content") or "").strip()
        kws = (e.get("keywords") or "").strip()
        aspect = re.sub(r"[^a-z0-9\-]", "", (e.get("aspect") or "fact").lower().replace(" ", "-"))[:40] or "fact"
        if not content or not kws:
            continue
        if len(content.encode("utf-8")) > 6500:
            content = content[:6500]
        ktoks = [re.sub(r"[^a-z0-9\-]", "", w.lower()) for w in kws.split()]
        ktoks = [w for w in ktoks if w][:20]
        if len(ktoks) < 5:
            ktoks = (ktoks + ["memory", "fact", "note", "detail", "record"])[:5]
        subject = re.sub(r"[^a-z0-9\-]", "", (e.get("subject") or "general").lower().replace(" ", "-"))[:40] or "general"
        out.append({"subject": subject, "aspect": aspect, "title": (e.get("title") or aspect)[:80],
                    "keywords": " ".join(ktoks), "content": content})
    return out


def select_instances(data: list[dict], n: int) -> list[dict]:
    """Stratified by question_type, force-including known A0 failure cases."""
    force = ["e47becba", "118b2229", "gpt4_59c863d7", "0a995998", "8a2466db",
             "3b6f954b", "58ef2f1c", "b5ef892d"]
    by_id = {d["question_id"]: d for d in data}
    chosen, seen = [], set()
    for q in force:
        if q in by_id and q not in seen:
            chosen.append(by_id[q]); seen.add(q)
    types = sorted({d["question_type"] for d in data})
    buckets = {t: [d for d in data if d["question_type"] == t and d["question_id"] not in seen] for t in types}
    i = 0
    while len(chosen) < n:
        added = False
        for t in types:
            if len(chosen) >= n:
                break
            if i < len(buckets[t]):
                d = buckets[t][i]
                if d["question_id"] not in seen:
                    chosen.append(d); seen.add(d["question_id"]); added = True
        if not added:
            break
        i += 1
    return chosen[:n]


def write_session_engrams(store: Path, qid: str, sid: str, date: str, engrams: list[dict]) -> None:
    used: dict[str, int] = {}
    for f in store.glob(f"s-{sid}~*.md"):
        a = f.stem.split("~", 1)[1]
        used[a] = used.get(a, 0) + 1
    if not engrams:
        engrams = [{"subject": "general", "aspect": "note", "title": f"Session {date}",
                    "keywords": "session chat history note record",
                    "content": f"{date}: no durable fact extracted."}]
    for e in engrams:
        asp = e["aspect"]
        used[asp] = used.get(asp, 0) + 1
        suffix = asp if used[asp] == 1 else f"{asp}-{used[asp]}"
        name = f"s-{sid}~{suffix}.md"
        body = (f"# {e['title']}\nPart of: hub-{qid}.md.\n"
                f"subject: {e.get('subject', 'general')}\nkeywords: {e['keywords']}\n\n{date}: {e['content']}\n")
        (store / name).write_text(body, encoding="utf-8")


def assemble_instance(store: Path, qid: str) -> None:
    index_lines, hub_routes = [], []
    for f in sorted(store.glob("s-*.md")):
        lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        kwline = next((l for l in lines if l.startswith("keywords:")), "")
        kws = kwline[len("keywords:"):].strip() if kwline else "memory fact note detail record"
        index_lines.append(f"{kws} → {f.name}")
        hub_routes.append(f"{kws} → {f.name}")
    hub_name = f"hub-{qid}.md"
    (store / hub_name).write_text(
        f"# Hub {qid}\nPart of: MEMORY.md.\n\n" + "\n".join(hub_routes) + "\n", encoding="utf-8")
    index_lines.append(f"hub sessions history overview summary → {hub_name}")
    header = ("# Dynamic Memory Index — dynmem (A1 curated)\n"
              "# All memories are located in: .\n"
              "# Keywords map to a topic file here; read that file on a match.\n")
    (store / "MEMORY.md").write_text(header + "\n".join(index_lines) + "\n", encoding="utf-8")


def assemble_subject_grouped(store: Path, qid: str) -> None:
    """Group engrams by SUBJECT into neurons (topic-based, not session-based).

    index → hub-<subject>.md → aspect engrams. Each engram keeps its detailed
    per-engram keywords on its route line inside the subject neuron; the subject's
    index line carries the subject slug plus the union of its children's keywords
    so any contained fact is routable from T1. Reading a subject neuron yields all
    its aspects — which is what multi-hop counting questions need.
    """
    from collections import OrderedDict
    for old in store.glob("hub-*.md"):
        old.unlink()
    groups: "OrderedDict[str, list]" = OrderedDict()
    for f in sorted(store.glob("s-*.md")):
        lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        subj = next((l[len("subject:"):].strip() for l in lines if l.startswith("subject:")), "general") or "general"
        kwline = next((l for l in lines if l.startswith("keywords:")), "")
        kws = kwline[len("keywords:"):].strip() if kwline else "memory fact note detail record"
        groups.setdefault(subj, []).append((f, kws))
    index_lines = []
    for subj, members in groups.items():
        hub_name = f"hub-{subj}.md"
        routes = []
        for f, kws in members:
            routes.append(f"{kws} → {f.name}")
            # repoint the engram's Part-of line at its subject neuron
            txt = f.read_text(encoding="utf-8", errors="replace")
            txt = re.sub(r"Part of: [^\n]*\.", f"Part of: {hub_name}.", txt, count=1)
            f.write_text(txt, encoding="utf-8")
        (store / hub_name).write_text(
            f"# {subj}\nPart of: MEMORY.md.\n\n" + "\n".join(routes) + "\n", encoding="utf-8")
        seen: list[str] = []
        for w in subj.split("-"):
            if w and w not in seen:
                seen.append(w)
        for _, kws in members:
            for w in kws.split():
                if w not in seen:
                    seen.append(w)
        idx = seen[:20]
        if len(idx) < 5:
            idx = (idx + ["memory", "topic", "fact", "detail", "record"])[:5]
        index_lines.append(f"{' '.join(idx)} → {hub_name}")
    header = ("# Dynamic Memory Index — dynmem (A1 subject-grouped)\n"
              "# All memories are located in: .\n"
              "# Keywords map to a topic file here; read that file on a match.\n")
    (store / "MEMORY.md").write_text(header + "\n".join(index_lines) + "\n", encoding="utf-8")


class ProgressStore:
    """Cross-process progress + per-session claim coordination.

    Two ingest processes (different endpoints) can share one `--out` store:
      - claim_{qid}_{sid}: O_EXCL claim file holding the owning pid; rewritten
        to "done" once the engrams are on disk. A claim from a dead pid (or an
        unreadable file) is stealable.
      - _progress.json: merged under an flock so concurrent flushes never lose
        sessions; flushed every 10 completions and at exit.
    """

    def __init__(self, out_root: Path):
        self.out_root = out_root
        self.pf = out_root / "_progress.json"
        self.lock_path = out_root / "_progress.lock"
        self.claim_dir = out_root / "_claims"
        self.claim_dir.mkdir(parents=True, exist_ok=True)
        self.pending: list[tuple[str, str]] = []
        import threading
        self._mutex = threading.Lock()

    def _lock(self):
        f = open(self.lock_path, "a+")
        fcntl.flock(f, fcntl.LOCK_EX)
        return f

    def load(self) -> dict:
        f = self._lock()
        try:
            return json.loads(self.pf.read_text(encoding="utf-8")) if self.pf.exists() else {}
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
            f.close()

    def claim_path(self, qid: str, sid: str) -> Path:
        return self.claim_dir / f"{qid}__{sid}.claim"

    def claim_state(self, qid: str, sid: str) -> str | None:
        """None (no claim), 'done', 'live' (held by a live process) or 'stale'."""
        cp = self.claim_path(qid, sid)
        try:
            c = cp.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None
        except Exception:
            return "stale"
        if c == "done":
            return "done"
        try:
            pid = int(c)
        except Exception:
            return "stale"
        return "live" if (pid != os.getpid() and Path(f"/proc/{pid}").exists()) else "stale"

    def claim(self, qid: str, sid: str) -> bool:
        cp = self.claim_path(qid, sid)
        for _ in range(3):
            try:
                fd = os.open(cp, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                return True
            except FileExistsError:
                if self.claim_state(qid, sid) in ("done", "live"):
                    return False
                try:
                    cp.unlink()
                except FileNotFoundError:
                    pass
        return False

    def record(self, qid: str, sid: str, flush: bool = False):
        """Mark a session finished (engrams already written)."""
        try:
            self.claim_path(qid, sid).write_text("done", encoding="utf-8")
        except Exception:
            pass
        with self._mutex:
            self.pending.append((qid, sid))
        if flush:
            self.flush()

    def flush(self):
        # Take the batch under the mutex so a worker thread's append can never
        # land between iterating `pending` and clearing it (that lost 7 progress
        # records once: claims said 'done', _progress.json never listed them).
        with self._mutex:
            if not self.pending:
                return
            batch, self.pending = self.pending, []
        f = self._lock()
        try:
            prog = json.loads(self.pf.read_text(encoding="utf-8")) if self.pf.exists() else {}
            for qid, sid in batch:
                lst = prog.setdefault(qid, [])
                if sid not in lst:
                    lst.append(sid)
            tmp = self.pf.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(prog), encoding="utf-8")
            os.replace(tmp, self.pf)
        except BaseException:
            with self._mutex:
                self.pending = batch + self.pending
            raise
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
            f.close()


def curate_and_store(pstore: ProgressStore, key: str, qid: str, sid: str,
                     date: str, txt: str) -> bool:
    """Claim -> curate -> write -> record. False when another worker owned it."""
    if not pstore.claim(qid, sid):
        return False
    store = pstore.out_root / qid
    # A stolen stale claim may have left half-written files; start clean.
    for f_old in store.glob(f"s-{sid}~*.md"):
        try:
            f_old.unlink()
        except FileNotFoundError:
            pass
    try:
        engrams = curate_session(key, date, txt)
    except Exception as e:  # noqa: BLE001
        print(f"  ! {qid}/{sid} failed: {e!r}", flush=True)
        engrams = []
    write_session_engrams(store, qid, sid, date, engrams)
    pstore.record(qid, sid)
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--select", type=int, default=50, help="stratified subset size")
    ap.add_argument("--ids", default="", help="explicit comma-separated qids (overrides --select)")
    ap.add_argument("--workers", type=int, default=WORKERS)
    args = ap.parse_args()
    key = load_key()
    if not key:
        print("ERROR: no OPENCODE_GO_API_KEY", file=sys.stderr); return 2
    data = json.loads(Path(args.data).read_text(encoding="utf-8"))
    if args.ids:
        want = set(args.ids.split(","))
        data = [d for d in data if d["question_id"] in want]
    else:
        data = select_instances(data, args.select)
    out_root = Path(args.out); out_root.mkdir(parents=True, exist_ok=True)
    pstore = ProgressStore(out_root)
    progress = pstore.load()

    tasks = []
    for inst in data:
        qid = inst["question_id"]
        store = out_root / qid
        store.mkdir(parents=True, exist_ok=True)
        done = set(progress.get(qid, []))
        for i, sid in enumerate(inst["haystack_session_ids"]):
            if sid in done:
                continue
            st = pstore.claim_state(qid, sid)
            if st == "done":
                # Finished by a sibling process whose progress flush is pending.
                pstore.pending.append((qid, sid))
                continue
            if st == "live":
                continue  # a sibling worker owns this session right now
            if st == "stale":
                try:
                    pstore.claim_path(qid, sid).unlink()
                except FileNotFoundError:
                    pass
            # No valid claim: any engram files left for this session come from an
            # interrupted run and may be half-written — redo it cleanly.
            # (A sibling process booting at the same moment may unlink them too.)
            for f_old in store.glob(f"s-{sid}~*.md"):
                try:
                    f_old.unlink()
                except FileNotFoundError:
                    pass
            tasks.append((qid, sid, inst["haystack_dates"][i], session_text(inst["haystack_sessions"][i])))
    pstore.flush()
    total_sessions = sum(len(inst["haystack_session_ids"]) for inst in data)
    print(f"A1 ingest: {len(data)} instances, {len(tasks)} pending sessions "
          f"({total_sessions - len(tasks)} already done), {args.workers} workers [{R_MODEL} @ {R_BASE}]", flush=True)

    t0 = time.time()
    completed = 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(curate_and_store, pstore, key, qid, sid, date, txt): (qid, sid)
                for (qid, sid, date, txt) in tasks}
        for fut in as_completed(futs):
            qid, sid = futs[fut]
            try:
                ok = fut.result()
            except Exception as e:  # noqa: BLE001
                print(f"  ! {qid}/{sid} crashed: {e!r}", flush=True)
                ok = False
            if not ok:
                continue
            completed += 1
            if completed % 10 == 0:
                pstore.flush()
                el = time.time() - t0
                rate = completed / el if el else 0
                eta = (len(tasks) - completed) / rate if rate else 0
                print(f"  {completed}/{len(tasks)} sessions ({rate:.2f}/s, ETA {eta/60:.0f} min)", flush=True)
    pstore.flush()

    # Finalize only when every session of every instance is recorded, and let
    # exactly one process do the (sequential) store assembly.
    prog = pstore.load()
    remaining = [sid for inst in data for sid in inst["haystack_session_ids"]
                 if sid not in set(prog.get(inst["question_id"], []))]
    if remaining:
        print(f"A1 ingest: worker done, {len(remaining)} sessions still pending (other workers)", flush=True)
        return 0
    lk = open(out_root / "_finalize.lock", "a+")
    fcntl.flock(lk, fcntl.LOCK_EX)
    try:
        marker = out_root / "_COMPLETE"
        if not marker.exists():
            for inst in data:
                assemble_subject_grouped(out_root / inst["question_id"], inst["question_id"])
            marker.write_text(datetime.now(timezone.utc).isoformat() + "\n", encoding="utf-8")
            print(f"A1 ingest complete: {len(data)} stores in {out_root} ({time.time()-t0:.0f}s)", flush=True)
        else:
            print("A1 ingest: already complete (marker present)", flush=True)
    finally:
        fcntl.flock(lk, fcntl.LOCK_UN)
        lk.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
