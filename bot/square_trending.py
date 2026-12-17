"""Binance Square attention signal: which coins is Square actually talking about?

The bot publishes *into* Square, so the coins Square readers are already
engaging with are the ones whose posts get seen. Binance's official Square
OpenAPI is **publish-only** (no read, list or search), but the public web app
uses unauthenticated ``bapi`` endpoints. This module reads two of them:

* ``v2/public/pgc/hashtag/hot-list`` — the **Trending Topics** list shown at
  ``/en/square/trends``. Each entry is a ranked topic (``hashtag``) with its
  ``viewCount`` and ``contentCount`` and, crucially, Binance's own coin tags in
  ``preview.tokens`` (symbol, 24h ``priceChange``). The array order is the
  page's rank order. This is the primary attention source.
* ``v3/friendly/pgc/content/article/list?type=1`` — trending articles
  (``data.vos``), whose text, cashtags and ``tradingPairsV2`` tags name coins.

Both are best-effort. If they change, throttle, or get blocked, this module
returns "no signal" and the bot keeps ranking on its own measured data.

Attention is evidence for *ranking*. Topic coins that Binance's 24h movers
list did not include at the momentum floor are admitted only when their
absolute 24h move clears ``square_attention.topic_min_abs_change_percent``
and they still pass the volume, cooldown, chase and setup gates downstream.

Design notes
------------
* Reads are cached on disk for ``cache_minutes`` so the pacer's five-minute
  ticks and a signal retry do not re-hit Square every time.
* Common English/Chinese words that also happen to be ticker symbols (SHELL,
  THE, ONE, AT, ALL…) are only counted when written as a cashtag (``$ONE``)
  — a bare "at" in a headline is not a vote for AT. A bare token is counted
  only when it matches a known tradable symbol.
* Topic coins come from Binance's explicit tags, not from parsing hashtag
  text: a name like ``#BTCBelow92K`` is not split into a ticker.
* Tokenized stocks (``STOCK_*`` markets, ``stockCode`` set, non-USDT symbols)
  are never counted as crypto topics.
* The score components are *relative*: a topic's strength is normalised
  within the same fetch, so one viral post cannot set the scale for all.
"""

from __future__ import annotations

import datetime
import json
import math
import re
import time
from pathlib import Path
from typing import Any, Callable, Iterable

import requests

SQUARE_BASE = "https://www.binance.com/bapi/composite/v3/friendly/pgc"
SQUARE_HASHTAG_URL = "https://www.binance.com/bapi/composite/v2/public/pgc/hashtag/hot-list"
CACHE_FILE = Path("data/square_trending.json")
TIMEOUT = 12
PAGE_SIZE = 20  # the public endpoint caps page size at 20
MAX_PAGES = 3

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.binance.com",
    "Referer": "https://www.binance.com/en/square/trending",
    "Clienttype": "web",
}

# English words (and a few Chinese ones) that are simultaneously listed tickers.
# A bare occurrence of these is prose, not a vote, so they are cashtag-only.
_AMBIGUOUS_TICKERS = frozenset(
    {
        "ALL", "AND", "ANY", "ARE", "AS", "AT", "BAN", "BIG", "BIO", "BUT",
        "BUY", "BY", "CAN", "CAT", "COW", "DAO", "DAY", "DOG", "DOWN", "EAT",
        "EDGE", "FOR", "FREE", "FROM", "GAS", "GOD", "HAS", "HE", "HER", "HERE",
        "HOT", "ICE", "IF", "IN", "IS", "IT", "KEY", "LA", "ME", "MEGA", "MOON",
        "MY", "NEW", "NO", "NOT", "NOW", "OF", "OFF", "ON", "ONE", "OR", "OUR",
        "OUT", "PAY", "PEOPLE", "PLAY", "PUMP", "RED", "SAFE", "SAY", "SHE",
        "SHELL", "SO", "SON", "THE", "TO", "TOO", "TOP", "UP", "US", "WAS",
        "WE", "WEB", "WHO", "WHY", "WILL", "WIN", "WON", "YES", "YOU",
    }
)

_CASHTAG_RE = re.compile(r"\$([A-Za-z][A-Za-z0-9]{1,14})\b")
_TOKEN_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,9})\b")

_VIEW_KEYS = ("viewCount", "views", "view_count", "readCount", "impressionCount")
_LIKE_KEYS = ("likeCount", "likes", "like_count")
_CONTENT_KEYS = ("contentCount", "discussCount", "discussing", "postCount")
_TITLE_KEYS = ("title", "content", "bodyTextOnly", "summary", "text")
_HASHTAG_KEYS = ("hashtag", "hashtagName", "tag", "name", "title")
# Topic list length kept from one fetch (the page itself shows the top 10).
TOPIC_LIMIT = 20


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _as_float(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return number if math.isfinite(number) and number > 0 else 0.0


def _first_number(item: dict[str, Any], keys: Iterable[str]) -> float:
    for key in keys:
        if key in item:
            value = _as_float(item.get(key))
            if value:
                return value
    return 0.0


def _first_text(item: dict[str, Any], keys: Iterable[str]) -> str:
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _walk_items(payload: Any) -> list[dict[str, Any]]:
    """Find the list of post/topic dicts inside an unknown bapi envelope.

    The envelope has changed shape between endpoint versions (``data`` list,
    ``data.list``, ``data.vos`` for articles, ``data.data`` for hot topics…),
    so this looks one and two levels down for the first list of dicts.

    A dict with no list in it is **not** returned as a single item. An earlier
    version did that, and the article envelope then counted as one "article"
    with no coins, so the feed looked alive while carrying nothing.
    """

    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("data", "result", "rows", "list"):
        child = payload.get(key)
        if isinstance(child, list):
            return [item for item in child if isinstance(item, dict)]
        if isinstance(child, dict):
            for inner_key in ("vos", "list", "rows", "items", "data"):
                inner = child.get(inner_key)
                if isinstance(inner, list):
                    return [item for item in inner if isinstance(item, dict)]
            return []
    return []


def _hashtag_name(item: dict[str, Any]) -> str:
    """Topic name without the leading ``#``/``$``. ``hashtag`` is the live key."""

    for key in _HASHTAG_KEYS:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().lstrip("#$")
    return ""


def _signed_float(value: Any) -> float | None:
    """A percent string such as ``"-0.22"``; ``None`` when it is missing."""

    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def coin_tags(item: dict[str, Any]) -> list[dict[str, Any]]:
    """Binance's own coin tags on a topic or article, as crypto USDT markets only.

    Reads ``preview.tokens`` (Trending Topics) and ``tradingPairsV2`` /
    ``tradingPairs`` (articles). Tokenized stocks are skipped: their market is
    ``STOCK_*``, they carry a ``stockCode``, or their symbol is not a USDT pair.
    """

    candidates: list[Any] = []
    preview = item.get("preview")
    if isinstance(preview, dict) and isinstance(preview.get("tokens"), list):
        candidates.extend(preview["tokens"])
    for key in ("tradingPairsV2", "tradingPairs"):
        if isinstance(item.get(key), list):
            candidates.extend(item[key])

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for token in candidates:
        if not isinstance(token, dict):
            continue
        symbol = str(token.get("symbol") or "").upper().strip()
        market = str(token.get("marketV2") or token.get("market") or "").upper()
        if not symbol.endswith("USDT") or market.startswith("STOCK") or token.get("stockCode"):
            continue
        coin = symbol.removesuffix("USDT")
        if not coin or coin in seen:
            continue
        seen.add(coin)
        rows.append(
            {
                "coin": coin,
                "symbol": symbol,
                "change": _signed_float(token.get("priceChange")),
            }
        )
    return rows


def parse_topics(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ranked Trending Topics. ``rank`` is the position in the Binance list."""

    topics: list[dict[str, Any]] = []
    for position, item in enumerate(items[:TOPIC_LIMIT], start=1):
        name = _hashtag_name(item)
        if not name:
            continue
        topics.append(
            {
                "rank": position,
                "hashtag": name,
                "views": _first_number(item, _VIEW_KEYS),
                "content_count": _first_number(item, _CONTENT_KEYS),
                "coins": coin_tags(item),
            }
        )
    return topics


def summarize_topics(topics: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per-coin topic attention from the ranked Trending Topics.

    A topic's strength blends three signals, each normalised inside this fetch:
    its Binance rank (0.5), its views (0.3) and its discussion count (0.2).
    A coin takes its strongest topic, plus 0.1 for each further topic up to
    two, because a coin that several trending topics name is more contested.
    The hot list is a live snapshot of what is trending now, not a
    24-hour-windowed count, so each fetch carries its own timestamp.
    """

    count = len(topics)
    if count == 0:
        return {}
    max_views = max((float(t["views"]) for t in topics), default=0.0)
    max_content = max((float(t["content_count"]) for t in topics), default=0.0)

    coins: dict[str, dict[str, Any]] = {}
    for topic in topics:
        rank_norm = (count - topic["rank"] + 1) / count
        views_norm = float(topic["views"]) / max_views if max_views > 0 else 0.0
        content_norm = float(topic["content_count"]) / max_content if max_content > 0 else 0.0
        strength = 0.5 * rank_norm + 0.3 * views_norm + 0.2 * content_norm
        for tag in topic["coins"]:
            row = coins.setdefault(
                tag["coin"],
                {
                    "symbol": tag["symbol"],
                    "change": tag["change"] or 0.0,
                    "strength": 0.0,
                    "topics": 0,
                    "best_rank": topic["rank"],
                    "views": 0.0,
                    "content_count": 0.0,
                    "hashtags": [],
                },
            )
            row["topics"] += 1
            row["best_rank"] = min(row["best_rank"], topic["rank"])
            row["strength"] = max(row["strength"], strength)
            row["views"] += float(topic["views"])
            row["content_count"] += float(topic["content_count"])
            if len(row["hashtags"]) < 3:
                row["hashtags"].append("#" + topic["hashtag"])

    for row in coins.values():
        bonus = 0.1 * min(2, row["topics"] - 1)
        row["topic_attention"] = round(min(1.0, row["strength"] + bonus), 4)
    return coins


def _get_json(url: str, *, params: dict[str, Any] | None = None) -> Any | None:
    try:
        response = requests.get(url, params=params, headers=_HEADERS, timeout=TIMEOUT)
        if response.status_code != 200:
            print(f"[Square Trending] {url} -> HTTP {response.status_code}")
            return None
        return response.json()
    except (requests.RequestException, ValueError) as exc:
        print(f"[Square Trending] {url} unavailable: {exc}")
        return None


def _symbol_set(tradable: Iterable[str] | None) -> set[str]:
    return {
        str(symbol).upper().strip().removesuffix("USDT")
        for symbol in (tradable or [])
        if str(symbol).strip()
    }


def extract_coin_mentions(
    text: str, tradable: set[str]
) -> dict[str, int]:
    """Return ``{coin: mentions}`` for one title/body string.

    Cashtags (``$PUMP``) always count. Bare uppercase tokens only count when the
    ticker is not an ordinary word, and never count less than 3 characters long
    (``AT``, ``IN`` are words far more often than coins).
    """

    mentions: dict[str, int] = {}
    if not isinstance(text, str) or not text.strip():
        return mentions

    for raw in _CASHTAG_RE.findall(text):
        coin = raw.upper()
        if not tradable or coin in tradable:
            mentions[coin] = mentions.get(coin, 0) + 2  # explicit intent
    for raw in _TOKEN_RE.findall(text):
        coin = raw.upper()
        if coin in _AMBIGUOUS_TICKERS or len(coin) < 3:
            continue
        # A bare word only counts against a known tradable symbol. With no
        # symbol list at all, nothing bare is counted (cashtags still are).
        if not tradable or coin not in tradable:
            continue
        mentions[coin] = mentions.get(coin, 0) + 1
    return mentions


def summarize_attention(
    articles: list[dict[str, Any]],
    hashtags: list[dict[str, Any]],
    *,
    tradable: set[str] | None = None,
    top_articles: int = 20,
) -> dict[str, dict[str, float]]:
    """Aggregate views/likes per coin across trending posts and hashtags."""

    tradable_set = _symbol_set(tradable) if tradable else set()
    coins: dict[str, dict[str, float]] = {}

    def bump(coin: str, *, views: float, likes: float, mentions: float) -> None:
        row = coins.setdefault(
            coin, {"views": 0.0, "likes": 0.0, "mentions": 0.0, "posts": 0.0}
        )
        row["views"] += views
        row["likes"] += likes
        row["mentions"] += mentions
        row["posts"] += 1

    for item in articles[:top_articles]:
        text = " ".join(
            part
            for part in (
                _first_text(item, _TITLE_KEYS),
                _first_text(item, ("tags", "hashtags")) if isinstance(item.get("tags"), str) else "",
            )
            if part
        )
        found = extract_coin_mentions(text, tradable_set)
        # Binance's own coin tags on the post are explicit intent, like a cashtag.
        for tag in coin_tags(item):
            if not tradable_set or tag["coin"] in tradable_set:
                found[tag["coin"]] = found.get(tag["coin"], 0) + 2
        if not found:
            continue
        views = _first_number(item, _VIEW_KEYS)
        likes = _first_number(item, _LIKE_KEYS)
        for coin, weight in found.items():
            bump(coin, views=views, likes=likes, mentions=weight)

    for tag in hashtags:
        # Hashtag names only count against a known symbol list. Without one a
        # name such as #BTCXmasOrDip would be read as a coin called BTCXMASORDIP.
        # Topic coins come from Binance's explicit tags (see summarize_topics).
        if not tradable_set:
            break
        name = _hashtag_name(tag)
        if not name:
            continue
        found = extract_coin_mentions(f"${name}" if name.isalnum() else name, tradable_set)
        if not found:
            continue
        views = _first_number(tag, _VIEW_KEYS)
        likes = _first_number(tag, _LIKE_KEYS)
        for coin in found:
            bump(coin, views=views, likes=likes, mentions=1)

    for row in coins.values():
        # Engagement, not raw views: a silent 300k-view post is weaker evidence
        # of *active* interest than a 40k-view post with 3k likes.
        row["attention"] = row["views"] + 25.0 * row["likes"]
    return coins


def fetch_square_attention(
    *,
    tradable: Iterable[str] | None = None,
    pages: int = MAX_PAGES,
) -> dict[str, Any]:
    """Fetch Trending Topics and trending articles; return the attention payload.

    ``coins`` is the article/hashtag mention map (as before). ``topics`` is the
    per-coin Trending Topics map, built from Binance's own coin tags, and it
    needs no tradable set: the tags already say which markets a topic is about.
    """

    articles: list[dict[str, Any]] = []
    for page in range(1, max(1, pages) + 1):
        payload = _get_json(
            f"{SQUARE_BASE}/content/article/list",
            params={"pageIndex": page, "pageSize": PAGE_SIZE, "type": 1},
        )
        items = _walk_items(payload)
        if not items:
            break
        articles.extend(items)
        if len(items) < PAGE_SIZE:
            break
        time.sleep(0.5)  # be a polite reader

    hot_items = _walk_items(_get_json(SQUARE_HASHTAG_URL))
    topic_list = parse_topics(hot_items)
    topics = summarize_topics(topic_list)

    if not articles and not topic_list:
        return {}

    coins = summarize_attention(articles, hot_items, tradable=tradable)
    return {
        "fetched_utc": _utc_now().isoformat(),
        "articles_seen": len(articles),
        "hashtags_seen": len(hot_items),
        "topics_seen": len(topic_list),
        "coins": coins,
        "topics": topics,
        "topic_list": topic_list,
    }


def _payload_parts(payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    coins = payload.get("coins") if isinstance(payload.get("coins"), dict) else {}
    topics = payload.get("topics") if isinstance(payload.get("topics"), dict) else {}
    return coins, topics


def load_attention(
    *,
    tradable: Iterable[str] | None = None,
    max_age_minutes: float = 30.0,
    force_refresh: bool = False,
    cache_file: Path | str | None = None,
    fetcher: Callable[..., dict[str, Any]] | None = None,
    topics_out: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, float]]:
    """Return ``{coin: attention}``, using a disk cache younger than the TTL.

    When ``topics_out`` is a dict, the per-coin Trending Topics map is written
    into it. Keeping that as an out-parameter means the coin-mention return
    value and its callers are unchanged.

    Never raises. An unavailable Square endpoint degrades to an empty map,
    which makes every coin's attention component 0 and leaves the existing
    ranking untouched.
    """

    path = Path(cache_file or CACHE_FILE)
    now = _utc_now()

    def _emit(payload: dict[str, Any]) -> dict[str, dict[str, float]]:
        coins, topics = _payload_parts(payload)
        if isinstance(topics_out, dict):
            topics_out.update(topics)
        return coins

    def _read_cache() -> dict[str, Any] | None:
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return cached if isinstance(cached, dict) else None

    cached = None if force_refresh else _read_cache()
    if cached:
        try:
            age_minutes = (now - datetime.datetime.fromisoformat(cached["fetched_utc"])).total_seconds() / 60
        except (KeyError, TypeError, ValueError):
            age_minutes = math.inf
        # A cache written before Trending Topics existed has no "topics" key;
        # treat it as stale so the first run after the upgrade refetches.
        if (
            0 <= age_minutes <= max_age_minutes
            and isinstance(cached.get("coins"), dict)
            and "topics" in cached
        ):
            return _emit(cached)

    fetch = fetcher or fetch_square_attention
    try:
        fresh = fetch(tradable=tradable)
    except Exception as exc:  # never let an optional feed break a publish
        print(f"[Square Trending] refresh failed ({exc}); using cached data if any")
        fresh = {}

    if fresh and isinstance(fresh.get("coins"), dict):
        cached_out = {
            "fetched_utc": fresh.get("fetched_utc") or now.isoformat(),
            "articles_seen": fresh.get("articles_seen", 0),
            "hashtags_seen": fresh.get("hashtags_seen", 0),
            "topics_seen": fresh.get("topics_seen", 0),
            "coins": fresh["coins"],
            "topics": fresh.get("topics") if isinstance(fresh.get("topics"), dict) else {},
            "topic_list": fresh.get("topic_list") if isinstance(fresh.get("topic_list"), list) else [],
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(cached_out, indent=2, sort_keys=True), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            print(f"[Square Trending] could not cache attention ({exc})")
        return _emit(cached_out)

    if cached and isinstance(cached.get("coins"), dict):
        print("[Square Trending] refresh produced nothing; reusing stale cache")
        return _emit(cached)
    return {}


def label_attention(
    candidates: list[dict[str, Any]], coins: dict[str, dict[str, float]]
) -> list[dict[str, Any]]:
    """Annotate candidates with ``square_attention`` in 0..1 and its raw views.

    Normalised against the best-attended coin **in this fetch**, so the score
    is comparable inside one ranking pass and is not inflated by a single viral
    post on a slow news day.
    """

    if not coins:
        return [{**row, "square_attention": 0.0, "square_views": 0.0} for row in candidates]

    peak = max((float(row.get("attention", 0.0)) for row in coins.values()), default=0.0)
    if peak <= 0:
        return [{**row, "square_attention": 0.0, "square_views": 0.0} for row in candidates]

    labelled: list[dict[str, Any]] = []
    for row in candidates:
        coin = str(row.get("coin", "")).upper().strip()
        stats = coins.get(coin) or {}
        attention = float(stats.get("attention", 0.0))
        labelled.append(
            {
                **row,
                "square_attention": max(0.0, min(1.0, attention / peak)),
                "square_views": float(stats.get("views", 0.0)),
            }
        )
    return labelled


def label_topics(
    candidates: list[dict[str, Any]], topics: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Annotate candidates with ``topic_attention`` (0..1) and their topic tags.

    The value is already normalised inside the fetch (see ``summarize_topics``),
    so it needs no further scaling here.
    """

    labelled: list[dict[str, Any]] = []
    for row in candidates:
        coin = str(row.get("coin", "")).upper().strip()
        stats = (topics or {}).get(coin) or {}
        try:
            strength = max(0.0, min(1.0, float(stats.get("topic_attention", 0.0))))
        except (TypeError, ValueError):
            strength = 0.0
        labelled.append(
            {
                **row,
                "topic_attention": strength,
                "topic_hashtags": list(stats.get("hashtags", []))[:3],
                "topic_rank": stats.get("best_rank"),
            }
        )
    return labelled


def main(argv: list[str] | None = None) -> int:
    """CLI: print (and optionally save) the current Square attention table.

    ``python -m bot.square_trending [--json PATH] [--force]``

    Read-only: it never publishes and never touches the schedule state.
    """

    import argparse

    parser = argparse.ArgumentParser(description="Inspect Binance Square attention")
    parser.add_argument("--json", dest="json_path", help="write the full payload here")
    parser.add_argument("--force", action="store_true", help="ignore the on-disk cache")
    parser.add_argument("--top", type=int, default=15, help="rows to print (default 15)")
    args = parser.parse_args(argv)

    topics: dict[str, dict[str, Any]] = {}
    if args.force:
        data = fetch_square_attention()
        topics = data.get("topics") or {}
    else:
        topic_box: dict[str, dict[str, Any]] = {}
        coins = load_attention(topics_out=topic_box)
        data = {"coins": coins, "topics": topic_box}
        topics = topic_box

    if args.json_path:
        Path(args.json_path).write_text(
            json.dumps(data, indent=2, sort_keys=True), encoding="utf-8"
        )

    coins = data.get("coins") or {}
    print(f"articles seen: {data.get('articles_seen', 'cached')}")
    print(f"hashtags seen: {data.get('hashtags_seen', 'cached')}")
    print(f"trending topics seen: {data.get('topics_seen', 'cached')}")
    if topics:
        print(f"{'topic coin':<12}{'strength':>10}{'topics':>8}{'best rank':>11}  hashtags")
        for coin, row in sorted(
            topics.items(), key=lambda kv: kv[1].get("topic_attention", 0.0), reverse=True
        )[: max(1, args.top)]:
            print(
                f"{coin:<12}{row.get('topic_attention', 0.0):>10.3f}"
                f"{int(row.get('topics', 0)):>8}{str(row.get('best_rank', '-')):>11}  "
                + " ".join(row.get("hashtags", []))
            )
    if not coins and not topics:
        print("::warning::No coin mentions or Trending Topics found. The endpoint may be blocked or its "
              "response shape may have changed; the bot degrades to no attention.")
        return 0

    ranked = sorted(
        coins.items(), key=lambda kv: kv[1].get("attention", 0.0), reverse=True
    )[: max(1, args.top)]
    print(f"{'coin':<12}{'views':>12}{'likes':>10}{'posts':>8}")
    for coin, row in ranked:
        print(
            f"{coin:<12}{int(row.get('views', 0)):>12}"
            f"{int(row.get('likes', 0)):>10}{int(row.get('posts', 0)):>8}"
        )
    print(f"[Square Trending] {len(coins)} coin(s) detected, top {len(ranked)} shown")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI
    raise SystemExit(main())
