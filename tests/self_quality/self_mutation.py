"""Mutation testing of our own core modules (M8). Not a test file: pytest does not collect it.

    python tests/self_quality/self_mutation.py run --work <empty dir> --label after      # all modules
    python tests/self_quality/self_mutation.py run --work <dir> --label after --modules dto score
    python tests/self_quality/self_mutation.py report --after <dir>                       # writes the summary
    python tests/self_quality/self_mutation.py report --before <dir> --after <dir>        # with a baseline

Each module is mutated in its own copy of src/, tests/ and config.yaml below `--work`; the repository is never
modified. mutmut (pinned 3.8.1) mutates only that module and runs only the test files listed in MODULES. For
generators/common.py only the budget and accounting functions are mutated (FUNCTIONS).

MS = (killed + timeout + segfault + suspicious) / mutants run, the mapping of D7. Nothing is removed as
"equivalent" from the score.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OUT = REPO / "results" / "self_quality"
KILLED = {"killed", "timeout", "segfault", "suspicious"}

# The generator tests that exercise the accounting code, without the pilot, interruption and suite-dir tests.
GENERATOR_TESTS = ("(not pilot and not interrupt and not ctrl_c and not m2 and not d27 and not projection and not "
                   "suite_dir and not two_runs) or m2_keeps or d24_m2 or d27_every_call or m2_targets")
MODULES = {
    "ast_filter": ("src/mgtg/validate/ast_filter.py",
                   ["tests/test_ast_filter.py", "tests/test_checks.py", "tests/test_core_mutants.py"]),
    "score": ("src/mgtg/mutation/score.py", ["tests/test_score_and_toolinfo.py"]),
    "dto": ("src/mgtg/llm/dto.py", ["tests/test_llm.py", "tests/test_core_mutants.py"]),
    "common": ("src/mgtg/generators/common.py", ["tests/test_budget_accounting.py", "tests/test_generators.py"]),
}
FUNCTIONS = {"common": ["xǁCallBudgetǁcharge", "xǁGenSettingsǁoutput_cap_for", "xǁGenContextǁcall",
                        "xǁGenContextǁprocess_test", "xǁGenContextǁrecord_unparsed_call", "x_unparsed_status",
                        "x_call_seed", "x_cell_summary", "x__reason_counts"]}


def selection(label: str, paths: list[str]) -> list[str]:
    """Test files, except that test_generators.py is narrowed to GENERATOR_TESTS (as node ids)."""
    out = []
    for p in paths:
        if not p.endswith("test_generators.py"):
            out.append(p)
            continue
        res = subprocess.run([sys.executable, "-m", "pytest", p, "--collect-only", "-q", "-k", GENERATOR_TESTS],
                             cwd=REPO, capture_output=True, text=True, check=True)
        out += [line for line in res.stdout.splitlines() if "::" in line]
    return out


def prepare(label: str, work: Path) -> Path:
    module, paths = MODULES[label]
    dest = work / label
    if dest.exists():
        raise SystemExit(f"{dest} exists; use an empty --work dir")
    skip = shutil.ignore_patterns("__pycache__", ".pytest_cache", "mutants")
    dest.mkdir(parents=True)
    for d in ("src", "tests"):
        shutil.copytree(REPO / d, dest / d, ignore=skip)
    shutil.copy2(REPO / "config.yaml", dest / "config.yaml")
    (dest / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\npythonpath = ["src"]\n[tool.mutmut]\n'
        f'source_paths = ["src"]\nonly_mutate = ["{module}"]\n'
        'also_copy = ["config.yaml", "tests", "src/mgtg/llm/prompts"]\n'
        f"pytest_add_cli_args_test_selection = {json.dumps(selection(label, paths))}\n", encoding="utf-8")
    return dest


def run(work: Path, labels: list[str], children: int) -> None:
    for label in labels:
        dest = prepare(label, work)
        dotted = MODULES[label][0].removeprefix("src/").removesuffix(".py").replace("/", ".")
        names = [f"{dotted}.{f}__mutmut_*" for f in FUNCTIONS.get(label, [])]
        start = time.monotonic()
        with open(dest / "run.log", "w", encoding="utf-8") as log:
            rc = subprocess.run([sys.executable, "-m", "mutmut", "run", "--max-children", str(children), *names],
                                cwd=dest, stdout=log, stderr=subprocess.STDOUT).returncode
        secs = round(time.monotonic() - start, 1)
        (dest / "elapsed.json").write_text(json.dumps({"seconds": secs, "max_children": children, "rc": rc}))
        print(label, f"rc={rc}", f"{secs}s", flush=True)


def collect(dest: Path, module: str) -> dict:
    """Read one finished project: statuses per function and the diff of every mutant that was not killed."""
    code = ("import json,sys;from pathlib import Path;from mutmut.mutation.diff_apply import get_diff_for_mutant;"
            "from mutmut.stats import status_by_exit_code as S;p=sys.argv[1];"
            "m=json.loads(Path('mutants',p+'.meta').read_text())['exit_code_by_key'];"
            "c=Path('mutants',p).read_text();"
            "K=sys.argv[2:];"  # diffs are slow and only kept for mutants that were not killed
            "print(json.dumps([[n,S[e],'' if S[e] in K else get_diff_for_mutant(n,source=c,path=p)] "
            "for n,e in m.items() if e is not None]))")
    rows = json.loads(subprocess.run([sys.executable, "-c", code, module, *sorted(KILLED)], cwd=dest, capture_output=True, text=True,
                                     check=True).stdout)
    per_fn: dict[str, Counter] = {}
    alive = []
    for name, status, diff in rows:
        fn = re.sub(r"__mutmut_\d+$", "", name.rsplit(".", 1)[-1]).removeprefix("x").replace("ǁ", ".").lstrip("_.")
        per_fn.setdefault(fn, Counter())["killed" if status in KILLED else "not_killed"] += 1
        if status not in KILLED:
            alive.append({"mutant": name.rsplit(".", 1)[-1], "status": status,
                          "diff": [ln for ln in diff.splitlines() if re.match(r"[-+](?![-+])", ln)]})
    killed = sum(s in KILLED for _, s, _ in rows)
    timing = dest / "elapsed.json"
    return {"mutants_run": len(rows), "killed": killed, "ms": killed / len(rows) if rows else None,
            "status_counts": dict(Counter(s for _, s, _ in rows)),
            "run": json.loads(timing.read_text()) if timing.exists() else None,
            "per_function": {k: dict(v) for k, v in per_fn.items()}, "not_killed": alive}


def report(before: Path | None, after: Path) -> None:
    """Scores per module. Without `before`, only the "after" score is reported (the baseline was lost, STATUS M8)."""
    dirs = {"before": before, "after": after} if before else {"after": after}
    data = {label: {"module": module, "scope": FUNCTIONS.get(label, "whole module"),
                    **{k: collect(d / label, module) for k, d in dirs.items()}} for label, (module, _) in MODULES.items()}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "self_mutation.json").write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    lines = ["# Mutation testing of our own core modules (mutmut 3.8.1)", "",
             "Written by `tests/self_quality/self_mutation.py report`. MS = killed / mutants run (D7 mapping; no",
             "mutant is removed as equivalent). Survivor diffs: `self_mutation.json`.", "",
             "| Module | Scope | " + " | ".join(f"Mutants {k} | Killed {k} | MS {k}" for k in dirs) + " |",
             "|---|---|" + "---|---|---|" * len(dirs)]
    tot = Counter()
    ms = lambda killed, n: f"{killed / n:.1%}" if n else "n/a"
    for d in data.values():
        scope = d["scope"] if isinstance(d["scope"], str) else f"{len(d['scope'])} budget/accounting functions"
        cols = " | ".join(f"{d[k]['mutants_run']} | {d[k]['killed']} | {ms(d[k]['killed'], d[k]['mutants_run'])}" for k in dirs)
        lines.append(f"| `{d['module']}` | {scope} | {cols} |")
        for k in dirs:
            tot.update({(k, "n"): d[k]["mutants_run"], (k, "killed"): d[k]["killed"]})
    cols = " | ".join(f"{tot[k, 'n']} | {tot[k, 'killed']} | {ms(tot[k, 'killed'], tot[k, 'n'])}" for k in dirs)
    lines.append(f"| **Total** | | {cols} |")
    (OUT / "self_mutation.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--work", type=Path, required=True)
    r.add_argument("--label", default="after")
    r.add_argument("--modules", nargs="+", choices=list(MODULES), default=list(MODULES))
    r.add_argument("--max-children", type=int, default=6)
    p = sub.add_parser("report")
    p.add_argument("--before", type=Path, default=None)
    p.add_argument("--after", type=Path, required=True)
    a = ap.parse_args()
    if a.cmd == "run":
        run(a.work.resolve() / a.label, a.modules, a.max_children)
    else:
        report(a.before.resolve() if a.before else None, a.after.resolve())


if __name__ == "__main__":
    main()
