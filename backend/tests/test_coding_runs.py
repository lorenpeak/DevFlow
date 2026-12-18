"""Offline integration from document versions through the actual runner, SSE and SQLite."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from api.coding_runs import start_run, stream_events
from coding_engine.core.paths import run_dir
from coding_engine.executors.factory import ExecutorFactory
from coding_engine.schemas.task import ExecutionResult
from db import database
from services import job_bus
from services.coding_inputs import CodingRequest
from services.coding_runs import coding_job, directory_for, snapshot
from services.document_version_service import (
    VersionSourceKind, checkpoint, get_current_version, patch_current_metadata, sync_from_job,
    update_current_content,
)
from services.job_runner import _build_derived_from
from services.session_service import load_session_data_raw, save_session

PRD = "# Atlas\n支持书签收藏"
API = "GET /bookmarks"
PROMPT = "实现收藏和查询"
SECRET = "sk-example-secret-123456"


def seed() -> str:
    sid = save_session({"viewState": "review-prompts", "prdContent": PRD, "requirementsSummary": {
        "product_name": "Atlas", "mvp_features": [{"name": "书签收藏"}]}})["id"]
    prd = get_current_version(sid, "prd")
    payload = {"prd_content": PRD, "api_docs_content": API}
    for artifact, body in [("api-docs", API), ("prompts", PROMPT)]:
        dep = _build_derived_from(sid, artifact, payload)
        sync_from_job(sid, artifact, body, extra_metadata={"derived_from": dep})
    save_session({**load_session_data_raw(sid), "apiDocsContent": API, "promptsContent": PROMPT,
                  "prdBaselineConfirmed": True, "prdBaselineVersionId": prd["id"],
                  "prdBaselineVersionNo": 1,
                  "prdBaselineContentHash": hashlib.sha256(PRD.encode()).hexdigest()[:16]}, sid)
    return sid


class MockExecutor:
    def __init__(self):
        self.calls = []
        self.fail = False
        self.block = threading.Event()
        self.block.set()
        self.started = threading.Event()
        self.retry_verification = False

    def execute(self, task, context, on_output=None):
        self.calls.append((task, context))
        on_output(f"executor {task.order_index} attempt {context.attempt} api_key={SECRET}")
        self.started.set()
        if not self.block.wait(15):
            raise TimeoutError("mock timeout")
        if self.fail:
            return ExecutionResult(success=False, exit_code=2, summary="mock failure")
        # CommandReviewer really runs pytest in this disposable project.
        fail_test = self.retry_verification and context.attempt == 1
        Path(context.path, "test_acceptance.py").write_text(
            f"def test_acceptance():\n    assert {not fail_test}\n", encoding="utf8"
        )
        return ExecutionResult(success=True, exit_code=0, summary="implemented", stdout="done")


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_DIR", tmp_path)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "sessions.db")
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    database.init_db()
    mock = MockExecutor()
    monkeypatch.setattr(ExecutorFactory, "create", staticmethod(lambda name: mock))
    return seed(), tmp_path / "project", mock


@pytest.fixture
def client(workspace):
    from main import app

    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000)) as test:
        yield test


def wait_for_job(client, run_id):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        response = client.get(f"/api/coding-runs/{run_id}")
        assert response.status_code == 200, response.text
        if response.json()["job_status"] in ("completed", "failed"):
            return response.json()
        time.sleep(0.08)
    raise AssertionError("job failed to reach a terminal state")


def parse_frame(frame):
    return json.loads(next(line[6:] for line in frame.splitlines() if line.startswith("data: ")))


def test_success_review_retry_and_history(client, workspace):
    sid, path, mock = workspace
    mock.retry_verification = True
    history = f"/api/sessions/{sid}/coding-runs"
    state = client.get(history).json()["readiness"]
    assert state["ready"], state
    response = client.post(history, json={"path": str(path), "max_tasks": 1, "expected_revision": state["source_revision"]})
    assert response.status_code == 202, response.text
    rid = response.json()["run_id"]
    run = wait_for_job(client, rid)
    assert run["status"] == "SUCCESS", run
    assert [t["status"] for t in run["tasks"]] == ["PASSED"]
    assert run["tasks"][0]["retries"] == 1
    assert "1 passed" in run["tasks"][0]["verification_summary"]
    assert mock.calls[1][1].retry_feedback.failed_attempt == 1
    assert all(x in mock.calls[0][1].project_memory for x in (PRD, API, PROMPT))
    assert run["git"]["after"]["is_repository"] is False
    assert client.get(history).json()["runs"][0]["prd_version"] == 1
    directory = run_dir(path, rid)
    assert json.loads((directory / "plan.json").read_text("utf8"))["session_id"] == sid
    assert json.loads((directory / "source.json").read_text("utf8"))["source_revision"] == state["source_revision"]
    events = [json.loads(line) for line in (directory / "events.jsonl").read_text("utf8").splitlines()]
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert all(e["trace"]["api_doc_version"] == 1 for e in events)
    assert SECRET not in json.dumps(events)
    assert {"RUN_CREATED", "PLAN_CREATED", "TASK_STARTED", "TASK_RETRY_SCHEDULED",
            "EXECUTOR_OUTPUT", "REVIEW_FINISHED", "VERIFICATION_OUTPUT", "RUN_FINISHED"} <= {e["event_type"] for e in events}
    report = client.get(f"/api/coding-runs/{rid}/report").json()
    assert sid in report["report"]
    assert "metrics.json" in report["artifacts"]["sha256"]
    assert {s["phase"] for s in report["metrics"]["spans"]} == {"planner", "executor", "reviewer"}
    assert report["metrics"]["recovered"] == 1 and report["metrics"]["first_pass"] == 0
    assert report["metrics"]["cost"] is None and report["metrics"]["context_tokens_estimate"] > 0
    assert "coverage.json" in report["artifacts"]["sha256"]
    assert report["coverage"]["verified"] == 0
    assert run["tasks"][0]["verification_level"] == "VERIFIED"
    assert mock.calls[1][1].retry_feedback.review_findings
    first, second = report["verification_logs"][0]["attempts"]
    assert "1 failed" in first["content"] and "1 passed" in second["content"]
    manifest = report["artifacts"]
    assert manifest["source_revision"] == state["source_revision"] and manifest["run_id"] == rid
    files = manifest["sha256"]
    assert {"plan.json", "events.jsonl", "report.md", "source.json"} <= files.keys()
    assert sum(key.endswith("/executor.log") for key in files) == 2
    assert sum(key.endswith("/verification.log") for key in files) == 2
    for name, digest in files.items():
        assert hashlib.sha256((directory / name).read_bytes()).hexdigest() == digest
    with sqlite3.connect(path / ".coding-agent/coding-agent.db") as db:
        assert db.execute("SELECT session_id, prd_version, api_doc_version, prompts_version FROM runs").fetchone() == (sid, 1, 1, 1)
    replay = client.get(f"/api/coding-runs/{rid}/stream")
    assert replay.headers["content-type"].startswith("text/event-stream")
    assert parse_frame(replay.text)["run"]["tasks"][0]["retries"] == 1
    assert replay.text.endswith("data: [DONE]\n\n")
    assert SECRET not in replay.text


def test_failed_update_skips_and_preserves_memory(client, workspace):
    sid, path, mock = workspace
    mock.fail = True
    memory = path / ".coding-agent/memory.md"
    memory.parent.mkdir(parents=True)
    memory.write_text("keep convention\n<!-- devflow:begin -->old<!-- devflow:end -->\nfooter", encoding="utf8")
    response = client.post(f"/api/sessions/{sid}/coding-runs", json={"path": str(path), "mode": "update", "executor": "claude"})
    rid = response.json()["run_id"]
    run = wait_for_job(client, rid)
    assert run["status"] == "FAILED"
    assert [t["status"] for t in run["tasks"]] == ["FAILED", "SKIPPED", "SKIPPED"]
    assert len(mock.calls) == 2 and mock.calls[0][0].task_id == mock.calls[1][0].task_id
    assert sum(e["event_type"] == "TASK_SKIPPED" for e in run["recent_events"]) == 2
    assert client.get(f"/api/coding-runs/{rid}/report").json()["report"].count("SKIPPED") == 2
    text = memory.read_text("utf8")
    assert text.startswith("keep convention") and text.endswith("footer") and "old" not in text
    assert text.count("devflow:begin") == 1


def test_llm_planner_and_executor_share_confirmed_input(client, workspace, monkeypatch):
    from coding_engine.core.config import settings
    from coding_engine.llm.openai_client import OpenAIChatClient

    sid, path, mock = workspace
    requests = []

    def complete_json(_client, messages):
        requests.append(messages[-1].content)
        return json.dumps({"tasks": [{"title": "Implement bookmarks", "description": "Implement the API",
                                       "verification_commands": ["pytest -q"]}]})

    monkeypatch.setattr(settings, "openai_api_key", "test-placeholder")
    monkeypatch.setattr(OpenAIChatClient, "complete_json", complete_json)
    # Clarification can continue after the PRD was confirmed. It is not an input to this run.
    session = load_session_data_raw(sid)
    save_session({**session, "requirementsSummary": {"product_name": "unconfirmed draft"}}, sid)
    response = client.post(f"/api/sessions/{sid}/coding-runs", json={"path": str(path), "planner": "llm"})
    assert response.status_code == 202, response.text
    run = wait_for_job(client, response.json()["run_id"])
    assert run["status"] == "SUCCESS" and run["planner"] == "llm"
    assert [t["title"] for t in run["tasks"]] == ["Implement bookmarks"]
    assert len(requests) == 1
    for text in (requests[0], mock.calls[0][1].project_memory):
        assert all(body in text for body in (PRD, API, PROMPT))
        assert "unconfirmed draft" not in text


@pytest.mark.parametrize("slow_reader", [False, True])
def test_live_sse_reconnect_no_gap_and_frozen_context(workspace, monkeypatch, slow_reader):
    sid, path, mock = workspace
    mock.block.clear()
    mock.fail = True

    async def check():
        req = CodingRequest(path=str(path), max_tasks=3)
        rid = (await start_run(sid, req))["run_id"]
        try:
            assert await asyncio.to_thread(mock.started.wait, 8)
            with pytest.raises(HTTPException) as conflict:
                await start_run(sid, req)
            assert conflict.value.status_code == 409
            directory = directory_for(coding_job(rid))
            initial = stream_events(rid, directory)
            first = parse_frame(await anext(initial))
            assert first["type"] == "snapshot"
            assert [t["status"] for t in first["run"]["tasks"]] == ["RUNNING", "PENDING", "PENDING"]
            await initial.aclose()
            assert rid not in job_bus._subscribers
            update_current_content(sid, "prompts", "new content", VersionSourceKind.AUTO_SAVE)
            if slow_reader:
                monkeypatch.setattr("api.coding_runs.subscribe", lambda key, maxsize: job_bus.subscribe(key, maxsize=2))
            resumed = stream_events(rid, directory)
            restored = parse_frame(await anext(resumed))["run"]
            assert restored["cursor"] >= first["run"]["cursor"]
            assert restored["recent_events"][-1]["event_type"] == "EXECUTOR_OUTPUT"
            mock.block.set()
            if slow_reader:
                # Let the entire run overflow a two-entry subscriber queue.
                while (await asyncio.to_thread(coding_job, rid))["status"] != "failed":
                    await asyncio.sleep(0.05)
            frames = [parse_frame(frame) async for frame in resumed if "[DONE]" not in frame and frame.startswith(("id:", "data:"))]
            progress = [f for f in frames if f["type"] == "progress"]
            assert [f["seq"] for f in progress] == list(range(restored["cursor"] + 1, frames[-1]["run"]["cursor"] + 1))
            assert progress[-1]["event_type"] == "RUN_FAILED"
            assert {"REVIEW_FINISHED", "EXECUTOR_OUTPUT", "TASK_RETRY_SCHEDULED", "TASK_SKIPPED"} <= {f["event_type"] for f in progress}
            assert frames[-1]["type"] == "done"
            assert rid not in job_bus._subscribers
            assert PROMPT in mock.calls[-1][1].project_memory and "new content" not in mock.calls[-1][1].project_memory
            assert snapshot(rid)["tasks"][-1]["status"] == "SKIPPED"
        finally:
            mock.block.set()

    asyncio.run(asyncio.wait_for(check(), 30))


@pytest.mark.parametrize("cause", ["stale-prd", "same-version", "missing", "skipped", "failed", "baseline", "race"])
def test_block_invalid_inputs_before_touching_disk(client, workspace, cause):
    sid, path, mock = workspace
    url = f"/api/sessions/{sid}/coding-runs"
    state = client.get(url).json()["readiness"]
    if cause == "stale-prd":
        checkpoint(sid, "prd", PRD)
    elif cause == "same-version":
        update_current_content(sid, "api-docs", "GET /changed", VersionSourceKind.AUTO_SAVE)
        save_session({**load_session_data_raw(sid), "apiDocsContent": "GET /changed"}, sid)
    elif cause == "missing":
        with database.get_connection() as conn:
            conn.execute("DELETE FROM documents WHERE doc_type='api-docs'")
            conn.commit()
    elif cause == "skipped":
        patch_current_metadata(sid, "prompts", {"derived_from": {"prd_version_no": 1, "api_docs_skipped": True}})
    elif cause == "failed":
        patch_current_metadata(sid, "prompts", {"job_status": "failed"})
    elif cause == "baseline":
        save_session({**load_session_data_raw(sid), "prdBaselineConfirmed": False}, sid)
    else:
        save_session({**load_session_data_raw(sid), "promptsContent": "changed"}, sid)
    response = client.post(url, json={"path": str(path), "expected_revision": state["source_revision"]})
    assert response.status_code == 409
    assert not path.exists() and mock.calls == [] and not client.get(url).json()["runs"]


def test_route_guards(client, workspace):
    sid, path, _ = workspace
    url = f"/api/sessions/{sid}/coding-runs"
    assert client.post(url, json={"path": "../bad"}).status_code == 422
    assert client.post(url, json={"path": str(path), "mode": "update"}).status_code == 422
    assert client.post(url, json={"path": str(path)}, headers={"Origin": "https://external.example"}).status_code == 403
    assert client.post("/api/jobs", json={"session_id": sid, "artifact": "coding", "payload": {}}).status_code == 400
    assert client.get("/api/coding-runs/unknown").status_code == 404
    assert not path.exists()


def test_repeated_assertion_stops_before_fourth_attempt(client, workspace, monkeypatch):
    sid, path, mock = workspace

    def fail_assertion(task, context, on_output=None):
        Path(context.path, "test_contract.py").write_text("def test_contract(): assert 422 == 200")
        return ExecutionResult(success=True, exit_code=0, summary="done")

    monkeypatch.setattr(mock, "execute", fail_assertion)
    response = client.post(f"/api/sessions/{sid}/coding-runs",
                           json={"path": str(path), "max_attempts": 4, "max_tasks": 2})
    run = wait_for_job(client, response.json()["run_id"])
    assert [t["status"] for t in run["tasks"]] == ["FAILED", "SKIPPED"]
    assert run["tasks"][0]["attempts"] == 2
    assert "连续两次" in run["tasks"][0]["review_summary"]
