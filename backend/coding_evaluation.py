"""Local regression set and paired comparison of archived DevFlow runs. No model calls."""
import argparse
import json
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import perf_counter

from coding_engine.planners.simple import SimplePlanner
from coding_engine.services.project import COMMANDS

CASES = Path(__file__).resolve().parents[1] / "evals/coding_cases/planner.jsonl"


def benchmark():
    rows = []
    for line in CASES.read_text("utf8").splitlines():
        case = json.loads(line)
        with TemporaryDirectory() as directory:
            for name in case["files"]:
                file = Path(directory, name)
                if not file.resolve().is_relative_to(Path(directory).resolve()):
                    raise ValueError("invalid test path")
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text("{}", encoding="utf8")
            query = case["query"]
            # Frozen original rule for the final task only.
            old = bool(re.search(r"\b(react|vue|vite|next\.js|npm)\b", query, re.I)
                       and not re.search(r"\b(python|fastapi|django|flask|pytest)\b", query, re.I))
            expected = [COMMANDS[k] for k in case["expected"]]
            start = perf_counter()
            plan = SimplePlanner().plan(run_id="eval", path=directory,
                command="update" if case["files"] else "create", requirement="# DevFlow · " + query,
                update_mode="requirement" if case["files"] else None, audit_report=None,
                strategy_name="skeleton-first", strategy_text="", max_tasks=6)
            actual = plan.tasks[-1].verification_commands
            rows.append({"id": case["id"], "expected": expected, "actual": actual,
                         "baseline": expected == [COMMANDS["npm" if old else "python"]],
                         "candidate": actual == expected, "ms": round((perf_counter()-start)*1000, 3)})
    return {"total": len(rows), "baseline": sum(r["baseline"] for r in rows),
            "candidate": sum(r["candidate"] for r in rows), "cases": rows}


def ratio(num, den):
    return round(num / den, 4) if den else None


def summarize(records):
    def total(key):
        return sum(r[key] for r in records)
    times = sorted(r["seconds"] for r in records if r["seconds"] is not None)
    success = sum(r["status"] == "SUCCESS" for r in records)
    judged = [r for r in records if r["status"] == "SUCCESS" and isinstance(r.get("oracle_pass"), bool)]
    return {"runs": len(records), "success_rate": ratio(success, len(records)),
            "first_pass_rate": ratio(total("first_pass"), total("coding_tasks")),
            "retry_recovery_rate": ratio(total("recovered"), total("retried")),
            "evidence_rate": ratio(total("verified"), total("total")),
            "false_pass_rate": ratio(sum(not r["oracle_pass"] for r in judged), len(judged)),
            "p95_seconds": times[math.ceil(.95*len(times))-1] if times else None,
            "estimated_context_tokens": total("context_tokens_estimate"),
            "cost_per_success": ratio(total("cost"), success) if all(r["cost"] is not None for r in records) else None}


def compare(manifest):
    groups = {"baseline": [], "candidate": []}
    seen, runs = set(), set()
    for pair in json.loads(manifest.read_text("utf8")):
        if not pair["id"] or pair["id"] in seen:
            raise ValueError("duplicate case")
        seen.add(pair["id"])
        for side, records in groups.items():
            directory = manifest.parent / pair[side]
            metrics = json.loads((directory / "metrics.json").read_text("utf8"))
            evidence = json.loads((directory / "coverage.json").read_text("utf8"))
            if metrics["run_id"] in runs or metrics["status"] not in ("SUCCESS","FAILED"):
                raise ValueError("duplicate or incomplete run")
            runs.add(metrics["run_id"])
            records.append({**metrics, "verified": evidence["verified"], "total": evidence["total"],
                            "oracle_pass": pair.get(side + "_oracle_pass")})
        a, b = (g[-1] for g in groups.values())
        if not a["revision"] or any(a[k] != b[k] for k in ("revision", "executor", "total")):
            raise ValueError("unmatched inputs or executor")
    if not seen:
        raise ValueError("no paired cases")
    return {side: summarize(rows) for side, rows in groups.items()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=Path)
    args = parser.parse_args()
    result = compare(args.pairs) if args.pairs else benchmark()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not args.pairs and result["candidate"] != result["total"]:
        raise SystemExit(1)
