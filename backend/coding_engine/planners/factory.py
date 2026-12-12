from __future__ import annotations

from coding_engine.core.config import settings
from coding_engine.core.exceptions import ValidationError
from coding_engine.planners.base import Planner
from coding_engine.planners.llm import LLMPlanner
from coding_engine.planners.simple import SimplePlanner


class PlannerFactory:
    @staticmethod
    def create(name: str | None = None) -> Planner:
        planner_name = (name or settings.default_planner).strip().lower()
        if planner_name == "simple":
            return SimplePlanner()
        if planner_name in {"openai", "llm"}:
            if not (settings.openai_api_key or "").strip():
                return SimplePlanner()
            if settings.llm_provider.strip().lower() != "openai":
                raise ValidationError(f"unsupported LLM_PROVIDER: {settings.llm_provider}")
            return LLMPlanner()
        raise ValidationError(f"unsupported planner: {planner_name}")
