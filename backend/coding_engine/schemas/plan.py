from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from coding_engine.schemas.run import AuditItem
from coding_engine.schemas.task import CodingTask


class Plan(BaseModel):
    run_id: str
    strategy_name: str
    max_tasks: int
    source_type: str
    source_summary: str
    truncated: bool = False
    truncation_reason: str | None = None
    audit_total_items: int = 0
    unprocessed_audit_items: list[AuditItem] = Field(default_factory=list)
    tasks: list[CodingTask] = Field(default_factory=list)


ResumeAction = Literal["recheck", "recheck_and_resume", "retry", "continue"]


class RecoveryPlan(BaseModel):
    """Server-side checkpoint. Never accept a plan or command list from a web client."""

    parent_run_id: str
    action: ResumeAction
    start_index: int = Field(ge=1)
    plan: Plan
    original_mode: str
    workspace_digest: str | None = None

    @property
    def recheck(self) -> bool:
        return self.action in ("recheck", "recheck_and_resume")

    def summary(self) -> dict:
        return self.model_dump(exclude={"plan", "workspace_digest"})
