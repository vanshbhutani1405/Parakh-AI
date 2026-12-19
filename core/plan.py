"""Typed interview plan: the immutable contract produced by planning and read by the Director.

Limits follow FINAL_ARCHITECTURE.md build assumptions: 3 to 6 equally weighted criteria,
5 to 30 minutes, one probe per criterion, at least 60 seconds per criterion plus 45 seconds
for opening and closing.
"""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

MIN_CRITERIA = 3
MAX_CRITERIA = 6
MIN_DURATION_S = 5 * 60
MAX_DURATION_S = 30 * 60
MIN_CRITERION_S = 60
OPENING_CLOSING_S = 45
PROBE_CAP = 1

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)]
CriterionId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")]


class Criterion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: CriterionId
    name: Text
    core_question: Text
    listen_for: tuple[Text, ...] = Field(min_length=2, max_length=3)
    anchors: tuple[Text, ...] = Field(min_length=5, max_length=5)
    """Behavioral scoring anchors for scores 1 to 5. Evaluator only, never sent to the interviewer."""
    fallback_probes: tuple[Text, ...] = Field(min_length=2, max_length=2)


class InterviewPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Text
    duration_s: int = Field(ge=MIN_DURATION_S, le=MAX_DURATION_S)
    jd_facts: tuple[Text, ...] = Field(min_length=1)
    criteria: tuple[Criterion, ...] = Field(min_length=MIN_CRITERIA, max_length=MAX_CRITERIA)

    @model_validator(mode="after")
    def _check_ids_and_budget(self) -> "InterviewPlan":
        ids = [c.id for c in self.criteria]
        if len(set(ids)) != len(ids):
            raise ValueError("criterion ids must be unique")
        required = MIN_CRITERION_S * len(self.criteria) + OPENING_CLOSING_S
        if self.duration_s < required:
            raise ValueError(
                f"duration {self.duration_s}s is below the minimum {required}s "
                f"for {len(self.criteria)} criteria"
            )
        return self
