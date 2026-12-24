"""Per-run counters. An inherited pass and an independent recheck are not first attempts."""
import json
from datetime import datetime
from pathlib import Path

from coding_engine.reviewers.counts import grade
from coding_engine.utils.redaction import redact_data


def elapsed(start, end):
    return round((end - start).total_seconds(), 3) if start and end else None


def measure(run, tasks, directory: Path):
    rows = {t.id: {"order": t.order_index, "status": t.status, "attempts": t.attempts,
                   "level": grade(t.status, t.review_findings or []),
                   "seconds": elapsed(t.started_at, t.finished_at), "kind": "coding",
                   "context_tokens_estimate": None, "sources": [], "failures": []}
            for t in tasks}
    starts, spans = {}, []
    phases = {"PLANNING_STARTED": ("planner", True), "PLAN_CREATED": ("planner", False),
              "TASK_ATTEMPT_STARTED": ("executor", True), "TASK_EXECUTED": ("executor", False),
              "REVIEW_STARTED": ("reviewer", True), "REVIEW_FINISHED": ("reviewer", False)}
    journal = directory / "events.jsonl"
    if journal.is_file() and journal.resolve() == journal.absolute():
        with journal.open(encoding="utf8", errors="replace") as stream:
            for line in stream:
                if not any(name in line for name in ("CONTEXT_SELECTED", "FAILURE_DIAGNOSED", *phases)):
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict) or event.get("run_id") != run.id:
                    continue
                row = rows.get(str(event.get("task_id")))
                data = event.get("payload")
                if not isinstance(data, dict):
                    continue
                kind = str(event.get("event_type"))
                if kind in phases and not (kind == "TASK_ATTEMPT_STARTED" and data.get("kind") == "recheck"):
                    phase, start = phases[kind]
                    key = (phase, str(event.get("task_id")))
                    try:
                        timestamp = datetime.fromisoformat(event["created_at"])
                        if start:
                            starts[key] = (timestamp, event.get("seq"), data.get("attempt"))
                        elif key in starts:
                            begin, seq, attempt = starts.pop(key)
                            spans.append({"phase": phase, "task_id": event.get("task_id"), "attempt": attempt,
                                          "start_seq": seq, "end_seq": event.get("seq"),
                                          "seconds": elapsed(begin, timestamp)})
                    except (ValueError, KeyError, TypeError):
                        continue
                if not row:
                    continue
                if kind == "CONTEXT_SELECTED" and type(data.get("estimated_tokens")) is int:
                    row["context_tokens_estimate"] = data["estimated_tokens"]
                    row["sources"] = data.get("sources", [])
                    row["history_enabled"] = data.get("history_enabled")
                elif kind == "FAILURE_DIAGNOSED":
                    row["failures"].append(str(data.get("code", "unknown"))[:64])
                elif kind == "TASK_ATTEMPT_STARTED" and data.get("kind") == "recheck":
                    row["kind"] = "recheck"
    executed = [r for r in rows.values() if r["attempts"] and r["kind"] == "coding"]
    retried = [r for r in executed if r["attempts"] > 1]
    return redact_data({
        "run_id": run.id, "revision": run.source_revision, "status": run.status,
        "planner": run.planner_type, "executor": run.executor_type,
        "seconds": elapsed(run.started_at, run.finished_at), "coding_tasks": len(executed),
        "first_pass": sum(r["status"] == "PASSED" and r["attempts"] == 1 for r in executed),
        "retried": len(retried), "recovered": sum(r["status"] == "PASSED" for r in retried),
        "context_tokens_estimate": sum((r["context_tokens_estimate"] or 0) * r["attempts"] for r in executed),
        "billed_tokens": None, "cost": None, "tasks": rows, "spans": spans,
    })


def metrics_section(run, tasks, directory):
    data = measure(run, tasks, directory)
    path = directory / "metrics.json"
    if path.resolve() == path.absolute():
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
    lines = ["## 运行统计", "", f"- 首次通过 {data['first_pass']}/{data['coding_tasks']} 个编码任务",
             f"- 重试恢复 {data['recovered']}/{data['retried']} 个重试任务",
             f"- 上下文估算 {data['context_tokens_estimate']} tokens（按尝试次数累计，仅含项目记忆与检索片段）",
             "- CLI 实际用量与费用未知。独立复验和沿用任务不参与首次通过统计。", ""]
    for row in data["tasks"].values():
        seconds = row["seconds"]
        if seconds is not None:
            lines.append(f"- 任务 {row['order']} · {seconds} 秒 · {row['level']}")
    return lines + [""]
