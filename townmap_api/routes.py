"""HTTP handlers for published PostgreSQL map data."""
import psycopg
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from news_locations import seoul_sigungu
from news_map.spatial import load_boundaries
from townmap_store.database import active_dataset, connect
from townmap_store.repository import marker_response, briefing_response
from news_map.mention_pipeline import build_mention_map

async def health(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


async def markers(_: Request) -> JSONResponse:
    try:
        dataset = active_dataset()
        payload = await run_in_threadpool(marker_response, dataset)
        if payload.get('_mention_live'):
            connection = await run_in_threadpool(connect)
            try:
                payload = await build_mention_map(connection, dataset)
            finally:
                await run_in_threadpool(connection.close)
        return JSONResponse(payload)
    except psycopg.Error:
        return JSONResponse({'error': '지도 데이터를 불러오지 못했습니다.'}, status_code=503)
    except ValueError as error:
        return JSONResponse({'error': str(error)}, status_code=503)


async def briefing(request: Request):
    district = seoul_sigungu(request.query_params.get("district"))
    if not district:
        return JSONResponse({"error": "서울 구 이름이 필요합니다."}, status_code=400)
    try:
        return JSONResponse(await run_in_threadpool(briefing_response, active_dataset(), district))
    except psycopg.Error:
        return JSONResponse({"error": "브리핑을 불러오지 못했습니다."}, status_code=503)


async def district_boundaries(_: Request) -> JSONResponse:
    try:
        payload = await run_in_threadpool(load_boundaries)
    except psycopg.Error as error:
        return JSONResponse({"error": f"지역 경계를 불러오지 못했습니다: {error}"}, status_code=500)
    if payload is None:
        return JSONResponse({"error": "서울특별시 경계를 찾지 못했습니다."}, status_code=500)
    return JSONResponse(payload)
