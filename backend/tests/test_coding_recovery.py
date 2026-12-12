"""Cover the gap between committing project state and completing the central job."""
import json

import pytest

from coding_engine.core.paths import db_path, run_dir
from coding_engine.db.session import create_session_factory, open_existing_session_factory
from coding_engine.models.run import Run
from coding_engine.models.task import Task
from coding_engine.services.progress_service import ProgressService
from db import database
from services.coding_inputs import CodingRequest, reserve_job
from services.coding_runs import coding_job, journal, report, snapshot
from services.job_service import update_job
from tests.test_coding_runs import seed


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
