"""The Job UUID is the Run UUID. The session DB locates each project's own SQLite history."""
from collections import deque
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import stat

from fastapi import HTTPException

from coding_engine.core.paths import run_dir
from coding_engine.services.diagnostics import diagnose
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
    if row["phase"] == "paused":
        status["completed"] = "PAUSED"
    proof = json.loads(row["result_json"] or "{}")
    recovery = proof.get("effective_recovery") or payload.get("recovery") or {}
    return {
        "id": row["id"], "job_id": row["id"], **payload["trace"],
        "parent_run_id": recovery.get("parent_run_id"), "resume_action": recovery.get("action"),
        "start_index": recovery.get("start_index"), "plan_pinned": bool(proof.get("plan_sha256")),
        "status": "PLANNING" if row["status"] == "running" and row["phase"] == "planning" else status[row["status"]],
        "job_status": row["status"], "error_message": row["error"], "created_at": row["created_at"],
        **{k: payload[k] for k in ("path", "mode", "planner", "strategy", "executor", "max_tasks", "max_attempts")},
    }


def list_runs(session_id: str) -> dict:
    with get_connection() as conn:
        conn.execute("BEGIN")
        readiness, _ = resolve_documents(conn, session_id)
        rows = conn.execute("""
            SELECT id, status, phase, created_at, error, payload_json, result_json FROM generation_jobs
            WHERE session_id=? AND artifact='coding' ORDER BY created_at DESC, rowid DESC
        """, (session_id,))
        return {"readiness": readiness, "runs": [_summary(row) for row in rows]}


def _inside(directory: Path, *parts: str) -> Path:
    # Never follow redirected logs or databases. On Windows realpath on a
    # nonexistent leaf can return a transient alias while its parent is created.
    # Check each existing component with lstat, rejecting junctions as well.
    def conflict():
        return HTTPException(409, "项目物料路径已变化，请检查目录和链接")

    item = directory
    for part in parts:
        if not part or part in (".", "..") or Path(part).name != part or ":" in part:
            raise conflict()
        item /= part
    current = item
    while True:
        try:
            info = current.lstat()
        except FileNotFoundError:
            if current == current.parent:
                raise conflict()
            current = current.parent
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise conflict()
        try:
            resolved = current.resolve(strict=True)
        except FileNotFoundError:
            if current == current.parent:
                raise conflict()
            current = current.parent
            continue
        if resolved != current:
            raise conflict()
        break
    return item


def _read(directory: Path, *parts: str, tail: int = 0) -> str:
    path = _inside(directory, *parts)
    if not path.is_file():
        return ""
    with path.open("rb") as stream:
        if tail:
            stream.seek(max(0, path.stat().st_size - tail))
        return redact_text(stream.read().decode("utf8", errors="replace"))


def _read_object(directory: Path, *parts: str) -> dict:
    """Redact structured data after parsing, so quoting stays valid."""
    path = _inside(directory, *parts)
    try:
        data = json.loads(path.read_text(encoding="utf8"))
        return redact_data(data) if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _git(directory: Path) -> dict:
    return {key: _read_object(directory, f"git_{key}.json") or None for key in ("before", "after", "commit")}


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


def _attempt_info(directory: Path, task: dict, executor: str) -> None:
    """Also surface actionable errors for v1 runs, without rewriting sealed files."""
    parts = ("tasks", task["id"])
    task["preflight"] = _read_object(directory, *parts, "preflight.json")
    if not task["attempts"]:
        return
    last = f"attempt-{task['attempts']}"
    task["verification_summary"] = _read(directory, *parts, last, "verification.log", tail=2048)
    if task["status"] != "FAILED":
        return
    detail = next((f for f in task["review_findings"] if f.get("kind") == "diagnostic"), None)
    if not detail:
        code = task.get("executor_exit_code")
        if code:
            detail = diagnose(_read(directory, *parts, last, "executor.log", tail=6000),
                              "execution", executor, code)
        else:
            detail = diagnose(task["verification_summary"], "verification", executor)
    if detail:
        task["diagnostic"] = detail
        if "Executor basic check failed" in (task["review_summary"] or ""):
            task["review_summary"] = detail["message"] + " 验收命令未执行。"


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
        if "resume_action" in run.keys() and run["resume_action"]:
            result["resume_action"] = run["resume_action"]
        rows = conn.execute("SELECT * FROM tasks WHERE run_id=? ORDER BY order_index", (run_id,))
        for row in rows:
            task = dict(row)
            for key in ("verification_commands", "scope", "acceptance_criteria", "review_findings"):
                task[key] = json.loads(task[key])
            from coding_engine.reviewers.counts import grade
            task["verification_level"] = grade(task["status"], task["review_findings"] or [])
            task["retries"] = max(0, task["attempts"] - 1)
            task["verification_summary"] = ""
            _attempt_info(directory, task, result["executor"])
            if task.get("diagnostic") and result["error_message"] == "存在未通过的任务":
                result["error_message"] = f"任务 {task['order_index']} 未通过。{task['diagnostic']['message']}"
            result["tasks"].append(redact_data(task))
        result["completed_task_ids"] = [t["id"] for t in result["tasks"] if t["status"] == "PASSED"]
    if job["status"] == "failed" and result["status"] not in ("FAILED", "CANCELED"):
        result.update(status="FAILED", current_task_id=None, error_message=job["error"])
        for task in result["tasks"]:
            if task["status"] in ("RUNNING", "REVIEWING"):
                task["status"] = "FAILED"
            elif task["status"] == "PENDING":
                task["status"] = "SKIPPED"
    return result


def _inherited_verification(run: dict, task: dict, cache: dict) -> dict | None:
    """Link back to the attempt that passed, even across multiple continuations."""
    child = run["id"]
    index = task["order_index"] - 1
    if task["attempts"] or not task.get("source_task_id") or task["status"] != "PASSED" or index < 0:
        return None
    seen = set()
    while child and child not in seen:
        seen.add(child)
        if child not in cache:
            try:
                job = coding_job(child)
            except HTTPException as exc:
                if exc.status_code == 404:
                    return None
                raise
            payload = json.loads(job["payload_json"])
            if (job["session_id"] != run["session_id"] or payload["path"] != run["path"]
                    or payload["trace"]["source_revision"] != run["source_revision"]):
                return None
            cache[child] = payload.get("recovery", {})
        checkpoint = cache[child]
        tasks = checkpoint.get("plan", {}).get("tasks", [])
        if index >= len(tasks) or index + 1 >= checkpoint["start_index"]:
            return None
        child = checkpoint["parent_run_id"]
        task_id = tasks[index]["task_id"]
        if len(seen) == 1 and task_id != task["source_task_id"]:
            return None
        directory = run_dir(Path(run["path"]), child)
        parts = ("tasks", task_id)
        attempts = _read_object(directory, *parts, "attempts.json").get("attempts")
        if isinstance(attempts, list) and attempts:
            last = attempts[-1]
            if not isinstance(last, dict) or last.get("outcome") != "PASSED":
                return None
            return {"run_id": child, "task_id": task_id, "kind": last.get("kind", "attempt"),
                    "content": _read(directory, *parts, f"attempt-{len(attempts)}", "verification.log")}
    return None


def report(run_id: str) -> dict:
    run = snapshot(run_id)
    directory = run_dir(Path(run["path"]), run_id)
    if run["job_status"] not in TERMINAL:
        raise HTTPException(409, "执行尚未结束，请稍后读取报告")
    body = _read(directory, "report.md")
    if not body:
        raise HTTPException(404, run["error_message"] or "没有可用的验收报告")
    logs = []
    checkpoints = {}
    for task in run["tasks"]:
        attempts = []
        history = _read_object(directory, "tasks", task["id"], "attempts.json").get("attempts", [])
        for number in range(1, min(task["attempts"], run["max_attempts"]) + 1):
            log = _read(directory, "tasks", task["id"], f"attempt-{number}", "verification.log")
            record = history[number - 1] if isinstance(history, list) and number <= len(history) else {}
            kind = record.get("kind") if isinstance(record, dict) else None
            record = record if isinstance(record, dict) else {}
            executed = record.get("executor_success")
            exit_code = record.get("executor_exit_code")
            issue = None
            if executed is False:
                issue = diagnose(_read(directory, "tasks", task["id"], f"attempt-{number}", "executor.log",
                                       tail=6000), "execution", run["executor"], exit_code)
            elif record.get("review_status") == "FAILED":
                issue = diagnose(log, "verification", run["executor"])
            attempts.append({"attempt": number, "content": log, "kind": kind or "attempt",
                             "commands": record.get("commands"), "executor_success": executed,
                             "executor_exit_code": exit_code, "diagnostic": issue})
        if task.get("diagnostic") and task["diagnostic"]["message"] not in body:
            body += f"\n\n## 任务 {task['order_index']} · 日志诊断\n\n{task['diagnostic']['message']}\n"
        logs.append({"task_id": task["id"], "title": task["title"], "status": task["status"],
                     "attempts": attempts, "preflight": task.get("preflight"), "source_task_id": task.get("source_task_id"),
                     "inherited": _inherited_verification(run, task, checkpoints)})
    return {"run_id": run_id, "coverage": _read_object(directory, "coverage.json"),
            "metrics": _read_object(directory, "metrics.json"), "report": body, "verification_logs": logs, "git": run["git"],
            "source_revision": run["source_revision"],
            "artifacts": _read_object(directory, "artifacts.json")}
