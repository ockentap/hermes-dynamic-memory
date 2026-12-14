#!/usr/bin/env python3
"""Keyword gate: one keyword, one neuron, per tier.

Exit 0 when every tier is clean; exit 1 when a same-tier keyword collision or a
within-table duplicate exists. Intended for CI and pre-deploy checks; the dynmem
plugin calls the same module at write time.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugin" / "dynmem"))

import tier_gate  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("memdir", nargs="?",
                    default=str(Path.home() / ".iskra" / "memories"))
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--tier-only", action="store_true",
                    help="ignore within-table duplicates (report only cross-table tier collisions)")
    args = ap.parse_args()

    memdir = Path(args.memdir).expanduser()
    if not memdir.is_dir():
        print(f"keyword gate: not a directory: {memdir}", file=sys.stderr)
        return 2
    items = tier_gate.collisions(memdir)
    if args.tier_only:
        items = [i for i in items if i["kind"] == "tier"]

    if args.json:
        print(json.dumps(items, indent=1))
    else:
        if not items:
            print(f"keyword gate: clean ({memdir})")
        else:
            print(f"keyword gate: {len(items)} collision(s) in {memdir}")
            print(tier_gate.format_collisions(items))
    return 1 if items else 0


if __name__ == "__main__":
    raise SystemExit(main())
