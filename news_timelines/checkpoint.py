"""Timeline recovery records and console progress."""
import json
from pathlib import Path
from uuid import uuid4
from .core import PROMPT_VERSION

def write(stream, record):
    stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
    stream.flush()


def print_progress(record):
    kind = record.get("type")
    if kind == "representative":
        print(f"[대표 {record['attempt']}] 0.8 이상 후보 {record['priority_count']}개", flush=True)
    elif kind == "candidate_scan_skipped":
        print(f"  rank1 {record['rank1_similarity']:.4f} < 0.6 · 판정 생략", flush=True)
    elif kind == "candidate_scan_policy":
        print(f"  rank1 {record['rank1_similarity']:.4f} · 연속 비유사 {record['stop_after']}회면 중단", flush=True)
    elif kind == "allev_decision":
        print(f"  판정 모델 {'유사' if record['choice'] == 'A' else '비유사'} · 연속 비유사 {record['negative_streak']}회", flush=True)
    elif kind == "deepseek_request":
        print(f"  DeepSeek 정리 대상 {len(record['article_urls'])}개", flush=True)
    elif kind == "deepseek_decision":
        print(f"  배정 {len(record['assigned_article_urls'])}개 · 보류 {len(record['deferred_article_urls'])}개", flush=True)
    elif kind == "representative_complete":
        print("  처리 완료", flush=True)
    elif kind == "deepseek_validation_error":
        print(f"  DeepSeek 검증 실패: {record['diagnostic']['message']}", flush=True)
    elif kind == "deepseek_validation_retry":
        detail = record["diagnostic"]
        if "fields" in detail:
            print(f"  DeepSeek 필드 보완 요청 1/1 · {detail['fields']}", flush=True)
        else:
            print(f"  DeepSeek ID 보완 요청 1/1 · 누락 {detail['missing_ids']} "
                  f"· 중복 {detail['duplicate_ids']} · 범위 밖 {detail['unknown_ids']}", flush=True)


def restore_progress(records):
    completed, events, judgments, decisions = set(), {}, {}, {}
    singleton_urls = set()
    current = None
    for record in records:
        kind = record.get("type")
        if kind == "representative":
            if current is not None and current != record["url"]:
                completed.add(current)  # Old logs: a new representative implies previous completion.
            current = record["url"]
        elif kind == "representative_complete":
            completed.add(record["url"])
            current = None
        elif kind == "candidate_scan_skipped" and record.get("reason") == "rank1_below_0.6":
            singleton_urls.add(record["representative_url"])
        elif kind == "allev_decision":
            if record["choice"] not in ("A", "B"):
                raise ValueError("allev 선택지 기록 오류")
            judgments[(record["representative_url"], record["candidate_url"])] = record["choice"] == "A"
        elif kind == "deepseek_result" and record.get("prompt_version") == PROMPT_VERSION:
            decisions[tuple(record["article_urls"])] = record["decision"]
        elif kind == "deepseek_decision" and not record["assigned_article_urls"]:
            completed.add(record["representative_url"])
        elif kind == "event":
            event = {k: v for k, v in record.items() if k != "type"}
            events[event["group_key"]] = event
            if current is not None and event["steps"]:
                completed.add(current)
    assigned = {u for event in events.values() for step in event["steps"] for u in step["article_urls"]}
    return {"completed": completed, "assigned": assigned, "events": events,
            "judgments": judgments, "decisions": decisions, "singleton_urls": singleton_urls}


def repair_tail(path, data, valid_bytes):
    if valid_bytes != len(data):
        with Path(str(path) + f".interrupted_{uuid4().hex[:8]}.bak").open("xb") as backup:
            backup.write(data)
        with Path(path).open("r+b") as stream:
            stream.truncate(valid_bytes)
    if valid_bytes and not data[:valid_bytes].endswith(b"\n"):
        with Path(path).open("ab") as stream:
            stream.write(b"\n")


def load_checkpoint(path, *, restart=False):
    path.parent.mkdir(parents=True,exist_ok=True)
    if restart and path.exists():
        path.rename(path.with_suffix('.'+uuid4().hex+'.bak'))
    records=[]
    if path.exists():
        data=path.read_bytes()
        valid=0
        for line in data.splitlines(keepends=True):
            try:
                records.append(json.loads(line))
            except (ValueError,UnicodeDecodeError):
                if valid+len(line)!=len(data) or line.endswith(b'\n'):
                    raise ValueError('실행 로그 중간이 손상되었습니다')
                break
            valid+=len(line)
        repair_tail(path,data,valid)
    return records
