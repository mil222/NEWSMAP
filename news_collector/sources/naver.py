from __future__ import annotations

import re
from html.parser import HTMLParser
from collections.abc import Iterable
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from ..dates import normalize_published_at
from ..http import HttpClient
from ..models import ArticleCandidate, ArticleContent, SourceConfig


KIND = "naver_latest"
_ARTICLE_PATH = re.compile(r"^/mnews/article/\d{3}/\d+$")
_VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}


class _LatestNewsParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._current_url = ""
        self._title_parts: list[str] = []
        self.items: list[ArticleCandidate] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        attributes = dict(attrs)
        href = (attributes.get("href") or "").strip()
        classes = set((attributes.get("class") or "").split())
        nlog_area = (attributes.get("data-nlog-area") or "").strip()
        if not href or not _is_article_url(href):
            return
        if "nclicks(fls.list)" not in classes and nlog_area != "content.article_list.article":
            return
        self._current_url = href
        self._title_parts = []

    def handle_data(self, data: str) -> None:
        if self._current_url:
            self._title_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != "a" or not self._current_url:
            return
        title = " ".join("".join(self._title_parts).split())
        if title:
            self.items.append(
                ArticleCandidate(url=_canonical_article_url(self._current_url), title=title)
            )
        self._current_url = ""
        self._title_parts = []


class _ArticleParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.published_at = ""
        self.source = ""
        self.body_parts: list[str] = []
        self._capture_title = False
        self._title_parts: list[str] = []
        self._in_body = False
        self._body_depth = 0
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())

        if tag == "meta":
            property_name = attributes.get("property", "")
            content = (attributes.get("content") or "").strip()
            if property_name == "og:title" and content:
                self.title = content
            elif property_name == "article:published_time" and content:
                self.published_at = content
            elif property_name in {"og:article:author", "article:author"} and content:
                self.source = _clean_source(content)

        if tag == "img" and "media_end_head_top_logo_img" in classes:
            alt = (attributes.get("alt") or "").strip()
            if alt:
                self.source = alt

        if "media_end_head_info_datestamp_time" in classes:
            date_time = (attributes.get("data-date-time") or "").strip()
            if date_time:
                self.published_at = date_time

        if attributes.get("id") == "title_area":
            self._capture_title = True
            self._title_parts = []

        if not self._in_body and attributes.get("id") == "dic_area":
            self._in_body = True
            self._body_depth = 1
            return

        if not self._in_body:
            return

        if tag not in _VOID_TAGS:
            self._body_depth += 1

        if self._skip_depth:
            if tag not in _VOID_TAGS:
                self._skip_depth += 1
            return

        skip_classes = {
            "end_photo_org",
            "img_desc",
            "article_journalist",
            "media_end_copyright",
        }
        if tag in {"script", "style", "iframe", "noscript"} or classes & skip_classes:
            if tag not in _VOID_TAGS:
                self._skip_depth = 1
            return

        if tag == "br" or tag in {"p", "div"}:
            self.body_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._capture_title:
            self._title_parts.append(data)
        if self._in_body and not self._skip_depth:
            self.body_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._capture_title and tag in {"span", "h2"}:
            title = " ".join("".join(self._title_parts).split())
            if title:
                self.title = title
            self._capture_title = False
            self._title_parts = []

        if not self._in_body:
            return

        if self._skip_depth:
            self._skip_depth -= 1
        elif tag in {"p", "div"}:
            self.body_parts.append("\n")

        if tag not in _VOID_TAGS:
            self._body_depth -= 1
            if self._body_depth == 0:
                self._in_body = False


def collect(source: SourceConfig, client: HttpClient) -> list[ArticleCandidate]:
    return collect_pages(
        source,
        client,
        range(1, source.backfill_pages + 1),
        stop_on_duplicate_page=True,
    )


def collect_pages(
    source: SourceConfig,
    client: HttpClient,
    page_numbers: Iterable[int],
    *,
    stop_on_duplicate_page: bool = False,
) -> list[ArticleCandidate]:
    """지정한 네이버 목록 페이지를 순서대로 읽는다.

    일반 증분 수집은 같은 페이지만 반복되면 일찍 끝낸다. 백필은 페이지 이동 중
    새 기사가 끼어드는 상황에 대비해 일부 페이지를 겹쳐 읽으므로, 겹친 페이지가
    모두 중복이어도 다음 페이지 탐색을 계속할 수 있다.
    """
    all_items: dict[str, ArticleCandidate] = {}
    for page_number in page_numbers:
        page_url = _page_url(source.url, page_number)
        response = client.get(
            page_url,
            check_robots=source.check_robots,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        parser = _LatestNewsParser()
        parser.feed(_decode_html(response.body))
        if not parser.items:
            break

        new_count = 0
        for article in parser.items:
            absolute_url = _canonical_article_url(urljoin(source.url, article.url))
            if _office_id(absolute_url) in source.exclude_office_ids:
                continue
            if absolute_url not in all_items:
                all_items[absolute_url] = ArticleCandidate(
                    url=absolute_url,
                    title=article.title,
                    source_url=page_url,
                )
                new_count += 1
        if stop_on_duplicate_page and new_count == 0:
            break
    return list(all_items.values())


def parse_article(content: bytes, candidate: ArticleCandidate) -> ArticleContent:
    parser = _ArticleParser()
    parser.feed(_decode_html(content))
    title = parser.title or candidate.title.strip()
    title = re.sub(r"\s*[|｜]\s*네이버\s*뉴스\s*$", "", title).strip()
    body_text = _clean_body("".join(parser.body_parts))
    if not title:
        raise ValueError(f"기사 제목을 찾지 못했습니다: {candidate.url}")
    if not body_text:
        body_text = title
    return ArticleContent(
        title=title,
        published_at=normalize_published_at(
            parser.published_at or candidate.published_at.strip()
        ),
        body_text=body_text,
        source=parser.source,
    )


def _page_url(base_url: str, page_number: int) -> str:
    parts = urlsplit(base_url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    if page_number > 1:
        query["page"] = str(page_number)
    else:
        query.pop("page", None)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def _is_article_url(url: str) -> bool:
    parts = urlsplit(urljoin("https://n.news.naver.com", url))
    return parts.netloc.lower() == "n.news.naver.com" and bool(
        _ARTICLE_PATH.fullmatch(parts.path)
    )


def _canonical_article_url(url: str) -> str:
    parts = urlsplit(urljoin("https://n.news.naver.com", url))
    return urlunsplit(("https", "n.news.naver.com", parts.path, "", ""))


def _office_id(url: str) -> str:
    match = _ARTICLE_PATH.fullmatch(urlsplit(url).path)
    if not match:
        return ""
    return urlsplit(url).path.split("/")[3]


def _decode_html(content: bytes) -> str:
    for encoding in ("utf-8", "euc-kr"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("utf-8", errors="replace")


def _clean_source(value: str) -> str:
    return re.sub(r"\s*[|｜]\s*네이버\s*$", "", value).strip()


def _clean_body(value: str) -> str:
    paragraphs: list[str] = []
    for part in re.split(r"\n+", value.replace("\u00a0", " ")):
        cleaned = " ".join(part.split())
        if not cleaned or _is_notice(cleaned):
            continue
        paragraphs.append(cleaned)
    return "\n\n".join(paragraphs)


def _is_notice(value: str) -> bool:
    if re.fullmatch(r"[^\s@]+@[^\s@]+", value):
        return True
    return "무단 전재" in value or "재배포 금지" in value
