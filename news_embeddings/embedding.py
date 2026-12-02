from __future__ import annotations

import json
import math



MODEL = "b200/bge-m3"
DIMENSIONS = 1024
BASE_URL = "https://rsc.all4land.com:14144/llm/v1"


def initialize_database(connection):
    # Fixed model/table prevents accidentally mixing embedding spaces.
    with connection.transaction():
        connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS public.news_embeddings (
                url TEXT PRIMARY KEY,
                vector vector(1024) NOT NULL
            )
        """)
        columns = connection.execute("""
            SELECT attname, format_type(atttypid, atttypmod)
            FROM pg_attribute
            WHERE attrelid = 'public.news_embeddings'::regclass
              AND attnum > 0 AND NOT attisdropped
            ORDER BY attnum
        """).fetchall()
        if columns != [("url", "text"), ("vector", "vector(1024)")]:
            raise ValueError("news_embeddings 테이블은 url TEXT, vector vector(1024) 구조여야 합니다")


def embed_batch(client, texts: list[str]) -> list[str]:
    response = client.embeddings.create(model=MODEL, input=texts, encoding_format="float")
    by_index = {}
    for item in response.data:
        if type(item.index) is not int or item.index in by_index or not 0 <= item.index < len(texts):
            raise ValueError("임베딩 응답 index가 중복되거나 범위를 벗어났습니다")
        values = item.embedding
        if len(values) != DIMENSIONS or any(
            isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value)
            for value in values
        ) or not any(values):
            raise ValueError("임베딩은 유한한 숫자 1024개로 된 0이 아닌 벡터여야 합니다")
        by_index[item.index] = json.dumps(values, separators=(",", ":"), allow_nan=False)
    if len(by_index) != len(texts):
        raise ValueError("임베딩 응답 개수가 입력과 다릅니다")
    return [by_index[index] for index in range(len(texts))]


def ingest(connection, client, articles: dict[str, str], *, batch_size=16, refresh=False):
    stats = {"articles": len(articles), "skipped": 0, "saved": 0, "batches": 0}
    items = list(articles.items())
    for start in range(0, len(items), batch_size):
        batch = items[start:start + batch_size]
        if not refresh:
            existing = {row[0] for row in connection.execute(
                "SELECT url FROM public.news_embeddings WHERE url = ANY(%s)",
                ([url for url, _ in batch],),
            ).fetchall()}
            stats["skipped"] += sum(url in existing for url, _ in batch)
            batch = [(url, text) for url, text in batch if url not in existing]
        if not batch:
            continue
        vectors = embed_batch(client, [text for _, text in batch])
        # Commit each successful batch so interrupted runs can resume by URL.
        with connection.transaction():
            with connection.cursor() as cursor:
                cursor.executemany("""
                    INSERT INTO public.news_embeddings (url, vector)
                    VALUES (%s, %s::vector)
                    ON CONFLICT (url) DO UPDATE SET vector = EXCLUDED.vector
                """, [(url, vector) for (url, _), vector in zip(batch, vectors, strict=True)])
        stats["saved"] += len(batch)
        stats["batches"] += 1
        print(f"저장 {stats['saved']}건 · 기존 건너뜀 {stats['skipped']}건", flush=True)
    return stats




def embed(connection,dataset,client,*,batch_size=16,refresh=False):
    from townmap_store.repository import records_for_search
    initialize_database(connection)
    articles=records_for_search(connection,dataset)
    texts={u:f"제목: {a['title'].strip()}\n요약: {a['summary'].strip()}" for u,a in articles.items()}
    return ingest(connection,client,texts,batch_size=batch_size,refresh=refresh)
