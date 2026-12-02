"""PostgreSQL representative points and administrative boundaries."""
from __future__ import annotations

import json
import os
from functools import lru_cache
from typing import Any

import psycopg

from news_locations import SEOUL_NAMES, seoul_sigungu as _seoul_sigungu


def _database_connection() -> psycopg.Connection[Any]:
    database_url = os.getenv("TOWNMAP_DATABASE_URL", "").strip()
    if database_url:
        return psycopg.connect(database_url, connect_timeout=5)
    # libpq의 PGHOST, PGPORT, PGDATABASE, PGUSER, PGPASSWORD도 지원한다.
    return psycopg.connect(connect_timeout=5)


def _select_dong_row(
    rows: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, str | None]:
    if not rows:
        return None, "PostgreSQL에서 일치하는 동을 찾지 못했습니다."
    if len(rows) == 1:
        return rows[0], None

    contexts = {
        (row.get("sido_nm"), row.get("sigungu_nm"), row.get("dong_nm"))
        for row in rows
    }
    admin_rows = [row for row in rows if row.get("dong_type") == "admin_dong"]
    has_legal_row = any(row.get("dong_type") == "legal_dong" for row in rows)
    only_admin_or_legal = all(
        row.get("dong_type") in {"admin_dong", "legal_dong"} for row in rows
    )

    # 같은 시군구·동 이름의 법정동과 행정동이 함께 조회된 경우에는
    # 동네 생활권을 나타내는 행정동 대표점을 우선한다.
    if (
        len(contexts) == 1
        and len(admin_rows) == 1
        and has_legal_row
        and only_admin_or_legal
    ):
        return admin_rows[0], None

    return None, "같은 이름의 동이 여러 개라 위치를 확정할 수 없습니다."


def _resolve_dong(
    connection: psycopg.Connection[Any], location: dict[str, Any]
) -> tuple[dict[str, Any] | None, str | None]:
    sido = location.get("sido")
    sigungu = _seoul_sigungu(location.get("sigungu")) or location.get("sigungu")
    if sido in SEOUL_NAMES:
        sido = "서울특별시"
    params: list[Any] = [location["eupmyeondong"]]
    sido_clause = ""
    if sido in {"전남광주", "전남광주특별시", "전남광주통합특별시"}:
        sido_clause = " AND sido_nm = ANY(%s)"
        params.append(["전라남도", "광주광역시"])
    elif sido:
        sido = {"강원도": "강원특별자치도", "전라북도": "전북특별자치도", "제주도": "제주특별자치도"}.get(sido, sido)
        sido_clause = " AND sido_nm = %s"
        params.append(sido)
    sigungu_clause = ""
    if sigungu:
        sigungu_clause = " AND sigungu_nm = %s"
        params.append(sigungu)
        if sigungu.endswith("시"):
            sigungu_clause = " AND (sigungu_nm = %s OR sigungu_nm LIKE %s)"
            params.append(sigungu + " %")

    query = f"""
        SELECT
            dong_type,
            sido_nm,
            sigungu_nm,
            dong_cd,
            dong_nm,
            ST_AsGeoJSON(
                ST_Transform(center_geom_5179, 4326)
            )::json AS location
        FROM boundary.v_dong_search
        WHERE dong_nm = %s
          {sido_clause}
          {sigungu_clause}
        ORDER BY dong_type, dong_cd
    """
    with connection.cursor() as cursor:
        cursor.execute(query, params)
        columns = [column.name for column in cursor.description or []]
        rows = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]

    row, reason = _select_dong_row(rows)
    if row is None:
        return None, reason
    coordinates = row.pop("location")["coordinates"]
    return {
        "lng": coordinates[0],
        "lat": coordinates[1],
        "location_method": f"{row['dong_type']}_representative",
        "matched": row,
    }, None


def _resolve_district(connection, district, sido=None):
    """Use a district representative point only for explicitly corrected district-only locations."""
    rows = connection.execute("""
        SELECT ST_X(point), ST_Y(point) FROM (
            SELECT ST_Transform(ST_PointOnSurface(geom),4326) AS point
            FROM boundary.admin_sigungu_2025q2
            WHERE sigungu_nm=%s AND (%s::text IS NULL OR LEFT(sigungu_cd::text,2) IN
                (SELECT sido_cd::text FROM boundary.admin_sido_2025q2 WHERE sido_nm=%s))
        ) AS district
    """, (district, sido, sido)).fetchall()
    if len(rows) != 1:
        return None, "구 대표 위치를 찾지 못했습니다."
    row = rows[0]
    return {"lng": row[0], "lat": row[1], "location_method": "district_representative",
            "matched": {"sigungu_nm": district, "place_name": district + " 대표 위치"}}, None


def _seoul_marker_ids(
    connection: psycopg.Connection[Any], coordinates: dict[str, dict[str, Any]]
) -> set[str]:
    """Check candidate coordinates against the stored domestic polygons."""
    if not coordinates:
        return set()
    points = [
        {"marker_id": marker_id, "lng": value["lng"], "lat": value["lat"]}
        for marker_id, value in coordinates.items()
    ]
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT DISTINCT points.marker_id
            FROM jsonb_to_recordset(%s::jsonb)
                AS points(marker_id text, lng double precision, lat double precision)
            JOIN boundary.admin_sido_2025q2 AS sido
              ON ST_Covers(
                 sido.geom,
                 ST_Transform(ST_SetSRID(ST_MakePoint(points.lng, points.lat), 4326), 5179)
             )
        """, (json.dumps(points),))
        return {row[0] for row in cursor.fetchall()}




@lru_cache(maxsize=1)
def load_boundaries():
    district_query = """
        SELECT
            d.sigungu_cd,
            d.sigungu_nm,
            ST_AsGeoJSON(
                ST_Transform(
                    ST_SimplifyPreserveTopology(d.geom, 15),
                    4326
                ),
                6
            )::json AS geometry,
            ST_AsGeoJSON(
                ST_Transform(
                    CASE
                        WHEN ST_Covers(d.geom, ST_Centroid(d.geom))
                            THEN ST_Centroid(d.geom)
                        ELSE ST_PointOnSurface(d.geom)
                    END,
                    4326
                ),
                6
            )::json AS center
        FROM boundary.admin_sigungu_2025q2 d
        WHERE LEFT(d.sigungu_cd::text, 2) = '11'
        ORDER BY d.sigungu_cd
    """
    seoul_query = """
        SELECT ST_AsGeoJSON(
            ST_Transform(
                ST_SimplifyPreserveTopology(geom, 15),
                4326
            ),
            6
        )::json AS geometry
        FROM boundary.admin_sido_2025q2
        WHERE sido_cd::text = '11'
    """
    with _database_connection() as connection, connection.cursor() as cursor:
        cursor.execute(district_query)
        columns = [column.name for column in cursor.description or []]
        boundaries = [
            dict(zip(columns, row, strict=True)) for row in cursor.fetchall()
        ]
        cursor.execute(seoul_query)
        seoul_row = cursor.fetchone()
        if seoul_row is None:
            return None
        seoul_boundary = seoul_row[0]
        cursor.execute("""SELECT sido_nm, ST_AsGeoJSON(ST_Transform(ST_SimplifyPreserveTopology(geom, 15), 4326), 6)::json
                          FROM boundary.admin_sido_2025q2""")
        provinces = [{"name": name, "geometry": geometry} for name, geometry in cursor.fetchall()]
    return {"boundaries": boundaries, "seoul_boundary": seoul_boundary, "provinces": provinces}
