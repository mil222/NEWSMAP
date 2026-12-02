"""Fixed representative priority and similarity-ordered candidate selection."""
import math
import time

from .core import valid_time


def prepare_rows(rows, threshold=0.8):
    """Count only this row's directed candidates, once; ties retain file order."""
    if not math.isfinite(threshold) or not -1 <= threshold <= 1:
        raise ValueError("threshold는 -1~1이어야 합니다")
    prepared, articles, primary = [], {}, set()

    def validate(article):
        if not all(isinstance(article.get(k), str) and article[k].strip()
                   for k in ("url", "title", "summary")):
            raise ValueError("기사 URL·제목·요약이 필요합니다")
        if article.get("action") is not None and not isinstance(article["action"], str):
            raise ValueError("action은 문자열 또는 null이어야 합니다")
        valid_time(article.get("occurred_at"))

    for index, row in enumerate(rows, 1):
        article = row["article"]
        validate(article)
        url = article["url"]
        if url in primary:
            raise ValueError("기준 기사 URL이 중복된 입력입니다")
        primary.add(url)
        articles[url] = article
        neighbors = {}
        for candidate in row["candidates"]:
            other = candidate["article"]
            validate(other)
            score = candidate["cosine_similarity"]
            if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score):
                raise ValueError("유사도는 유한한 숫자여야 합니다")
            if not -1.000001 <= score <= 1.000001:
                raise ValueError("유사도 범위 오류")
            other_url = other["url"]
            articles.setdefault(other_url, other)
            if other_url == url:
                continue
            if other_url not in neighbors or score > neighbors[other_url]["cosine_similarity"]:
                neighbors[other_url] = candidate
        ordered = sorted(neighbors.values(), key=lambda c: -c["cosine_similarity"])
        prepared.append({"article": article, "candidates": ordered, "input_row": index,
                         "priority_count": sum(c["cosine_similarity"] >= threshold for c in ordered)})
    # Prefer the original article row over its copies inside other rows.
    for row in prepared:
        row["candidates"] = [{**c, "article": articles[c["article"]["url"]]} for c in row["candidates"]]
    prepared.sort(key=lambda row: -row["priority_count"])
    return prepared, articles


def rank1_similarity(row, excluded):
    """Highest score still eligible when this representative starts processing."""
    return next((c["cosine_similarity"] for c in row["candidates"]
                 if c["article"]["url"] not in excluded), None)


def select_candidates(row, assigned, judge, emit, *, threshold=0.8, stop_after=2, compatible=None):
    """Choose the scan policy from the first remaining candidate, then keep it fixed."""
    representative = row["article"]
    selected, negative_run, allev_calls = [representative], 0, 0
    rank1_score = rank1_similarity(row, assigned)
    if rank1_score is None:
        return selected, allev_calls
    if rank1_score < 0.6:
        emit({"type": "candidate_scan_skipped", "representative_url": representative["url"],
              "rank1_similarity": rank1_score, "reason": "rank1_below_0.6"})
        return selected, allev_calls
    effective_stop_after = 1 if rank1_score < 0.7 else stop_after
    emit({"type": "candidate_scan_policy", "representative_url": representative["url"],
          "rank1_similarity": rank1_score, "stop_after": effective_stop_after})
    for candidate in row["candidates"]:
        article, score = candidate["article"], candidate["cosine_similarity"]
        if article["url"] in assigned:
            continue  # A skipped candidate neither increments nor resets the streak.
        if compatible is not None and not compatible(selected, article):
            continue
        if score >= threshold:
            selected.append(article)
            continue
        start = time.perf_counter()
        # Errors propagate; never interpret a timeout or invalid answer as B.
        accepted = judge(representative, article)
        if type(accepted) is not bool:
            raise ValueError("allev 판정은 bool이어야 합니다")
        allev_calls += 1
        negative_run = 0 if accepted else negative_run + 1
        emit({"type": "allev_decision", "representative_url": representative["url"],
              "candidate_url": article["url"], "cosine_similarity": score,
              "choice": "A" if accepted else "B", "negative_streak": negative_run,
              "elapsed_seconds": round(time.perf_counter() - start, 3)})
        if accepted:
            selected.append(article)
        elif negative_run >= effective_stop_after:
            emit({"type": "candidate_scan_stopped", "representative_url": representative["url"],
                  "candidate_url": article["url"], "negative_streak": negative_run})
            break
    return selected, allev_calls
