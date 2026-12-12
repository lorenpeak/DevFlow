from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from coding_engine.core.time import naive_utcnow


class ProgressEvent(BaseModel):
    id: str
    seq: int = 0
    trace: dict = Field(default_factory=dict)
    run_id: str
    event_type: str
    message: str
    task_id: str | None = None
    payload: dict = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=naive_utcnow)
