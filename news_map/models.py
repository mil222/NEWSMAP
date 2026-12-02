"""Article and primary-location data shared by map services."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ArticleLocation:
    marker_id: str
    article: dict[str, Any]
    result: dict[str, Any]
    location: dict[str, Any]
    search_stage: int = 1
