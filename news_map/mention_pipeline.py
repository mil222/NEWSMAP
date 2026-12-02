"""Publish event-location mention timelines through the existing map API."""
from __future__ import annotations

from psycopg.types.json import Jsonb

from news_locations import search_stage
from .markers import build_markers
from .models import ArticleLocation


def load_mention_events(connection, dataset):
    events = {}
    rows = connection.execute("""SELECT e.event_id,e.representative_id,e.event_data,m.id,m.item,a.article
        FROM townmap.mention_events e
        JOIN townmap.mention_event_members em ON em.event_id=e.event_id
        JOIN townmap.mentions m ON m.id=em.mention_id AND m.dataset=e.dataset
        JOIN townmap.mention_articles a ON a.dataset=m.dataset AND a.url=m.article_url
        WHERE e.dataset=%s ORDER BY e.event_id,m.article_url,m.item_order""", (dataset,))
    for event_id, representative, data, mid, item, article in rows:
        eid = str(event_id)
        event = events.setdefault(eid, {"id": eid, "representative": str(representative),
                                         "data": data, "members": {}})
        event["members"][str(mid)] = {"item": item, "article": article}
    total = connection.execute("SELECT count(*) FROM townmap.mentions WHERE dataset=%s", (dataset,)).fetchone()[0]
    covered = [mid for event in events.values() for mid in event["members"]]
    if not events or len(covered) != total or len(set(covered)) != total:
        raise ValueError("통합 결과가 없거나 추출 항목과 일치하지 않습니다. mention-timeline을 먼저 완료하세요")
    for event in events.values():
        members = event["members"]
        urls = [member["article"]["url"] for member in members.values()]
        if len(urls) != len(set(urls)) or event["representative"] not in members:
            raise ValueError("통합 사건의 기사 또는 대표 항목이 잘못되었습니다. mention-timeline을 다시 실행하세요")
        steps = event["data"].get("steps", [])
        step_ids = [mid for step in steps for mid in step.get("mention_ids", [])]
        if steps and (len(step_ids) != len(set(step_ids)) or set(step_ids) != set(members)):
            raise ValueError("통합 사건의 진행 단계와 항목이 일치하지 않습니다")
    return events


def article_location(event, member_id):
    member = event["members"][member_id]
    item, article = member["item"], member["article"]
    location = dict(item["location"])
    stage = search_stage(location)
    if stage is None and location.get("sigungu"):
        location["coordinate_precision"] = "district"
        stage = 1 if location.get("sido") else 2
    if stage is None:
        return None
    return ArticleLocation("mention-event-" + event["id"], article, item, location, stage)


def apply_event(marker, event):
    steps = event["data"].get("steps", [])
    if not steps:
        return marker
    members = event["members"]
    result_steps = []
    for step in steps:
        sources = [{key: members[mid]["article"].get(key) for key in ("url", "title", "source", "published_at")}
                   for mid in step["mention_ids"]]
        result_steps.append({**step, "sources": sources})
    sources = [source for step in result_steps for source in step["sources"]]
    marker["article"].update(title=event["data"].get("title"), url=None, published_at=None, summary=None)
    marker["event"] = {"id": event["id"], "kind": "merged" if len(steps) == 1 else "timeline",
                       "article_count": len(sources),
                       "source_count": len({source["source"] for source in sources if source.get("source")}),
                       "steps": result_steps}
    return marker


async def build_mention_map(connection, dataset, *, strict=False):
    events = load_mention_events(connection, dataset)
    pending = {eid: [event["representative"], *[mid for mid in event["members"] if mid != event["representative"]]]
               for eid, event in events.items()}
    markers, unresolved, warnings = [], {}, []
    while pending:
        items = []
        for eid, candidates in list(pending.items()):
            while candidates:
                item = article_location(events[eid], candidates.pop(0))
                if item is not None:
                    items.append(item)
                    break
            else:
                pending.pop(eid)
                unresolved.setdefault(eid, {"id": "mention-event-" + eid, "reason": "지도 위치 정보가 없습니다."})
        if not items:
            break
        payload = await build_markers(items, [], strict=strict, check_boundaries=False)
        warnings.extend(payload.get("warnings", []))
        for marker in payload["markers"]:
            eid = marker["id"].removeprefix("mention-event-")
            markers.append(apply_event(marker, events[eid]))
            pending.pop(eid)
            unresolved.pop(eid, None)
        for row in payload["unresolved"]:
            eid = row["id"].removeprefix("mention-event-")
            unresolved[eid] = row
    if not markers and strict:
        raise ValueError("지도 표시 가능한 사건이 없어 기존 결과를 보존합니다")
    result = {"markers": markers, "unresolved": list(unresolved.values()), "warnings": warnings,
              "stats": {"resolved": len(markers), "unresolved": len(unresolved),
                        "facility_locations": sum(bool(m["location"].get("facility_name")) for m in markers),
                        "dong_locations": sum(m["location_method"] in ("admin_dong_representative", "legal_dong_representative") for m in markers)}}
    return result


async def publish_mentions(connection, dataset):
    result = await build_mention_map(connection, dataset, strict=True)
    with connection.transaction():
        connection.execute("""INSERT INTO townmap.mention_maps (dataset,payload) VALUES (%s,%s)
            ON CONFLICT(dataset) DO UPDATE SET payload=EXCLUDED.payload""", (dataset, Jsonb(result)))
    return {"events": len(result["markers"]) + len(result["unresolved"]),
            "resolved": len(result["markers"]), "unresolved": len(result["unresolved"])}
