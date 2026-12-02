from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from datetime import date, datetime
import re
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Category(StrEnum):
    LIVING = "생활"
    TRAFFIC = "교통"
    INCIDENT = "사건사고"


SIDO_ALIASES = {
    "서울": "서울특별시",
    "부산": "부산광역시",
    "대구": "대구광역시",
    "인천": "인천광역시",
    "광주": "광주광역시",
    "대전": "대전광역시",
    "울산": "울산광역시",
    "세종": "세종특별자치시",
    "경기": "경기도",
    "강원": "강원특별자치도",
    "충북": "충청북도",
    "충남": "충청남도",
    "전북": "전북특별자치도",
    "전남": "전라남도",
    "경북": "경상북도",
    "경남": "경상남도",
    "제주": "제주특별자치도",
}


class Location(StrictModel):
    sido: str | None = Field(default=None, max_length=30)
    sigungu: str | None = Field(default=None, max_length=40)
    eupmyeondong: str | None = Field(default=None, max_length=40)
    facility_name: str | None = Field(default=None, max_length=150)
    evidence_text: str = Field(min_length=1, max_length=1000)

    @field_validator("sido", "sigungu", "eupmyeondong", "facility_name", mode="before")
    @classmethod
    def empty_string_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("sido")
    @classmethod
    def normalize_sido(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return SIDO_ALIASES.get(value, value)

    @model_validator(mode="after")
    def require_mappable_detail(self) -> Location:
        if self.eupmyeondong is None and self.facility_name is None:
            raise ValueError("위치는 읍·면·동 또는 구체적인 시설명 중 하나가 필요합니다")
        return self


class RejectedAnalysis(StrictModel):
    keep: Literal[False]


class AcceptedAnalysis(StrictModel):
    keep: Literal[True]
    category: Category
    summary: str = Field(min_length=20, max_length=600)
    locations: list[Location] = Field(min_length=1, max_length=1)
    # 행동 필드가 없던 이전 JSONL도 읽을 수 있다.
    action: str | None = Field(default=None, min_length=1, max_length=100)
    occurred_at: str | None = None

    @field_validator("occurred_at")
    @classmethod
    def validate_occurrence_time(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            date.fromisoformat(value)
        elif re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})", value
        ):
            datetime.fromisoformat(value)
        else:
            raise ValueError("occurred_at은 ISO 날짜 또는 시간대가 있는 일시, 불명이면 null이어야 합니다")
        return value


    @model_validator(mode="after")
    def require_action_for_occurrence_time(self) -> AcceptedAnalysis:
        if self.action is None and self.occurred_at is not None:
            raise ValueError("대표 action이 없으면 occurred_at도 null이어야 합니다")
        return self


class EventLocation(Location):
    @model_validator(mode="after")
    def require_mappable_detail(self) -> EventLocation:
        if self.sigungu is None and self.eupmyeondong is None and self.facility_name is None:
            raise ValueError("위치는 시군구·읍면동·시설명 중 하나가 필요합니다")
        return self


class EventMention(StrictModel):
    """One article's account of an event at a particular location."""
    category: Category
    summary: str = Field(min_length=1, max_length=600)
    location: EventLocation
    action: str | None = Field(default=None, min_length=1, max_length=100)
    occurred_at: str | None = None

    @field_validator("occurred_at")
    @classmethod
    def validate_occurrence_time(cls, value: str | None) -> str | None:
        return AcceptedAnalysis.validate_occurrence_time(value)

    @model_validator(mode="after")
    def require_action_for_occurrence_time(self) -> EventMention:
        if self.action is None and self.occurred_at is not None:
            raise ValueError("action이 없으면 occurred_at도 null이어야 합니다")
        return self


AnalysisResult = Annotated[
    RejectedAnalysis | AcceptedAnalysis,
    Field(discriminator="keep"),
]
analysis_adapter = TypeAdapter(AnalysisResult)


class RejectedBatchAnalysis(RejectedAnalysis):
    id: int = Field(ge=0)


class AcceptedBatchAnalysis(AcceptedAnalysis):
    id: int = Field(ge=0)


BatchAnalysisResult = Annotated[
    RejectedBatchAnalysis | AcceptedBatchAnalysis,
    Field(discriminator="keep"),
]


class BatchAnalysisResponse(StrictModel):
    results: list[BatchAnalysisResult] = Field(min_length=1, max_length=20)


class ArticleReference(StrictModel):
    source: str
    title: str
    url: str
    published_at: str


class Usage(StrictModel):
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)


class ProcessedRecord(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    prompt_version: str
    model_group: str
    article: ArticleReference
    result: AnalysisResult
    usage: Usage
    elapsed_seconds: float = Field(ge=0.0)
    processed_at: datetime


@dataclass(frozen=True, slots=True)
class Article:
    source: str
    title: str
    url: str
    published_at: str
    body_text: str

    def reference(self) -> ArticleReference:
        return ArticleReference(
            source=self.source,
            title=self.title,
            url=self.url,
            published_at=self.published_at,
        )


@dataclass(frozen=True, slots=True)
class RunOptions:
    database: Path
    output: Path
    router_config: Path
    model_group: str
    tenant_id: str = "local"
    limit: int | None = None
    concurrency: int = 1
    batch_size: int = 10
    retries: int = 2
    max_output_tokens: int = 8000
    request_timeout_seconds: float = 120.0
    max_body_chars: int | None = None
    json_mode: bool = True
    region_filter: bool = True
    prefilter_only: bool = False
    dataset: str | None = None
