"""Prepare map inputs, coordinate districts and visible article membership."""
from datetime import timedelta
import asyncio

from psycopg.types.json import Jsonb

from news_locations import search_stage, select_primary_location
from news_map.models import ArticleLocation


def validate_week(events, articles):
    from news_briefing.categories import published_day
    weeks = set()
    for event in events:
        for member in event["articles"]:
            article = articles.get(member["url"], member)
            day = published_day(article.get("published_at"))
            if day is None:
                raise ValueError("기사 발행일이 없어 주간 집계할 수 없습니다")
            weeks.add(day - timedelta(days=day.weekday()))
    if len(weeks) != 1:
        raise ValueError("기간 컬럼 없는 현재 DB에는 월~일 한 주 데이터만 저장할 수 있습니다")


def map_inputs(events, articles):
    """Same primary-location eligibility as the map loader, from this exact run."""
    items, seen = [], set()
    for event in events:
        for member in event["articles"]:
            url = member["url"]
            if url in seen:
                raise ValueError("타임라인 기사 중복 배정")
            seen.add(url)
            article = {**member, **articles.get(url, {})}
            selected = select_primary_location(article.get("locations") or [])
            if selected is None:
                continue
            _, location = selected
            stage = search_stage(location)
            if stage is not None:
                items.append(ArticleLocation(url, article, article, location, stage))
    return sorted(items, key=lambda item: item.search_stage)


def coordinate_districts(connection, markers):
    if not markers:
        return {}
    points = [{"id": m["id"], "lng": m["lng"], "lat": m["lat"]} for m in markers]
    rows = connection.execute("""
        SELECT DISTINCT ON (p.id) p.id,
            CASE WHEN s.sido_nm = '서울특별시' THEN d.sigungu_nm
                 ELSE s.sido_nm || ' ' || d.sigungu_nm END
        FROM jsonb_to_recordset(%s::jsonb) AS p(id text, lng double precision, lat double precision)
        JOIN boundary.admin_sigungu_2025q2 d
          ON ST_Covers(d.geom, ST_Transform(ST_SetSRID(ST_MakePoint(p.lng,p.lat),4326),5179))
        JOIN boundary.admin_sido_2025q2 s ON LEFT(d.sigungu_cd::text, 2) = s.sido_cd::text
        ORDER BY p.id, d.sigungu_cd
    """, (Jsonb(points),)).fetchall()
    return dict(rows)


def expand_markers(markers, events, districts):
    """Every article in a displayed group inherits that marker's resolved place."""
    by_event = {e["event_id"]: e for e in events}
    by_url = {a["url"]: e for e in events for a in e["articles"]}
    rows = {}
    for marker in markers:
        district = districts.get(marker["id"])
        if district is None:
            raise ValueError("표시 마커의 행정구역 경계를 확정하지 못했습니다")
        event_id = (marker.get("event") or {}).get("id")
        if event_id:
            event = by_event[event_id]
            visible_urls = {url for step in marker["event"]["steps"] for url in step["article_urls"]}
        else:
            url = marker["article"]["url"]
            event = by_url[url]
            visible_urls = {url}
        location = marker.get("location") or {}
        matched = marker.get("matched") or {}
        # A dong fallback is a dong point, not a verified facility point.
        if marker.get("location_method") in ("admin_dong_representative", "legal_dong_representative"):
            place = matched.get("dong_nm") or location.get("eupmyeondong")
        else:
            place = matched.get("place_name") or location.get("facility_name") or location.get("eupmyeondong")
        members = {a["url"]: a for a in event["articles"]}
        if not visible_urls <= members.keys():
            raise ValueError("지도 기사와 타임라인의 소속이 다릅니다")
        for url in sorted(visible_urls):
            if url in rows:
                raise ValueError("여러 마커에 동일 기사가 있습니다")
            rows[url] = {"article_url": url, "event_id": event["event_id"],
                         "title": members[url]["title"], "district": district, "place_name": place}
    return list(rows.values())


def prepare_map(connection,events,articles):
    from .markers import build_markers
    validate_week(events,articles)
    payload=asyncio.run(build_markers(map_inputs(events,articles),events,strict=True))
    districts=coordinate_districts(connection,payload['markers'])
    expanded=expand_markers(payload['markers'],events,districts)
    if not expanded:
        raise ValueError('지도 표시 기사가 없어 기존 결과를 보존합니다')
    return payload,districts,expanded
