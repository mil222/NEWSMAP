"""Location candidate selection shared before embedding and geocoding."""
from typing import Any

SEOUL_SIGUNGU = frozenset({
    "종로구", "중구", "용산구", "성동구", "광진구", "동대문구", "중랑구",
    "성북구", "강북구", "도봉구", "노원구", "은평구", "서대문구", "마포구",
    "양천구", "강서구", "구로구", "금천구", "영등포구", "동작구", "관악구",
    "서초구", "강남구", "송파구", "강동구",
})
SEOUL_NAMES = frozenset({"서울특별시", "서울시", "서울"})


def seoul_sigungu(value: str | None) -> str | None:
    text = (value or "").strip()
    for prefix in ("서울특별시 ", "서울시 ", "서울 "):
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
            break
    return text if text in SEOUL_SIGUNGU else None


def search_stage(location: dict[str, Any]) -> int | None:
    if not (location.get("facility_name") or location.get("eupmyeondong")):
        return None
    sido = (location.get("sido") or "").strip()
    if sido:
        return 1
    if (location.get("sigungu") or "").strip():
        return 2
    return 3


def select_primary_location(locations: list[dict[str, Any]]) -> tuple[int, dict[str, Any]] | None:
    for number, location in enumerate(locations):
        if location.get("importance") == "primary" and location.get("role") != "mentioned":
            return number, location
    if len(locations) == 1 and not {"importance", "role"}.intersection(locations[0]):
        return 0, locations[0]
    return None


def is_seoul_candidate(result: dict[str, Any]) -> bool:
    if result.get("keep") is not True:
        return False
    selected = select_primary_location(result.get("locations") or [])
    return selected is not None and search_stage(selected[1]) is not None
