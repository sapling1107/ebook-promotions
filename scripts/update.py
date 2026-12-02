"""Build the v2 ebook promotion snapshot JSON and static HTML page."""

from __future__ import annotations

import html as html_module
import json
import re
import unicodedata
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup, Tag


SCHEMA_VERSION = 2
PARSER_VERSION = 4
PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUT_JSON = PROJECT_ROOT / "data" / "deals.json"
OUT_HTML = PROJECT_ROOT / "index.html"

PUBU_DAILY_99_URL = "https://www.pubu.com.tw/campaign/event/pubu99select"
REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.6",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}

PLATFORMS: list[dict[str, Any]] = [
    {
        "platform": "Pubu",
        "url": "https://www.pubu.com.tw/activity/ongoing",
        "mode": "full",
        "note": "完整擷取本次活動頁回應中的全部卡片（不含每日 99 元專區）",
        "parser": "pubu",
        "extra_links": [
            {
                "label": "Pubu 每日 99 元專區",
                "url": PUBU_DAILY_99_URL,
                "note": "補充入口，不納入活動清單、新活動判定或活動數量",
            }
        ],
    },
    {
        "platform": "BookWalker",
        "url": "https://www.bookwalker.com.tw/event",
        "mode": "partial",
        "note": "部分擷取活動卡片；同一 href 合併為同一筆活動",
        "parser": "bookwalker",
        "extra_links": [],
    },
    {
        "platform": "Kobo",
        "url": "https://www.kobo.com/zh/blog/booklist_promotion-featured-books",
        "mode": "entry",
        "note": "入口模式，提供官方優惠書展與補充入口",
        "parser": None,
        "extra_links": [
            {
                "label": "Kobo 九九書單",
                "url": "https://www.kobo.com/zh/blog/tag/%E4%B9%9D%E4%B9%9D%E6%9B%B8%E5%96%AE",
                "note": "補充入口，不納入活動清單、新活動判定或活動數量",
            },
            {
                "label": "Kobo 獨家優惠",
                "url": "https://www.kobo.com/zh/blog/booklist_exclusive-bookpromotion",
                "note": "補充入口，不納入活動清單、新活動判定或活動數量",
            },
        ],
    },
    {
        "platform": "Readmoo",
        "url": "https://readmoo.com/campaign/activities",
        "mode": "entry",
        "note": "入口模式，不嘗試繞過 403 或反機器人機制",
        "parser": None,
        "extra_links": [
            {
                "label": "Readmoo 每日優惠",
                "url": "https://readmoo.com/campaign/specialoffer/index",
                "note": "補充入口，不納入活動清單、新活動判定或活動數量",
            }
        ],
    },
    {
        "platform": "HyRead",
        "url": "https://ebook.hyread.com.tw/Template/store/event_list.jsp",
        "mode": "entry",
        "note": "入口模式，不使用猜測式 parser",
        "parser": None,
        "extra_links": [
            {
                "label": "HyRead 週末快閃99",
                "url": "https://ebook.hyread.com.tw/Template/store/eventPage.jsp?id=1200",
                "note": "補充入口，不納入活動清單、新活動判定或活動數量",
            }
        ],
    },
    {
        "platform": "博客來",
        "url": "https://activity.books.com.tw/crosscat/show/A00000062854?loc=mood_001",
        "mode": "entry",
        "note": "入口模式，不解析商品、榜單或預告",
        "parser": None,
        "extra_links": [
            {
                "label": "博客來電子書館",
                "url": "https://www.books.com.tw/web/ebook",
                "note": "補充入口，不納入活動清單、新活動判定或活動數量",
            }
        ],
    },
]


def clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def normalize_title(value: str) -> str:
    return clean_text(unicodedata.normalize("NFKC", value)).casefold()


def normalize_url(value: str | None, base_url: str) -> str | None:
    if not value:
        return None

    absolute = urljoin(base_url, clean_text(value))
    parts = urlsplit(absolute)
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        return None

    filtered_query = []
    for query_part in parts.query.split("&") if parts.query else []:
        key = query_part.split("=", 1)[0]
        lowered = key.casefold()
        if lowered.startswith("utm_") or lowered in {"fbclid", "gclid", "loc"}:
            continue
        filtered_query.append(query_part)

    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/")

    return urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower(),
            path,
            "&".join(filtered_query),
            "",
        )
    )


def make_item(
    title: str,
    url: str | None,
    *,
    subtitle: str | None = None,
    period_text: str | None = None,
) -> dict[str, Any]:
    return {
        "title": clean_text(title),
        "subtitle": clean_text(subtitle) or None,
        "period_text": clean_text(period_text) or None,
        "url": url,
        "is_new": False,
    }


def extract_page_title(raw_html: str) -> str | None:
    soup = BeautifulSoup(raw_html, "html.parser")
    if not soup.title:
        return None
    return clean_text(soup.title.get_text(" ", strip=True)) or None


def fetch_html_requests(url: str) -> dict[str, Any]:
    response = requests.get(url, headers=REQUEST_HEADERS, timeout=25)
    status = response.status_code
    response.raise_for_status()
    response.encoding = response.apparent_encoding or "utf-8"
    return {"text": response.text, "status": status, "fetcher": "requests"}


def extract_pubu_items(raw_html: str, base_url: str) -> dict[str, Any]:
    soup = BeautifulSoup(raw_html, "html.parser")
    cards = soup.select("main a.card-shadow[href], a.card-shadow[href]")
    daily_99_key = normalize_url(PUBU_DAILY_99_URL, base_url)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()

    for card in cards:
        url = normalize_url(card.get("href"), base_url)
        if not url or url == daily_99_key or url in seen:
            continue

        heading = card.select_one("h1, h2, h3, h4")
        title = clean_text(heading.get_text(" ", strip=True) if heading else "")
        if not title:
            image = card.find("img", alt=True)
            title = clean_text(image.get("alt") if image else "")
        if not title:
            continue

        period_node = card.select_one(".time")
        period_text = clean_text(
            period_node.get_text(" ", strip=True) if period_node else ""
        )
        seen.add(url)
        items.append(make_item(title, url, period_text=period_text))

    return {"items": items, "found_container": bool(cards)}


def collect_tag_signals(tag: Tag) -> list[str]:
    # BookWalker commonly puts the main title in ``title`` and the subtitle in
    # ``alt``. Visible text is considered after those explicit signals because
    # malformed nesting can otherwise concatenate title and subtitle.
    signals = [tag.get("title"), tag.get("alt"), tag.get_text(" ", strip=True)]
    signals.extend(image.get("alt") for image in tag.select("img[alt]"))
    return [text for value in signals if (text := clean_text(value))]


def merge_unique_signals(target: list[str], signals: list[str]) -> None:
    normalized = {normalize_title(value) for value in target}
    for signal in signals:
        key = normalize_title(signal)
        if key and key not in normalized:
            target.append(signal)
            normalized.add(key)


_BOOKWALKER_EVERGREEN_PATH_TITLES = {
    "/pointshop/help": {"點數商店上線囉!"},
    "/selfapply": {"免費上架!流程便利!"},
    "/block/14": {"期間限定免費書籍"},
    "/block/13": {"附電子書獨家特別內容或贈品"},
    "/user/register": {"首次消費享結帳金額79折"},
    "/block/47": {"預購優惠活動"},
}
_BOOKWALKER_REPORT_RE = re.compile(
    r"(?P<year>20\d{2}).*(?:年度閱讀報告|b\s*☆\s*w\s*觀察報告)", re.IGNORECASE
)
_BOOKWALKER_DATE_TOKEN = (
    r"(?:20\d{2}[/-]\d{1,2}[/-]\d{1,2}|\d{1,2}[/.]\d{1,2})"
)
_BOOKWALKER_DATE_RANGE_RE = re.compile(
    rf"(?P<start>{_BOOKWALKER_DATE_TOKEN})\s*"
    rf"(?:至|到|[-~～—–－])\s*(?P<end>{_BOOKWALKER_DATE_TOKEN})"
)
_BOOKWALKER_PREFIX_END_RE = re.compile(
    rf"(?:至|到|截止(?:至)?)\s*(?P<end>{_BOOKWALKER_DATE_TOKEN})(?:\s*止)?"
)
_BOOKWALKER_SUFFIX_END_RE = re.compile(
    rf"(?P<end>{_BOOKWALKER_DATE_TOKEN})\s*(?:前|止|截止)"
)


def _bookwalker_url_parts(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    path = parts.path.rstrip("/") or "/"
    return parts.netloc.casefold(), path.casefold()


def is_bookwalker_evergreen_entry(title: str, url: str) -> bool:
    normalized_title = normalize_title(title)
    if normalized_title == "漫讀內容情報局":
        return True
    hostname, path = _bookwalker_url_parts(url)

    expected_titles = _BOOKWALKER_EVERGREEN_PATH_TITLES.get(path)
    if (
        hostname in {"bookwalker.com.tw", "www.bookwalker.com.tw"}
        and expected_titles
        and normalized_title in expected_titles
    ):
        return True
    if hostname == "lin.ee" and normalized_title == "line好友限定9折優惠券":
        return True
    if (
        hostname == "cp.bookwalker.com.tw"
        and path == "/event/2023/20230407"
        and normalized_title == "快來追蹤這些社群"
    ):
        return True
    return (
        hostname in {"bookwalker.com.tw", "www.bookwalker.com.tw"}
        and path == "/search"
        and normalized_title == "動畫化書籍一覽"
    )


def is_bookwalker_historical_report(title: str, today: date) -> bool:
    match = _BOOKWALKER_REPORT_RE.search(normalize_title(title))
    return bool(match and int(match.group("year")) < today.year)


def _parse_bookwalker_date_token(token: str) -> tuple[int | None, int, int] | None:
    values = [int(value) for value in re.split(r"[./-]", token)]
    if len(values) == 3:
        return values[0], values[1], values[2]
    if len(values) == 2:
        return None, values[0], values[1]
    return None


def _make_bookwalker_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _bookwalker_range_end(start_token: str, end_token: str, today: date) -> date | None:
    start_parts = _parse_bookwalker_date_token(start_token)
    end_parts = _parse_bookwalker_date_token(end_token)
    if not start_parts or not end_parts:
        return None

    start_year, start_month, start_day = start_parts
    end_year, end_month, end_day = end_parts
    crosses_year = (end_month, end_day) < (start_month, start_day)
    if start_year is None and end_year is not None:
        start_year = end_year - crosses_year
    if start_year is not None:
        if end_year is None:
            end_year = start_year + crosses_year
        start_date = _make_bookwalker_date(start_year, start_month, start_day)
        end_date = _make_bookwalker_date(end_year, end_month, end_day)
        if start_date and end_date and start_date <= end_date:
            return end_date
        return None

    intervals: list[tuple[int, date]] = []
    for inferred_start_year in range(today.year - 1, today.year + 2):
        inferred_end_year = inferred_start_year + crosses_year
        start_date = _make_bookwalker_date(
            inferred_start_year, start_month, start_day
        )
        end_date = _make_bookwalker_date(inferred_end_year, end_month, end_day)
        if not start_date or not end_date:
            continue
        if start_date <= today <= end_date:
            distance = 0
        else:
            distance = min(
                abs((today - start_date).days), abs((today - end_date).days)
            )
        intervals.append((distance, end_date))

    return min(intervals, key=lambda value: value[0])[1] if intervals else None


def _bookwalker_deadline(token: str, today: date) -> date | None:
    parts = _parse_bookwalker_date_token(token)
    if not parts:
        return None
    year, month, day = parts
    if year is not None:
        return _make_bookwalker_date(year, month, day)

    candidates = [
        candidate
        for candidate_year in range(today.year - 1, today.year + 2)
        if (candidate := _make_bookwalker_date(candidate_year, month, day))
    ]
    return min(candidates, key=lambda value: abs((value - today).days), default=None)


def extract_bookwalker_end_date(
    title: str, subtitle: str | None, today: date
) -> date | None:
    text = " ".join(value for value in (title, subtitle) if value)
    candidates: list[date] = []
    ranges = list(_BOOKWALKER_DATE_RANGE_RE.finditer(text))

    for match in ranges:
        end_date = _bookwalker_range_end(
            match.group("start"), match.group("end"), today
        )
        if end_date:
            candidates.append(end_date)

    for pattern in (_BOOKWALKER_PREFIX_END_RE, _BOOKWALKER_SUFFIX_END_RE):
        for match in pattern.finditer(text):
            if any(
                match.start() < span.end() and span.start() < match.end()
                for span in ranges
            ):
                continue
            end_date = _bookwalker_deadline(match.group("end"), today)
            if end_date:
                candidates.append(end_date)

    # If multiple explicit deadlines are present, use the latest one. This is
    # deliberately conservative and avoids dropping an activity too early.
    return max(candidates, default=None)


def should_exclude_bookwalker_item(
    title: str, subtitle: str | None, url: str, today: date
) -> bool:
    if is_bookwalker_evergreen_entry(title, url):
        return True
    if is_bookwalker_historical_report(title, today):
        return True
    end_date = extract_bookwalker_end_date(title, subtitle, today)
    return bool(end_date and end_date < today - timedelta(days=1))


def extract_bookwalker_items(raw_html: str, base_url: str) -> dict[str, Any]:
    soup = BeautifulSoup(raw_html, "html.parser")
    cards = soup.select(".listbox_bwmain .banner_package")
    grouped: OrderedDict[str, list[str]] = OrderedDict()

    for card in cards:
        card_groups: OrderedDict[str, list[str]] = OrderedDict()
        for anchor in card.select("a[href]"):
            url = normalize_url(anchor.get("href"), base_url)
            if not url:
                continue
            signals = collect_tag_signals(anchor)
            if url not in card_groups:
                card_groups[url] = []
            merge_unique_signals(card_groups[url], signals)

        for url, signals in card_groups.items():
            if not signals:
                continue
            if url not in grouped:
                grouped[url] = []
            merge_unique_signals(grouped[url], signals)

    items: list[dict[str, Any]] = []
    today = datetime.now(timezone(timedelta(hours=8))).date()
    for url, signals in grouped.items():
        if not signals:
            continue
        title = signals[0]
        subtitle = next(
            (
                value
                for value in signals[1:]
                if normalize_title(value) != normalize_title(title)
                and normalize_title(value) not in normalize_title(title)
                and normalize_title(title) not in normalize_title(value)
            ),
            None,
        )
        if should_exclude_bookwalker_item(title, subtitle, url, today):
            continue
        items.append(make_item(title, url, subtitle=subtitle))

    return {"items": items, "found_container": bool(cards)}


PARSERS: dict[str, Callable[[str, str], dict[str, Any]]] = {
    "pubu": extract_pubu_items,
    "bookwalker": extract_bookwalker_items,
}


def entry_platform_result(config: dict[str, Any]) -> dict[str, Any]:
    return {
        "platform": config["platform"],
        "url": config["url"],
        "mode": config["mode"],
        "note": config["note"],
        "page_title": None,
        "status": "entry_only",
        "http_status": None,
        "error": None,
        "items": [],
        "extra_links": config["extra_links"],
    }


def status_from_parse(parse_result: dict[str, Any]) -> str:
    if parse_result["items"]:
        return "ok"
    if parse_result["found_container"]:
        return "empty"
    return "parse_error"


def get_http_status(exc: Exception) -> int | None:
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return exc.response.status_code
    return None


def short_error(exc: Exception) -> str:
    return clean_text(str(exc))[:500] or exc.__class__.__name__


def scraped_platform_result(config: dict[str, Any]) -> dict[str, Any]:
    parser = PARSERS[config["parser"]]
    raw_html = ""
    http_status: int | None = None
    request_error: Exception | None = None

    try:
        response = fetch_html_requests(config["url"])
        raw_html = response["text"]
        http_status = response["status"]
        parse_result = parser(raw_html, config["url"])
    except Exception as exc:
        request_error = exc
        http_status = get_http_status(exc)
        parse_result = {"items": [], "found_container": False}

    if request_error is not None:
        return {
            "platform": config["platform"],
            "url": config["url"],
            "mode": config["mode"],
            "note": config["note"],
            "page_title": None,
            "status": "http_error" if http_status else "fetch_error",
            "http_status": http_status,
            "error": short_error(request_error),
            "items": [],
            "extra_links": config["extra_links"],
        }

    status = status_from_parse(parse_result)
    error = None
    if status == "parse_error":
        error = "HTTP 回應成功，但找不到預期的活動卡片結構"

    return {
        "platform": config["platform"],
        "url": config["url"],
        "mode": config["mode"],
        "note": config["note"],
        "page_title": extract_page_title(raw_html),
        "status": status,
        "http_status": http_status,
        "error": error,
        "items": parse_result["items"],
        "extra_links": config["extra_links"],
    }


def load_previous_payload() -> dict[str, Any] | None:
    try:
        with OUT_JSON.open("r", encoding="utf-8") as file:
            data = json.load(file)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def item_identity(item: dict[str, Any], platform_url: str) -> str | None:
    item_url = normalize_url(item.get("url"), platform_url)
    source_url = normalize_url(platform_url, platform_url)
    if item_url and item_url != source_url:
        return f"url:{item_url}"
    title = normalize_title(item.get("title") or "")
    return f"title:{title}" if title else None


def mark_new_items(
    platforms: list[dict[str, Any]], previous: dict[str, Any] | None
) -> list[str]:
    for platform in platforms:
        for item in platform.get("items", []):
            item["is_new"] = False

    # A v1 file has no reliable activity URLs, so the first v2 run deliberately
    # establishes a baseline without marking any existing activity as new.
    if not previous or previous.get("schema_version") != SCHEMA_VERSION:
        return []

    previous_by_platform = {
        value.get("platform"): value
        for value in previous.get("platforms", [])
        if isinstance(value, dict) and value.get("platform")
    }
    new_platforms: list[str] = []

    for platform in platforms:
        previous_platform = previous_by_platform.get(platform["platform"])
        if (
            platform["status"] != "ok"
            or not previous_platform
            or previous_platform.get("status") != "ok"
        ):
            continue

        previous_keys = {
            key
            for item in previous_platform.get("items", [])
            if isinstance(item, dict)
            if (key := item_identity(item, previous_platform.get("url") or platform["url"]))
        }
        for item in platform["items"]:
            key = item_identity(item, platform["url"])
            item["is_new"] = bool(key and key not in previous_keys)

        if any(item["is_new"] for item in platform["items"]):
            new_platforms.append(platform["platform"])

    return new_platforms


def escape_text(value: Any) -> str:
    return html_module.escape(str(value or ""), quote=True)


def render_header() -> str:
    return """<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>電子書平台活動快照</title>
<style>
:root {
  color-scheme: light;
  --page: #F8F5EF;
  --card: #FFFFFF;
  --text: #514238;
  --accent: #87694B;
  --muted: #746358;
  --border: #E6DCD0;
}
*, *::before, *::after { box-sizing: border-box; }
body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Noto Sans TC", Helvetica, Arial, sans-serif;
  line-height: 1.65;
  margin: 0;
  background: var(--page);
  color: var(--text);
  overflow-wrap: anywhere;
}
h1 { margin: 0 0 8px; font-size: clamp(1.5rem, 4vw, 2rem); }
h2 { margin: 0; font-size: 1.25rem; }
p { margin: 4px 0; }
a { color: var(--accent); text-underline-offset: .18em; }
a:hover { color: var(--text); }
a:focus { outline: 2px solid var(--accent); outline-offset: 3px; }
a:focus-visible { outline-width: 3px; }
.notice, .status, .item-subtitle, .item-period, footer { color: var(--muted); font-size: .875rem; }
.notice { margin-top: 8px; }
.official-links { display: flex; flex-wrap: wrap; gap: 8px; }
.platform-nav a, .official-links a {
  display: inline-block;
  min-height: 44px;
  max-width: 100%;
  padding: 8px 12px;
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 8px;
}
.platform-nav a:hover, .official-links a:hover { background: var(--page); border-color: var(--accent); }
main { display: grid; gap: 16px; }
.page { margin-inline: auto; }
#top { scroll-margin-top: max(64px, env(safe-area-inset-top, 0px)); }
.platform-nav a { text-align: center; }
.platform-nav .back-to-top {
  display: grid;
  place-items: center;
  inline-size: var(--nav-control);
  block-size: var(--nav-control);
  padding: 0;
  font-size: 1.25rem;
  text-decoration: none;
}
.platform {
  min-width: 0;
  padding: 20px;
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 14px;
  scroll-margin-top: 12px;
}
.status-error { color: #8D3D30; }
.official-links, .items { list-style: none; padding: 0; }
.official-links { margin: 10px 0 0; }
.official-links li { min-width: 0; max-width: 100%; }
.items { margin: 12px 0 0; }
.items li { padding: 10px 0; }
.items li + li { border-top: 1px solid var(--border); }
.items li:last-child { padding-bottom: 0; }
.item-title { font-weight: 700; }
.item-subtitle, .item-period { margin-top: 2px; }
.new-badge { margin-right: .3em; white-space: nowrap; }
footer { margin-top: 16px; }
:root {
  --nav-control: max(44px, 2.75rem);
  --dock-gap: 8px;
  --dock-padding: 8px;
  --dock-safe-bottom: env(safe-area-inset-bottom, 0px);
  --dock-height: calc(3 * var(--nav-control) + 2 * var(--dock-gap) + 2 * var(--dock-padding) + 1px + var(--dock-safe-bottom));
}
/* Keep the fixed navigation outside the content scrollport. */
.page-scroll {
  position: fixed;
  inset: 0 0 var(--dock-height);
  overflow-y: auto;
  scroll-padding-block: 8px;
}
.page-content {
  max-width: 1020px;
  margin-inline: auto;
  padding: max(32px, env(safe-area-inset-top, 0px))
      max(20px, env(safe-area-inset-right, 0px))
      32px max(20px, env(safe-area-inset-left, 0px));
}
.page-content main { margin-top: 20px; }
.platform-nav {
  position: fixed;
  inset: auto 0 0;
  z-index: 1;
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  grid-template-rows: repeat(3, var(--nav-control));
  gap: var(--dock-gap);
  padding: var(--dock-padding) max(12px, env(safe-area-inset-right, 0px))
      calc(var(--dock-padding) + var(--dock-safe-bottom))
      max(12px, env(safe-area-inset-left, 0px));
  background: var(--page);
  border-top: 1px solid var(--border);
}
.platform-nav a {
  display: grid;
  place-items: center;
  min-width: 0;
  padding: 0 4px;
  line-height: 1.1;
}
.platform-nav > :nth-child(-n+3) { grid-row: 2; }
.platform-nav > :nth-child(n+4) { grid-row: 3; }
.platform-nav .back-to-top { grid-area: 1 / 3; justify-self: end; }
.platform-nav .back-to-top-text { display: none; }
@media (max-width: 480px) {
  .page-content {
    padding: max(20px, env(safe-area-inset-top, 0px))
      max(12px, env(safe-area-inset-right, 0px))
      20px max(12px, env(safe-area-inset-left, 0px));
  }
  .platform { padding: 14px; }
}
@media (min-width: 1280px) {
  .page {
    display: grid;
    grid-template-columns: 144px minmax(0, 980px);
    grid-template-areas: "header header" "nav main" "footer footer";
    align-items: start;
    column-gap: 20px;
    max-width: 1272px;
    padding: 32px 64px;
  }
  .page-scroll, .page-content { display: contents; }
  .page-content header { grid-area: header; margin-bottom: 20px; }
  .page-content main { grid-area: main; margin-top: 0; }
  .page-content footer { grid-area: footer; }
  .platform-nav {
    grid-area: nav;
    position: sticky;
    inset: 16px auto auto;
    z-index: auto;
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: none;
    max-height: calc(100vh - 32px);
    max-height: calc(100dvh - 32px);
    overflow-y: auto;
    padding: 6px;
    scroll-padding-block: 6px;
    border: 0;
  }
  .platform-nav > :nth-child(n) { grid-area: auto; }
  .platform-nav a { padding: 8px 12px; line-height: inherit; }
  .platform-nav .back-to-top-text { display: grid; }
  .platform-nav .back-to-top {
    position: fixed;
    right: 8px;
    bottom: 16px;
  }
}
</style>
</head>
<body>"""


def render_summary(payload: dict[str, Any]) -> str:
    has_new = payload["has_new_items"]
    new_platforms = payload["new_platforms"]
    updated_at_text = datetime.fromisoformat(payload["updated_at"]).strftime(
        "%Y/%m/%d %H:%M"
    )
    platform_text = "、".join(escape_text(value) for value in new_platforms)
    platform_suffix = f"（新增活動平台：{platform_text}）" if platform_text else ""
    return (
        '<header id="top">'
        "<h1>📚 電子書平台活動快照</h1>"
        f"<p>更新時間（台灣）：<strong>{escape_text(updated_at_text)}</strong></p>"
        f"<p class=\"summary\">今天是否有新增活動：<strong>{'是' if has_new else '否'}</strong>"
        f"{platform_suffix}</p>"
        "<p class=\"notice\">※ 本頁僅彙整活動標題與官方入口；不保證資訊完整性、即時性或實際優惠內容，請以各平台官方說明為準。</p>"
        "</header>"
    )


def render_status(platform: dict[str, Any]) -> str:
    status = platform["status"]
    if status == "entry_only":
        return ""
    if status == "ok":
        return f'<p class="status">活動數量：{len(platform["items"])}</p>'
    if status == "empty":
        return '<p class="status">本次未找到可顯示的活動。</p>'

    http_status = platform.get("http_status")
    http_text = f"（HTTP {escape_text(http_status)}）" if http_status is not None else ""
    return f'<p class="status status-error">活動暫時無法更新{http_text}</p>'


def render_items(items: list[dict[str, Any]]) -> str:
    if not items:
        return ""

    lines = ['<ul class="items" aria-label="活動清單">']
    for item in items:
        badge = '<span class="new-badge" aria-label="新活動">🆕</span>' if item["is_new"] else ""
        title = escape_text(item["title"])
        if item.get("url"):
            title_html = (
                f'<a href="{escape_text(item["url"])}" target="_blank" '
                f'rel="noopener noreferrer">{title}</a>'
            )
        else:
            title_html = title

        subtitle = item.get("subtitle")
        period = item.get("period_text")
        subtitle_html = f'<div class="item-subtitle">{escape_text(subtitle)}</div>' if subtitle else ""
        period_html = f'<div class="item-period">{escape_text(period)}</div>' if period else ""
        lines.append(
            f'<li><div class="item-title">{badge}{title_html}</div>{subtitle_html}{period_html}</li>'
        )
    lines.append("</ul>")
    return "\n".join(lines)


_PLATFORM_ANCHORS = {
    "Pubu": "pubu",
    "BookWalker": "bookwalker",
    "Kobo": "kobo",
    "Readmoo": "readmoo",
    "HyRead": "hyread",
    "博客來": "books",
}


def render_platform_nav(platforms: list[dict[str, Any]]) -> str:
    links = [
        f'<a href="#{_PLATFORM_ANCHORS[value["platform"]]}">{escape_text(value["platform"])}</a>'
        for value in platforms
    ]
    return "\n".join(
        [
            '<nav class="platform-nav" aria-label="平台快速導覽">',
            *links,
            '<a class="back-to-top-text" href="#top">返回頂端</a>',
            '<a class="back-to-top" href="#top" aria-label="返回頂端">'
            '<span aria-hidden="true">↑</span></a>',
            "</nav>",
        ]
    )


def render_official_links(platform: dict[str, Any]) -> str:
    source_label = "Kobo 優惠書展" if platform["platform"] == "Kobo" else "前往官方活動頁"
    links = [(source_label, platform["url"])]
    links.extend((link["label"], link["url"]) for link in platform["extra_links"])
    return "\n".join(
        [
            '<ul class="official-links" aria-label="官方入口">',
            *(
                f'<li><a href="{escape_text(url)}" target="_blank" rel="noopener noreferrer">'
                f'{escape_text(label)} <span aria-hidden="true">↗</span></a></li>'
                for label, url in links
            ),
            "</ul>",
        ]
    )


def render_platform_section(platform: dict[str, Any]) -> str:
    anchor = _PLATFORM_ANCHORS[platform["platform"]]
    return "\n".join(
        [
            f'<section class="platform" id="{anchor}" aria-labelledby="{anchor}-title">',
            f'<h2 id="{anchor}-title">{escape_text(platform["platform"])}</h2>',
            render_status(platform),
            render_official_links(platform),
            render_items(platform["items"]),
            "</section>",
        ]
    )


def render_footer() -> str:
    return (
        "<footer>僅整理指定官方活動頁及入口；不計券後價、單書比價或推薦。</footer>"
    )


def render_document(payload: dict[str, Any]) -> str:
    platforms = payload["platforms"]
    sections = "\n".join(render_platform_section(value) for value in platforms)
    return "\n".join(
        [
            render_header(),
            '<div class="page">',
            render_platform_nav(platforms),
            '<div class="page-scroll"><div class="page-content">',
            render_summary(payload),
            "<main>",
            sections,
            "</main>",
            render_footer(),
            "</div></div></div></body></html>",
        ]
    )


def build_payload(previous: dict[str, Any] | None) -> dict[str, Any]:
    platforms = [
        entry_platform_result(config)
        if config["mode"] == "entry"
        else scraped_platform_result(config)
        for config in PLATFORMS
    ]
    new_platforms = mark_new_items(platforms, previous)
    now = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="minutes")
    return {
        "schema_version": SCHEMA_VERSION,
        "parser_version": PARSER_VERSION,
        "updated_at": now,
        "has_new_items": bool(new_platforms),
        "new_platforms": new_platforms,
        "platforms": platforms,
    }


def main() -> None:
    previous = load_previous_payload()
    payload = build_payload(previous)

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    OUT_HTML.write_text(render_document(payload) + "\n", encoding="utf-8")

    for platform in payload["platforms"]:
        print(
            f"[{platform['platform']}] mode={platform['mode']} "
            f"status={platform['status']} items={len(platform['items'])}"
        )


if __name__ == "__main__":
    main()
