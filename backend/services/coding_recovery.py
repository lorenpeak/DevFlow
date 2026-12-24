"""Settle interrupted single-worker jobs from the project's last committed transaction."""
import json
import logging
from pathlib import Path

from coding_engine.core.paths import db_path
from coding_engine.db.session import open_existing_session_factory
from coding_engine.domain.enums import RunStatus, TaskStatus
from coding_engine.domain.state_machine import WorkflowStateMachine
from coding_engine.models.run import Run
from coding_engine.models.task import Task
from coding_engine.repositories.task_repository import TaskRepository
from coding_engine.services.progress_service import ProgressService
from coding_engine.services.project_context import seal_artifacts
from coding_engine.services.report_service import ReportService
from coding_engine.utils.redaction import redact_text
from services.coding_runs import _inside, coding_job, directory_for, journal
from services.job_service import update_job

logger = logging.getLogger(__name__)
INTERRUPTED = "服务重启，编码任务中断"


def _committed_outcome(run: Run, tasks: list[Task], recovery: dict) -> RunStatus | None:
    """Recognize only the window after task commit and before run finalization."""
    if (run.status != RunStatus.RUNNING or not tasks or len(tasks) != run.total_tasks
            or any(t.order_index != n for n, t in enumerate(tasks, 1))):
        return None
    passed = sum(t.status == TaskStatus.PASSED for t in tasks)
    if not passed or any(t.status != TaskStatus.PASSED for t in tasks[:passed]):
        return None
    last = tasks[passed - 1]
    if not last.attempts or last.review_status != "PASSED":
        return None  # An inherited prefix cannot prove this worker performed a check.
    if passed == len(tasks):
        return RunStatus.SUCCESS
    if (run.resume_action == recovery.get("action") == "recheck"
            and run.parent_run_id and run.parent_run_id == recovery.get("parent_run_id")
            and recovery.get("start_index") == passed and last.attempts == 1
            and any(f.get("kind") == "verification_command" and f.get("status") == "PASSED"
                    for f in last.review_findings or [])
            and all(t.status == TaskStatus.PENDING and not t.attempts for t in tasks[passed:])):
        return RunStatus.PAUSED
    return None


def _settle(job: dict) -> str | None:
    payload = json.loads(job["payload_json"])
    target = Path(payload["path"])
    database = db_path(target)
    directory = directory_for(job)
    if database.resolve() != database or not database.is_file() or not directory.is_dir():
        return INTERRUPTED
    with open_existing_session_factory(target)() as session:
        run = session.get(Run, job["id"])
        if not run or run.session_id != job["session_id"] or run.source_revision != payload["trace"]["source_revision"]:
            return "无法匹配项目内的 Run 与需求版本"
        progress = ProgressService(run.id, directory, "silent", trace=payload["trace"])
        # A complete final object without its newline must count toward the
        # watermark. A truncated object remains on disk but journal skips it.
        path = _inside(directory, "events.jsonl")
        if path.is_file() and path.stat().st_size:
            with path.open("rb+") as stream:
                stream.seek(-1, 2)
                if stream.read(1) != b"\n":
                    stream.write(b"\n")
        events = journal(directory)
        progress.seq = events[-1]["seq"] if events else 0
        tasks = TaskRepository(session).list_by_run(run.id)
        terminal = run.status in (RunStatus.SUCCESS, RunStatus.FAILED, RunStatus.CANCELED, RunStatus.PAUSED)
        if not terminal:
            machine = WorkflowStateMachine()
            outcome = _committed_outcome(run, tasks, payload.get("recovery") or {})
            if outcome:
                run.current_task_id = None
                machine.transition_run(run, outcome, failed_task_ids=[],
                                       completed_task_ids=[t.id for t in tasks if t.status == TaskStatus.PASSED])
                changed = []
            else:
                changed = machine.fail_unfinished_run(run, tasks, INTERRUPTED)
            session.commit()
            for task in changed:
                kind = "TASK_SKIPPED" if task.status == TaskStatus.SKIPPED else "TASK_FINISHED"
                progress.emit(kind, task.status, task_id=task.id)
        error = None if run.status in (RunStatus.SUCCESS, RunStatus.PAUSED) else run.error_message or INTERRUPTED
        final_event = "RUN_PAUSED" if run.status == RunStatus.PAUSED else "RUN_FAILED" if error else "RUN_FINISHED"
        last_event = events[-1].get("event_type") if events else None
        if not terminal or not (directory / "report.md").is_file():
            ReportService().generate(run, tasks, directory)
            if last_event not in (final_event, "REPORT_CREATED"):
                progress.emit("REPORT_CREATED", "report.md")
        if last_event != final_event:
            progress.emit(final_event, error or "success")
        seal_artifacts(directory, payload["trace"])
        job["paused"] = run.status == RunStatus.PAUSED
        job["passed_count"] = sum(t.status == TaskStatus.PASSED for t in tasks)
        return error


def recover_job(job_id: str) -> None:
    job = {}
    try:
        job = coding_job(job_id)
        error = _settle(job)
    except Exception as exc:
        logger.exception("Failed to reconcile coding run %s", job_id)
        error = f"{INTERRUPTED}，物料恢复失败。{redact_text(exc)}"
    status = "failed" if error else "completed"
    result = {**(job.get("result") or {}), "type": "error" if error else "done", "run_id": job_id, "message": error}
    if "passed_count" in job:
        result["passed_count"] = job["passed_count"]
    update_job(job_id, status=status, phase="paused" if job.get("paused") else "done",
               error=error, result_json=json.dumps(result, ensure_ascii=False))
