"""Binance Square attention signal: which coins is Square actually talking about?

The bot publishes *into* Square, so the coins Square readers are already
engaging with are the ones whose posts get seen. Binance's official Square
OpenAPI is **publish-only** (no read, list or search), but the public web app
uses unauthenticated ``bapi`` endpoints. This module reads two of them:

* ``v2/public/pgc/hashtag/hot-list``            — trending hashtags/topics
* ``v3/friendly/pgc/content/article/list?type=1`` — trending articles, whose
  titles/cashtags name the coins being discussed

Both are best-effort. If they change, throttle, or get blocked, this module
returns "no signal" and the bot keeps ranking on its own measured data. The
attention feed can only *promote* a coin inside the band the trading gates
already accept — it can never put a coin into the pool that Binance's 24h
movers did not.

Design notes
------------
* Reads are cached on disk for ``cache_minutes`` so the pacer's five-minute
  ticks and a signal retry do not re-hit Square every time.
* Common English/Chinese words that also happen to be ticker symbols (SHELL,
  THE, ONE, AT, ALL…) are only counted when written as a cashtag (``$ONE``)
  — a bare "at" in a headline is not a vote for AT.
* The score component is *relative*: (views of posts naming this coin) /
  (views of the best coin in the same fetch), so the newest, silliest trending
  post cannot set the normalisation.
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
_TITLE_KEYS = ("title", "content", "bodyTextOnly", "summary", "text")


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
    """Find the list of post/article dicts inside an unknown bapi envelope.

    The envelope has changed shape between endpoint versions (``data`` list,
    ``data.list``, ``data.rows``…), so this looks one and two levels down for
    the first list of dicts instead of hard-coding one schema.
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
            for inner_key in ("list", "rows", "items", "data"):
                inner = child.get(inner_key)
                if isinstance(inner, list):
                    return [item for item in inner if isinstance(item, dict)]
            return [child]
    return []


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
        if tradable and coin not in tradable:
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
        if not found:
            continue
        views = _first_number(item, _VIEW_KEYS)
        likes = _first_number(item, _LIKE_KEYS)
        for coin, weight in found.items():
            bump(coin, views=views, likes=likes, mentions=weight)

    for tag in hashtags:
        name = str(
            tag.get("hashtagName")
            or tag.get("tag")
            or tag.get("name")
            or tag.get("title")
            or ""
        ).strip().lstrip("#$")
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
    """Fetch trending articles + hashtags, return the aggregated attention map."""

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

    hashtags = _walk_items(_get_json(SQUARE_HASHTAG_URL))

    if not articles and not hashtags:
        return {}

    coins = summarize_attention(articles, hashtags, tradable=tradable)
    return {
        "fetched_utc": _utc_now().isoformat(),
        "articles_seen": len(articles),
        "hashtags_seen": len(hashtags),
        "coins": coins,
    }


def load_attention(
    *,
    tradable: Iterable[str] | None = None,
    max_age_minutes: float = 30.0,
    force_refresh: bool = False,
    cache_file: Path | str | None = None,
    fetcher: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, dict[str, float]]:
    """Return ``{coin: attention}``, using a disk cache younger than the TTL.

    Never raises. An unavailable Square endpoint degrades to an empty map,
    which makes every coin's attention component 0 and leaves the existing
    ranking untouched.
    """

    path = Path(cache_file or CACHE_FILE)
    now = _utc_now()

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
        if 0 <= age_minutes <= max_age_minutes and isinstance(cached.get("coins"), dict):
            return cached["coins"]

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
            "coins": fresh["coins"],
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(cached_out, indent=2, sort_keys=True), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            print(f"[Square Trending] could not cache attention ({exc})")
        return fresh["coins"]

    if cached and isinstance(cached.get("coins"), dict):
        print("[Square Trending] refresh produced nothing; reusing stale cache")
        return cached["coins"]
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
    parser.add_argument(
        "--summary-md",
        dest="summary_md",
        help="write a GitHub step-summary markdown table to this path",
    )
    parser.add_argument(
        "--annotate",
        action="store_true",
        help="also emit one ::notice:: line so the verdict shows on the run page",
    )
    args = parser.parse_args(argv)

    if args.force:
        data = fetch_square_attention()
    else:
        coins = load_attention()
        data = {"coins": coins}

    if args.json_path:
        Path(args.json_path).write_text(
            json.dumps(data, indent=2, sort_keys=True), encoding="utf-8"
        )

    coins = data.get("coins") or {}
    print(f"articles seen: {data.get('articles_seen', 'cached')}")
    print(f"hashtags seen: {data.get('hashtags_seen', 'cached')}")
    if not coins:
        print("::warning::No coin mentions found. The endpoint may be blocked or its "
              "response shape may have changed; the bot degrades to no attention.")
        if args.summary_md:
            Path(args.summary_md).write_text(
                "### Square attention probe\n\n"
                "**No coin mentions found.** The endpoint may be blocked or its response "
                "shape changed; `square_attention` degrades to 0 for every coin.\n",
                encoding="utf-8",
            )
        if args.annotate:
            print("::notice title=Square attention:: no coins detected")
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

    if args.summary_md:
        lines = [
            "### Square attention probe",
            "",
            f"articles seen: **{data.get('articles_seen', 0)}** · "
            f"hashtags seen: **{data.get('hashtags_seen', 0)}** · "
            f"coins detected: **{len(coins)}**",
            "",
            "| coin | views | likes | posts |",
            "| --- | --- | --- | --- |",
        ]
        lines += [
            f"| {coin} | {int(row.get('views', 0))} | {int(row.get('likes', 0))} "
            f"| {int(row.get('posts', 0))} |"
            for coin, row in ranked
        ]
        Path(args.summary_md).write_text("\n".join(lines) + "\n", encoding="utf-8")

    if args.annotate:
        headline = " · ".join(
            f"{coin} {int(row.get('views', 0))}v/{int(row.get('likes', 0))}l"
            for coin, row in ranked[:10]
        ) or "no coins detected"
        # Single line on purpose: GitHub renders one annotation per line.
        print(f"::notice title=Square attention ({len(coins)} coins):: {headline}")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI
    raise SystemExit(main())
