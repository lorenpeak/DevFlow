"""DevFlow coding API. Only the validated session endpoint may create coding jobs."""
import asyncio
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse

from core.config import settings
from coding_engine.services.preflight import inspect_environment
from services.coding_inputs import CodingRequest, reserve_job, validate_target
from services.coding_resume import ResumeRequest, reserve_resume
from services.coding_submission import Submission, Replayed
from services.coding_runs import TERMINAL, coding_job, directory_for, journal, list_runs, report, snapshot
from services.job_bus import subscribe, unsubscribe
from services.job_runner import schedule_job


async def local_only(request: Request) -> None:
    # Coding jobs can modify local files. CORS on its own does not block POSTs.
    local = {"127.0.0.1", "::1", "localhost"}
    origin = request.headers.get("origin")
    if (not request.client or request.client.host not in local or request.url.hostname not in local or
            (origin and origin not in settings.cors_origins_list and origin != str(request.base_url).rstrip("/"))):
        raise HTTPException(403, "编码工作台只允许本机受信任来源访问")


router = APIRouter(prefix="/api", tags=["coding"], dependencies=[Depends(local_only)])


RequestKey = Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128,
                                           pattern=r"^[a-zA-Z0-9._:-]+$")]
_submissions: set[asyncio.Task] = set()


async def _submit(reserve, owner, request, key, *, parent=None):
    submission = Submission.identify(key, request, parent) if key else None

    async def commit_and_schedule():
        try:
            job_id = await asyncio.to_thread(reserve, owner, request, submission)
        except Replayed as replay:
            return replay.job_id
        schedule_job(job_id, "coding")
        return job_id

    # Client cancellation cannot stop a worker thread after it commits. Keep
    # scheduling in the same shielded task, even if no client awaits its result.
    task = asyncio.create_task(commit_and_schedule())
    _submissions.add(task)
    task.add_done_callback(_submissions.discard)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        raise


@router.post("/sessions/{session_id}/coding-runs", status_code=202)
async def start_run(session_id: str, request: CodingRequest, key: RequestKey = None):
    run_id = await _submit(reserve_job, session_id, request, key)
    return {"job_id": run_id, "run_id": run_id, "status": "PENDING"}


@router.get("/sessions/{session_id}/coding-runs")
def history(session_id: str):
    return list_runs(session_id)


@router.post("/sessions/{session_id}/coding-runs/preflight")
def preflight(session_id: str, request: CodingRequest):
    from db.database import get_connection
    from services.coding_inputs import resolve_documents

    target = validate_target(request.path, request.mode)
    with get_connection() as conn:
        conn.execute("BEGIN")
        state, docs = resolve_documents(conn, session_id)
    if not state["ready"] or request.expected_revision and request.expected_revision != state["source_revision"]:
        raise HTTPException(409, "请核对当前文档版本后再预检")
    from coding_engine.planners.simple import SimplePlanner
    from coding_engine.services.project import commands_for
    commands = commands_for(docs["requirement"], target if request.mode == "update" else None, SimplePlanner.uses_npm(docs["requirement"]))
    return inspect_environment(target, request.executor, commands, probe_network=True)


@router.post("/coding-runs/{run_id}/resume", status_code=202)
async def resume_run(run_id: str, request: ResumeRequest, key: RequestKey = None):
    job_id = await _submit(reserve_resume, run_id, request, key, parent=run_id)
    return {"job_id": job_id, "run_id": job_id, "parent_run_id": run_id, "status": "PENDING"}


@router.get("/coding-runs/{run_id}")
def detail(run_id: str):
    return snapshot(run_id)


@router.get("/coding-runs/{run_id}/report")
def run_report(run_id: str):
    return report(run_id)


def _frame(data: dict, seq: int | None = None) -> str:
    prefix = f"id: {seq}\n" if seq is not None else ""
    return f"{prefix}data: {json.dumps(data, ensure_ascii=False)}\n\n"


async def stream_events(run_id: str, directory):
    queue = subscribe(run_id, maxsize=512)
    try:
        current = await asyncio.to_thread(snapshot, run_id)
        cursor = current["cursor"]
        yield _frame({"type": "snapshot", "run": current}, cursor)
        while current["job_status"] not in TERMINAL:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=10)
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"
                event = None

            if event and event["type"] == "progress":
                seq = event["seq"]
                if seq <= cursor:
                    continue
                if seq > cursor + 1:
                    missed = await asyncio.to_thread(journal, directory, after=cursor, before=seq)
                    for item in missed:
                        yield _frame({"type": "progress", **item}, item["seq"])
                cursor = seq
                yield _frame(event, cursor)
                continue

            # Job completion or heartbeat. A slow subscriber may have lost its
            # last queued events. Catch up to the new durable watermark first.
            current = await asyncio.to_thread(snapshot, run_id)
            if current["cursor"] > cursor:
                missed = await asyncio.to_thread(journal, directory, after=cursor, before=current["cursor"] + 1)
                for item in missed:
                    cursor = item["seq"]
                    yield _frame({"type": "progress", **item}, cursor)
        yield _frame({"type": "done", "run": current})
        yield "data: [DONE]\n\n"
    finally:
        unsubscribe(run_id, queue)


@router.get("/coding-runs/{run_id}/stream")
async def stream_run(run_id: str):
    directory = directory_for(await asyncio.to_thread(coding_job, run_id))
    return StreamingResponse(stream_events(run_id, directory), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})
