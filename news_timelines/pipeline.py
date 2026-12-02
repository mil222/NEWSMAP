"""Fixed original-row priority, binary allev expansion, then DeepSeek timelines."""
from __future__ import annotations


from .candidates import rank1_similarity, select_candidates
from .core import PROMPT_VERSION, Decision, DecisionError
from datetime import datetime
import hashlib
import json
from uuid import uuid4
from zoneinfo import ZoneInfo
from townmap_config import PROJECT_ROOT as ROOT

PIPELINE_VERSION = "townmap-fixed-priority-allev-remaining-rank1-v3"


def run_pipeline(rows, articles, run_id, judge, summarize, persist, emit, *, threshold=0.8,
                 stop_after=2, limit=None, progress=None, compatible=None):
    """Callbacks isolate external effects. Persist succeeds before claiming any URL."""
    assigned = set(progress["assigned"]) if progress else set()
    completed = set(progress["completed"]) if progress else set()
    # A rank1 below 0.6 is a singleton policy, including when another row lists it.
    singleton_urls = {row["article"]["url"] for row in rows
                      if row["candidates"] and row["candidates"][0]["cosine_similarity"] < 0.6}
    if progress:
        singleton_urls.update(progress.get("singleton_urls", ()))
    attempted, limited = len(completed), False
    counts = {"allev_calls": 0, "deepseek_groups": 0,
              "events": sum(bool(e["steps"]) for e in progress["events"].values()) if progress else 0,
              "singletons": 0}
    for row in rows:
        representative = row["article"]
        if representative["url"] in assigned or representative["url"] in completed:
            continue
        if limit is not None and attempted >= limit:
            limited = True
            break
        attempted += 1
        emit({"type": "representative", "url": representative["url"], "input_row": row["input_row"],
              "priority_count": row["priority_count"], "attempt": attempted})
        # Re-evaluate rank1 after earlier groups consumed candidates. Preserve a
        # low-score singleton even if a later representative lists that article.
        excluded = assigned | singleton_urls
        rank1_score = rank1_similarity(row, excluded)
        if rank1_score is not None and rank1_score < 0.6:
            singleton_urls.add(representative["url"])
        selected, allev_calls = select_candidates(
            row, excluded, judge, emit, threshold=threshold, stop_after=stop_after, compatible=compatible)
        counts["allev_calls"] += allev_calls
        if len(selected) < 2:
            emit({"type": "representative_complete", "url": representative["url"]})
            continue  # Keep available for later representatives; emit singles only at the end.
        emit({"type": "deepseek_request", "representative_url": representative["url"],
              "article_urls": [a["url"] for a in selected]})
        try:
            decision = summarize(selected)
        except DecisionError as exc:
            emit({"type": "deepseek_validation_error", "representative_url": representative["url"],
                  "article_urls": [a["url"] for a in selected],
                  "diagnostic": {**exc.details, "message": str(exc)}})
            raise
        counts["deepseek_groups"] += 1
        emit({"type": "deepseek_result", "article_urls": [a["url"] for a in selected],
              "decision": decision.model_dump(), "prompt_version": PROMPT_VERSION})
        event = make_event(run_id, selected, decision)
        members = {u for step in event["steps"] for u in step["article_urls"]}
        emit({"type": "deepseek_decision", "representative_url": representative["url"],
              "assigned_article_urls": sorted(members) if len(members) >= 2 else [],
              "deferred_article_urls": [a["url"] for a in selected
                                        if len(members) < 2 or a["url"] not in members]})
        if len(members) < 2:
            emit({"type": "representative_complete", "url": representative["url"]})
            continue
        # Deferred articles may still merge later. Don't emit/store duplicate originals now.
        event["articles"] = [a for a in selected if a["url"] in members]
        event["unassigned_article_urls"] = []
        event["group_key"] = group_key(event["articles"])
        if event["representative_url"] not in members:
            event["representative_url"] = event["articles"][0]["url"]
            event["title"] = event["articles"][0]["title"]
        persist(event)
        assigned.update(members)
        counts["events"] += 1
        emit({"type": "representative_complete", "url": representative["url"]})
    for url, article in articles.items():
        if url not in assigned:
            event = make_event(run_id, [article], Decision(steps=[], unassigned_article_ids=[0]))
            persist(event)
            counts["singletons"] += 1
    return {**counts, "representatives_attempted": attempted, "assigned_articles": len(assigned),
            "input_articles": len(articles), "limited": limited}


def main(argv=None):
    from townmap_store.entrypoints import dispatch
    return dispatch('timeline', argv)


def group_key(articles):
    return hashlib.sha256(json.dumps(sorted(a["url"] for a in articles)).encode()).hexdigest()


def make_event(run_id, articles, decision):
    steps = []
    for step in decision.steps:
        source = articles[step.time_source_id] if step.time_source_id is not None else None
        occurred = source.get("occurred_at") if source else None
        day = (occurred if len(occurred) == 10 else
               datetime.fromisoformat(occurred).astimezone(ZoneInfo("Asia/Seoul")).date().isoformat()) if occurred else None
        steps.append({"step_id": str(uuid4()), "action": step.action, "summary": step.summary,
                      "occurred_at": occurred, "date": day,
                      "time_source_url": source["url"] if source else None,
                      "time_precision": "unknown" if not occurred else "date" if len(occurred) == 10 else "time",
                      "article_urls": [articles[i]["url"] for i in step.article_ids]})
    # If any step on a day lacks a clock time, the whole day's internal order is unknown.
    uncertain_days = {s["date"] for s in steps if s["time_precision"] == "date"}
    for step in steps:
        step["order_within_date_known"] = step["date"] is not None and step["date"] not in uncertain_days
    def order(step):
        clock = datetime.fromisoformat(step["occurred_at"]).timestamp() if step["order_within_date_known"] else 0
        return (step["date"] is None, step["date"] or "", clock)
    steps.sort(key=order)
    return {"run_id": run_id, "event_id": str(uuid4()), "group_key": group_key(articles),
            "title": articles[0]["title"], "representative_url": articles[0]["url"],
            "steps": steps, "articles": articles,
            "unassigned_article_urls": [articles[i]["url"] for i in decision.unassigned_article_ids]}


def timeline(connection,dataset,client,*,candidate_set='current',threshold=.8,stop_after=2,max_tokens=8192,restart=False):
    from townmap_store.repository import fingerprint, current_candidates
    from news_timelines.candidates import prepare_rows
    from news_timelines.core import classify,validate_decision,PROMPT_VERSION
    from news_timelines.rerank import same_event,BINARY_PROMPT,JUDGE_CONFIG
    from .checkpoint import restore_progress,load_checkpoint,write,print_progress
    rows,articles=prepare_rows(current_candidates(connection,dataset,candidate_set),threshold)
    if not rows:
        raise ValueError('유사도 후보가 없습니다. search 단계를 먼저 실행하세요')
    digest=hashlib.sha256()
    for row in rows:
        digest.update(fingerprint(row).encode())
    identity=fingerprint([dataset,digest.hexdigest(),PIPELINE_VERSION,PROMPT_VERSION,BINARY_PROMPT,JUDGE_CONFIG,threshold,stop_after])
    # Only recovery diagnostics remain on disk; normal stage inputs/outputs are DB records.
    path=ROOT/'data'/'logs'/'postgres'/f'{hashlib.sha256(dataset.encode()).hexdigest()[:16]}_{identity}.jsonl'
    records=load_checkpoint(path,restart=restart)
    progress=restore_progress(records)
    if records and records[-1].get('type')=='completion':
        return list(progress['events'].values()),articles
    run_id=records[0]['run_id'] if records else str(uuid4())
    saved=dict(progress['events'])
    with path.open('a',encoding='utf-8') as stream:
        if not records:
            write(stream,{'type':'run','run_id':run_id,'input_hash':identity,'execute':True})
        def emit(record):
            write(stream,record)
            print_progress(record)
        def persist(event):
            if event['group_key'] not in saved:
                emit({'type':'event',**event})
                saved[event['group_key']]=event
        def judge(a,b):
            key=(a['url'],b['url'])
            return progress['judgments'][key] if key in progress['judgments'] else same_event(client,a,b)
        def summarize(group):
            old=progress['decisions'].get(tuple(a['url'] for a in group))
            return validate_decision(old,group) if old else classify(client,group,max_tokens=max_tokens,on_validation_retry=emit)
        stats=run_pipeline(rows,articles,run_id,judge,summarize,persist,emit,
                           threshold=threshold,stop_after=stop_after,progress=progress)
        emit({'type':'completion','status':'complete',**stats})
    return list(saved.values()),articles


if __name__ == "__main__":
    raise SystemExit(main())
