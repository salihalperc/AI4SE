"""D34: subject sets of the main experiment, written once and committed before any run.

    python -m mgtg.experiment.selection            # writes experiment.selection_path (refuses to change it)

S65 = census CUTs with MS(M0) < 1 and >= analysis.min_mutants_N mutants (the pilot candidate rule,
`pilot.census_candidates`), minus `experiment.dev_set`, in natural task order.
S20 = random.Random(experiment.open_subset_seed).sample(S65, experiment.open_subset_size).
Closed model: S65; open model: S20; M0: S65. RQ1 on S65 (closed) and S20 (open); RQ3 paired on S20.

The file records the census file's SHA-256 so a later census change is detected. Running the command again
rewrites nothing if the result is identical and refuses (exit 1) if it differs: the selection is pre-registered.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from pathlib import Path
from typing import Any

from mgtg.config import load_config
from mgtg.generators.pilot import census_candidates

SUBJECT_SETS = ("S65", "S20")


def build_selection(census: dict, census_sha256: str, min_mutants: int, dev_set: list[str], n_open: int,
                    open_seed: int) -> dict[str, Any]:
    cands = census_candidates(census, min_mutants)
    missing = [d for d in dev_set if d not in cands]
    if missing:
        raise ValueError(f"dev-set CUTs not among the candidates: {missing}")
    s65 = [w for w in cands if w not in dev_set]
    if len(s65) < n_open:
        raise ValueError(f"S65 has {len(s65)} CUTs, fewer than {n_open}")
    s20 = random.Random(open_seed).sample(s65, n_open)
    return {
        "decision": "D34 (pre-registered 2026-12-18, before any main run)",
        "rule": f"census CUTs with ms_m0 < 1 and n_mutants >= {min_mutants}, minus the dev set",
        "census_sha256": census_sha256, "n_candidates": len(cands), "dev_set": list(dev_set),
        "open_subset": {"size": n_open, "seed": open_seed,
                        "method": "random.Random(seed).sample(S65, size), S65 in natural task order"},
        "sets": {"S65": s65, "S20": s20},
        "use": {"closed": "S65", "open": "S20", "M0": "S65"},
    }


def subject_set(selection: dict, name: str) -> list[str]:
    if name not in selection["sets"]:
        raise ValueError(f"unknown subject set {name!r}; known: {sorted(selection['sets'])}")
    return list(selection["sets"][name])


def load_selection(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=Path("config.yaml"))
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    base = args.config.resolve().parent
    census_path = base / cfg.paths.results / "m2_census.json"
    raw = census_path.read_bytes()
    e = cfg.experiment
    sel = build_selection(json.loads(raw), hashlib.sha256(raw).hexdigest(), cfg.analysis.min_mutants_N,
                          e.dev_set, e.open_subset_size, e.open_subset_seed)
    out = base / e.selection_path
    if out.exists():
        old = load_selection(out)
        if old == sel:
            print(f"{out} is up to date (S65: {len(sel['sets']['S65'])}, S20: {len(sel['sets']['S20'])})")
            return 0
        print(f"{out} exists and differs from a fresh selection; it is pre-registered (D34) and is not changed.")
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(sel, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out}: S65 {len(sel['sets']['S65'])} CUTs, S20 {len(sel['sets']['S20'])} CUTs")
    print("S20:", ", ".join(sel["sets"]["S20"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
