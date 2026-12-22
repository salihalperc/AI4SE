"""M6: main-experiment runner. Cells {method} x {model} x {seed} x {CUT} from config.yaml + the D34 selection.

    python -m mgtg.experiment.runner --model open --seeds 1 --run-name open_main            # one Qwen seed (S20)
    python -m mgtg.experiment.runner --model closed --seeds 1 2 3 --run-name closed_main     # estimate only
    python -m mgtg.experiment.runner --model closed ... --i-approve-paid-call                # paid run (S65)
    python -m mgtg.experiment.runner --run-name open_main --report-only                     # rebuild cells.csv

Subjects: `--subjects S65|S20` (default: the set the selection assigns to the model, D34: closed S65, open S20).
`--tasks` narrows the run to some CUTs of that set (e.g. a smoke run); a CUT outside the set is refused.
`--methods` (default M0 M1 M2). M0 does not depend on the model or seed: one cell per CUT, run once.
D36: `--exclude-cuts` drops CUTs of the set from this invocation (their cells are not planned, not created and not
reported as done; a CUT outside the set is refused). `--mutmut-max-children N` overrides `mutation.max_children`
for this invocation only (every mutmut run: M0, M2 rounds, final scores). Both are recorded in the manifest entry.
Without them the run is the same as before D36.

Reuse, not duplication: every M1/M2 cell goes through `generators.pilot.run_tracked_gen_cell` (the M5 generator,
validation, response cache, spend ledger with its pending/completed lines, attempt log, resume and
interruption handling); M0 through `pilot.run_m0_cell`. A lock on the output dir refuses a second runner on it.

Pre-flight, before any file is touched: open model = Ollama reachable and the model present (`/api/tags`);
closed model = ANTHROPIC_API_KEY set (environment or `.env`, never printed), then the cost estimate (from the
Haiku pilot's ledger, `estimate_from_pilot`), and nothing runs without `--i-approve-paid-call`. Paid requests use
the hard cap `spending.experiment_max_cost_usd` for the output dir (D33); when it would be exceeded the run stops
(exit 4), finished cells stay, and the same command resumes.

Outputs under results/experiment/<run_name>/:
  cells/<ws>__M0.json, cells/<ws>__<M1|M2>__<open|closed>__s<seed>.json (cell summary + `metrics`, see metrics.py),
  cells.csv (one row per cell), manifest.json (one entry per invocation: git commit, config hash, package
  versions, Ollama version + model digest or Anthropic SDK/API version, prompt SHAs, documented sampling defaults,
  caps, hardware), attempts.jsonl, spend.jsonl (closed), suites/<ws>/<label>/ (copies, git-ignored).
Raw logs: results/runs/<run_id>/<cell key>/*.jsonl (git-ignored).
The post-hoc MS-vs-calls evaluation (D30) is a separate command: `python -m mgtg.experiment.posthoc`.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from importlib import metadata
from pathlib import Path
from typing import Any

from mgtg.config import load_config
from mgtg.experiment import metrics as mx
from mgtg.experiment.selection import load_selection, subject_set
from mgtg.generators.pilot import (EXIT_NO_KEY, EXIT_NOT_APPROVED, EXIT_SPEND_CAP, OutLock, _git_commit, _now,
                                   cell_label, mark_finished, new_run_id, run_m0_cell, run_tracked_gen_cell,
                                   spend_ledger_for, write_atomic)
from mgtg.llm.factory import api_key_present, documented_defaults
from mgtg.llm.prompts import FORMAT_REPAIR_PROMPT, TASK_PROMPTS, load_prompt
from mgtg.llm.spend import SpendCapReached, request_cost_usd, summarize
from mgtg.subjects.workspace import M0_TESTS_DIR

EXIT_PREFLIGHT = 5
METHODS = ("M0", "M1", "M2")
DEFAULT_PILOT = "results/m5_pilot_haiku_s1"


# ------------------------------------------------------------------------------------------ cells

def cell_key(ws: str, method: str, which: str, seed: int) -> str:
    return f"{ws}__M0" if method == "M0" else f"{ws}__{method}__{which}__s{seed}"


def plan_cells(tasks: list[str], seeds: list[int], methods: list[str], which: str) -> list[tuple[str, str, int]]:
    """(workspace, method, seed) in run order: seed by seed, CUT by CUT, M0 -> M1 -> M2 (M2 replays M1's initial
    call from the cache, D22). M0 appears once per CUT, with the first seed."""
    out, m0_done = [], set()
    for seed in seeds:
        for ws in tasks:
            for m in METHODS:
                if m not in methods:
                    continue
                if m == "M0":
                    if ws in m0_done:
                        continue
                    m0_done.add(ws)
                out.append((ws, m, seed))
    return out


def _ws_name(task: str) -> str:
    """"HumanEval_39", "HumanEval/39" or "39" -> "HumanEval_39"."""
    return task if task.startswith("HumanEval_") else "HumanEval_" + task.rsplit("/", 1)[-1]


def resolve_tasks(selection: dict, which: str, subjects: str | None, tasks: list[str] | None,
                  exclude: list[str] | None = None) -> tuple[str, list[str]]:
    """The CUTs of this invocation: the subject set (or `tasks` from it), minus `exclude` (D36). An id in `tasks` or
    `exclude` that is not in the set is refused, so a typo cannot silently run or skip the wrong CUT."""
    name = subjects or selection["use"][which]
    members = subject_set(selection, name)
    chosen = [_ws_name(t) for t in tasks] if tasks else members
    excluded = [_ws_name(t) for t in exclude or []]
    outside = [t for t in chosen + excluded if t not in members]
    if outside:
        raise ValueError(f"not in subject set {name}: {outside}")
    return name, [t for t in chosen if t not in excluded]


def with_max_children(cfg, max_children: int | None):
    """cfg with `mutation.max_children` replaced (D36), or cfg itself when no override is given."""
    if max_children is None:
        return cfg
    return cfg.model_copy(update={"mutation": cfg.mutation.model_copy(update={"max_children": max_children})})


def _positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return value


# ------------------------------------------------------------------------------------------ pre-flight

def preflight_open(base_url: str, model: str, get=None) -> tuple[bool, str, dict[str, Any]]:
    """Ollama reachable and `model` present. Returns (ok, message, {version, digest})."""
    import requests
    get = get or requests.get
    try:
        tags = get(f"{base_url}/api/tags", timeout=10).json()
    except Exception as exc:   # noqa: BLE001 - any failure means "not reachable"
        return False, f"Ollama is not reachable at {base_url} ({type(exc).__name__}); start it with `ollama serve`.", {}
    found = next((m for m in tags.get("models", []) if m.get("name") == model or m.get("model") == model), None)
    if found is None:
        names = ", ".join(m.get("name", "?") for m in tags.get("models", [])) or "none"
        return False, f"model {model} is not present in Ollama (present: {names}); run `ollama pull {model}`.", {}
    try:
        version = get(f"{base_url}/api/version", timeout=10).json().get("version")
    except Exception:  # noqa: BLE001
        version = None
    return True, "ok", {"version": version, "model": model, "digest": found.get("digest"),
                        "size": found.get("size"), "details": found.get("details")}


# ------------------------------------------------------------------------------------------ estimate

def estimate_from_pilot(cfg, base: Path, pilot: Path, n_task_seeds: int) -> dict[str, Any]:
    """Cost estimate for `n_task_seeds` (CUT x seed, M1 + M2) closed-model units, from the Haiku pilot's ledger.

    mean = mean paid cost per task x seed in the pilot (live calls only). D31 adjustment: every pilot kill call
    cut at the old cap is assumed to use the whole new kill cap, i.e. (new cap - logged cap) more output tokens
    each (an upper-side assumption). Upper bound: every one of the 2 x B calls at the largest input seen in the
    pilot and the largest output cap. The hard cap is what actually limits spending."""
    from mgtg.analysis.closed_pilot import cell_costs
    costs = cell_costs(base, pilot)
    per_task: dict[str, float] = {}
    for c in costs["cells"]:
        per_task[c["workspace"]] = per_task.get(c["workspace"], 0.0) + c["usd"]
    price = cfg.prices_usd_per_mtok.closed
    kill_cap = cfg.generation.output_caps.kill
    extra_out, max_in, n_trunc = 0, 0, 0
    for method in ("M1", "M2"):
        for p in sorted((pilot / "cells").glob(f"*__{method}.json")):
            cell = json.loads(p.read_text(encoding="utf-8"))
            for c in mx.load_calls(base / cell["log_dir"] / "llm_calls.jsonl"):
                if c.get("cached"):
                    continue
                max_in = max(max_in, c.get("input_tokens") or 0)
                if c.get("purpose") == "kill_mutant" and c.get("stop_reason") in ("max_tokens", "length"):
                    n_trunc += 1
                    extra_out += max(0, kill_cap - (c.get("max_tokens") or c.get("num_predict") or kill_cap))
    n_pilot = len(per_task)
    mean = sum(per_task.values()) / n_pilot
    adj = mean + extra_out * price.output / 1e6 / n_pilot
    max_cap = max(cfg.generation.output_caps.model_dump().values())
    upper_call = request_cost_usd(price, max_in, max_cap)
    return {"pilot": str(pilot), "pilot_task_seeds": n_pilot, "mean_usd_per_task_seed": mean,
            "pilot_truncated_kill_calls": n_trunc, "d31_extra_output_tokens": extra_out,
            "adjusted_usd_per_task_seed": adj, "n_task_seeds": n_task_seeds,
            "estimate_usd": mean * n_task_seeds, "adjusted_estimate_usd": adj * n_task_seeds,
            "upper_bound_usd": n_task_seeds * 2 * cfg.budget.B * upper_call,
            "upper_bound_basis": f"2 x B = {2 * cfg.budget.B} calls per task x seed, each at {max_in:,} input tokens "
                                 f"(largest in the pilot) and {max_cap} output tokens"}


def render_estimate(est: dict[str, Any], cap: float, spent: float, model: str) -> str:
    return "\n".join([
        f"Paid-run estimate, {model}: {est['n_task_seeds']} task x seed units (M1 + M2), from {est['pilot']} "
        f"({est['pilot_task_seeds']} task x seed units):",
        f"  mean pilot cost per unit ${est['mean_usd_per_task_seed']:.4f} -> ${est['estimate_usd']:.2f}",
        f"  D31-adjusted (each of the pilot's {est['pilot_truncated_kill_calls']} cut kill calls uses the new kill cap: "
        f"+{est['d31_extra_output_tokens']:,} output tokens): ${est['adjusted_usd_per_task_seed']:.4f} per unit -> "
        f"${est['adjusted_estimate_usd']:.2f}",
        f"  upper bound ({est['upper_bound_basis']}): ${est['upper_bound_usd']:.2f}",
        f"  hard cap for this output dir (spending.experiment_max_cost_usd, D33): ${cap:.2f}; already spent here: "
        f"${spent:.4f}",
        *(["  note: the adjusted estimate exceeds the remaining cap; the run stops cleanly when the cap is reached "
           "and resumes after the cap is raised."] if est["adjusted_estimate_usd"] > cap - spent else []),
    ])


# ------------------------------------------------------------------------------------------ manifest

def package_versions(requirements: Path) -> dict[str, str | None]:
    out = {}
    for line in requirements.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if "==" in line:
            name = line.split("==", 1)[0].strip()
            try:
                out[name] = metadata.version(name)
            except metadata.PackageNotFoundError:
                out[name] = None
    return out


def hardware() -> dict[str, Any]:
    mem = None
    try:
        if sys.platform == "darwin":
            mem = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True,
                                     check=True).stdout.strip())
        else:
            mem = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (OSError, ValueError, subprocess.CalledProcessError):  # pragma: no cover - recorded as unknown
        pass
    return {"platform": platform.platform(), "machine": platform.machine(), "processor": platform.processor(),
            "cpu_count": os.cpu_count(), "memory_bytes": mem, "python": platform.python_version()}


def _git_dirty(base: Path) -> bool | None:
    try:
        return bool(subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=base,
                                   capture_output=True, text=True, check=True).stdout.strip())
    except (OSError, subprocess.CalledProcessError):  # pragma: no cover
        return None


def manifest_entry(cfg, base: Path, config_path: Path, argv: list[str], run_id: str, which: str,
                   subjects: str, tasks: list[str], seeds: list[int], methods: list[str], use_cache: bool,
                   ollama: dict[str, Any] | None, note: str, exclude_cuts: list[str] | None = None,
                   mutmut_max_children: int | None = None) -> dict[str, Any]:
    m = getattr(cfg.models, which)
    entry: dict[str, Any] = {
        "run_id": run_id, "started_at": _now(), "command": "python -m mgtg.experiment.runner " + " ".join(argv),
        "git_commit": _git_commit(base), "git_dirty": _git_dirty(base),
        "config_sha256": hashlib.sha256(config_path.read_bytes()).hexdigest(),
        "selection_sha256": hashlib.sha256((base / cfg.experiment.selection_path).read_bytes()).hexdigest(),
        "packages": package_versions(base / "requirements.txt"),
        "provider": m.provider, "model": m.model, "subjects": subjects, "tasks": tasks, "seeds": seeds,
        "methods": methods, "cache": use_cache,
        "budget": cfg.budget.model_dump(), "generation": cfg.generation.model_dump(),
        "output_caps": cfg.generation.output_caps.model_dump(),
        "documented_sampling_defaults": documented_defaults(m),
        "prompts": {n: load_prompt(n).sha256 for n in (*TASK_PROMPTS, FORMAT_REPAIR_PROMPT)},
        "mutation": {"tool": cfg.mutation.tool, "version": cfg.mutation.version,
                     "max_children": cfg.mutation.max_children},
        "exclude_cuts": list(exclude_cuts or []), "mutmut_max_children": mutmut_max_children,   # D36 options
        "hardware": hardware(), "hardware_note": note,
    }
    if which == "open":
        entry["ollama"] = ollama
        entry["num_ctx"] = cfg.models.open.num_ctx
    else:
        import anthropic
        from anthropic._constants import ANTHROPIC_API_VERSION  # type: ignore[attr-defined]
        entry["anthropic"] = {"sdk_version": anthropic.__version__, "api_version": ANTHROPIC_API_VERSION,
                              "thinking": cfg.models.closed.thinking, "effort": cfg.models.closed.effort}
        entry["prices_usd_per_mtok"] = cfg.prices_usd_per_mtok.closed.model_dump()
        entry["max_cost_usd"] = cfg.spending.experiment_max_cost_usd
        entry["paid_call_approved_flag"] = True
    return entry


def append_manifest(out: Path, entry: dict[str, Any]) -> None:
    path = out / "manifest.json"
    history = json.loads(path.read_text(encoding="utf-8"))["runs"] if path.exists() else []
    write_atomic(path, json.dumps({"runs": history + [entry]}, indent=2, default=str))


# ------------------------------------------------------------------------------------------ running

def _with_metrics(cell: dict, ws: Path, test_paths: list[str], cfg, base: Path, out: Path, which: str) -> dict:
    calls = mx.load_calls(base / cell["log_dir"] / "llm_calls.jsonl") if cell.get("log_dir") else None
    costs = mx.ledger_costs(out / "spend.jsonl") if which == "closed" and cell["method"] != "M0" else None
    t0 = time.monotonic()
    cell["metrics"] = mx.cell_metrics(cell, ws, test_paths, cfg, calls, costs)
    cell["metrics"]["metrics_wall_clock_s"] = round(time.monotonic() - t0, 3)
    return cell


def run_experiment(cfg, base: Path, out: Path, plan: list[tuple[str, str, int]], which: str, run_id: str,
                   use_cache: bool = True, log=print) -> str:
    """Run every planned cell that has no cell file yet. Returns "done" or "spend_cap"."""
    cells_dir = out / "cells"
    cells_dir.mkdir(parents=True, exist_ok=True)
    run_dir = base / cfg.paths.results / "runs" / run_id
    ws_root = base / cfg.paths.workspaces / "humaneval"
    ledger = spend_ledger_for(cfg, out, run_id, cfg.spending.experiment_max_cost_usd) if which == "closed" else None
    references: dict[str, Any] = {}
    for i, (name, method, seed) in enumerate(plan, 1):
        key = cell_key(name, method, which, seed)
        path = cells_dir / f"{key}.json"
        tag = f"[{i}/{len(plan)}] {key}"
        if path.exists():
            log(f"{tag}: exists, skipped")
            continue
        ws = ws_root / name
        meta = json.loads((ws / "meta.json").read_text(encoding="utf-8"))
        t0 = time.monotonic()
        if method == "M0":
            cell, references[name] = run_m0_cell(ws, cfg)
            cell.update(cut_id=meta["task_id"], cell="m0", workspace=name, run_id=None, finished_at=_now())
            _with_metrics(cell, ws, [M0_TESTS_DIR], cfg, base, out, which)
            write_atomic(path, json.dumps(cell, indent=2, default=str))
        else:
            try:
                cell = run_tracked_gen_cell(
                    cfg=cfg, base=base, out=out, ws=ws, meta=meta, method=method, seed=seed, which=which,
                    run_id=run_id, run_dir=run_dir, B=None, reference=references.get(name), use_cache=use_cache,
                    ledger=ledger, cell_key=key, suite_dest=out / "suites" / name / cell_label(method, seed, which),
                    log=log)
            except SpendCapReached as exc:
                log(f"{tag}: STOPPED, {exc}. Finished cells are kept; this cell restarts when the same command "
                    "is run again (after raising the cap).")
                return "spend_cap"
            cell.update(workspace=name, run_id=run_id, finished_at=_now())
            _with_metrics(cell, ws, cell["suite_files"], cfg, base, out, which)
            event = cell.pop("_attempt_event")
            write_atomic(path, json.dumps(cell, indent=2, default=str))
            mark_finished(out, {"_attempt_event": event})
        m = cell["metrics"]
        cov = m["coverage"].get("line_coverage")
        log(f"{tag}: ms={m['ms']} line_cov={cov if cov is None else round(cov, 3)} flaky={m['flakiness']['n_flaky']} "
            f"calls={m.get('calls', '-')} {time.monotonic() - t0:.0f}s")
    return "done"


def write_cells_csv(out: Path) -> int:
    rows = [mx.csv_row(json.loads(p.read_text(encoding="utf-8"))) for p in sorted((out / "cells").glob("*.json"))]
    with open(out / "cells.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=mx.CSV_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    return len(rows)


# ------------------------------------------------------------------------------------------ CLI

def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=Path("config.yaml"))
    ap.add_argument("--run-name", required=True, help="output dir name under results/experiment/")
    ap.add_argument("--model", choices=["open", "closed"], default=None)
    ap.add_argument("--seeds", type=int, nargs="+", default=None, help="default: generation.seeds")
    ap.add_argument("--subjects", choices=["S65", "S20"], default=None, help="default: the set D34 assigns the model")
    ap.add_argument("--tasks", nargs="*", default=None, help="only these CUTs of the subject set (e.g. a smoke run)")
    ap.add_argument("--methods", nargs="+", choices=list(METHODS), default=list(METHODS))
    ap.add_argument("--exclude-cuts", nargs="+", default=None, metavar="CUT",
                    help="skip these CUTs of the subject set (D36): their cells are not created and not counted")
    ap.add_argument("--mutmut-max-children", type=_positive_int, default=None, metavar="N",
                    help="mutmut --max-children for this invocation only (D36); default: mutation.max_children")
    ap.add_argument("--i-approve-paid-call", action="store_true", help="required for --model closed")
    ap.add_argument("--estimate-from", type=Path, default=Path(DEFAULT_PILOT))
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--note", default="", help="hardware/environment note stored in the manifest")
    ap.add_argument("--report-only", action="store_true", help="only rebuild cells.csv from the saved cells")
    args = ap.parse_args(argv)

    cfg = with_max_children(load_config(args.config), args.mutmut_max_children)
    base = args.config.resolve().parent
    out = base / cfg.paths.results / "experiment" / args.run_name
    if args.report_only:
        if not (out / "cells").is_dir():
            print(f"no cells in {out}")
            return 1
        print(f"wrote {out / 'cells.csv'} ({write_cells_csv(out)} cells)")
        return 0
    if args.model is None:
        ap.error("--model is required unless --report-only")
    which = args.model
    seeds = args.seeds or list(cfg.generation.seeds)
    selection = load_selection(base / cfg.experiment.selection_path)
    try:
        subjects, tasks = resolve_tasks(selection, which, args.subjects, args.tasks, args.exclude_cuts)
    except ValueError as exc:
        print(str(exc))
        return EXIT_PREFLIGHT
    plan = plan_cells(tasks, seeds, args.methods, which)
    needs_model = any(m != "M0" for m in args.methods)

    # ---- pre-flight: nothing is written before it passes
    ollama = None
    if needs_model and which == "open":
        ok, msg, ollama = preflight_open(cfg.models.open.base_url, cfg.models.open.model)
        if not ok:
            print(f"pre-flight failed: {msg}")
            return EXIT_PREFLIGHT
    if needs_model and which == "closed":
        if not api_key_present(base):
            print("ANTHROPIC_API_KEY is not set (environment or .env): no paid call made.")
            return EXIT_NO_KEY
        todo = {(ws, s) for ws, m, s in plan if m != "M0" and not (out / "cells" / f"{cell_key(ws, m, which, s)}.json").exists()}
        cap = cfg.spending.experiment_max_cost_usd
        spent = summarize(mx.ledger_records(out / "spend.jsonl"), cap)["spent_usd"]
        est = estimate_from_pilot(cfg, base, base / args.estimate_from, len(todo))
        print(render_estimate(est, cap, spent, cfg.models.closed.model), flush=True)
        if not args.i_approve_paid_call:
            print("Refusing to call the paid API without --i-approve-paid-call (nothing was sent).")
            return EXIT_NOT_APPROVED

    if _git_dirty(base):
        print("warning: the working tree has uncommitted changes to tracked files; the manifest records "
              "git_dirty = true. Main runs should start from a clean commit.", flush=True)
    out.mkdir(parents=True, exist_ok=True)
    run_id = new_run_id(f"m6_{args.run_name}")
    with OutLock(out):
        append_manifest(out, manifest_entry(cfg, base, args.config.resolve(), argv, run_id, which, subjects, tasks,
                                            seeds, args.methods, not args.no_cache, ollama, args.note,
                                            exclude_cuts=[_ws_name(t) for t in args.exclude_cuts or []],
                                            mutmut_max_children=args.mutmut_max_children))
        extra = "".join([f", excluded {[_ws_name(t) for t in args.exclude_cuts]}" if args.exclude_cuts else "",
                         f", mutmut max_children {args.mutmut_max_children}" if args.mutmut_max_children else ""])
        print(f"run {run_id}: {len(plan)} cells ({subjects}, {len(tasks)} CUTs, seeds {seeds}, {args.methods}{extra}) "
              f"-> {out}", flush=True)
        status = run_experiment(cfg, base, out, plan, which, run_id, use_cache=not args.no_cache,
                                log=lambda s: print(s, flush=True))
        n = write_cells_csv(out)
    print(f"wrote {out / 'cells.csv'} ({n} cells); status: {status}")
    return EXIT_SPEND_CAP if status == "spend_cap" else 0


if __name__ == "__main__":
    sys.exit(main())
