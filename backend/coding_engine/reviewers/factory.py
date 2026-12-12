from __future__ import annotations

from coding_engine.core.config import settings
from coding_engine.core.exceptions import ValidationError
from coding_engine.reviewers.base import Reviewer
from coding_engine.reviewers.basic import BasicReviewer
from coding_engine.reviewers.command import CommandReviewer


class ReviewerFactory:
    @staticmethod
    def create(name: str | None = None) -> Reviewer:
        reviewer_name = (name or settings.default_reviewer).strip().lower()
        if reviewer_name == "basic":
            return BasicReviewer()
        if reviewer_name == "command":
            return CommandReviewer()
        raise ValidationError(f"unsupported reviewer: {reviewer_name or '<empty>'}")
