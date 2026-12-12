"""The Job UUID is the Run UUID. The session DB locates each project's own SQLite history."""
from collections import deque
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from fastapi import HTTPException

from coding_engine.core.paths import run_dir
from coding_engine.utils.redaction import redact_data, redact_text
from db.database import get_connection
from services.coding_inputs import resolve_documents
from services.job_service import get_job

TERMINAL = ("completed", "failed")
RECENT_LIMIT = 300


def coding_job(run_id: str) -> dict:
    try:
        job = get_job(run_id)
    except KeyError:
        job = None
    if not job or job["artifact"] != "coding":
        raise HTTPException(404, "编码 Run 不存在")
    return job


def _summary(row) -> dict:
    payload = json.loads(row["payload_json"])
    status = {"pending": "PENDING", "running": "RUNNING", "failed": "FAILED", "completed": "SUCCESS"}
    return {
        "id": row["id"], "job_id": row["id"], **payload["trace"],
        "status": "PLANNING" if row["status"] == "running" and row["phase"] == "planning" else status[row["status"]],
        "job_status": row["status"], "error_message": row["error"], "created_at": row["created_at"],
        **{k: payload[k] for k in ("path", "mode", "planner", "strategy", "executor", "max_tasks", "max_attempts")},
    }


def list_runs(session_id: str) -> dict:
    with get_connection() as conn:
        conn.execute("BEGIN")
        readiness, _ = resolve_documents(conn, session_id)
        rows = conn.execute("""
            SELECT id, status, phase, created_at, error, payload_json FROM generation_jobs
            WHERE session_id=? AND artifact='coding' ORDER BY created_at DESC
        """, (session_id,))
        return {"readiness": readiness, "runs": [_summary(row) for row in rows]}


def _inside(directory: Path, *parts: str) -> Path:
    # The target is writable by the executor. Never follow a redirected log or DB.
    item = directory.joinpath(*parts)
    if not item.resolve().is_relative_to(directory) or item.resolve() != item:
        raise HTTPException(409, "项目物料路径已变化，请检查目录和链接")
    return item


def _read(directory: Path, *parts: str, tail: int = 0) -> str:
    path = _inside(directory, *parts)
    if not path.is_file():
        return ""
    with path.open("rb") as stream:
        if tail:
            stream.seek(max(0, path.stat().st_size - tail))
        return redact_text(stream.read().decode("utf8", errors="replace"))


def _git(directory: Path) -> dict:
    result = {}
    for key in ("before", "after", "commit"):
        path = _inside(directory, f"git_{key}.json")
        try:
            result[key] = redact_data(json.loads(path.read_text(encoding="utf8"))) if path.is_file() else None
        except (OSError, ValueError):
            result[key] = None
    return result


def journal(directory: Path, *, after: int | None = None, before: int | None = None) -> list[dict]:
    path = _inside(directory, "events.jsonl")
    if not path.is_file():
        return []
    events = deque(maxlen=RECENT_LIMIT if after is None else None)
    with path.open("rb") as stream:
        if after is None:
            # Count complete lines backwards. One large CLI event can exceed a megabyte.
            position = stream.seek(0, 2)
            lines = 0
            while position and lines <= RECENT_LIMIT:
                size = min(position, 64 * 1024)
                position -= size
                stream.seek(position)
                lines += stream.read(size).count(b"\n")
            stream.seek(position)
            if position:
                stream.readline()
        for line in stream:
            if not line.endswith(b"\n"):
                break  # An append in progress is also queued on the bus.
            try:
                event = json.loads(line)
                seq = event["seq"]
            except (ValueError, KeyError, TypeError):
                continue
            if event.get("run_id") != directory.name or not isinstance(seq, int):
                continue
            if before is not None and seq >= before:
                break
            if after is None or seq > after:
                events.append(event)
    return list(events)


def directory_for(job: dict) -> Path:
    target = Path(json.loads(job["payload_json"])["path"])
    _inside(target, ".coding-agent", "runs", job["id"])
    return run_dir(target, job["id"])


def snapshot(run_id: str) -> dict:
    job = coding_job(run_id)
    result = _summary(job)
    target = Path(result["path"])
    directory = directory_for(job)
    # Always read the journal before the state. Each transition is committed
    # before publication. Anything after this watermark is in the subscribed queue.
    events = journal(directory)
    result.update(tasks=[], total_tasks=0, current_task_id=None, git=_git(directory),
                  recent_events=events, cursor=events[-1]["seq"] if events else 0,
                  report_ready=_inside(directory, "report.md").is_file())
    db = _inside(target, ".coding-agent", "coding-agent.db")
    if not db.is_file():
        if job["status"] == "completed":
            result["artifact_error"] = "项目数据库已移动或删除"
        return result
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone():
            return result
        run = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if not run:
            return result
        if run["session_id"] != job["session_id"] or run["source_revision"] != result["source_revision"]:
            raise HTTPException(409, "项目中的 Run 与本次需求版本不匹配")
        for key in ("status", "current_task_id", "total_tasks", "started_at", "finished_at", "error_message"):
            result[key] = run[key]
        for key in ("completed_task_ids", "failed_task_ids"):
            result[key] = json.loads(run[key])
        rows = conn.execute("SELECT * FROM tasks WHERE run_id=? ORDER BY order_index", (run_id,))
        for row in rows:
            task = dict(row)
            for key in ("verification_commands", "scope", "acceptance_criteria", "review_findings"):
                task[key] = json.loads(task[key])
            task["retries"] = max(0, task["attempts"] - 1)
            task["verification_summary"] = _read(
                directory, "tasks", task["id"], f"attempt-{task['attempts']}", "verification.log", tail=2048
            ) if task["attempts"] else ""
            result["tasks"].append(redact_data(task))
    if job["status"] == "failed" and result["status"] not in ("FAILED", "CANCELED"):
        result.update(status="FAILED", current_task_id=None, error_message=job["error"])
        for task in result["tasks"]:
            if task["status"] in ("RUNNING", "REVIEWING"):
                task["status"] = "FAILED"
            elif task["status"] == "PENDING":
                task["status"] = "SKIPPED"
    return result


def report(run_id: str) -> dict:
    run = snapshot(run_id)
    directory = run_dir(Path(run["path"]), run_id)
    if run["job_status"] not in TERMINAL:
        raise HTTPException(409, "执行尚未结束，请稍后读取报告")
    body = _read(directory, "report.md")
    if not body:
        raise HTTPException(404, run["error_message"] or "没有可用的验收报告")
    logs = []
    for task in run["tasks"]:
        attempts = []
        for number in range(1, min(task["attempts"], run["max_attempts"]) + 1):
            log = _read(directory, "tasks", task["id"], f"attempt-{number}", "verification.log")
            attempts.append({"attempt": number, "content": log})
        logs.append({"task_id": task["id"], "title": task["title"], "status": task["status"],
                     "attempts": attempts})
    return {"run_id": run_id, "report": body, "verification_logs": logs, "git": run["git"],
            "source_revision": run["source_revision"],
            "artifacts": json.loads(_read(directory, "artifacts.json") or "{}")}
