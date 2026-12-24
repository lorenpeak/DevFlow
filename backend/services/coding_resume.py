"""Reserve a continuation without changing a terminal run, its tasks or its logs."""
from hashlib import sha256
import json
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from coding_engine.reviewers.command import CommandReviewer
from coding_engine.schemas.plan import Plan, RecoveryPlan, ResumeAction
from coding_engine.utils.redaction import redact_text
from db.database import get_connection
from services.coding_inputs import check_available, resolve_documents, validate_target
from services.coding_runs import _inside, coding_job, directory_for, snapshot
from services.coding_submission import Replayed, Submission
from services.job_service import insert_job


class ResumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: ResumeAction
    task_id: str = Field(min_length=1, max_length=128)
    expected_revision: str = Field(min_length=64, max_length=64)


def _read_plan(job: dict, payload: dict, run: dict) -> Plan:
    """Old runs have a local manifest. New runs also pin the plan in the upstream DB."""
    directory = directory_for(job)
    try:
        manifest = json.loads(_inside(directory, "artifacts.json").read_text("utf8"))
        plan_bytes = _inside(directory, "plan.json").read_bytes()
        body = json.loads(plan_bytes)
        plan = Plan.model_validate(body)
        pinned = job["result"] or {}
        digest = sha256(plan_bytes).hexdigest()
        expected = {"run_id": job["id"], **payload["trace"]}
        for data in (body, manifest):
            if not all(data.get(k) == v for k, v in expected.items()):
                raise ValueError("identity")
        # Compare with the upstream job as well as the manifest on the target disk.
        # The old Windows worker wrote platform-specific newlines to input.md.
        for name in ("input.md", "source.json"):
            content = _inside(directory, name).read_bytes()
            if sha256(content).hexdigest() != manifest["sha256"][name]:
                raise ValueError(name)
            if name == "source.json":
                if json.loads(content) != {**expected, "documents": payload["sources"]}:
                    raise ValueError(name)
            elif content.decode("utf8").replace("\r\n", "\n") != redact_text(payload["requirement"]).replace("\r\n", "\n"):
                raise ValueError(name)
        if (manifest["sha256"]["plan.json"] != digest
                or pinned.get("plan_sha256", digest) != digest
                or plan.strategy_name != payload["strategy"]
                or plan.max_tasks != payload["max_tasks"]
                or not 1 <= len(plan.tasks) <= plan.max_tasks
                or len(plan.tasks) != len(run["tasks"]) or len(plan.tasks) != run["total_tasks"]):
            raise ValueError("plan")
        for number, (item, state) in enumerate(zip(plan.tasks, run["tasks"]), 1):
            if (item.order_index != number or state["id"] != item.task_id
                    or any(state[k] != v for k, v in item.model_dump(exclude={"task_id"}).items())):
                raise ValueError("task")
            # Continuations always use the restricted reviewer, even for an older trusted-shell run.
            for command in item.verification_commands:
                CommandReviewer._approved_args(command)
        return plan
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
        raise HTTPException(409, "无法复用原计划，请检查物料完整性、任务顺序和验收命令") from exc


def _checkpoint(job: dict, payload: dict, request: ResumeRequest) -> RecoveryPlan:
    run = snapshot(job["id"])
    if job["status"] not in ("completed", "failed") or run["status"] not in ("FAILED", "PAUSED"):
        raise HTTPException(409, "只有已停止的失败或待继续 Run 可以恢复")
    plan = _read_plan(job, payload, run)
    tasks = run["tasks"]
    current = next((t for t in tasks if t["status"] != "PASSED"), None)
    if not current or current["id"] != request.task_id:
        raise HTTPException(409, "只能从首个未通过的任务恢复，请刷新后重试")
    index = current["order_index"]
    status = run["status"]
    pinned = job["result"] or {}
    if (pinned.get("passed_count", index - 1) != index - 1
            or any(t["status"] not in ("PENDING", "SKIPPED") for t in tasks[index:])):
        raise HTTPException(409, "原任务状态不连续，不能跳过未验收的任务")
    if status == "PAUSED":
        if request.action != "continue" or current["status"] != "PENDING" or job["phase"] != "paused":
            raise HTTPException(409, "请从复验通过后的下一项继续")
    elif request.action == "continue":
        raise HTTPException(409, "失败任务必须先复验或重新执行")
    if request.action in ("recheck", "recheck_and_resume") and (
        current["status"] != "FAILED" or not current["verification_commands"]
    ):
        raise HTTPException(409, "该任务没有可独立复验的命令，请重新执行任务")
    return RecoveryPlan(
        parent_run_id=job["id"], action=request.action, start_index=index, plan=plan,
        original_mode=payload.get("recovery", {}).get("original_mode", payload["mode"]),
        workspace_digest=pinned.get("workspace_digest") if status == "PAUSED" else None,
    )


def reserve_resume(run_id: str, request: ResumeRequest, submission: Submission | None = None) -> str:
    job = coding_job(run_id)
    sid = job["session_id"]
    # A replay must also work after the original project has moved. Keep the
    # expensive plan validation outside the write lock, then recheck for races.
    if submission:
        with get_connection() as conn:
            if previous := submission.lookup(conn, sid):
                raise Replayed(previous)
    payload = json.loads(job["payload_json"])
    target = validate_target(payload["path"], "update")
    if target != Path(payload["path"]):
        raise HTTPException(409, "项目路径已经变化，请核对目标目录")
    recovery = _checkpoint(job, payload, request)
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if submission and (previous := submission.lookup(conn, sid)):
            raise Replayed(previous)
        state, frozen = resolve_documents(conn, sid)
        if (state["issues"] or request.expected_revision != state["source_revision"]
                or frozen["trace"] != payload["trace"] or frozen["sources"] != payload["sources"]):
            raise HTTPException(409, "需求版本已变化，请核对文档并新建更新任务")
        check_available(conn, sid, target)
        # Keep a single head per project. Reject both double submission and stale browser tabs.
        newer = conn.execute("""
            SELECT payload_json, result_json FROM generation_jobs WHERE artifact='coding'
            AND rowid > (SELECT rowid FROM generation_jobs WHERE id=?)
        """, (run_id,))
        for other in newer:
            if (Path(json.loads(other["payload_json"])["path"]) == target
                    and json.loads(other["result_json"] or "{}").get("plan_sha256")):
                raise HTTPException(409, "该目录已有更新的运行记录，请从最新记录继续")
        new_payload = {
            **payload, "mode": "update", "path": str(target),
            "requirement": redact_text(payload["requirement"]), "recovery": recovery.model_dump(),
        }
        job_id = insert_job(conn, sid, "coding", new_payload)
        if submission:
            submission.record(conn, sid, job_id)
        conn.commit()
    return job_id
