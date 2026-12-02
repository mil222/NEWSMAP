from __future__ import annotations

import logging
import urllib.error
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from .database import NewsDatabase
from .filters import is_english_only_title
from .http import HttpClient, RobotsDenied
from .models import ArticleCandidate, CollectorConfig, SourceConfig
from .sources import get_adapter


LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class RunSummary:
    discovered: int = 0
    inserted: int = 0
    fetched: int = 0
    failed: int = 0
    filtered: int = 0
    source_failures: int = 0


def build_http_client(config: CollectorConfig) -> HttpClient:
    return HttpClient(
        delay_seconds=config.request_delay_seconds,
        jitter_seconds=config.request_jitter_seconds,
        timeout_seconds=config.timeout_seconds,
        max_retries=config.max_retries,
        respect_robots_txt=config.respect_robots_txt,
    )


def collect_once(config: CollectorConfig) -> RunSummary:
    database = NewsDatabase(
        config.database,
        excluded_title_keywords=config.excluded_title_keywords,
    )
    client = build_http_client(config)
    sources_by_id = {source.id: source for source in config.sources}
    summary = RunSummary()
    run_id = database.begin_run()
    try:
        for source in config.sources:
            if not source.enabled:
                continue
            try:
                active_source = source
                if database.has_source_articles(source.id):
                    active_source = replace(
                        source,
                        backfill_pages=source.poll_pages,
                        initial_backfill=False,
                    )
                candidates = _discover_source(active_source, client)
                inserted = sum(database.discover(source, article) for article in candidates)
                database.commit()
                summary.discovered += len(candidates)
                summary.inserted += inserted
                LOGGER.info("[%s] 발견 %d건, 신규 %d건", source.name, len(candidates), inserted)
            except Exception as error:
                summary.source_failures += 1
                LOGGER.error("[%s] 목록 수집 실패: %s", source.name, error)

        body_summary = process_pending(
            database,
            client,
            sources_by_id,
            limit=config.max_articles_per_run,
        )
        summary.fetched += body_summary.fetched
        summary.failed += body_summary.failed
        summary.filtered += body_summary.filtered

        status = "partial" if summary.source_failures or summary.failed else "success"
        database.finish_run(
            run_id,
            discovered=summary.discovered,
            inserted=summary.inserted,
            fetched=summary.fetched,
            failed=summary.failed,
            status=status,
            message=(
                f"source_failures={summary.source_failures} "
                f"filtered={summary.filtered}"
            ),
        )
        return summary
    except BaseException as error:
        database.finish_run(
            run_id,
            discovered=summary.discovered,
            inserted=summary.inserted,
            fetched=summary.fetched,
            failed=summary.failed,
            status="failed",
            message=str(error),
        )
        raise
    finally:
        database.close()


def _discover_source(source: SourceConfig, client: HttpClient):
    return get_adapter(source.kind).collect(source, client)


def process_pending(
    database: NewsDatabase,
    client: HttpClient,
    sources_by_id: Mapping[str, SourceConfig],
    *,
    limit: int,
    urls: Iterable[str] | None = None,
    blocked_hosts: set[str] | None = None,
) -> RunSummary:
    """대기 중인 본문을 처리한다. 백필도 일반 수집과 동일한 저장 로직을 쓴다."""
    summary = RunSummary()
    blocked = blocked_hosts if blocked_hosts is not None else set()
    articles = (
        database.pending(limit)
        if urls is None
        else database.pending_for_urls(urls, limit)
    )

    for article in articles:
        article_host = urlsplit(article["url"]).netloc.lower()
        if article_host in blocked:
            continue
        try:
            if database.title_is_excluded(article["title_hint"]):
                database.mark_filtered(
                    article["url"],
                    "제외 키워드가 포함된 목록 제목",
                )
                summary.filtered += 1
                continue
            if is_english_only_title(article["title_hint"]):
                database.mark_filtered(
                    article["url"],
                    "영문 전용 목록 제목으로 본문 요청 전 제외",
                )
                summary.filtered += 1
                continue
            article_source = sources_by_id.get(article["source_id"])
            response = client.get(
                article["url"],
                check_robots=(
                    article_source.check_robots if article_source is not None else True
                ),
            )
            adapter = get_adapter(article["source_kind"])
            content = adapter.parse_article(
                response.body,
                ArticleCandidate(
                    url=article["url"],
                    title=article["title_hint"],
                    published_at=article["published_hint"],
                    source_url=article["source_url"],
                ),
            )
            if database.title_is_excluded(content.title):
                database.mark_filtered(
                    article["url"],
                    "제외 키워드가 포함된 최종 제목",
                )
                summary.filtered += 1
                continue
            if is_english_only_title(content.title):
                database.mark_filtered(
                    article["url"],
                    "영문 전용 최종 제목으로 articles 저장 전 제외",
                )
                summary.filtered += 1
                continue
            database.mark_fetched(
                article["url"], content.source or article["source"], content
            )
            summary.fetched += 1
        except RobotsDenied as error:
            database.mark_failed(article["url"], str(error), permanent=True)
            summary.failed += 1
        except urllib.error.HTTPError as error:
            if error.code in {401, 403, 429}:
                blocked.add(article_host)
                LOGGER.warning(
                    "[%s] HTTP %d 응답으로 이번 실행의 추가 요청을 중단합니다.",
                    article_host,
                    error.code,
                )
            permanent = error.code in {404, 410}
            database.mark_failed(
                article["url"], f"HTTP {error.code}: {error.reason}", permanent=permanent
            )
            summary.failed += 1
        except Exception as error:
            database.mark_failed(article["url"], str(error), permanent=False)
            summary.failed += 1
        finally:
            database.commit()

    return summary
