"""Run the existing timeline policy on event-location mention IDs."""
from __future__ import annotations

import hashlib
from uuid import uuid4

from psycopg.types.json import Jsonb

from townmap_config import PROJECT_ROOT
from townmap_store.repository import fingerprint
from .candidates import prepare_rows
from .checkpoint import load_checkpoint, print_progress, restore_progress, write
from .core import PROMPT_VERSION, classify, validate_decision
from .pipeline import PIPELINE_VERSION, run_pipeline
from .rerank import BINARY_PROMPT, JUDGE_CONFIG, same_event


def load_rows(connection, dataset):
    mentions = {}
    for mid, article, item in connection.execute("""SELECT m.id,a.article,m.item
        FROM townmap.mentions m JOIN townmap.mention_articles a
          ON a.dataset=m.dataset AND a.url=m.article_url
        WHERE m.dataset=%s ORDER BY m.article_url,m.item_order""", (dataset,)):
        key = str(mid)
        mentions[key] = {**article, **{k: item.get(k) for k in
            ("summary", "category", "action", "occurred_at")},
            "locations": [item["location"]], "source_url": article["url"], "url": key}
    if not mentions:
        raise ValueError("사건 항목이 없습니다")
    neighbors = {key: [] for key in mentions}
    for source_id, candidate_id, rank, similarity in connection.execute("""SELECT c.source_id,c.candidate_id,c.rank,c.similarity
        FROM townmap.mention_candidates c JOIN townmap.mentions m ON m.id=c.source_id
        WHERE m.dataset=%s ORDER BY c.source_id,c.rank""", (dataset,)):
        source, candidate = str(source_id), str(candidate_id)
        if candidate not in mentions or source == candidate:
            raise ValueError("유사 후보의 데이터셋 또는 ID가 올바르지 않습니다")
        neighbors[source].append({"rank": rank, "cosine_similarity": similarity,
                                  "article": mentions[candidate]})
    if len(mentions) > 1 and any(not candidates for candidates in neighbors.values()):
        raise ValueError("유사 후보가 없는 항목이 있습니다. mention-search를 먼저 실행하세요")
    return [{"article": article, "candidates": [candidate for candidate in neighbors[key]
             if candidate["article"]["source_url"] != article["source_url"]]}
            for key, article in mentions.items()]


def model_article(article):
    return {**article, "url": article["source_url"]}


def save_events(connection, dataset, events, mentions):
    covered = [a["url"] for event in events for a in event["articles"]]
    if len(covered) != len(set(covered)) or set(covered) != set(mentions):
        raise ValueError("통합 결과에서 항목 ID가 누락되거나 중복되었습니다")
    for event in events:
        urls = [mentions[article["url"]]["source_url"] for article in event["articles"]]
        if len(urls) != len(set(urls)):
            raise ValueError("한 기사의 여러 추출 항목이 같은 사건에 포함되었습니다")
    with connection.transaction():
        connection.execute("DELETE FROM townmap.mention_maps WHERE dataset=%s", (dataset,))
        connection.execute("DELETE FROM townmap.mention_events WHERE dataset=%s", (dataset,))
        for event in events:
            steps = [{**{k: v for k, v in step.items() if k not in ("article_urls", "time_source_url")},
                      "mention_ids": step["article_urls"],
                      "time_source_mention_id": step["time_source_url"]} for step in event["steps"]]
            data = {"title": event["title"], "steps": steps, "group_key": event["group_key"]}
            connection.execute("""INSERT INTO townmap.mention_events
                (event_id,dataset,representative_id,event_data) VALUES (%s,%s,%s,%s)""",
                (event["event_id"], dataset, event["representative_url"], Jsonb(data)))
            for article in event["articles"]:
                connection.execute("INSERT INTO townmap.mention_event_members (event_id,mention_id) VALUES (%s,%s)",
                                   (event["event_id"], article["url"]))


def timeline_mentions(connection, dataset, client, *, threshold=.8, stop_after=2, max_tokens=8192, restart=False):
    rows, mentions = prepare_rows(load_rows(connection, dataset), threshold)
    identity = fingerprint(["mention-timeline-v2", dataset, [fingerprint(row) for row in rows],
                            PIPELINE_VERSION, PROMPT_VERSION, BINARY_PROMPT, JUDGE_CONFIG, threshold, stop_after])
    name = hashlib.sha256(dataset.encode()).hexdigest()[:16]
    path = PROJECT_ROOT / "data" / "logs" / "postgres" / f"mention_{name}_{identity}.jsonl"
    records = load_checkpoint(path, restart=restart)
    progress = restore_progress(records)
    saved = dict(progress["events"])
    if not records or records[-1].get("type") != "completion":
        run_id = records[0]["run_id"] if records else str(uuid4())
        with path.open("a", encoding="utf-8") as stream:
            if not records:
                write(stream, {"type": "run", "run_id": run_id, "input_hash": identity, "execute": True})
            def emit(record):
                write(stream, record)
                print_progress(record)
            def persist(event):
                if event["group_key"] not in saved:
                    emit({"type": "event", **event})
                    saved[event["group_key"]] = event
            def judge(a, b):
                key = (a["url"], b["url"])
                return progress["judgments"][key] if key in progress["judgments"] else same_event(client, model_article(a), model_article(b))
            def summarize(group):
                old = progress["decisions"].get(tuple(a["url"] for a in group))
                return validate_decision(old, group) if old else classify(
                    client, [model_article(a) for a in group], max_tokens=max_tokens, on_validation_retry=emit)
            def compatible(selected, candidate):
                return all(item["source_url"] != candidate["source_url"] for item in selected)
            stats = run_pipeline(rows, mentions, run_id, judge, summarize, persist, emit,
                                 threshold=threshold, stop_after=stop_after, progress=progress, compatible=compatible)
            emit({"type": "completion", "status": "complete", **stats})
    events = list(saved.values())
    save_events(connection, dataset, events, mentions)
    return {"mentions": len(mentions), "events": len(events),
            "merged_events": sum(bool(event["steps"]) for event in events)}
