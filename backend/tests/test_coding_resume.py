"""Recovery uses the original project plan and real local commands, without live model requests."""
import hashlib
import json
from pathlib import Path
import shutil

import pytest

from coding_engine.core.paths import run_dir
from coding_engine.planners.simple import SimplePlanner
from coding_engine.schemas.task import ExecutionResult
from db import database
from services.coding_runs import coding_job, snapshot
from services.document_version_service import VersionSourceKind, update_current_content
from tests.test_coding_runs import client, workspace, wait_for_job, parse_frame  # noqa: F401


def start_failed(client, workspace, monkeypatch, *, quota=False, node=False):
    sid, target, mock = workspace

    def fail(task, context, on_output=None):
        mock.calls.append((task, context))
        on_output("Partial implementation")
        if node:
            (target / "package.json").write_text(json.dumps({
                "name": "fixture", "private": True, "scripts": {"build": "node -e \"process.exit(0)\""},
            }), encoding="utf8")
            (target / "tests").mkdir(exist_ok=True)
            (target / "tests/config.test.mjs").write_text(
                "import test from 'node:test'; test('config', () => {});", encoding="utf8")
        return ExecutionResult(success=False, exit_code=1, summary="Codex execution failed",
                               stdout="ERROR: You've hit your usage limit. sk-sample-key-11111" if quota else "error")

    with monkeypatch.context() as patch:
        patch.setattr(mock, "execute", fail)
        if node:
            patch.setattr(SimplePlanner, "uses_npm", staticmethod(lambda _: True))
        response = client.post(f"/api/sessions/{sid}/coding-runs",
                               json={"path": str(target), "max_attempts": 2, "max_tasks": 3})
        assert response.status_code == 202
        result = wait_for_job(client, response.json()["run_id"])
        assert [t["status"] for t in result["tasks"]] == ["FAILED", "SKIPPED", "SKIPPED"]
        assert not result["completed_task_ids"]
        return result


def submit(client, original, action, **extra):
    url = f"/api/coding-runs/{original['id']}/resume"
    task = next(t for t in original["tasks"] if t["status"] != "PASSED")
    return client.post(url, json={"action": action, "task_id": task["id"],
                                  "expected_revision": original["source_revision"], **extra})


def recover(client, original, action):
    resp = submit(client, original, action)
    assert resp.status_code == 202, resp.text
    result = wait_for_job(client, resp.json()["run_id"])
    assert result["id"] != original["id"] and result["parent_run_id"] == original["id"]
    assert result["source_revision"] == original["source_revision"]
    return result


def test_quota_recheck_resume_no_replan_preserves_history(client, workspace, monkeypatch):
    _, path, mock = workspace
    original = start_failed(client, workspace, monkeypatch, quota=True)
    root = run_dir(path, original["id"])
    before = {f: hashlib.sha256(f.read_bytes()).hexdigest() for f in root.rglob("*") if f.is_file()}
    assert len(mock.calls) == 1
    assert original["tasks"][0]["diagnostic"]["code"] == "quota"
    assert "额度" in original["error_message"]
    assert "TASK_RETRY_SCHEDULED" not in {x["event_type"] for x in original["recent_events"]}
    assert "sk-sample-key-11111" not in (root / "events.jsonl").read_text("utf8")
    (path / "test_acceptance.py").write_text("def test_ok(): assert True\n", encoding="utf8")
    (path / "original.txt").write_text("retain", encoding="utf8")
    mock.calls.clear()
    monkeypatch.setattr(SimplePlanner, "plan", lambda *a, **kw: pytest.fail("must not replan"))
    paused = recover(client, original, "recheck")
    assert paused["status"] == "PAUSED" and paused["job_status"] == "completed"
    assert [t["status"] for t in paused["tasks"]] == ["PASSED", "PENDING", "PENDING"]
    assert not mock.calls
    assert paused["tasks"][0]["executor_exit_code"] is None
    assert "1 passed" in paused["tasks"][0]["verification_summary"]
    assert not list(run_dir(path, paused["id"]).rglob("executor.log"))
    assert "RUN_PAUSED" in [x["event_type"] for x in paused["recent_events"]]
    assert client.get(f"/api/sessions/{original['session_id']}/coding-runs").json()["runs"][0]["status"] == "PAUSED"
    assert submit(client, original, "retry").status_code == 409
    assert submit(client, paused, "retry").status_code == 409
    frames = client.get(f"/api/coding-runs/{paused['id']}/stream").text
    assert parse_frame(frames)["run"]["status"] == "PAUSED"
    resumed = recover(client, paused, "continue")
    assert resumed["status"] == "SUCCESS", resumed["error_message"]
    assert [item.order_index for item, _ in mock.calls] == [2, 3]
    assert mock.calls[0][1].completed_tasks[0].title == original["tasks"][0]["title"]
    assert resumed["tasks"][0]["attempts"] == 0
    first_log = client.get(f"/api/coding-runs/{resumed['id']}/report").json()["verification_logs"][0]
    assert first_log["attempts"] == []
    assert first_log["inherited"]["run_id"] == paused["id"]
    assert first_log["inherited"]["kind"] == "recheck"
    assert "1 passed" in first_log["inherited"]["content"]
    assert [t["source_task_id"] for t in resumed["tasks"]] == [t["id"] for t in paused["tasks"]]
    assert [t["title"] for t in resumed["tasks"]] == [t["title"] for t in original["tasks"]]
    assert (path / "original.txt").read_text("utf8") == "retain"
    assert all(hashlib.sha256(f.read_bytes()).hexdigest() == digest for f, digest in before.items())
    assert snapshot(original["id"])["status"] == "FAILED"
    refused = client.post(f"/api/coding-runs/{resumed['id']}/resume", json={
        "task_id": resumed["tasks"][0]["id"], "action": "retry", "expected_revision": resumed["source_revision"],
    })
    assert refused.status_code == 409


def test_combined_recheck_stops_on_failure_then_continues_at_two(client, workspace, monkeypatch):
    _, path, mock = workspace
    original = start_failed(client, workspace, monkeypatch)
    assert len(mock.calls) == 2
    mock.calls.clear()
    check = path / "test_acceptance.py"
    check.write_text("def test_existing(): assert False\n", encoding="utf8")
    failed = recover(client, original, "recheck_and_resume")
    assert failed["status"] == "FAILED" and failed["tasks"][0]["attempts"] == 1
    assert not mock.calls and failed["tasks"][1]["status"] == "SKIPPED"
    check.write_text("def test_existing(): assert True\n", encoding="utf8")
    passed = recover(client, failed, "recheck_and_resume")
    assert passed["status"] == "SUCCESS", passed["error_message"]
    assert [item.order_index for item, _ in mock.calls] == [2, 3]
    timeline = passed["recent_events"]
    first = passed["tasks"][0]["id"]
    assert not any(e["task_id"] == first and e["event_type"] == "TASK_EXECUTED" for e in timeline)
    assert [t["status"] for t in passed["tasks"]] == ["PASSED"] * 3
    report = client.get(f"/api/coding-runs/{passed['id']}/report").json()
    assert report["verification_logs"][0]["attempts"][0]["kind"] == "recheck"
    assert "独立复验" in report["report"] and failed["id"] in report["report"]
    assert coding_job(passed["id"])["result"]["passed_count"] == 3


def test_paused_source_change_rechecks_before_model(client, workspace, monkeypatch):
    _, path, mock = workspace
    original = start_failed(client, workspace, monkeypatch, quota=True)
    check = path / "test_acceptance.py"
    check.write_text("def test_initial(): assert True\n", encoding="utf8")
    paused = recover(client, original, "recheck")
    mock.calls.clear()
    check.write_text("def test_changed(): assert False\n", encoding="utf8")
    changed = recover(client, paused, "continue")
    assert changed["status"] == "FAILED"
    assert changed["tasks"][0]["status"] == "FAILED"
    latest = client.get(f"/api/sessions/{original['session_id']}/coding-runs").json()["runs"][0]
    for item in (changed, latest):
        assert item["start_index"] == 1
        assert item["resume_action"] == "recheck_and_resume"
    assert not mock.calls


def test_restore_boundary_and_inconsistent_documents(client, workspace, monkeypatch):
    sid, path, mock = workspace
    first = start_failed(client, workspace, monkeypatch, quota=True)
    assert submit(client, first, "continue").status_code == 409
    assert submit(client, first, "retry", task_id=first["tasks"][1]["id"]).status_code == 409
    assert submit(client, first, "retry", commands=["npm run build"]).status_code == 422
    assert submit(client, first, "retry", expected_revision="a" * 64).status_code == 409
    for filename in ("input.md", "source.json"):
        path_to_input = run_dir(path, first["id"]) / filename
        before = path_to_input.read_bytes()
        path_to_input.write_bytes(before + b" ")
        assert submit(client, first, "recheck").status_code == 409
        path_to_input.write_bytes(before)
    plan = run_dir(path, first["id"]) / "plan.json"
    original = plan.read_bytes()
    plan.write_bytes(original + b" ")
    assert submit(client, first, "recheck").status_code == 409
    plan.write_bytes(original)
    with database.get_connection() as conn:
        conn.execute("UPDATE generation_jobs SET result_json=? WHERE id=?",
                     (json.dumps({"plan_sha256": "0" * 64}), first["id"]))
        conn.commit()
    assert submit(client, first, "recheck").status_code == 409
    with database.get_connection() as conn:
        conn.execute("UPDATE generation_jobs SET result_json='{}' WHERE id=?", (first["id"],))
        conn.commit()
    update_current_content(sid, "prompts", "new version", VersionSourceKind.AUTO_SAVE)
    assert submit(client, first, "recheck").status_code == 409
    assert len(mock.calls) == 1


def test_legacy_resume_and_busy_guard(client, workspace, monkeypatch):
    _, _, mock = workspace
    original = start_failed(client, workspace, monkeypatch, quota=True)
    with database.get_connection() as conn:
        conn.execute("UPDATE generation_jobs SET result_json='{}' WHERE id=?", (original["id"],))
        conn.commit()
    mock.started.clear()
    mock.block.clear()
    try:
        response = submit(client, original, "retry")
        assert response.status_code == 202
        assert mock.started.wait(10)
        assert submit(client, original, "retry").status_code == 409
    finally:
        mock.block.set()
    assert wait_for_job(client, response.json()["run_id"])["status"] == "SUCCESS"


@pytest.mark.skipif(not (shutil.which("npm") and shutil.which("node")), reason="Node and npm required")
def test_node_recheck_executes_real_build_and_existing_tests(client, workspace, monkeypatch):
    _, target, mock = workspace
    original = start_failed(client, workspace, monkeypatch, quota=True, node=True)
    mock.calls.clear()
    paused = recover(client, original, "recheck")
    assert paused["status"] == "PAUSED", paused["error_message"]
    assert not mock.calls
    info = paused["tasks"][0]
    assert "$ npm run build" in info["verification_summary"] and "$ node --test" in info["verification_summary"]
    assert info["preflight"]["ready"]
    assert json.loads((run_dir(target, paused["id"]) / "plan.json").read_text("utf8"))["recovery"]["start_index"] == 1


def test_preflight_is_read_only_and_version_bound(client, workspace, monkeypatch):
    sid, target, mock = workspace
    revision = client.get(f"/api/sessions/{sid}/coding-runs").json()["readiness"]["source_revision"]
    body = {"path": str(target), "expected_revision": revision, "executor": "codex"}
    url = f"/api/sessions/{sid}/coding-runs/preflight"
    monkeypatch.setattr("coding_engine.services.preflight.shutil.which", lambda cmd: None)
    response = client.post(url, json=body)
    assert response.status_code == 200
    assert not response.json()["ready"] and response.json()["checks"][0]["code"] == "codex"
    assert not mock.calls and not target.exists()
    assert client.post(url, json={**body, "expected_revision": "a" * 64}).status_code == 409
    assert not client.get(f"/api/sessions/{sid}/coding-runs").json()["runs"]


@pytest.mark.skipif(not (shutil.which("npm") and shutil.which("node")), reason="Node and npm required")
def test_node_feature_assertion_fails_despite_build_then_recovers(client, workspace, monkeypatch):
    _, target, mock = workspace
    original = start_failed(client, workspace, monkeypatch, quota=True, node=True)
    mock.calls.clear()

    def implement(task, context, on_output=None):
        mock.calls.append((task.order_index, context.attempt))
        if task.order_index == 2:
            assert task.verification_commands[-1] == "node --test tests/devflow-02.test.mjs"
            if context.attempt == 2:
                assert "AssertionError" in context.retry_feedback.verification_log_excerpt
            (target / "limit.mjs").write_text(
                "export const allowed = remaining => " + ("true" if context.attempt == 1 else "remaining > 0"),
                encoding="utf8")
            (target / "tests/devflow-02.test.mjs").write_text(
                "import test from 'node:test'; import assert from 'node:assert/strict';"
                "import { allowed } from '../limit.mjs';"
                "test('limit', () => {assert.ok(allowed(1)); assert.equal(allowed(0),false)});", encoding="utf8")
        return ExecutionResult(success=True, exit_code=0, summary="implemented")

    monkeypatch.setattr(mock, "execute", implement)
    passed = recover(client, original, "recheck_and_resume")
    assert passed["status"] == "SUCCESS", passed["error_message"]
    assert mock.calls == [(2, 1), (2, 2), (3, 1)]
    assert passed["tasks"][1]["retries"] == 1
    body = client.get(f"/api/coding-runs/{passed['id']}/report").json()
    logs = body["verification_logs"]
    assert logs[1]["attempts"][0]["commands"] == ["npm run build", "node --test tests/devflow-02.test.mjs"]
    assert logs[2]["attempts"][0]["commands"] == ["npm run build", "node --test"]
