"""Parse model JSON and validate locations against the original article."""
from __future__ import annotations

import json
import unicodedata
from typing import Any

from .models import AcceptedAnalysis, EventMention, RejectedAnalysis, analysis_adapter


def parse_model_json(content: str) -> Any:
    text = content.strip()
    if text.startswith("```"):
        first_newline = text.find("\n")
        if first_newline >= 0:
            text = text[first_newline + 1 :]
        if text.endswith("```"):
            text = text[:-3]
        text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            raise
        return json.loads(text[start : end + 1])


def sanitize_location_candidates(payload: Any) -> Any:
    """Normalize recoverable location issues before strict validation.

    A model response is rejected normally when no mappable location remains.
    No rejection reason is generated or required by the extraction contract.
    """
    if not isinstance(payload, dict):
        return payload
    payload = {k:v for k,v in payload.items() if k != 'reason'}
    if payload.get("keep") is False:
        return {"keep": False}
    if payload.get("keep") is not True:
        return payload
    locations = payload.get("locations")
    if not isinstance(locations, list):
        return payload

    sanitized: list[dict[str, Any]] = []
    for location in locations:
        if not isinstance(location, dict):
            continue
        eupmyeondong = location.get("eupmyeondong")
        facility_name = location.get("facility_name")
        administrative_names = {
            location.get("sido"),
            location.get("sigungu"),
            eupmyeondong,
        }
        if facility_name in administrative_names:
            location["facility_name"] = None
            facility_name = None
        if eupmyeondong or facility_name:
            sanitized.append(location)

    if not sanitized:
        return {"keep": False}
    if len(sanitized) != 1:
        return {"keep": False}
    payload["locations"] = sanitized
    return payload


def _searchable_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return "".join(normalized.split())


class EventEvidenceError(ValueError):
    pass


def validate_event_evidence(items: list[EventMention], body_text: str) -> None:
    """Require each location and its evidence to occur in the article body."""
    body = _searchable_text(body_text)
    for item in items:
        location = item.location
        evidence = _searchable_text(location.evidence_text)
        names = [name for name in (location.eupmyeondong, location.facility_name) if name]
        if not names and location.sigungu:
            names = [location.sigungu]
        if evidence not in body or not any(_searchable_text(name) in evidence for name in names):
            raise EventEvidenceError("사건 장소의 근거가 본문과 일치하지 않습니다")


def enforce_verbatim_location_candidates(
    result: Any, *, title: str, body_text: str
) -> Any:
    """Drop dong/facility values that the model invented from outside knowledge."""
    if not isinstance(result, AcceptedAnalysis):
        return result

    article_text = _searchable_text(f"{title}\n{body_text}")
    payload = result.model_dump(mode="json")
    verified_locations: list[dict[str, Any]] = []
    for location in payload["locations"]:
        eupmyeondong = location.get("eupmyeondong")
        if eupmyeondong and _searchable_text(eupmyeondong) not in article_text:
            location["eupmyeondong"] = None

        facility_name = location.get("facility_name")
        if facility_name and _searchable_text(facility_name) not in article_text:
            location["facility_name"] = None

        if location.get("eupmyeondong") or location.get("facility_name"):
            verified_locations.append(location)

    payload["locations"] = verified_locations
    if not verified_locations:
        return RejectedAnalysis(keep=False)
    if len(verified_locations) != 1:
        return RejectedAnalysis(keep=False)
    return analysis_adapter.validate_python(payload)


def _sanitize_batch_payload(payload: Any) -> Any:
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        return payload
    sanitized_results: list[Any] = []
    for item in payload["results"]:
        if not isinstance(item, dict):
            sanitized_results.append(item)
            continue
        item_id = item.get("id")
        result_payload = {key: value for key, value in item.items() if key != "id"}
        sanitized = sanitize_location_candidates(result_payload)
        if isinstance(sanitized, dict):
            sanitized_results.append({"id": item_id, **sanitized})
        else:
            sanitized_results.append(sanitized)
    return {"results": sanitized_results}
