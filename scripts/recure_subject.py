#!/usr/bin/env python3
# Re-curate instances with the improved curator (acquisition facts + subject +
# slice fallback) and assemble SUBJECT-grouped stores. Used by the stop-on-first-
# fail loop to apply the faithful dynmem shape to specific instances.
import json, sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
sys.path.insert(0, str(Path(__file__).resolve().parent))
import longmemeval_run as R
from longmemeval_ingest import session_text
from longmemeval_ingest_a1 import curate_session, write_session_engrams, assemble_subject_grouped

DATA = Path(__file__).resolve().parents[1] / "benchmarks/longmemeval/data/longmemeval_s_cleaned.json"
ROOT = Path(__file__).resolve().parents[1] / "benchmarks/longmemeval/stores-a1"


def recure(qid, data, key, workers=6):
    d = data[qid]
    store = ROOT / qid
    store.mkdir(parents=True, exist_ok=True)
    for f in store.glob("s-*.md"):
        f.unlink()
    for f in store.glob("hub-*.md"):
        f.unlink()
    tasks = [(sid, d["haystack_dates"][i], session_text(d["haystack_sessions"][i]))
             for i, sid in enumerate(d["haystack_session_ids"])]

    def work(t):
        sid, date, txt = t
        try:
            return sid, date, curate_session(key, date, txt)
        except Exception:
            return sid, date, []

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for fut in as_completed([ex.submit(work, t) for t in tasks]):
            sid, date, eng = fut.result()
            write_session_engrams(store, qid, sid, date, eng)
            done += 1
    assemble_subject_grouped(store, qid)
    subj = sorted(p.stem for p in store.glob("hub-*.md"))
    print(f"{qid}: {done} sessions, {len(subj)} subjects", flush=True)
    return store


if __name__ == "__main__":
    data = {d["question_id"]: d for d in json.load(open(DATA))}
    key = R.load_key()
    for qid in sys.argv[1:]:
        recure(qid, data, key)
    print("done")
