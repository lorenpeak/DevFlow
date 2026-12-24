"""Concurrent, retried and disconnected clients share a single authoritative reservation."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from api import coding_runs as routes
from db import database
from services.coding_inputs import CodingRequest
from services.job_service import create_job, insert_job, JobConflictError
from services.document_version_service import (
    VersionSourceKind, get_current_version, patch_current_metadata, update_current_content,
)
from services.session_service import save_session, load_session_data_raw
from tests.test_coding_runs import client, workspace, seed, wait_for_job  # noqa: F401
from tests.test_coding_resume import start_failed


def simultaneously(calls):
    barrier = threading.Barrier(len(calls))
    def invoke(call):
        barrier.wait(timeout=10)
        return call()
    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(invoke, calls))


@pytest.mark.parametrize("distinct_keys", [False, True])
def test_concurrent_start(client, workspace, monkeypatch, distinct_keys):
    sid, path, _ = workspace
    scheduled = []
    monkeypatch.setattr(routes, "schedule_job", lambda job, _: scheduled.append(job))
    url = f"/api/sessions/{sid}/coding-runs"
    def post(key):
        return client.post(url, json={"path": str(path)}, headers={"Idempotency-Key": key})
    responses = simultaneously([lambda i=i: post(str(i) if distinct_keys else "one") for i in range(8)])
    codes = [resp.status_code for resp in responses]
    assert codes.count(202) == (1 if distinct_keys else 8) and set(codes) <= {202, 409}
    assert len(scheduled) == 1
    assert {r.json()["run_id"] for r in responses if r.status_code == 202} == set(scheduled)
    assert len(client.get(url).json()["runs"]) == 1


def test_concurrent_overlapping_projects(client, workspace, monkeypatch):
    sid, path, _ = workspace
    nested = path / "frontend"
    nested.mkdir(parents=True)
    other = seed()
    monkeypatch.setattr(routes, "schedule_job", lambda *_: None)
    def post(session, folder):
        return client.post(f"/api/sessions/{session}/coding-runs", json={"path":str(folder), "mode":"update"})
    responses = simultaneously([lambda: post(sid, path), lambda: post(other, nested)])
    assert sorted(r.status_code for r in responses) == [202, 409]


def test_update_replay_after_completion(client, workspace):
    sid, path, mock = workspace
    path.mkdir()
    url = f"/api/sessions/{sid}/coding-runs"
    body = {"path":str(path), "mode":"update", "max_tasks":1}
    headers = {"Idempotency-Key":"retry-1"}
    first = client.post(url, json=body, headers=headers)
    assert first.status_code == 202
    run_id = first.json()["run_id"]
    assert wait_for_job(client, run_id)["status"] == "SUCCESS"
    database.init_db()
    again = client.post(url, json=body, headers=headers)
    assert again.status_code == 202 and again.json()["run_id"] == run_id
    assert client.post(url, json={**body, "max_tasks":2}, headers=headers).status_code == 409
    assert len(mock.calls) == len(client.get(url).json()["runs"]) == 1


def test_resume_replay_after_completion(client, workspace, monkeypatch):
    _, path, mock = workspace
    failed = start_failed(client, workspace, monkeypatch, quota=True)
    (path / "test_ok.py").write_text("def test_it(): assert True")
    url = f"/api/coding-runs/{failed['id']}/resume"
    body = dict(task_id=failed["tasks"][0]["id"], action="recheck", expected_revision=failed["source_revision"])
    headers = {"Idempotency-Key":"check-1"}
    child = client.post(url, json=body, headers=headers).json()["run_id"]
    assert wait_for_job(client, child)["status"] == "PAUSED"
    response = client.post(url, json=body, headers=headers)
    assert response.status_code == 202 and response.json()["run_id"] == child
    assert client.post(url, json={**body,"action":"retry"}, headers=headers).status_code == 409
    assert len(mock.calls) == 1


def test_disconnect_after_reservation(workspace, monkeypatch):
    sid, path, _ = workspace
    reserved, release = threading.Event(), threading.Event()
    scheduled = []
    real = routes.reserve_job
    def delayed(*args, **kwargs):
        result = real(*args, **kwargs)
        reserved.set()
        assert release.wait(5)
        return result
    monkeypatch.setattr(routes, "reserve_job", delayed)
    monkeypatch.setattr(routes, "schedule_job", lambda job, _: scheduled.append(job))

    async def simulate():
        task = asyncio.create_task(routes.start_run(sid, CodingRequest(path=str(path))))
        try:
            assert await asyncio.to_thread(reserved.wait, 5)
            task.cancel()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        for _ in range(100):
            if scheduled:
                break
            await asyncio.sleep(.01)
        assert len(scheduled) == 1
    asyncio.run(simulate())


def test_unverifiable_legacy_dependency(client, workspace):
    sid, path, _ = workspace
    meta = get_current_version(sid, "prompts")["metadata"]["derived_from"]
    meta.pop("api_docs_sha256")
    patch_current_metadata(sid, "prompts", {"derived_from": meta})
    update_current_content(sid, "api-docs", "GET /v2", VersionSourceKind.AUTO_SAVE)
    save_session({**load_session_data_raw(sid), "apiDocsContent": "GET /v2"}, sid)
    url = f"/api/sessions/{sid}/coding-runs"
    assert not client.get(url).json()["readiness"]["ready"]
    for suffix in ["/preflight", ""]:
        assert client.post(url+suffix, json={"path":str(path)}).status_code == 409
    assert not path.exists()


def test_old_job_can_still_prove_dependency(client, workspace):
    sid, _, _ = workspace
    meta = get_current_version(sid, "prompts")["metadata"]["derived_from"]
    meta.pop("api_docs_sha256")
    patch_current_metadata(sid, "prompts", {"derived_from": meta})
    doc_id = get_current_version(sid, "prompts")["id"]
    content = get_current_version(sid, "api-docs")["content"]
    with database.get_connection() as conn:
        job = insert_job(conn, sid, "prompts", {"api_docs_content":content})
        conn.execute("UPDATE document_versions SET source_job_id=? WHERE id=?", (job, doc_id))
        conn.execute("UPDATE generation_jobs SET status='completed' WHERE id=?", (job,))
        conn.commit()
    url = f"/api/sessions/{sid}/coding-runs"
    assert client.get(url).json()["readiness"]["ready"]
    update_current_content(sid, "api-docs", "GET /new", VersionSourceKind.AUTO_SAVE)
    save_session({**load_session_data_raw(sid), "apiDocsContent": "GET /new"}, sid)
    assert not client.get(url).json()["readiness"]["ready"]


def test_no_race_between_generate_and_optimize(workspace):
    sid, _, _ = workspace

    def submit(artifact):
        try:
            return True, create_job(sid, artifact, {})
        except JobConflictError as exc:
            return False, exc.job_id

    rows = simultaneously([lambda: submit("prd"), lambda: submit("optimize-prd")] * 4)
    assert sum(created for created, _ in rows) == 1
    assert len({job_id for _, job_id in rows}) == 1


def test_history_switch_keeps_source_retrieval(client, workspace, monkeypatch):
    from coding_engine.core.config import settings
    from coding_engine.services import run_service

    sid, path, _ = workspace
    monkeypatch.setattr(settings, "coding_history_retrieval", False)
    monkeypatch.setattr(settings, "coding_retrieval", True)
    monkeypatch.setattr(run_service, "history", lambda *_: pytest.fail("history must stay off"))
    path.mkdir()
    (path / "feature.py").write_text("# 完成剩余功能与验收，按顺序实现需求并完成验收", encoding="utf8")
    response = client.post(f"/api/sessions/{sid}/coding-runs",
                           json={"path": str(path), "mode":"update", "max_tasks":1})
    rid = response.json()["run_id"]
    run = wait_for_job(client, rid)
    assert run["status"] == "SUCCESS"
    selected = next(e["payload"] for e in run["recent_events"] if e["event_type"] == "CONTEXT_SELECTED")
    assert selected["history_enabled"] is False
    assert "feature.py:L1" in selected["sources"]
    data = client.get(f"/api/coding-runs/{rid}/report").json()["metrics"]
    assert data["tasks"][run["tasks"][0]["id"]]["history_enabled"] is False
