"""Extract and embed independent event-location mentions without altering published data."""
from __future__ import annotations

import json
from uuid import uuid4

from pydantic import ValidationError
from psycopg.types.json import Jsonb

from news_embeddings.embedding import embed_batch
from townmap_config import PROJECT_ROOT
from .event_mentions import extract_mentions
from .validation import EventEvidenceError

PROMPT_VERSION = "event-mentions-v2"


def store_article(connection, dataset, article, items, model_group):
    """Insert one completed article and all of its mentions atomically."""
    # 같은 기사에서 같은 장소가 반복되면 마지막 항목 하나만 저장한다.
    unique = {}
    for item in items:
        location = item.location
        place = location.facility_name or location.eupmyeondong
        key = tuple((value or "").replace(" ", "") for value in
                    (location.sido, location.sigungu, place))
        unique[key] = item
    items = list(unique.values())
    with connection.transaction():
        connection.execute("""INSERT INTO townmap.mention_articles
            (dataset,url,article,prompt_version,model_group) VALUES (%s,%s,%s,%s,%s)""",
            (dataset, article.url, Jsonb(article.reference().model_dump(mode="json")),
             PROMPT_VERSION, model_group))
        for order, item in enumerate(items):
            connection.execute("""INSERT INTO townmap.mentions
                (id,dataset,article_url,item_order,item) VALUES (%s,%s,%s,%s,%s)""",
                (uuid4(), dataset, article.url, order, Jsonb(item.model_dump(mode="json"))))


async def preprocess(connection, dataset, articles, router, model_group):
    completed = {row[0]: (row[1], row[2]) for row in connection.execute(
        "SELECT url,prompt_version,model_group FROM townmap.mention_articles WHERE dataset=%s", (dataset,))}
    if any(value != (PROMPT_VERSION, model_group) for value in completed.values()):
        raise ValueError("기존 결과의 추출 버전 또는 모델이 다릅니다. 새 데이터셋을 사용하세요")
    pending = [article for article in articles if article.url not in completed]
    total = processed = failed = failed_validation = 0
    for number, article in enumerate(pending, 1):
        print(f"[{number}/{len(pending)}] 처리 중: {article.title}", flush=True)
        try:
            items = await extract_mentions(router, article, model_group=model_group, tenant_id="local")
        except EventEvidenceError as error:
            log_dir = PROJECT_ROOT / "data" / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_path = log_dir / "mention_evidence_errors.jsonl"
            with log_path.open("a", encoding="utf-8") as log:
                log.write(json.dumps({"dataset": dataset, "url": article.url, "title": article.title,
                                      "error": str(error)}, ensure_ascii=False) + "\n")
            failed += 1
            print(f"[{number}/{len(pending)}] 장소 근거 확인 실패: 기록 후 다음 기사로 넘어갑니다.", flush=True)
            continue
        except ValidationError as error:
            log_dir = PROJECT_ROOT / "data" / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_path = log_dir / "mention_validation_errors.jsonl"
            issues = [{"field": ".".join(map(str, issue["loc"])), "message": issue["msg"]}
                      for issue in error.errors()]
            with log_path.open("a", encoding="utf-8") as log:
                log.write(json.dumps({"dataset": dataset, "url": article.url, "title": article.title,
                                      "errors": issues}, ensure_ascii=False) + "\n")
            failed_validation += 1
            print(f"[{number}/{len(pending)}] 응답 형식 오류: {issues}; 기록 후 다음 기사로 넘어갑니다.", flush=True)
            continue
        store_article(connection, dataset, article, items, model_group)
        processed += 1
        total += len(items)
        print(f"[{number}/{len(pending)}] 저장 완료: {len(items)}개 항목", flush=True)
    return {"processed": processed, "mentions": total, "failed_evidence": failed,
            "failed_validation": failed_validation,
            "skipped_existing": len(articles) - len(pending)}


def embed_mentions(connection, dataset, client, *, batch_size=16):
    rows = connection.execute("""SELECT m.id, a.article->>'title', m.item->>'summary'
        FROM townmap.mentions m
        JOIN townmap.mention_articles a ON a.dataset=m.dataset AND a.url=m.article_url
        LEFT JOIN townmap.mention_embeddings e ON e.mention_id=m.id
        WHERE m.dataset=%s AND e.mention_id IS NULL ORDER BY m.article_url,m.item_order""",
        (dataset,)).fetchall()
    saved = 0
    for start in range(0, len(rows), batch_size):
        batch = rows[start:start + batch_size]
        vectors = embed_batch(client, [f"제목: {title}\n요약: {summary}" for _, title, summary in batch])
        with connection.transaction():
            for (mention_id, _, _), vector in zip(batch, vectors, strict=True):
                connection.execute("""INSERT INTO townmap.mention_embeddings(mention_id, vector)
                    VALUES (%s,%s::vector) ON CONFLICT (mention_id) DO NOTHING""", (mention_id, vector))
        saved += len(batch)
        print(f"임베딩 저장 {saved}/{len(rows)}건", flush=True)
    return {"embedded": saved}


def search_mentions(connection, dataset, *, top_k=150):
    """Replace candidate lists atomically, scoped to one dataset."""
    if top_k < 1:
        raise ValueError("top-k는 양수여야 합니다")
    total, missing = connection.execute("""SELECT count(*), count(*) FILTER (WHERE e.mention_id IS NULL)
        FROM townmap.mentions m LEFT JOIN townmap.mention_embeddings e ON e.mention_id=m.id
        WHERE m.dataset=%s""", (dataset,)).fetchone()
    if total == 0:
        raise ValueError("검색할 사건 항목이 없습니다")
    if missing:
        raise ValueError(f"임베딩이 없는 항목 {missing}건: 먼저 mention-embed를 실행하세요")
    with connection.transaction():
        sources = connection.execute("SELECT id FROM townmap.mentions WHERE dataset=%s ORDER BY id", (dataset,)).fetchall()
        connection.execute("""DELETE FROM townmap.mention_candidates c USING townmap.mentions m
            WHERE c.source_id=m.id AND m.dataset=%s""", (dataset,))
        count = 0
        for index, (source_id,) in enumerate(sources, 1):
            cursor = connection.execute("""INSERT INTO townmap.mention_candidates
            (source_id,candidate_id,rank,similarity)
            SELECT source.id, candidate.id,
                row_number() OVER (PARTITION BY source.id ORDER BY candidate.distance,candidate.id),
                1 - candidate.distance
            FROM townmap.mentions source
            JOIN townmap.mention_embeddings source_vector ON source_vector.mention_id=source.id
            CROSS JOIN LATERAL (
                SELECT target.id, target_vector.vector <=> source_vector.vector AS distance
                FROM townmap.mentions target
                JOIN townmap.mention_embeddings target_vector ON target_vector.mention_id=target.id
                WHERE target.dataset=source.dataset AND target.id<>source.id
                ORDER BY distance,target.id LIMIT %s
            ) candidate
            WHERE source.dataset=%s AND source.id=%s""", (top_k, dataset, source_id))
            count += cursor.rowcount
            print(f"[{index}/{total}] 후보 {cursor.rowcount}개 선정 (최종 저장 전)", flush=True)
    return {"mentions": total, "candidate_pairs": count, "top_k": top_k}


