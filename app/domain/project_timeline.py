"""Dated project activity with explicit date provenance."""

from datetime import date
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from app.domain.models import MemoryKey


TimelineKind = Literal[
    "task", "adr", "commit", "pull_request", "test_run", "guidance",
    "observation", "constraint", "goal", "risk", "evaluation", "index", "deployment",
]


class ProjectTimelineQuery(BaseModel):
    kind: TimelineKind | None = None
    kinds: list[TimelineKind] = Field(default_factory=list, max_length=13)
    start: date | None = None
    end: date | None = None
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=40, ge=1, le=100)

    @property
    def selected_kinds(self) -> list[TimelineKind]:
        return list(dict.fromkeys([*self.kinds, *([self.kind] if self.kind else [])]))

    @model_validator(mode="after")
    def ordered_dates(self):
        if self.start and self.end and self.start > self.end:
            raise ValueError("Start date must not be after end date")
        return self


class TimelineEntry(BaseModel):
    id: str
    kind: TimelineKind
    title: str
    action: str
    timestamp: AwareDatetime
    basis: Literal["occurred", "recorded", "effective"]
    source: str | None = None
    destination: Literal["entities", "records", "Testing", "Guidance", "Effectiveness"] | None = None
    key: MemoryKey | None = None


class ProjectTimeline(BaseModel):
    entries: list[TimelineEntry]
    next_offset: int | None = None
