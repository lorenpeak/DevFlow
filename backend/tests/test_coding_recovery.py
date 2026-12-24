"""Cover the gap between committing project state and completing the central job."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from coding_engine.core.paths import db_path, run_dir
from coding_engine.db.session import create_session_factory, open_existing_session_factory
from coding_engine.executors.factory import ExecutorFactory
from coding_engine.models.run import Run
from coding_engine.models.task import Task
from coding_engine.services.progress_service import ProgressService
from db import database
from services.coding_inputs import CodingRequest, reserve_job
from services.coding_recovery import _committed_outcome
from services.coding_resume import ResumeRequest, reserve_resume
from services.coding_runs import coding_job, journal, report, snapshot
from services.job_runner import run_coding_job
from services.job_service import update_job
from tests.test_coding_runs import MockExecutor, seed, workspace  # noqa: F401


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_DIR", tmp_path)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "sessions.db")
    database.init_db()
    target = tmp_path / "project"
    sid = seed()
    rid = reserve_job(sid, CodingRequest(path=str(target)))
    payload = json.loads(coding_job(rid)["payload_json"])
    return target, rid, payload


def persist_interrupted(target, rid, payload, *, complete):
    directory = run_dir(target, rid)
    directory.mkdir(parents=True)
    state = "SUCCESS" if complete else "RUNNING"
    with create_session_factory(target)() as session:
        task_states = ("PASSED",) if complete else ("PASSED", "REVIEWING", "PENDING")
        run = Run(id=rid, path=str(target), command="create", strategy_name="skeleton-first",
                  max_tasks=3, executor_type="codex", status=state, total_tasks=len(task_states),
                  current_task_id=None if complete else "task2", **payload["trace"])
        session.add(run)
        for n, status in enumerate(task_states, start=1):
            session.add(Task(id=f"task{n}", run_id=rid, order_index=n, title=f"Task {n}", description="work",
                             executor_type="codex", status=status, attempts=int(status != "PENDING")))
        session.commit()
    progress = ProgressService(rid, directory, "silent", trace=payload["trace"])
    progress.emit("RUN_CREATED", "create")
    progress.emit("RUN_FINISHED" if complete else "REVIEW_STARTED", state)
    update_job(rid, status="running", phase="executing")
    return directory


@pytest.mark.parametrize("complete", [True, False])
def test_restart_reconciles_project_and_job(prepared, complete):
    target, rid, payload = prepared
    directory = persist_interrupted(target, rid, payload, complete=complete)
    with (directory / "events.jsonl").open("ab") as file:
        file.write(b'{"partial":')
    database.init_db()
    after = snapshot(rid)
    if complete:
        assert after["status"] == "SUCCESS" and after["job_status"] == "completed"
        assert [t["status"] for t in after["tasks"]] == ["PASSED"]
        assert journal(directory)[-1]["event_type"] == "RUN_FINISHED"
    else:
        assert after["status"] == "FAILED" and after["job_status"] == "failed"
        assert [t["status"] for t in after["tasks"]] == ["PASSED", "FAILED", "SKIPPED"]
        assert after["failed_task_ids"] == ["task2"]
        assert after["current_task_id"] is None
        with open_existing_session_factory(target)() as session:
            assert session.get(Task, "task3").status == "SKIPPED"
        assert "服务重启" in report(rid)["report"]
        assert journal(directory)[-1]["event_type"] == "RUN_FAILED"
    assert after["report_ready"] and (directory / "artifacts.json").exists()
    events = journal(directory)
    assert [event["seq"] for event in events] == list(range(1, len(events) + 1))
    database.init_db()
    assert journal(directory) == events


def test_restart_after_complete_event_without_newline(prepared):
    target, rid, payload = prepared
    directory = persist_interrupted(target, rid, payload, complete=False)
    path = directory / "events.jsonl"
    path.write_bytes(path.read_bytes().rstrip(b"\r\n"))
    database.init_db()
    events = journal(directory)
    assert events[1]["event_type"] == "REVIEW_STARTED"
    assert [event["seq"] for event in events] == list(range(1, len(events) + 1))


def _interrupt_worker():
    """Simulate an abrupt process exit without unwinding any error handlers."""
    database.DB_PATH = Path(sys.argv[1])
    database.DB_DIR = database.DB_PATH.parent
    ExecutorFactory.create = staticmethod(lambda name: MockExecutor())
    emit = ProgressService.emit

    def interrupt(self, event_type, message, **kwargs):
        if event_type == "REVIEW_FINISHED" and message == "PASSED":
            os._exit(47)
        return emit(self, event_type, message, **kwargs)

    ProgressService.emit = interrupt
    asyncio.run(run_coding_job(sys.argv[2]))


@pytest.mark.parametrize("recheck", [False, True])
def test_worker_exits_after_review_commit_before_run_commit(workspace, recheck):
    sid, target, mock = workspace
    rid = reserve_job(sid, CodingRequest(path=str(target), max_tasks=2 if recheck else 1, max_attempts=1))
    if recheck:
        mock.fail = True
        asyncio.run(run_coding_job(rid))
        failed = snapshot(rid)
        (target / "test_ok.py").write_text("def test_ok(): assert True\n", encoding="utf8")
        rid = reserve_resume(rid, ResumeRequest(action="recheck", task_id=failed["tasks"][0]["id"],
                                                expected_revision=failed["source_revision"]))

    worker = "from tests.test_coding_recovery import _interrupt_worker; _interrupt_worker()"
    child = subprocess.run([sys.executable, "-B", "-c", worker, str(database.DB_PATH), rid],
                           cwd=Path(__file__).resolve().parents[1], timeout=90)
    assert child.returncode == 47
    assert snapshot(rid)["status"] == "RUNNING"
    database.init_db()
    after = snapshot(rid)
    expected = "PAUSED" if recheck else "SUCCESS"
    assert after["status"] == expected and after["job_status"] == "completed"
    assert [t["status"] for t in after["tasks"]] == (["PASSED", "PENDING"] if recheck else ["PASSED"])
    assert after["current_task_id"] is None and not after["failed_task_ids"]
    assert coding_job(rid)["result"]["passed_count"] == 1
    assert f"Status: {expected}" in report(rid)["report"]
    directory = run_dir(target, rid)
    events = journal(directory)
    assert events[-1]["event_type"] == ("RUN_PAUSED" if recheck else "RUN_FINISHED")
    assert sum(e["event_type"] == "REPORT_CREATED" for e in events) == 1
    manifest = (directory / "artifacts.json").read_bytes()
    database.init_db()
    assert journal(directory) == events and (directory / "artifacts.json").read_bytes() == manifest


def test_recheck_cannot_settle_from_inheritance_or_incomplete_plan():
    run = Run(status="RUNNING", total_tasks=2, resume_action="recheck", parent_run_id="old")
    recovery = {"parent_run_id": "old", "action": "recheck", "start_index": 1}
    first = Task(order_index=1, status="PASSED", review_status="PASSED", attempts=0)
    tail = Task(order_index=2, status="PENDING", attempts=0)
    assert _committed_outcome(run, [first, tail], recovery) is None
    first.attempts = 1
    first.review_findings = [{"kind": "verification_command", "status": "PASSED"}]
    assert _committed_outcome(run, [first], recovery) is None
    tail.order_index = 3
    assert _committed_outcome(run, [first, tail], recovery) is None


def test_restart_of_reserved_job_without_target_does_not_create_project(prepared):
    target, rid, _ = prepared
    database.init_db()
    assert snapshot(rid)["status"] == "FAILED"
    assert not target.exists()


def test_migrate_existing_project_retains_the_original_run(tmp_path):
    import sqlite3

    target = tmp_path / "legacy"
    with create_session_factory(target)() as session:
        session.add(Run(id="original", command="create", path=str(target), strategy_name="skeleton-first",
                        max_tasks=1, executor_type="codex", status="SUCCESS"))
        session.add(Task(id="legacy-task", run_id="original", title="first", description="done", order_index=1,
                         executor_type="codex", status="PASSED"))
        session.commit()
    # Reproduce the original Coding-Harness schema before opening it as a DevFlow project.
    with sqlite3.connect(db_path(target)) as conn:
        for field in ("session_id", "prd_version", "api_doc_version", "prompts_version", "planner_type", "source_revision"):
            conn.execute(f"ALTER TABLE runs DROP COLUMN {field}")
        conn.execute("ALTER TABLE tasks DROP COLUMN attempts")
    for _ in range(2):
        with open_existing_session_factory(target)() as session:
            run = session.get(Run, "original")
            assert run.status == "SUCCESS" and run.session_id is None
            assert session.get(Task, "legacy-task").status == "PASSED"
