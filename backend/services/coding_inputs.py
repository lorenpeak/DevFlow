"""Resolve the three current documents in one SQLite snapshot before scheduling."""
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from coding_engine.core.config import settings
from coding_engine.core.limits import HARD_MAX_TASKS, HARD_MAX_TASK_ATTEMPTS
from coding_engine.utils.redaction import redact_text
from db.database import get_connection
from services.document_version_service import DOC_TYPE_TO_SESSION_FIELD
from services.coding_submission import Replayed, Submission
from services.job_service import insert_job

LABELS = {"prd": "PRD", "api-docs": "接口文档", "prompts": "开发提示词"}
KEYS = {"prd": "prd_version", "api-docs": "api_doc_version", "prompts": "prompts_version"}


class CodingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    path: str = Field(min_length=1, max_length=4096)
    mode: Literal["create", "update"] = "create"
    planner: Literal["simple", "llm"] = "simple"
    strategy: Literal["skeleton-first"] = "skeleton-first"
    executor: Literal["codex", "claude"] = "codex"
    max_tasks: int = Field(default=settings.default_max_tasks, ge=1, le=HARD_MAX_TASKS)
    max_attempts: int = Field(default=settings.max_task_attempts, ge=1, le=HARD_MAX_TASK_ATTEMPTS)
    expected_revision: str | None = None


def _digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def resolve_documents(conn: sqlite3.Connection, session_id: str) -> tuple[dict, dict]:
    session = conn.execute("SELECT session_data FROM project_sessions WHERE id=?", (session_id,)).fetchone()
    if session is None:
        raise HTTPException(404, "方案不存在")
    data = json.loads(session["session_data"])
    rows = conn.execute("""
        SELECT d.doc_type, v.id, v.version_no, v.content, v.metadata_json, g.payload_json,
               g.artifact, g.draft_content
        FROM documents d JOIN document_versions v
          ON d.current_version_id = v.id AND v.document_id = d.id
        LEFT JOIN generation_jobs g ON g.id = v.source_job_id AND g.session_id = d.session_id
        WHERE d.session_id = ?
    """, (session_id,)).fetchall()
    docs = {row["doc_type"]: row for row in rows}
    issues = []
    versions = {}
    sources = {}
    dependencies = {}
    for name, label in LABELS.items():
        doc = docs.get(name)
        versions[KEYS[name]] = doc["version_no"] if doc else None
        if not doc or not doc["content"].strip():
            issues.append(f"请先生成{label}")
            continue
        text = doc["content"]
        sources[name] = {"id": doc["id"], "version": doc["version_no"], "sha256": _digest(text)}
        meta = json.loads(doc["metadata_json"] or "{}")
        if meta.get("job_status") == "failed":
            issues.append(f"{label}是失败任务留下的草稿，请重新生成")
        if (data.get(DOC_TYPE_TO_SESSION_FIELD[name]) or "").strip() != text.strip():
            issues.append(f"{label}与已保存的版本不一致，请刷新核对")
        dependencies[name] = meta.get("derived_from") or {}

    if data.get("prdBaselineConfirmed") is not True:
        issues.append("请先在 PRD 页面确认需求基线")
    elif "prd" in sources:
        original = sources["prd"]
        if any(data.get(k) != value for k, value in (
            ("prdBaselineVersionId", original["id"]),
            ("prdBaselineVersionNo", original["version"]),
            ("prdBaselineContentHash", original["sha256"][:16]),
        ) if data.get(k) is not None) or not (
            data.get("prdBaselineVersionId") or data.get("prdBaselineContentHash")
        ):
            issues.append("PRD 基线已过期，请重新确认当前版本")

    for child, parent, prefix in (("api-docs", "prd", "prd"), ("prompts", "prd", "prd"),
                                  ("prompts", "api-docs", "api_docs")):
        if child not in sources or parent not in sources:
            continue
        dep = dependencies[child]
        upstream = sources[parent]
        version_id = dep.get(f"{prefix}_version_id")
        number = dep.get(f"{prefix}_version_no")
        fingerprint = dep.get(f"{prefix}_sha256")
        # Older versions can be checked against the generating job's original input.
        if not fingerprint and docs[child]["payload_json"]:
            source = json.loads(docs[child]["payload_json"]).get(f"{prefix}_content")
            if isinstance(source, str):
                fingerprint = _digest(source.strip())
        if prefix == "api_docs" and dep.get("api_docs_skipped"):
            issues.append("提示词生成时跳过了接口文档，请带上接口文档重新生成")
        elif not version_id and number is None:
            issues.append(f"{LABELS[child]}缺少{LABELS[parent]}依赖记录，请重新生成")
        elif not fingerprint:
            issues.append(f"{LABELS[child]}缺少可核对的{LABELS[parent]}正文记录，请重新生成")
        elif ((version_id is not None and version_id != upstream["id"])
              or (number is not None and number != upstream["version"])
              or fingerprint != _digest(docs[parent]["content"].strip())):
            issues.append(f"{LABELS[child]}已过期，请基于当前{LABELS[parent]} v{upstream['version']} 重新生成")

    revision = _digest(json.dumps(sources, sort_keys=True))
    state = {"issues": issues, "ready": not issues, **versions, "source_revision": revision}
    if issues:
        return state, {}

    trace = {"session_id": session_id, **versions, "source_revision": revision}
    prd = docs["prd"]["content"].strip()
    # A session can keep editing its clarification form after the PRD is confirmed.
    # Only use a structured summary belonging to the generating job for this body.
    prd_doc = docs["prd"]
    summary = {}
    if (prd_doc["artifact"] == "prd" and prd_doc["payload_json"]
            and (prd_doc["draft_content"] or "").strip() == prd):
        summary = json.loads(prd_doc["payload_json"]).get("requirements_summary") or {}
    brief = json.dumps(summary, ensure_ascii=False, indent=2) if summary else prd[:2000]
    sections = [
        f"# DevFlow · {session_id}",
        f"PRD v{versions['prd_version']} · 接口文档 v{versions['api_doc_version']} · 开发提示词 v{versions['prompts_version']}",
        "## 需求摘要\n" + brief,
        "## 已确认的 PRD（以正文为准）\n" + prd,
        "## 接口文档\n" + docs["api-docs"]["content"],
        "## 开发提示词\n" + docs["prompts"]["content"],
    ]
    return state, {"trace": trace, "sources": sources, "requirement": redact_text("\n\n".join(sections))}


def validate_target(path: str, mode: str) -> Path:
    try:
        target = Path(path).expanduser()
        if not target.is_absolute() or path.startswith(("\\\\", "//")):
            raise HTTPException(422, "请输入本机项目的绝对路径")
        target = target.resolve()
        if target == target.parent or ".coding-agent" in target.parts:
            raise HTTPException(422, "请选择项目目录，不能选择根目录或 .coding-agent")
        if settings.coding_workspace and not target.is_relative_to(Path(settings.coding_workspace).resolve()):
            raise HTTPException(422, "目标目录超出 CODING_WORKSPACE")
        if mode == "update" and not target.is_dir():
            raise HTTPException(422, "更新模式需要已有项目目录")
        if mode == "create":
            if not target.parent.is_dir():
                raise HTTPException(422, "新项目的父目录必须存在")
            if target.exists() and (not target.is_dir() or any(
                x.name not in {".coding-agent", ".git"} for x in target.iterdir()
            )):
                raise HTTPException(422, "新建模式需要空目录，已有项目请使用更新模式")
        agent = target / ".coding-agent"
        for item in (agent, agent / "runs", agent / "memory.md", agent / "coding-agent.db"):
            if item.is_symlink() or item.resolve() != item:
                raise HTTPException(422, "编码工作目录不能使用链接或联接点")
        return target
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(422, "无法访问项目路径") from exc


def check_available(conn: sqlite3.Connection, session_id: str, target: Path) -> None:
    active = conn.execute("""
        SELECT session_id, artifact, payload_json FROM generation_jobs
        WHERE status IN ('pending', 'running') AND (session_id = ? OR artifact = 'coding')
    """, (session_id,))
    for row in active:
        if row["session_id"] == session_id:
            raise HTTPException(409, "该方案已有任务正在执行，请等待完成")
        other = Path(json.loads(row["payload_json"])["path"])
        if other.is_relative_to(target) or target.is_relative_to(other):
            raise HTTPException(409, "该项目目录已有编码任务正在执行")


def reserve_job(session_id: str, request: CodingRequest, submission: Submission | None = None) -> str:
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if submission and (previous := submission.lookup(conn, session_id)):
            raise Replayed(previous)
        state, frozen = resolve_documents(conn, session_id)
        if state["issues"]:
            raise HTTPException(409, "；".join(state["issues"]))
        if request.expected_revision and request.expected_revision != state["source_revision"]:
            raise HTTPException(409, "启动前文档已有变更，请重新核对版本")
        if request.planner == "llm" and (not (settings.openai_api_key or "").strip()
                                         or settings.openai_api_key.startswith("your_")):
            raise HTTPException(422, "LLM 规划需要配置 OPENAI_API_KEY")
        target = validate_target(request.path, request.mode)
        check_available(conn, session_id, target)
        payload = {**request.model_dump(exclude={"expected_revision"}), "path": str(target), **frozen}
        job_id = insert_job(conn, session_id, "coding", payload)
        if submission:
            submission.record(conn, session_id, job_id)
        conn.commit()
        return job_id
