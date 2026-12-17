"""Master multi-mode signal, macro overview, and community content engine.

Executes the six-slot rotation in ``bot/config.json``: one BTC outlook, one
explicitly fictional community meme and four concise explained setups. Manual
rapid alerts and educational posts remain available. The weekly scorecard
recap was removed on request; trade outcomes are still recorded silently in
the ledger, and TP/SL handling is unchanged.

Which of those four shapes a run takes is decided by :mod:`bot.schedule`: the
next *pending* slot of the continuous rotation. It is neither derived from the
clock nor reset at midnight. Delayed GitHub cron runs therefore finish the
current mix before another BTC outlook can appear. A manual "Run workflow"
click advances the same queue, and a retryable failure returns its slot to the
front rather than losing it.
"""

from __future__ import annotations

import datetime
import json
import math
import os
import uuid
from pathlib import Path
from typing import Any, Callable

from bot import schedule, trade_state
from bot.chart_generator import generate_btc_market_chart, generate_single_chart
from bot.market_data import MarketDataError
from bot.meme_card_generator import generate_meme_card
from bot.square_trending import label_attention, label_topics, load_attention
from bot.visual_strategy import select_visual_plan, validate_visual_asset
from bot.poster import (
    assert_post_quality,
    check_and_record_similarity,
    format_explained_post,
    format_explainer_post,
    format_market_overview_post,
    format_meme_community_post,
    format_rapid_alert_post,
)
from bot.signal_generator import (
    generate_explainer_with_groq,
    generate_market_overview_with_groq,
    generate_meme_post_with_groq,
    generate_signal_with_groq,
    get_live_price,
    get_trending_coins,
    score_trending_candidates,
)

CLOSED_TRADES_FILE = "data/closed_trades.json"

POSTED_FILE = "data/posted_coins.json"
ACTIVE_FILE = "data/active_trades.json"
LATEST_POST_FILE = "data/latest_post.txt"
LATEST_SIGNAL_FILE = "data/latest_signal.json"
CHART_DIR = "charts"


class NoPostableSignal(RuntimeError):
    """A scheduled opportunity has no eligible, sufficiently strong setup."""


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _read_json_list(path: str, *, missing_ok: bool = True) -> list[dict[str, Any]]:
    file_path = Path(path)
    if not file_path.exists():
        if missing_ok:
            return []
        raise FileNotFoundError(path)

    try:
        value = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Unable to read valid JSON list from {path}: {exc}") from exc

    if not isinstance(value, list):
        raise RuntimeError(f"Expected a JSON list in {path}")

    return [item for item in value if isinstance(item, dict)]


def _atomic_write_json(path: str, value: Any) -> None:
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = file_path.with_suffix(file_path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, file_path)


def load_config() -> dict[str, Any]:
    """Read ``bot/config.json`` through the shared helper, so the engine, the
    queue and the monitor all agree on the plan and the filters."""

    return trade_state.load_config()


def get_active_coins(*, include_stale: bool = False) -> set[str]:
    """Return coins that already have an open model setup.

    Records older than the active-trade TTL are ignored by default: the monitor
    only scans a bounded lookback window, so a stale ``ACTIVE`` entry would
    otherwise block its coin from ever being signalled again.
    """

    trades = _read_json_list(ACTIVE_FILE)
    if include_stale:
        live = trades
    else:
        live, expired = trade_state.split_expired(trades, now=_utc_now())
        if expired:
            names = ", ".join(
                str(item.get("coin", "?")).upper() for item in expired if item.get("coin")
            )
            print(
                f"[Active Trades] Ignoring {len(expired)} stale ACTIVE record(s) past the "
                f"{trade_state.active_trade_ttl_hours():.0f}h TTL: {names}"
            )

    return {
        str(trade.get("coin", "")).upper().strip()
        for trade in live
        if str(trade.get("status", "ACTIVE")).upper().strip() == "ACTIVE"
    }


def can_post(coin: str, hours: int | float | None = None) -> bool:
    """Return False when the same coin was signalled inside the cooldown."""

    if hours is None:
        hours = float(load_config().get("duplicate_filter_hours", 24))

    return not trade_state.in_cooldown(
        _read_json_list(POSTED_FILE), coin, hours=float(hours), now=_utc_now()
    )


def record_posted(coin: str) -> str:
    """Persist the signal cooldown only after all generation checks pass.

    Returns the timestamp that was written, which is what lets a failed publish
    remove exactly this entry again.
    """

    posted_time = _utc_now().isoformat()
    posted = _read_json_list(POSTED_FILE)
    posted.append(
        {
            "coin": str(coin).upper().strip(),
            "time": posted_time,
        }
    )
    _atomic_write_json(POSTED_FILE, posted[-100:])
    return posted_time


def save_active(signal: dict[str, Any]) -> dict[str, Any]:
    """Save a signal with a stable ID and reject an overlapping same-coin trade."""

    trades = _read_json_list(ACTIVE_FILE)
    coin = str(signal.get("coin", "")).upper().strip()
    if not coin:
        raise ValueError("Signal coin cannot be empty")

    for existing in trades:
        existing_coin = str(existing.get("coin", "")).upper().strip()
        existing_status = str(existing.get("status", "ACTIVE")).upper().strip()
        if existing_coin == coin and existing_status == "ACTIVE":
            raise RuntimeError(
                f"Duplicate active signal blocked for {coin}; existing setup must close first."
            )

    created_at = _utc_now().isoformat()
    saved_trade = {
        **signal,
        "coin": coin,
        "trade_id": str(signal.get("trade_id") or uuid.uuid4().hex),
        "created_at": created_at,
        "last_checked_at": created_at,
        "status": "ACTIVE",
    }
    trades.append(saved_trade)
    _atomic_write_json(ACTIVE_FILE, trades)
    return saved_trade


def validate_chart(path: str) -> bool:
    """Confirm generated image integrity; warn on mobile-format concerns.

    This deterministic check cannot establish visual relevance or whether a
    human has inspected the image.
    """

    if not path or not os.path.isfile(path):
        return False
    try:
        if os.path.getsize(path) <= 1000:
            return False
        valid, issues = validate_visual_asset(path)
        if not valid:
            print(f"[Visual QC] Review {path}: {'; '.join(issues)}")
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Candidate selection
# ---------------------------------------------------------------------------

def _change_thresholds(config: dict[str, Any]) -> list[float]:
    """Strict momentum filter first, then the configured relaxations."""

    trending = config.get("trending", {})
    wanted = [trending.get("min_change_percent", 5.0), *trending.get("min_change_fallbacks", [])]
    thresholds: list[float] = []
    for value in wanted:
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number) and number >= 0 and number not in thresholds:
            thresholds.append(number)
    return thresholds or [5.0]


def select_trending_coin(
    config: dict[str, Any] | None = None,
    *,
    skip_coins: set[str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], float]:
    """Pick the strongest trending coin that is neither open nor in cooldown.

    Only explicitly configured fallback thresholds are tried. The production
    plan has no momentum relaxation: a quiet market produces no post.
    """

    settings = config if config is not None else load_config()
    trending_config = settings.get("trending", {})
    try:
        top_n = int(trending_config.get("top_n", 30))
        min_volume = float(trending_config.get("min_volume_usdt", 5_000_000))
    except (TypeError, ValueError):
        top_n, min_volume = 30, 5_000_000

    active_coins = get_active_coins()
    excluded = {str(coin).upper().strip().removesuffix("USDT")
                for coin in trending_config.get("exclude_coins", [])}
    excluded.update(str(coin).upper().strip() for coin in (skip_coins or set()))
    cooldown_hours = float(settings.get("duplicate_filter_hours", 24))
    try:
        fallback_cooldown = float(settings.get("duplicate_filter_fallback_hours", cooldown_hours))
    except (TypeError, ValueError):
        fallback_cooldown = cooldown_hours
    # Legacy configurations can explicitly relax cooldowns. The six-slot plan
    # keeps the full cooldown; quality and momentum gates never relax here.
    cooldown_passes = [cooldown_hours]
    if 0 <= fallback_cooldown < cooldown_hours:
        cooldown_passes.append(fallback_cooldown)
    thresholds = _change_thresholds(settings)
    strict_threshold = thresholds[0]
    score_weights = settings.get("trending", {}).get("score_weights")
    score_weights = score_weights if isinstance(score_weights, dict) else None
    # The same momentum ceiling the setup gates enforce, applied up front.
    try:
        max_entry_change = float(
            settings.get("trading", {}).get("max_entry_change_percent", 15.0)
        )
    except (TypeError, ValueError, OverflowError, AttributeError):
        max_entry_change = 15.0

    # Square's own feeds: the Trending Topics list (what readers are discussing
    # now, with Binance's coin tags) and trending articles. Optional and
    # best-effort - a missing feed leaves every coin at 0 attention.
    attention_config = trending_config.get("square_attention") or {}
    if not isinstance(attention_config, dict):
        attention_config = {}
    use_attention = bool(attention_config.get("enabled", False))
    try:
        attention_freshness = float(attention_config.get("cache_minutes", 30))
    except (TypeError, ValueError):
        attention_freshness = 30.0
    try:
        topic_min_abs_change = float(attention_config.get("topic_min_abs_change_percent", 2.0))
    except (TypeError, ValueError):
        topic_min_abs_change = 2.0
    # Loaded once per selection, before the pool is built, so Trending Topic
    # coins below the momentum floor can join the pool (cached 30 min).
    topic_box: dict[str, dict[str, Any]] = {}
    attention: dict[str, dict[str, float]] = {}
    if use_attention:
        attention = load_attention(
            max_age_minutes=attention_freshness, topics_out=topic_box
        )
        if attention or topic_box:
            top = max(attention.items(), key=lambda kv: kv[1].get("attention", 0.0), default=None)
            if top is not None:
                print(
                    f"[Square Trending] {len(attention)} coin(s) in Square's trending articles; "
                    f"most attention: {top[0]} ({int(top[1].get('views', 0))} views, "
                    f"{int(top[1].get('likes', 0))} likes)"
                )
        else:
            print("[Square Trending] feed unavailable or empty; ranking on measured data only")
    topic_coins = sorted(topic_box)
    if topic_coins:
        print(
            f"[Trending Topics] {len(topic_coins)} coin(s) tagged by Square's Trending Topics: "
            + ", ".join(
                f"{coin} ({topic_box[coin].get('topic_attention', 0.0):.2f}, "
                f"#{topic_box[coin].get('best_rank', '-')})"
                for coin in sorted(
                    topic_coins,
                    key=lambda c: topic_box[c].get("topic_attention", 0.0),
                    reverse=True,
                )[:8]
            )
        )
    errors: list[str] = []
    blocked_active = blocked_cooldown = blocked_chase = 0
    fetched_pool = False

    for cooldown in cooldown_passes:
        for threshold in thresholds:
            try:
                options = {}
                if "exclude_coins" in trending_config:
                    options["exclude_coins"] = trending_config["exclude_coins"]
                # Topic arguments are passed only when there is something to
                # admit, so with the feed off or empty the call is unchanged.
                if topic_coins:
                    options["topic_coins"] = topic_coins
                    options["topic_min_abs_change"] = topic_min_abs_change
                trending = get_trending_coins(
                    top_n=top_n, min_change=threshold, min_volume=min_volume, **options
                )
                fetched_pool = True
            except (RuntimeError, MarketDataError) as exc:
                errors.append(f">={threshold}%: {exc}")
                continue

            posted_log = _read_json_list(POSTED_FILE)
            eligible: list[dict[str, Any]] = []
            for coin_data in trending:
                candidate = str(coin_data["coin"]).upper().strip()
                if candidate in excluded:
                    continue
                if candidate in active_coins:
                    blocked_active += 1
                    continue
                if trade_state.in_cooldown(posted_log, candidate, hours=cooldown, now=_utc_now()):
                    blocked_cooldown += 1
                    continue
                # Hard alignment with the setup gates before any ranking or
                # (expensive) research: a coin that already ran cannot produce
                # a fast-target continuation, and scoring it first only spends
                # the run's attempts on coins that are certain to be rejected.
                try:
                    move = float(coin_data.get("change", 0.0))
                except (TypeError, ValueError, OverflowError):
                    move = 0.0
                if max_entry_change > 0 and move > max_entry_change:
                    blocked_chase += 1
                    continue
                eligible.append(coin_data)

            if eligible:
                if use_attention:
                    eligible = label_attention(eligible, attention)
                    eligible = label_topics(eligible, topic_box)
                # Composite topic score (momentum + volatility + liquidity +
                # participation + novelty, plus Square attention and Trending
                # Topics when enabled) beats raw 24h gain ordering: the biggest
                # green candle is not automatically the most interesting post.
                ranked = score_trending_candidates(
                    eligible,
                    posted_log,
                    now=_utc_now(),
                    weights=score_weights,
                    max_entry_change_percent=max_entry_change,
                )
                selected = ranked[0]
                print(
                    f"[Topic Score] {selected['coin']} wins the pool: score {selected['score']} "
                    f"(parts: {selected['score_parts']}) among {len(ranked)} eligible candidate(s)"
                )
                if selected.get("topic_attention", 0.0) > 0:
                    print(
                        f"[Trending Topics] {selected['coin']} selected from Square's Trending Topics "
                        f"{selected.get('topic_hashtags', [])} (24h {float(selected['change']):+.2f}%"
                        f"{', admitted below the momentum floor' if selected.get('topic_only') else ''})"
                    )
                if threshold != strict_threshold:
                    print(
                        f"[Trending] Nothing passed the strict filter; relaxing the momentum "
                        f"threshold to >={threshold}%"
                    )
                if cooldown != cooldown_hours:
                    print(
                        f"[Trending] Every candidate was in the {cooldown_hours:g}h cooldown; "
                        f"using the {cooldown:g}h last-resort cooldown"
                    )
                return selected, trending, threshold

            errors.append(
                f">={threshold}% ({cooldown:g}h cooldown): all {len(trending)} candidates "
                "excluded, quality-rejected, already open or in cooldown"
                + (f", {blocked_chase} already ran >{max_entry_change:g}%" if blocked_chase else "")
            )

    error_type = NoPostableSignal if fetched_pool else RuntimeError
    raise error_type(
        "No postable trending coin found. "
        + "; ".join(errors)
        + f" | blocked: {blocked_active} active, {blocked_cooldown} in cooldown"
        + (f", {blocked_chase} already ran >{max_entry_change:g}% (chase filter)" if blocked_chase else "")
    )


# ---------------------------------------------------------------------------
# Content builders
# ---------------------------------------------------------------------------

def _with_duplicate_guard(
    builder: Callable[[dict[str, Any]], tuple[str, dict[str, Any], str]],
    config: dict[str, Any],
) -> tuple[str, dict[str, Any], str]:
    """Regenerate while the caption is a near-duplicate of a recent post.

    ``check_and_record_similarity`` used to be called for its side effect only
    and its verdict thrown away, so a flagged caption still went out. Duplicated
    wording costs reach on Binance Square, so a hit now costs a regeneration
    instead of a bad post.
    """

    try:
        attempts = max(1, int(config.get("caption_regeneration_attempts", 3)))
    except (TypeError, ValueError):
        attempts = 3
    try:
        max_similarity = float(config.get("caption_similarity_max", 0.82))
    except (TypeError, ValueError):
        max_similarity = 0.82

    result = builder(config)
    for attempt in range(1, attempts + 1):
        quality_error: str | None = None
        try:
            # Editorial gate: banned outcome language, question discipline, and
            # hook numerals verified against the payload before duplication
            # history is even considered.
            assert_post_quality(result[0], result[1] if len(result) > 1 else None)
        except (ValueError, IndexError) as exc:
            quality_error = str(exc)

        if quality_error is None and check_and_record_similarity(result[0], max_similarity=max_similarity):
            return result
        if attempt < attempts:
            reason = quality_error or "too similar to a recent post"
            print(
                f"[Quality Guard] Variant {attempt}/{attempts} rejected ({reason}); regenerating"
            )
            result = builder(config)

    if quality_error is not None:
        raise NoPostableSignal(f"Editorial quality checks failed after {attempts} drafts: {quality_error}")
    print("[Duplicate Guard] Using the final clean variant after similarity retries")
    return result


def build_market_overview(config: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    """Return ``(post_text, payload, chart_path)`` for the macro overview slot."""

    plan = select_visual_plan("Bitcoin macro market overview", "market analysis")
    print(f"[Visual Strategy] {plan.format}: {plan.purpose} ({plan.evidence})")
    print("[Engine] Generating Macro & Bitcoin Market Overview...")
    trending: list[dict[str, Any]] = []
    try:
        trending = get_trending_coins(top_n=10, min_change=2.0, min_volume=3_000_000)
    except (RuntimeError, MarketDataError) as exc:
        print(f"[Warning] Could not get trending list for macro context: {exc}")

    overview_data = generate_market_overview_with_groq(trending)
    post = format_market_overview_post(overview_data)

    chart_path = generate_btc_market_chart(os.path.join(CHART_DIR, "BTC_1H.png"))
    if not validate_chart(chart_path):
        raise RuntimeError(f"BTC Chart generation failed: {chart_path}")

    return post, overview_data, chart_path


def build_meme_post(config: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    """Return ``(post_text, payload, card_path)`` for the community meme slot."""

    plan = select_visual_plan("trader psychology meme", "community editorial")
    print(f"[Visual Strategy] {plan.format}: {plan.purpose} ({plan.evidence})")
    print("[Engine] Generating Viral Trader Psychology / Community Meme...")
    trending_context = ""
    try:
        movers = get_trending_coins(top_n=1, min_change=2.0, min_volume=3_000_000)
        if movers:
            trending_context = f"{str(movers[0]['coin']).upper()} ({float(movers[0]['change']):+.1f}% 24h)"
    except (RuntimeError, MarketDataError) as exc:
        print(f"[Warning] No trending context for the meme slot: {exc}")
    meme_data = generate_meme_post_with_groq(trending_context)
    post = format_meme_community_post(meme_data)

    card_path = generate_meme_card(
        title="Fictional humor: " + str(meme_data.get("title", "Crypto Trader Psychology 101")),
        content=meme_data.get(
            "content", "Me: 'Strict risk management today.'\nAlso me: 'Market order 50x!'"
        ),
        lesson=meme_data.get(
            "lesson", "Discipline is what separates traders from gamblers."
        ),
        save_path=os.path.join(CHART_DIR, "MEME_CARD.png"),
    )
    if not validate_chart(card_path):
        raise RuntimeError(f"Meme Card generation failed: {card_path}")

    return post, meme_data, card_path


def build_signal_post(
    mode: str, config: dict[str, Any]
) -> tuple[str, dict[str, Any], str, dict[str, Any]]:
    """Return ``(post_text, payload, chart_path, effects)`` for a coin signal."""

    try:
        max_attempts = min(20, max(1, int(config.get("trading", {}).get("max_candidate_attempts", 12))))
    except (TypeError, ValueError, OverflowError):
        max_attempts = 12

    previous_angle = ""
    try:
        previous_payload = json.loads(Path(LATEST_SIGNAL_FILE).read_text(encoding="utf-8"))
        if isinstance(previous_payload, dict):
            previous_angle = str(previous_payload.get("angle_family", ""))
    except (OSError, json.JSONDecodeError):
        pass

    rejected: set[str] = set()
    reasons: list[str] = []
    signal: dict[str, Any] | None = None
    for attempt in range(max_attempts):
        try:
            selected, _pool, threshold = select_trending_coin(config, skip_coins=rejected)
        except NoPostableSignal as exc:
            reasons.append(str(exc))
            break
        coin = str(selected["coin"]).upper().strip()
        change = float(selected["change"])
        live_price = get_live_price(coin)
        # A top gainer is not automatically related to this setup. Only a broad
        # crypto-market context tag is used, never an arbitrary second mover.
        trending_bonus = "ETH" if coin == "BTC" else "BTC"
        print(
            f"[Selected {attempt + 1}/{max_attempts}] {coin} {change:+.2f}% @ ${live_price} "
            f"| momentum filter >={threshold}% | Context: {trending_bonus}"
        )
        try:
            signal = generate_signal_with_groq(
                coin=coin,
                price=live_price,
                change=change,
                trending_bonus=trending_bonus,
                previous_angle_family=previous_angle,
            )
            signal["coin"] = coin
            # Keep the newer authoritative entry returned by normalization;
            # overwriting it with selection-time CMP would corrupt computed RR.
            signal["change"] = change
            signal["trending_bonus"] = trending_bonus
            signal["slot_mode"] = mode
            formatter = format_rapid_alert_post if mode == "rapid_alert" else format_explained_post
            post = formatter(signal)
            try:
                assert_post_quality(post, signal)
            except ValueError:
                # An unverifiable hook can be omitted; never relax a prose,
                # direction or level-quality gate to fill a scheduled slot.
                signal["hook_line"] = ""
                post = formatter(signal)
                assert_post_quality(post, signal)
        except ValueError as exc:
            signal = None
            rejected.add(coin)
            reasons.append(f"{coin}: {exc}")
            print(f"[Signal Quality] Skipping {coin}: {exc}")
            continue
        break

    if signal is None:
        raise NoPostableSignal("No candidate passed the signal quality gates. " + " | ".join(reasons))

    plan = select_visual_plan(f"{coin} verified price setup", "trade thesis")
    print(f"[Visual Strategy] {plan.format}: {plan.purpose} ({plan.evidence})")
    print(f"[Chart] Generating single 1H chart for {coin}...")
    chart_path = generate_single_chart(coin, signal, out_dir=CHART_DIR)
    if not validate_chart(chart_path):
        raise RuntimeError(f"Chart generation failed or invalid: {chart_path}")

    saved_trade = save_active(signal)
    posted_time = record_posted(coin)

    effects = {
        "coin": coin,
        "trade_id": saved_trade["trade_id"],
        "posted_time": posted_time,
    }
    print(
        f"[Done] {mode.upper()} post and 1H chart ready for {coin} "
        f"(Trade ID: {saved_trade['trade_id']})"
    )
    return post, signal, chart_path, effects


def build_explainer_post(config: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    """Return ``(post_text, payload, chart_path)`` for the manual explainer slot."""

    plan = select_visual_plan("crypto education concept", "explain")
    print(f"[Visual Strategy] {plan.format}: {plan.purpose} ({plan.evidence})")
    print("[Engine] Generating the data-driven educational explainer...")
    trending: list[dict[str, Any]] = []
    try:
        trending = get_trending_coins(top_n=5, min_change=2.0, min_volume=3_000_000)
    except (RuntimeError, MarketDataError) as exc:
        print(f"[Warning] Could not get trending list for explainer context: {exc}")

    explainer = generate_explainer_with_groq(trending)
    post = format_explainer_post(explainer)

    chart_path = generate_btc_market_chart(os.path.join(CHART_DIR, "BTC_1H.png"))
    if not validate_chart(chart_path):
        raise RuntimeError(f"BTC Chart generation failed: {chart_path}")

    return post, explainer, chart_path


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def _write_step_summary(lines: list[str]) -> None:
    summary_file = os.getenv("GITHUB_STEP_SUMMARY")
    if not summary_file:
        return
    try:
        with open(summary_file, "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError as exc:
        print(f"[Warning] Could not write the step summary: {exc}")


def _generation_output(ready: bool) -> None:
    output_file = os.getenv("GITHUB_OUTPUT")
    if output_file:
        with open(output_file, "a", encoding="utf-8") as handle:
            handle.write(f"ready={'true' if ready else 'false'}\n")


def run() -> None:
    _generation_output(False)
    config = load_config()
    now = _utc_now()
    print(f"[Signal Engine] Starting run at {now.isoformat()}")

    os.makedirs("data", exist_ok=True)
    os.makedirs(CHART_DIR, exist_ok=True)

    try:
        slot = schedule.select_slot(
            os.getenv("SLOT"),
            reset=_env_flag("SLOT_RESET"),
        )
    except schedule.ScheduleError as exc:
        raise SystemExit(f"[Schedule] {exc}") from None

    schedule.begin_run(slot)
    mode = str(slot["type"])
    print(
        f"[Slot Engine] Slot #{slot['slot']}: {slot['name']} (Mode: {mode}) - "
        f"rotation #{slot['rotation']} (UTC date {slot['day_utc']}), "
        f"{slot['published_before']}/{slot['total_slots']} queued slots already resolved"
    )
    if slot.get("forced"):
        print(
            f"[Slot Engine] Slot #{slot['slot']} was requested explicitly and is not "
            "pending in this rotation; the automatic queue is left untouched"
        )
    if slot.get("wrapped"):
        print("[Slot Engine] Every queued slot was resolved, so the next rotation started")

    chart_path: str = ""
    try:
        if mode == "market_overview":
            post, payload, chart_path = _with_duplicate_guard(build_market_overview, config)
        elif mode == "meme_community":
            post, payload, chart_path = _with_duplicate_guard(build_meme_post, config)
        elif mode == "educational_explainer":
            post, payload, chart_path = _with_duplicate_guard(build_explainer_post, config)
        else:
            post, payload, chart_path, effects = build_signal_post(mode, config)
            # Remember what this run mutated: a failed publish undoes exactly
            # these entries so the retried slot starts from a clean slate.
            schedule.record_run_effects(**effects)

        Path(LATEST_POST_FILE).write_text(post, encoding="utf-8")
        _atomic_write_json(LATEST_SIGNAL_FILE, payload)

    except NoPostableSignal as exc:
        reason = str(exc)
        if _env_flag("PREVIEW_ONLY"):
            schedule.abort_run(f"preview: {reason}")
        else:
            schedule.skip_run(reason)
        print(f"[Quality Skip] Nothing will be published: {reason}")
        _write_step_summary([f"### ⏭️ Slot #{slot['slot']} skipped", f"- {reason}",
                             "- No post or trade was created; quality gates were not relaxed."])
        return

    except BaseException as exc:  # noqa: BLE001 - re-raised after cleanup
        reason = f"{type(exc).__name__}: {exc}"
        schedule.abort_run(reason)
        _write_step_summary([f"### ❌ Slot #{slot['slot']} failed", f"- {reason}", "- Slot returned to the queue."])
        raise

    _generation_output(True)
    preview_only = _env_flag("PREVIEW_ONLY")
    if preview_only:
        # Nothing reached Square, so the slot and its side effects must be undone.
        schedule.abort_run("preview-only run (no post was published)")
        print("[Preview] Post generated but not published; the slot is back in the queue.")

    print(f"[Done] {mode} content generated. Chart: {chart_path or 'none (text-only post)'}")
    print(post)
    _write_step_summary(
        [
            f"### 📝 Slot #{slot['slot']} · `{mode}`",
            f"- Coin: `{payload.get('coin', 'n/a')}`" if payload.get("coin") else "- Coin: n/a",
            f"- Chart: `{Path(chart_path).name}`" if chart_path else "- Chart: none (text-only post)",
            f"- Published: {'no (preview)' if preview_only else 'awaiting Square step'}",
        ]
    )


if __name__ == "__main__":
    run()
