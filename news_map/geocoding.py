"""Kakao facility lookup, shared query cache and cached coordinates."""
from __future__ import annotations

import asyncio
import json
import math
from typing import Any

import httpx

from news_locations import SEOUL_NAMES, seoul_sigungu as _seoul_sigungu
from news_preprocessor.models import SIDO_ALIASES
from .models import ArticleLocation
from townmap_config import DEFAULT_CACHE_PATH

KAKAO_KEYWORD_URL = "https://dapi.kakao.com/v2/local/search/keyword.json"
_facility_resolution_lock = asyncio.Lock()


def _load_kakao_cache() -> dict[str, Any]:
    try:
        return json.loads(DEFAULT_CACHE_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save_kakao_cache(cache: dict[str, Any]) -> None:
    temporary = DEFAULT_CACHE_PATH.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    temporary.replace(DEFAULT_CACHE_PATH)


def _facility_name_candidates(facility_name: str) -> list[str]:
    """Return progressively shorter whitespace-delimited facility names."""
    words = facility_name.split()
    return [" ".join(words[:end]) for end in range(len(words), 0, -1)]


def _facility_query(
    location: dict[str, Any], *, facility_name: str | None = None
) -> str:
    sido = location.get("sido")
    sigungu = _seoul_sigungu(location.get("sigungu")) or location.get("sigungu")
    if sido in SEOUL_NAMES:
        sido = "서울특별시"
    return " ".join(
        value
        for value in (
            sido,
            sigungu,
            facility_name or location.get("facility_name"),
        )
        if value
    )


def _select_kakao_place(
    documents: list[dict[str, Any]], location: dict[str, Any]
) -> dict[str, Any] | None:
    sido = location.get("sido")
    sido = "서울특별시" if sido in SEOUL_NAMES else SIDO_ALIASES.get(sido, sido)
    candidates = []
    for document in documents:
        address = document.get("address_name") or document.get("road_address_name") or ""
        parts = address.split()
        if not parts:
            continue
        address_sido = SIDO_ALIASES.get(parts[0], parts[0])
        if sido and sido != address_sido:
            continue
        candidates.append((document, address_sido, address))
    sigungu = _seoul_sigungu(location.get("sigungu")) or location.get("sigungu")
    if sigungu:
        candidates = [item for item in candidates if sigungu in item[2]]
    if not sido and len({item[1] for item in candidates}) > 1:
        return None
    return candidates[0][0] if candidates else None


def _cached_facility_documents(
    cache: dict[str, Any], query: str, candidate: str, location: dict[str, Any]
) -> list[dict[str, Any]] | None:
    if query in cache:
        return cache[query]
    # E.g. stage 1 searched "서울특별시 시설", while stage 2 adds "서초구".
    # Reuse the successful response if it also fits this article's district.
    for cached_query, documents in cache.items():
        if cached_query == candidate or cached_query.endswith(" " + candidate):
            if _select_kakao_place(documents, location) is not None:
                return documents
    return None


def _cached_coordinate(item: ArticleLocation, cache: dict[str, Any]) -> dict[str, Any] | None:
    """Resolve a member strictly from existing Kakao cache, without cache writes."""
    location = item.location
    name = str(location.get("facility_name") or "").strip()
    for candidate in _facility_name_candidates(name):
        query = _facility_query(location, facility_name=candidate)
        documents = _cached_facility_documents(cache, query, candidate, location)
        if documents is None:
            continue
        place = _select_kakao_place(documents, location)
        if not place:
            continue
        try:
            lng, lat = float(place["x"]), float(place["y"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (math.isfinite(lng) and math.isfinite(lat)):
            continue
        return {
            "lng": lng, "lat": lat, "location_method": "kakao_cache_group_fallback",
            "matched": {"query_name": candidate, "place_name": place.get("place_name"),
                        "address_name": place.get("address_name"),
                        "road_address_name": place.get("road_address_name"),
                        "place_url": place.get("place_url")},
        }
    return None


async def _resolve_facilities(
    items: list[ArticleLocation], kakao_key: str
) -> dict[str, tuple[dict[str, Any] | None, str | None]]:
    # Serialize cache sessions so concurrent /markers requests also reuse writes.
    async with _facility_resolution_lock:
        return await _resolve_facilities_cached(items, kakao_key)


async def _resolve_facilities_cached(
    items: list[ArticleLocation], kakao_key: str
) -> dict[str, tuple[dict[str, Any] | None, str | None]]:
    cache = _load_kakao_cache()
    cache_changed = False
    semaphore = asyncio.Semaphore(5)
    resolved: dict[str, tuple[dict[str, Any] | None, str | None]] = {}
    query_locks: dict[str, asyncio.Lock] = {}

    async with httpx.AsyncClient(timeout=8) as client:
        async def resolve(item: ArticleLocation) -> None:
            nonlocal cache_changed
            location = item.location
            original_name = str(location.get("facility_name") or "").strip()
            candidates = _facility_name_candidates(original_name)

            for candidate_number, candidate in enumerate(candidates):
                query = _facility_query(location, facility_name=candidate)

                async with query_locks.setdefault(query, asyncio.Lock()):
                    if query not in cache:
                        documents = _cached_facility_documents(cache, query, candidate, location)
                        if documents is not None:
                            cache[query] = documents
                            cache_changed = True
                    if query not in cache:
                        async with semaphore:
                            response = await client.get(
                                KAKAO_KEYWORD_URL,
                                params={"query": query, "size": 10},
                                headers={"Authorization": f"KakaoAK {kakao_key}"},
                            )
                            if response.is_error:
                                try:
                                    error_body = response.json()
                                    detail = error_body.get("msg") or error_body.get(
                                        "message"
                                    )
                                    error_code = error_body.get("code")
                                    suffix = (
                                        f" ({error_code})"
                                        if error_code is not None
                                        else ""
                                    )
                                    message = f": {detail}{suffix}" if detail else ""
                                except (ValueError, AttributeError):
                                    message = ""
                                raise RuntimeError(
                                    f"Kakao HTTP {response.status_code}{message}"
                                )
                            cache[query] = response.json().get("documents", [])
                            cache_changed = True

                place = _select_kakao_place(cache[query], location)
                if not place:
                    continue

                resolved[item.marker_id] = (
                    {
                        "lng": float(place["x"]),
                        "lat": float(place["y"]),
                        "location_method": (
                            "kakao_keyword"
                            if candidate_number == 0
                            else "kakao_keyword_shortened"
                        ),
                        "matched": {
                            "query_name": candidate,
                            "place_name": place.get("place_name"),
                            "address_name": place.get("address_name"),
                            "road_address_name": place.get("road_address_name"),
                            "place_url": place.get("place_url"),
                        },
                    },
                    None,
                )
                return

            resolved[item.marker_id] = (
                None,
                "카카오에서 일치하는 시설을 찾지 못했습니다.",
            )

        # Finish the previous stage before the next stage checks its cache.
        for stage in (1, 2, 3):
            stage_items = [item for item in items if item.search_stage == stage]
            results = await asyncio.gather(
                *(resolve(item) for item in stage_items), return_exceptions=True
            )
            for item, result in zip(stage_items, results, strict=True):
                if isinstance(result, Exception):
                    resolved[item.marker_id] = (None, f"카카오 조회 실패: {result}")

    if cache_changed:
        _save_kakao_cache(cache)
    return resolved
