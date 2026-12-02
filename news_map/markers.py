"""Build map markers from articles, timelines and resolved coordinates."""
from __future__ import annotations

import os
from copy import deepcopy
from typing import Any

import psycopg

from news_locations import seoul_sigungu as _seoul_sigungu
from .fallbacks import cached_group_fallbacks, resolve_group_fallbacks
from .geocoding import _cached_coordinate, _load_kakao_cache, _resolve_facilities
from .models import ArticleLocation
from .spatial import _database_connection, _resolve_district, _resolve_dong, _seoul_marker_ids


def _marker_payload(item: ArticleLocation, coordinate: dict[str, Any]) -> dict[str, Any]:
    location = item.location
    return {
        "id": item.marker_id,
        "lat": coordinate["lat"],
        "lng": coordinate["lng"],
        "location_method": coordinate["location_method"],
        "matched": coordinate["matched"],
        "location": {
            "sido": location.get("sido"),
            "sigungu": location.get("sigungu"),
            "eupmyeondong": location.get("eupmyeondong"),
            "facility_name": location.get("facility_name"),
        },
        "article": {
            "source": item.article.get("source"),
            "title": item.article.get("title"),
            "url": item.article.get("url"),
            "published_at": item.article.get("published_at"),
            "summary": item.result.get("summary"),
            "category": item.result.get("category"),
        },
    }




async def build_markers(items, events, *, strict=False, check_boundaries=True):
    """Resolve coordinates before publishing completed timelines to PostgreSQL."""

    warnings: list[str] = []
    source_count = len(items)
    all_items = items
    event_templates = {}
    try:
        items, event_templates = plan_marker_items(items, events)
    except (OSError, ValueError, KeyError, TypeError) as error:
        if strict:
            raise
        warnings.append(f"통합 결과를 읽지 못해 원래 기사로 표시합니다: {type(error).__name__}")

    district_items = [item for item in items if item.location.get("coordinate_precision") == "district"]
    exact_items = [item for item in items if item.location.get("coordinate_precision") != "district"]
    facility_items = [item for item in exact_items if item.location.get("facility_name")]
    dong_items = [item for item in exact_items if not item.location.get("facility_name")]
    resolutions: dict[str, tuple[dict[str, Any] | None, str | None]] = {}

    if district_items:
        with _database_connection() as connection:
            for item in district_items:
                resolutions[item.marker_id] = _resolve_district(connection, item.location["sigungu"], item.location.get("sido"))

    kakao_key = os.getenv("KAKAO_REST_API_KEY", "").strip()
    if kakao_key:
        resolutions.update(await _resolve_facilities(facility_items, kakao_key))
    else:
        if strict and facility_items:
            raise ValueError("지도 저장에는 기존 KAKAO_REST_API_KEY 환경변수가 필요합니다")
        for item in facility_items:
            resolutions[item.marker_id] = (None, "KAKAO_REST_API_KEY가 설정되지 않았습니다.")
        if facility_items:
            warnings.append("카카오 REST API 키가 없어 시설명 위치는 아직 표시하지 않았습니다.")

    # A representative outside the country must fail before trying another member.
    boundary_facilities = {
        item.marker_id: resolutions[item.marker_id][0] for item in facility_items
        if item.search_stage in (2, 3) and resolutions.get(item.marker_id, (None, None))[0] is not None
    }
    if check_boundaries and boundary_facilities:
        try:
            with _database_connection() as connection:
                inside = _seoul_marker_ids(connection, boundary_facilities)
            for marker_id in boundary_facilities:
                if marker_id not in inside:
                    resolutions[marker_id] = (None, "검색된 좌표가 국내 행정경계 밖입니다.")
        except psycopg.Error:
            if strict:
                raise
            for marker_id in boundary_facilities:
                resolutions[marker_id] = (None, "국내 행정경계를 확인하지 못해 표시를 보류했습니다.")

    replacements = {}
    try:
        cache = _load_kakao_cache()
        if kakao_key:
            replacements = await resolve_group_fallbacks(
                facility_items, all_items, event_templates, resolutions,
                cached_coordinate=lambda item: _cached_coordinate(item, cache),
                resolve_facilities=lambda selected: _resolve_facilities(selected, kakao_key),
                connection_factory=_database_connection, inside_seoul=_seoul_marker_ids,
            )
        else:
            replacements = cached_group_fallbacks(
                facility_items, all_items, event_templates, resolutions,
                cached_coordinate=lambda item: _cached_coordinate(item, cache),
                connection_factory=_database_connection, inside_seoul=_seoul_marker_ids,
            )
        for marker_id, (_, coordinate) in replacements.items():
            resolutions[marker_id] = (coordinate, None)
    except (psycopg.Error, OSError, ValueError, TypeError, KeyError) as error:
        if strict:
            raise
        warnings.append(f"그룹 시설 대체 좌표를 확인하지 못했습니다: {type(error).__name__}")

    facility_dong_fallbacks = [
        item
        for item in facility_items
        if item.location.get("eupmyeondong")
        and resolutions.get(item.marker_id, (None, None))[0] is None
    ]
    dong_candidates = dong_items + facility_dong_fallbacks
    dong_fallback_successes = 0

    boundary_items = [item for item in items if item.search_stage in (2, 3)] if check_boundaries else []
    if dong_candidates or boundary_items:
        try:
            with _database_connection() as connection:
                dong_cache: dict[tuple[Any, ...], tuple[dict[str, Any] | None, str | None]] = {}
                for item in dong_candidates:
                    key = (
                        item.location.get("sido"),
                        _seoul_sigungu(item.location.get("sigungu")) or item.location.get("sigungu"),
                        item.location.get("eupmyeondong"),
                    )
                    if key not in dong_cache:
                        dong_cache[key] = _resolve_dong(connection, item.location)
                    coordinate, reason = dong_cache[key]
                    if coordinate:
                        resolutions[item.marker_id] = (coordinate, None)
                        if item in facility_dong_fallbacks:
                            dong_fallback_successes += 1
                    elif item.marker_id in resolutions:
                        facility_reason = resolutions[item.marker_id][1]
                        resolutions[item.marker_id] = (
                            None,
                            f"{facility_reason} 동 fallback 실패: {reason}",
                        )
                    elif item.marker_id not in resolutions:
                        resolutions[item.marker_id] = (None, reason)
                candidate_coordinates = {
                    item.marker_id: resolutions[item.marker_id][0]
                    for item in boundary_items
                    if resolutions.get(item.marker_id, (None, None))[0] is not None
                }
                inside = _seoul_marker_ids(connection, candidate_coordinates)
                for marker_id in candidate_coordinates:
                    if marker_id not in inside:
                        resolutions[marker_id] = (None, "검색된 좌표가 국내 행정경계 밖입니다.")
        except psycopg.Error as error:
            if strict:
                raise
            for item in dong_candidates:
                if item.marker_id in resolutions:
                    facility_reason = resolutions[item.marker_id][1]
                    resolutions[item.marker_id] = (
                        None,
                        f"{facility_reason} 동 fallback 실패: PostgreSQL에 연결하지 못했습니다.",
                    )
                else:
                    resolutions[item.marker_id] = (
                        None,
                        "PostgreSQL에 연결하지 못했습니다.",
                    )
            warnings.append(f"PostgreSQL 연결 실패: {error}")
            for item in boundary_items:
                if resolutions.get(item.marker_id, (None, None))[0] is not None:
                    resolutions[item.marker_id] = (None, "국내 행정경계를 확인하지 못해 표시를 보류했습니다.")

    try:
        cache = _load_kakao_cache()
        # Preserve the old cache-only recovery for unresolved dong/district anchors.
        cached_replacements = cached_group_fallbacks(
            dong_items + district_items, all_items, event_templates, resolutions,
            cached_coordinate=lambda item: _cached_coordinate(item, cache),
            connection_factory=_database_connection,
            inside_seoul=_seoul_marker_ids,
        )
        replacements.update(cached_replacements)
        for marker_id, (_, coordinate) in cached_replacements.items():
            resolutions[marker_id] = (coordinate, None)
    except (psycopg.Error, OSError, ValueError, TypeError, KeyError) as error:
        if strict:
            raise
        warnings.append(f"그룹 캐시 대체 좌표를 확인하지 못했습니다: {type(error).__name__}")

    marker_list: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    for item in items:
        coordinate, reason = resolutions[item.marker_id]
        if strict and reason and "조회 실패" in reason:
            raise RuntimeError("지도 좌표 조회에 실패하여 DB 교체를 보류했습니다")
        if coordinate:
            marker = _marker_payload(item, coordinate)
            if item.marker_id in replacements:
                member, _ = replacements[item.marker_id]
                marker["location"] = _marker_payload(member, coordinate)["location"]
            template = event_templates.get(item.marker_id)
            if template:
                marker["id"] = template["id"]
                marker["article"].update(template["article"])
                marker["event"] = template["event"]
            marker_list.append(marker)
        else:
            unresolved.append(
                {
                    "id": item.marker_id,
                    "title": item.article.get("title"),
                    "url": item.article.get("url"),
                    "source": item.article.get("source"),
                    "published_at": item.article.get("published_at"),
                    "sido": item.location.get("sido"),
                    "sigungu": item.location.get("sigungu"),
                    "facility_name": item.location.get("facility_name"),
                    "eupmyeondong": item.location.get("eupmyeondong"),
                    "reason": reason,
                }
            )

    return {
        "markers": marker_list,
        "unresolved": unresolved,
        "stats": {
            "seoul_locations": len(items),
            "source_articles": source_count,
            "group_cached_fallbacks": sum(coordinate.get("location_method") == "kakao_cache_group_fallback"
                                          for _, coordinate in replacements.values()),
            "group_facility_fallbacks": len(replacements),
            "resolved": len(marker_list),
            "unresolved": len(unresolved),
            "facility_locations": len(facility_items),
            "dong_locations": len(dong_items),
            "facility_dong_fallbacks": dong_fallback_successes,
            "search_stage_1": sum(item.search_stage == 1 for item in items),
            "search_stage_2": sum(item.search_stage == 2 for item in items),
            "search_stage_3": sum(item.search_stage == 3 for item in items),
        },
        "warnings": warnings,
    }


def combine_markers(markers, events):
    by_url = {m["article"].get("url"): m for m in markers}
    consumed, groups = set(), []
    for event in events:
        articles = {a["url"]: a for a in event.get("articles", [])}
        steps = event.get("steps", [])
        assigned = {url for step in steps for url in step["article_urls"]}
        visible = assigned & by_url.keys()
        if len(assigned) < 2 or not visible or assigned & consumed:
            continue
        preferred = event.get("representative_url")
        anchor = preferred if preferred in visible else next(u for u in articles if u in visible)
        marker = deepcopy(by_url[anchor])
        marker["id"] = "event-" + event["event_id"]
        marker["article"].update(title=event["title"], url=None, published_at=None, summary=None)
        marker["event"] = {
            "id": event["event_id"], "kind": "merged" if len(steps) == 1 else "timeline",
            "article_count": len(assigned),
            "source_count": len({articles[u].get("source") for u in assigned if articles[u].get("source")}),
            "steps": [{**step, "sources": [{k: articles[u].get(k) for k in
                         ("url", "title", "source", "published_at")} for u in step["article_urls"]]}
                      for step in steps],
        }
        groups.append(marker)
        consumed.update(assigned)
    return groups + [m for m in markers if m["article"].get("url") not in consumed]


def plan_marker_items(items, events):
    """Select anchors and singletons for the initial coordinate lookup.

Failed facility anchors try similarity-ranked group members before dong fallback.
A missing representative uses the first eligible event member.
"""
    by_id = {item.marker_id: item for item in items}
    placeholders = [
        {"id": item.marker_id, "_source_id": item.marker_id, "article": dict(item.article)}
        for item in items
    ]
    planned = combine_markers(placeholders, events)
    selected = [by_id[marker["_source_id"]] for marker in planned]
    templates = {
        marker["_source_id"]: marker for marker in planned if "event" in marker
    }
    return selected, templates
