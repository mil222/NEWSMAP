"""Cosine candidate retrieval and PostgreSQL storage, without LLM calls."""
from __future__ import annotations

import json
from time import perf_counter

import numpy as np



def candidate_rows(connection, records, *, top_k=100, limit=None, url=None, batch_size=256):
    if top_k < 1 or batch_size < 1 or (limit is not None and limit < 1):
        raise ValueError("top-k, batch-size, limit은 양수여야 합니다")
    if url is not None and url not in records:
        raise ValueError("지정 URL이 입력 JSONL에 없습니다")
    started = perf_counter()
    print("검색 대상 벡터 일괄 로딩 중...", flush=True)
    # Cast explicitly so no pgvector client adapter is required.
    stored = dict(connection.execute(
        "SELECT url, vector::text FROM public.news_embeddings WHERE url = ANY(%s)",
        (list(records),),
    ).fetchall())
    available = stored.keys()
    missing = [key for key in records if key not in available]
    if url is not None:
        if url not in available:
            raise ValueError("지정 URL의 임베딩이 DB에 없습니다")
        targets = [url]
    else:
        targets = [key for key in records if key in available]
        if limit is not None:
            targets = targets[:limit]
    # Stable sorting of scores below breaks exact ties by URL.
    scope = sorted(key for key in records if key in available)
    indices = {key: index for index, key in enumerate(scope)}
    vectors = np.empty((len(scope), 1024), dtype=np.float64)
    for index, key in enumerate(scope):
        try:
            vector = np.asarray(json.loads(stored[key]), dtype=np.float64)
        except (ValueError, TypeError) as exc:
            raise ValueError("저장된 벡터 형식을 확인하세요") from exc
        if vector.shape != (1024,) or not np.isfinite(vector).all():
            raise ValueError("저장된 벡터는 유한한 숫자 1024개여야 합니다")
        norm = np.linalg.norm(vector)
        if not np.isfinite(norm) or norm == 0:
            raise ValueError("저장된 벡터의 길이는 유한한 양수여야 합니다")
        vectors[index] = vector / norm
    del stored
    print(f"벡터 {len(scope)}건 로딩 완료 ({perf_counter() - started:.1f}초) · "
          f"기준 기사 {len(targets)}건을 {batch_size}건씩 계산", flush=True)
    stats = {"input_articles": len(records), "embedded_articles": len(available),
             "missing_embedding_urls": missing, "queries": 0, "candidate_pairs": 0}

    def generate():
        count = min(top_k, max(0, len(scope) - 1))
        for start in range(0, len(targets), batch_size):
            batch = targets[start:start + batch_size]
            batch_indices = [indices[target] for target in batch]
            # Only batch_size x N scores live in memory, never the full N x N matrix.
            scores = vectors[batch_indices] @ vectors.T
            np.clip(scores, -1.0, 1.0, out=scores)
            scores[np.arange(len(batch)), batch_indices] = -np.inf
            for target, similarities in zip(batch, scores, strict=True):
                best = np.argsort(-similarities, kind="stable")[:count]
                candidates = [
                    {"rank": rank, "cosine_similarity": float(similarities[index]),
                     "article": records[scope[index]]}
                    for rank, index in enumerate(best, 1)
                ]
                # Preserve the output statistics: queries counts processed articles.
                stats["queries"] += 1
                stats["candidate_pairs"] += len(candidates)
                yield {"article": records[target], "candidates": candidates}
    return generate(), stats


def main(argv=None):
    from townmap_store.entrypoints import dispatch
    return dispatch('search', argv)


def search(connection,dataset,*,top_k=150,batch_size=256):
    from townmap_store.repository import records_for_search, save_current_candidates
    records=records_for_search(connection,dataset)
    rows,stats=candidate_rows(connection,records,top_k=top_k,batch_size=batch_size)
    if stats['missing_embedding_urls']:
        raise ValueError(f"임베딩 누락 {len(stats['missing_embedding_urls'])}건: 먼저 embed 단계를 완료하세요")
    save_current_candidates(connection,dataset,rows)
    return stats


if __name__ == "__main__":
    raise SystemExit(main())
