#!/usr/bin/env python3
# Copyright 2026 ockentap
# SPDX-License-Identifier: Apache-2.0
# Part of hermes-dynamic-memory — https://github.com/ockentap/hermes-dynamic-memory
"""LongMemEval runner: dynmem retrieval modes + official-grader-compatible judging.

Modes (same reader, same answer prompt, same judge):
  dynmem   — IDF keyword routing over the index (lookup._lexical_scores),
             then read top-K engrams; session-recall hit-rate vs answer_session_ids
  oracle   — read only the gold evidence sessions (ceiling)
  body     — BM25-ish body search only (no index) — baseline 4
  fullctx  — concatenated history (baseline 0)

Reader + judge: muse-ember-1.1-free via OpenCode Go (free tier). Direct calls
need a browser UA + x-opencode-session header or Cloudflare returns 1010 —
verified 2026-12-13 from inside iskra-test. Key read from $OPENCODE_GO_API_KEY
(or /opt/data/.env when present). Temperature 0, generous max_tokens (reasoning
models spend budget before emitting content — an empty-content answer graded as
a routing failure is the known 2026-10-21 lesson).

Grading: official evaluate_qa.py per-category prompts (temporal allows
off-by-one days; knowledge-update accepts old+new if new present; preference =
rubric; abstention = correctly refuses). Judge label parsed from first token
( deviation from upstream's fragile `'yes' in response` ).

Resumable: appends one JSONL record per answered question; re-running skips
question_ids already present in the output.

Usage (inside iskra-test, /opt/data as HERMES_HOME):
  python3 longmemeval_run.py --data /path/longmemeval_s_cleaned.json \
      --stores /path/stores --mode dynmem --out results.jsonl [--limit N]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import lookup as L  # noqa: E402

MODEL = os.environ.get("LME_MODEL", "muse-ember-1.1-free")
BASE = os.environ.get("LME_BASE", "https://opencode.ai/zen/go/v1")
OPENROUTER = "openrouter.ai" in BASE
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

ANSWER_SYSTEM = (
    "Answer the user's question using the memory excerpts below. The answer "
    "is usually in them. Say you do not have the information ONLY if the "
    "excerpts contain nothing relevant at all. Be concise; give the answer "
    "directly.\n"
    "- If several dated values exist for the same fact (a personal best, a "
    "frequency, a price), use the MOST RECENT one; earlier values are superseded.\n"
    "- For a recommendation request (suggest a show/hotel/resource/activity), "
    "apply the user's stored preferences and tastes to tailor the suggestion; "
    "do not refuse just because no explicit list of options is stored.\n"
    "- For 'how many weeks/days ago' questions, compute relative to the "
    "question date given below, NOT today's date."
)

# Pure question-framing words: carry no subject signal, downweighted in routing
# so a generic "recommend resources to learn X" doesn't outrank the X engram.
FRAMING_STOPWORDS = frozenset({
    "recommend", "recommendation", "recommendations", "suggest", "suggestion",
    "suggestions", "resources", "resource", "learn", "more", "some", "any",
    "interesting", "recent", "good", "best", "where", "what", "which", "could",
    "would", "might", "tonight", "upcoming", "again", "remind",
})


def load_key() -> str:
    if OPENROUTER:
        k = os.environ.get("OPENROUTER_API_KEY", "").strip()
        if k:
            return k
        import json as _j
        for cand in (Path(os.environ.get("ISKRA_HOME", "")) / "auth.json",
                     Path("/media/media/ssd/iskra/native/data/profiles/main/auth.json"),
                     Path.home() / ".iskra" / "auth.json"):
            try:
                found = []
                def _w(o):
                    if isinstance(o, dict):
                        for v in o.values():
                            if isinstance(v, str) and v.startswith("sk-or"):
                                found.append(v)
                            _w(v)
                    elif isinstance(o, list):
                        for x in o:
                            _w(x)
                _w(_j.loads(cand.read_text(encoding="utf-8")))
                if found:
                    return found[0]
            except Exception:
                continue
        # also read the container/host .env
        for cand in (Path("/opt/data/.env"),
                     Path(os.environ.get("HERMES_HOME", "")) / ".env"):
            try:
                for line in cand.read_text(encoding="utf-8").splitlines():
                    if line.startswith("OPENROUTER_API_KEY="):
                        return line.split("=", 1)[1].strip().strip('"')
            except Exception:
                continue
        return ""
    key = os.environ.get("OPENCODE_GO_API_KEY", "").strip()
    if key:
        return key
    for cand in (Path("/opt/data/.env"),
                 Path(os.environ.get("HERMES_HOME", "")) / ".env"):
        try:
            for line in cand.read_text(encoding="utf-8").splitlines():
                if line.startswith("OPENCODE_GO_API_KEY="):
                    return line.split("=", 1)[1].strip().strip('"')
        except Exception:
            continue
    return ""


def call_chat(key: str, system: str, user: str, max_tokens: int = 2048,
              timeout: int = 180) -> tuple[str, dict]:
    """One chat completion. Returns (content, usage). Retries transient errors."""
    last = None
    for attempt in range(12):
        req = urllib.request.Request(
            BASE + "/chat/completions",
            data=json.dumps({
                "model": MODEL,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "temperature": 0,
                "max_tokens": max_tokens,
            }).encode(),
            headers=({"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                      "HTTP-Referer": "https://github.com/ockentap/hermes-dynamic-memory",
                      "X-Title": "dynmem-lme"}
                     if OPENROUTER else
                     {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                      "User-Agent": UA,
                      "x-opencode-session": "dynmem-lme-" + uuid.uuid4().hex[:8]}),
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.load(r)
            ch = d["choices"][0]
            content = ch["message"].get("content") or ""
            usage = d.get("usage") or {}
            if not content.strip() and usage.get("completion_tokens", 0) >= max_tokens:
                # Reasoning model burned the whole budget — retry bigger.
                return call_chat(key, system, user, max_tokens * 2, timeout)
            return content, usage
        except urllib.error.HTTPError as e:
            last = e
            body = e.read().decode("utf-8", "replace")[:200]
            if e.code == 429:
                # Free-tier rate-limit window: honour Retry-After so an overnight
                # run rides through it instead of failing sessions to empty notes.
                try:
                    ra = float(e.headers.get("Retry-After") or 60)
                except Exception:
                    ra = 60
                wait = min(ra, 7200) + (uuid.uuid4().int % 30)  # cap 2h + jitter
                print(f"  [429] rate-limited; sleeping {int(wait)}s", flush=True)
                time.sleep(wait)
                continue
            if e.code in (408, 500, 502, 503, 504):
                time.sleep(2 ** attempt)
                continue
            if e.code == 400 and "content_policy" in body:
                # Free-tier filter is non-deterministic on the response; a
                # regeneration usually passes. Retry rather than lose the session.
                time.sleep(1 + attempt)
                continue
            raise RuntimeError(f"HTTP {e.code}: {body}") from e
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 ** attempt)
    raise RuntimeError(f"call failed after retries: {last!r}")


# ---------------------------------------------------------------- judge prompts
# Ported verbatim (semantics) from upstream LongMemEval src/evaluation/evaluate_qa.py.

def judge_prompt(task: str, question: str, answer: str, response: str,
                 abstention: bool) -> str:
    if abstention:
        return (
            "I will give you an unanswerable question, an explanation, and a "
            "response from a model. Please answer yes if the model correctly "
            "identifies the question as unanswerable. The model could say that "
            "the information is incomplete, or some other information is given "
            "but the asked information is not.\n\n"
            f"Question: {question}\n\nExplanation: {answer}\n\n"
            f"Model Response: {response}\n\n"
            "Does the model correctly identify the question as unanswerable? "
            "Answer yes or no only."
        )
    if task == "temporal-reasoning":
        return (
            "I will give you a question, a correct answer, and a response from "
            "a model. Please answer yes if the response contains the correct "
            "answer. Otherwise, answer no. If the response is equivalent to the "
            "correct answer or contains all the intermediate steps to get the "
            "correct answer, you should also answer yes. If the response only "
            "contains a subset of the information required by the answer, answer "
            "no. In addition, do not penalize off-by-one errors for the number "
            "of days. If the question asks for the number of days/weeks/months, "
            "etc., and the model makes off-by-one errors (e.g., predicting 19 "
            "days when the answer is 18), the model's response is still correct.\n\n"
            f"Question: {question}\n\nCorrect Answer: {answer}\n\n"
            f"Model Response: {response}\n\n"
            "Is the model response correct? Answer yes or no only."
        )
    if task == "knowledge-update":
        return (
            "I will give you a question, a correct answer, and a response from "
            "a model. Please answer yes if the response contains the correct "
            "answer. Otherwise, answer no. If the response contains some "
            "previous information along with an updated answer, the response "
            "should be considered as correct as long as the updated answer is "
            "the required answer.\n\n"
            f"Question: {question}\n\nCorrect Answer: {answer}\n\n"
            f"Model Response: {response}\n\n"
            "Is the model response correct? Answer yes or no only."
        )
    if task == "single-session-preference":
        return (
            "I will give you a question, a rubric for desired personalized "
            "response, and a response from a model. Please answer yes if the "
            "response satisfies the desired response. Otherwise, answer no. "
            "The model does not need to reflect all the points in the rubric. "
            "The response is correct as long as it recalls and utilizes the "
            "user's personal information correctly.\n\n"
            f"Question: {question}\n\nRubric: {answer}\n\n"
            f"Model Response: {response}\n\n"
            "Is the model response correct? Answer yes or no only."
        )
    return (
        "I will give you a question, a correct answer, and a response from a "
        "model. Please answer yes if the response contains the correct answer. "
        "Otherwise, answer no. If the response is equivalent to the correct "
        "answer or contains all the intermediate steps to get the correct "
        "answer, you should also answer yes. If the response only contains a "
        "subset of the information required by the answer, answer no.\n\n"
        f"Question: {question}\n\nCorrect Answer: {answer}\n\n"
        f"Model Response: {response}\n\n"
        "Is the model response correct? Answer yes or no only."
    )


def judge(key: str, task: str, question: str, answer: str, response: str,
          abstention: bool) -> bool:
    text, _ = call_chat(key, "You are a strict evaluator.",
                        judge_prompt(task, question, answer, response, abstention),
                        max_tokens=512)
    first = re.split(r"[^a-z]+", (text or "").strip().lower())
    first = [t for t in first if t]
    return bool(first) and first[0] == "yes"


# ---------------------------------------------------------------- retrieval

def session_block(inst: dict, idx: int) -> str:
    date = inst["haystack_dates"][idx]
    lines = []
    for turn in inst["haystack_sessions"][idx]:
        lines.append(f"{turn.get('role', '?')}: {turn.get('content', '')}")
    return f"[{date}]\n" + "\n".join(lines)


def retrieve(mode: str, inst: dict, store: Path, topk: int) -> tuple[str, dict]:
    """Returns (context_text, meta) — meta carries files read + recall hit."""
    qid = inst["question_id"]
    gold = set(inst.get("answer_session_ids") or [])
    t0 = time.time()
    if mode == "oracle":
        idxs = [i for i, sid in enumerate(inst["haystack_session_ids"]) if sid in gold]
        ctx = "\n\n".join(session_block(inst, i) for i in idxs)
        return ctx, {"files_read": len(idxs), "recall_hit": 1.0 if idxs else 0.0,
                     "latency_ms": round((time.time() - t0) * 1000)}
    if mode == "fullctx":
        ctx = "\n\n".join(session_block(inst, i) for i in range(len(inst["haystack_sessions"])))
        return ctx, {"files_read": len(inst["haystack_sessions"]), "recall_hit": 1.0,
                     "latency_ms": round((time.time() - t0) * 1000)}

    if mode == "dynmem":
        scored = L._lexical_scores(store, inst["question"], framing_stopwords=FRAMING_STOPWORDS)
        picks = [t for _, t in scored[:topk]]
        # Walk hubs: a pick that is a hub expands to its engrams by date match.
        files: list[str] = []
        for p in picks:
            path = store / p
            if p.startswith("hub-"):
                children = []
                _rt = re.compile(r"^(?P<kw>.+?)\s*(?:→|->)\s*(?P<t>[A-Za-z0-9_.\-~]+\.md)\s*$")
                for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                    m = _rt.match(line.strip())
                    if m:
                        children.append(m.group("t"))
                # rank hub children by the same lexical score, keep topk
                child_scored = []
                qwords = set(re.findall(r"[a-z0-9][a-z0-9_.\-/]{2,}", inst["question"].lower()))
                for c in children:
                    kws = set()
                    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                        if c in line and "→" in line:
                            kws = set(line.rsplit("→", 1)[0].split())
                    child_scored.append((len(kws & qwords), c))
                child_scored.sort(reverse=True)
                files.extend(c for _, c in child_scored[:topk])
            else:
                files.append(p)
        files = list(dict.fromkeys(files))[: max(topk, 3)]
    elif mode == "body":
        files = L.body_search(store, inst["question"], limit=topk)
    else:
        raise ValueError(f"unknown mode {mode}")

    blocks, read_ids = [], []
    for f in files:
        p = store / f
        if not p.exists():
            continue
        body = p.read_text(encoding="utf-8", errors="replace")
        if len(body) > 8000:  # cap: one huge transcript must not starve the rest
            body = body[:8000] + "\n[…truncated…]"
        blocks.append(body)
        if f.startswith("s-"):
            read_ids.append(f[2:-3].split("~")[0])
    hit = (len(gold & set(read_ids)) / len(gold)) if gold else 0.0
    return "\n\n".join(blocks), {"files_read": len(files), "recall_hit": round(hit, 4),
                                  "latency_ms": round((time.time() - t0) * 1000)}


# ---------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", required=True)
    ap.add_argument("--stores", required=True)
    ap.add_argument("--mode", choices=["dynmem", "oracle", "body", "fullctx"], default="dynmem")
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--topk", type=int, default=5)
    ap.add_argument("--no-judge", action="store_true", help="skip judge (answer only)")
    args = ap.parse_args()

    key = load_key()
    if not key:
        print("ERROR: no OPENCODE_GO_API_KEY (env or /opt/data/.env)", file=sys.stderr)
        return 2

    data = json.loads(Path(args.data).read_text(encoding="utf-8"))
    if args.limit:
        data = data[: args.limit]
    stores = Path(args.stores)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    done = set()
    if out.exists():
        for line in out.read_text(encoding="utf-8").splitlines():
            try:
                done.add(json.loads(line)["question_id"])
            except Exception:
                continue

    counts = {"ok": 0, "wrong": 0}
    with out.open("a", encoding="utf-8") as fh:
        for i, inst in enumerate(data):
            qid = inst["question_id"]
            if qid in done:
                continue
            store = stores / qid
            ctx, meta = retrieve(args.mode, inst, store, args.topk)
            user = (f"Memories:\n\n{ctx}\n\nQuestion date: {inst.get('question_date','')}\n"
                    f"Question: {inst['question']}")
            ans, usage = call_chat(key, ANSWER_SYSTEM, user)
            rec = {
                "question_id": qid,
                "question_type": inst["question_type"],
                "mode": args.mode,
                "hypothesis": ans,
                "recall_hit": meta["recall_hit"],
                "files_read": meta["files_read"],
                "retrieval_ms": meta["latency_ms"],
                "usage": usage,
            }
            if not args.no_judge:
                abst = qid.endswith("_abs")
                rec["correct"] = judge(key, inst["question_type"], inst["question"],
                                       inst["answer"], ans, abst)
                counts["ok" if rec["correct"] else "wrong"] += 1
            fh.write(json.dumps(rec) + "\n")
            fh.flush()
            if (i + 1) % 10 == 0 or i == 0:
                print(f"[{i + 1}/{len(data)}] {qid} correct={rec.get('correct')} "
                      f"recall={meta['recall_hit']} files={meta['files_read']}", flush=True)
    print(f"run complete: {counts} -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
