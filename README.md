# Binance Trending Bot

Autonomous [Binance Square](https://www.binance.com/en/square) content engine. It scans Binance
spot movers, builds a verified trade setup with [Groq](https://console.groq.com) LLMs, renders a
dark-mode chart card, and publishes the result — then a separate monitor tracks the open setups and
posts proof when a target is hit.

```
Square Pacer        ──> checks every 5m; dispatches after gap + jitter (pacer.yml → bot.pacer)
signal.yml          ──> bot.main_signal (topic score → research → hook + verified levels → post + chart)
                     └─> bot.square_publisher (retry-aware publish via the official Square scripts)
GitHub Actions cron ──> bot.monitor_runner  (1m candle scan → TP1/TP2 proof cards only;
                                  │           SL/near-SL events are recorded silently, never posted)
                                  └──> data/*.json committed back to this repo (that IS the database)
```

## The six-slot rotation

`bot/config.json` → `schedule.slots` is the single source of truth. The cadence targets
**roughly six scheduled opportunities a day**, not 24 hourly posts:

| Count | Type | What it is |
| --- | --- | --- |
| 4 | `explained_setup` | Hook, verified levels, two short reasons, computed risk and one relevant question |
| 1 | `market_overview` | Bitcoin structure, market context and key levels |
| 1 | `meme_community` | Explicitly labelled fictional trading humor |

The example UTC hours are 00, 04, 08, 12, 16 and 20. They describe the plan's order, not
fixed publish appointments: the continuous queue, minimum gap and jitter decide when a run is due.
A `plan_signature` detects the change from the old plan and starts a fresh rotation while retaining
the historical ledger. Midnight never resets an unfinished queue.

**The user's monitoring exceptions are preserved:** position cards are unchanged, TP-hit posts still
publish their card, and SL hits close silently. There are **no new TP-post limits**. TP-hit posts and
explicit manual runs are additional to the six scheduled opportunities, so total account posts can
exceed six. There is no scheduled recap post any more.

**Exit rule: TP1 is the win.** A setup is banked and closed at TP1 (`status: TP1_HIT`). Holding
through a ~0.4-ATR first target to reach a ~2.5-ATR second one gave back the whole move on the stop
in the large majority of cases: that is exactly the 26% TP2 / 72% SL split the old ledger shows.
TP2 and SL are still stored (`tp2_reference`, `sl_reference`) for audit, and TP2 still closes a trade
as `TP2_HIT` if price gaps straight through it before the next 10-minute check.

### Cadence and posting-time variation

- `schedule.min_gap_minutes: 230` actually controls cadence; shortening the slot list alone would
  merely repeat that list four times a day.
- `post_jitter_min_minutes: 3` / `post_jitter_max_minutes: 40` add a stable pseudo-random delay to
  each opportunity. The next release is the last automatic resolution + 230 minutes + that delay.
  Selection is stable across pacer ticks/retries, using the prior timestamp, rotation and pending
  slot. The first post waits for a randomized minute within the current UTC hour.
- A single `pacer.yml` job checks state through the GitHub API every five minutes. Both it and the
  hourly `signal.yml` backup use the same `bot.schedule.due_status` gate. The one-post-per-UTC-hour
  safety guard remains, but an empty hour by itself is **not** permission to post.
- Failed API/generation/publication runs return their slot to the queue and can retry; the pacer
  allows at most three dispatches per hour. After ~330 minutes it hands off to a new pacer; cron
  revives a lost chain and a leader check suppresses duplicate pacers.
- A normal quality rejection is different from an outage: after up to five candidates, **no strong
  setup means no post**. The opportunity is recorded as `mode: skipped`, the queue advances and the
  cadence waits before trying again. No chart, active trade or coin cooldown is created for it.
  The generation step reports `ready=false`, so the workflow cannot accidentally publish the old
  `latest_post.txt`. Previews abort rather than consume a skipped opportunity.

Explicit manual type/slot requests and `reset` bypass automatic cadence. `rapid_alert` remains a
manual extra even though it is absent from the six-slot plan. The full 24-hour per-coin cooldown
is retained; legacy configurations can explicitly set a shorter cooldown fallback.

### Weekly outcomes recap (removed)

`signal.yml` no longer schedules a Sunday recap, and `slot: scorecard` is no longer accepted: an
unknown slot value fails the run instead of publishing a recap nobody asked for. Trade outcomes are
still written to `data/closed_trades.json` by the monitor, so the record is complete; it is simply
not posted. `bot.poster.scorecard_stats` / `format_scorecard_post` remain importable for offline
reporting, but nothing in production calls them.

## The high-win-rate setup model (why the gates look like this)

The old gates required **TP1 RR >= 1.0** and **TP2 RR >= 2.0** with **TP1 >= 0.6 ATR** away. That is
a perfectly normal swing-trade shape, and it lost: over 447 closed trades the bot hit TP2 26% of the
time and its stop 72% of the time. The gates were rewarding a far target without asking whether the
stop could survive the noise in between.

Re-fitting the gates on the same ledger (the 188 trades that recorded a 1H ATR) found one dominant
variable: **how far TP1 sat from entry, measured in ATR**.

| TP1 distance | trades | TP1-or-better |
| --- | --- | --- |
| under 0.5 ATR | 58 | **74.1%** |
| 0.5-1.0 ATR | 64 | 48.4% |
| 1.0-1.5 ATR | 39 | 38.5% |
| 1.5-2.5 ATR | 23 | 39.1% |

A second variable mattered almost as much: **not entering after the coin already ran**. Setups taken
with up to +15% on the day won **60.0%** (n=110); above +20% won **43.4%** (n=53). Combining
TP1 <= 0.5 ATR with momentum <= 15% produced **80.0% TP1-or-better** (n=40) versus 52.7% for the
whole ledger. Requiring TP1 <= 0.6 ATR *and* <= 1.2% away reached 82.9% (n=41).

Stop width was the decisive lever. Within the TP1-under-0.5-ATR / momentum-under-15% population
(n=40, 80.0%), requiring progressively wider stops gave:

| Stop floor | trades | TP1 win |
| --- | --- | --- |
| any | 40 | 80.0% |
| >= 0.5 ATR | 27 | 85.2% |
| >= 0.65 ATR | 16 | 87.5% |
| >= 0.75 ATR | 15 | 86.7% |
| >= 1.25 ATR | 3 | 100% |

Pushing the floor higher raises the win rate but shrinks the sample to nothing and destroys the
payoff: at a 0.5-ATR target, a 0.75-ATR stop is RR 0.67, and at 1.25 ATR it is RR 0.40, which needs
a >70% win rate just to break even. **0.65 ATR is the point where the win rate is still high (87.5%)
and the payoff still works (RR 0.67).** The derivation ships 0.715 ATR (the floor times 1.1) to leave
margin above the gate.

So the shipped model is:

| Gate | Config key | Value | Why |
| --- | --- | --- | --- |
| Entry momentum | `max_entry_change_percent` | `15` | No chasing a coin that already ran |
| TP1 floor | `min_tp1_atr_fraction` | `0.3` | A target closer than that pays for nothing |
| TP1 ceiling | `max_tp1_atr_fraction` | `0.5` | The strongest single predictor in the ledger |
| TP1 percent cap | `max_tp1_percent` | `1.2` | Keeps the first target a scalp, not a swing |
| Stop floor | `min_stop_atr_fraction` | `0.65` | Outside ordinary 1H noise |
| TP2 payoff | `min_rr_tp2` | `1.1` | The winners must fund the losers |
| TP1 RR floor | `min_rr_tp1` | `0.3` | Consistency check with the ATR window |
| Trend strength | `min_adx` | `20` | ADX < 20 is chop; ADX >= 25 with the opposite DI pair vetoes the side |
| Volatility cap | `max_atr_percent` | `4` | One ATR above 4% of price makes a fast target a coin flip |

The ATR window and the percent cap can be unsatisfiable together on a sub-cent token (one ATR is
several percent there). In that case the percent cap is disabled and the ATR window governs:
`percent_cap_min_atr_fraction` is the threshold for that switch.

### Where the edge actually comes from, and where it does not

The TP1-distance effect is not an artefact of one market regime. Split by volatility, it holds in
all three:

| 1H ATR as % of price | TP1 <= 0.5 ATR | TP1 > 0.5 ATR |
| --- | --- | --- |
| under 1.5% | **88%** (n=8) | 55% (n=22) |
| 1.5-3% | **80%** (n=20) | 48% (n=31) |
| 3% and over | **67%** (n=30) | 38% (n=77) |

That consistency is why the effect is trusted, and why `max_atr_percent` exists: the same target is
stronger on a calm coin. Adding the 4% cap takes the core population from 80.0% to **86.7%** (n=30).

Several tempting-looking additions were **tested and rejected**, because the sample collapsed or the
effect was noise rather than structure:

| Tested | Result | Verdict |
| --- | --- | --- |
| Volume spike / breakout-volume confirmation | 55.0% vs 52.4% (n=20) | Correlated with the target; no independent gain |
| Volume divergence as a reversal cue | 83.3% at n=6 | Too few trades to believe |
| Taker buy/sell order-flow pressure | 84.6% at n=26, but ~all trades sat in one bucket | No usable split |
| Session-of-day filter | 81.8% at n=22 and n=11 | Adds nothing over the core |
| Multi-timeframe alignment count | 86.4% at n=22 | Within noise of the core |
| Funding-rate Z-score filter | Published test: blocked the *best* entries (62.3% win on the blocked days) | Rejected before building |
| Mean-reversion "regime switch" | Published evidence says it lowers win rate (74.2% in strong range, 54.3% in weak trend) | Not viable for an 80%+ target |

These numbers are **in-sample** on 447 trades and the effective sample is 30-58 trades per bucket, so
treat 85% as a target with real uncertainty rather than a promise. The gates are deliberately few and
mechanically checkable for that reason; more filters made the sample smaller without making the edge
better.

## Content and setup quality

- `why_now` and `rapid_reason` must each have at least six words and cannot be copied schema
  instructions, empty strings or fragments like `Trigger.` / `1H trigger.`. A bad draft is regenerated
  once per model; persistent failures reject the candidate instead of publishing placeholders.
- Hooks are requested at **70 characters or fewer**. The drafter and formatter share a whole-word,
  whole-price clipper; clipped hooks drop trailing numeric tokens and dangling prepositions. Short
  or unusable hooks cannot become a malformed first line.
- Direction is rule-checked using 1H/4H trends, RSI (>=55 bullish, <=45 bearish), and price versus
  VWAP (>0.1% away). At least three inputs must agree and the 4H trend must not oppose the side.
  Missing/neutral readings do not vote. A model direction that disagrees is rejected.
- Rounded levels must be positive and correctly ordered, and must pass the high-win-rate window
  described below. Invalid/weak model levels get one deterministic ATR/support-resistance
  derivation; derived levels must pass the same gates. Missing ATR or a failed derivation skips the
  coin, never stretches or clamps the targets just to fill a slot.
- The language model's `confidence` field is **no longer trusted as a filter**. On this repo's own
  ledger it was anti-predictive: the 0-19 bucket won 52.7% of the time while the 80+ bucket won
  45.9%. Every gate below is computed from measured candles and the verified entry price.
- Topic scoring combines momentum, volatility, liquidity, participation, novelty, tradability and
  **Square attention** (see below). Rejected candidates are excluded from subsequent attempts.
  Tokenized stocks and gold-linked markets in `trending.exclude_coins` are filtered in
  `get_trending_coins`, including calls used for context. `min_change_fallbacks: []` means a quiet
  market does not relax the +5% filter.
- Explained posts are at most **1,000 characters**, normally much shorter, with no 15-point indicator
  wall. Public `Conf` and validation numbers are removed. Both the header and risk line calculate
  RR directly from entry, TP1 and SL; model-written `risk_management` claims are ignored.
- Missing derivatives/macro/context data are omitted, not repeated as `OI n/a` or feed warnings.
  Available measurements still appear. This is a formatting fix, **not** a claim that missing futures
  feeds have been restored; diagnostics remain in the run logs.
- Signals use only the setup coin and BTC/ETH as discovery context, with at most **two relevant,
  non-duplicated cashtag occurrences**. Hashtags describe the subject instead of reward campaigns.
  This editorial tag policy deliberately does not alter the existing TP-hit post templates.
- `assert_post_quality` rejects banned outcome promises, excessive questions, placeholders, public
  confidence scores and hooks quoting figures absent from the payload. A bad hook can be dropped;
  no direction, RR or explanation gate is relaxed to force publication.

### Which coins get picked — and Square attention

Selection is **not random**: the pool is every Binance USDT pair that clears the filters, then one
composite score decides the order. Randomness exists only in *when* a slot posts (jitter) and *which*
CTA/hook template is used.

```
all USDT tickers
  → drop stables, leveraged tokens, trending.exclude_coins
  → keep 24h change >= min_change_percent (5%) and quote volume >= min_volume_usdt
  → ALSO admit Square Trending Topics coins with |24h change| >= topic_min_abs_change_percent (2%)
     and the same volume floor (these are appended after the movers, so top_n never drops them)
  → top_n (60) movers by 24h change
  → drop coins already open or inside the 24h cooldown
  → drop coins that already ran > max_entry_change_percent (15%) — the chase filter
  → composite score → highest score is tried first; a quality rejection moves to the next
```

The composite score is `Σ(component × weight)` over `trending.score_weights`
(momentum 0.18, volatility 0.08, liquidity 0.06, participation 0.06, novelty 0.06,
tradability 0.25, square_attention 0.06, trending_topic 0.25). Weights are **renormalised to 1.0**, so
setting one to `0` drops that component and rescales the rest rather than shrinking every score.

**Square Trending Topics** (`bot/square_trending.py`, `hot-list` endpoint) is the priority signal. It is
the list shown at `binance.com/en/square/trends`: ranked topics, each with its view and discussion
counts and the coins Binance tags on it, with each coin's 24h move. For every tagged coin the bot
records:

- **Strength of its best topic**, from the Binance rank (0.5), views (0.3) and discussion count (0.2),
  each normalised within the fetch. A coin named by two or more topics gets +0.1 per extra topic, up
  to two.
- Tokenized stocks are never counted (`STOCK_*` markets, `stockCode` set, or non-USDT symbols).
  Hashtag text is not parsed for tickers: a name such as `#BTCBelow92K` is not split into `BTC`.

**Trending articles** (`v3 … article/list`, `data.vos`) add a second, smaller signal: the views and
likes of posts that name each coin, with explicit coin tags counted like a cashtag. Engagement is
weighted above raw views (`views + 25 × likes`). A bare word that is also a ticker (`SHELL`, `THE`,
`ONE`, `AT`…) counts only as `$CASHTAG`, or when it matches a known tradable symbol.

What it can and cannot do:

- It **can** admit a topic coin that the 5% mover floor would have excluded, but only when its absolute
  24h move is at least `topic_min_abs_change_percent`, its volume clears `min_volume_usdt`, and it passes
  the cooldown, open-trade, chase and setup gates. Quality gates are never bypassed.
- A coin with a 24h move under the floor that no topic tags is still excluded. Attention never lets an
  arbitrary quiet coin in.
- The hot list is a live snapshot of what is trending now. It is not a 24-hour-windowed count, so each
  cached fetch carries its own timestamp.
- The official Square OpenAPI is **publish-only**; these are unauthenticated web endpoints and are
  read best-effort. If they change shape, throttle, or block the runner, every coin gets attention 0
  and the ranking falls back to measured data (cached for `trending.square_attention.cache_minutes`,
  30 min). A failed refresh reuses the stale cache instead of failing the run.
- Turn it off with `trending.square_attention.enabled: false`, or ignore it while keeping the import
  by setting the `trending_topic` and `square_attention` weights to `0`.
- Verify reachability and see the current topic table any time with *Actions → Square Trending Probe*
  (read-only, publishes nothing), or locally:

```bash
python -m bot.square_trending --force    # print the current Trending Topics and article attention
```

### One-week measurement loop

For the first week after deployment, keep this configuration stable. Record each published post's
views, likes and replies at a consistent age (for example 24 hours) in
[`data/performance/posts.csv`](data/performance/README.md), then run:

```bash
python -m bot.analyze_performance --days 7
```

Views are not available from the posting endpoint and must not be invented. Compare like-for-like
posts, change one thing at a time, and keep all accuracy/risk gates. These changes address the report's
code defects; increased reach is a hypothesis to measure, not a guarantee.

## Visual strategy and image quality

The existing chart/card pipeline now logs a topic-to-visual plan for signal, overview, meme, and explainer assets. Routing rules, evidence requirements, research observations and limits, mobile-first design guidance, and human QC are documented in [`docs/visual-strategy.md`](docs/visual-strategy.md) and implemented in `bot/visual_strategy.py`. Signal and BTC charts use a near-square canvas; market values remain rendered from verified data in code, not generated by image models. Position-card rendering and TP-hit publication remain unchanged by this update. Automated image checks are integrity/aspect warnings, not a substitute for human visual inspection.

## Running it by hand

*Actions → Signal Poster - Six-Slot Rotation → Run workflow*

| Input | Effect |
| --- | --- |
| `slot: auto` (default) | Next pending slot of the continuous rotation |
| `slot: market_overview` / `rapid_alert` / `explained_setup` / `meme_community` | Publish that type now (takes its pending slot if it still has one; otherwise a forced extra run that leaves the queue untouched) |
| `slot: educational_explainer` | **Manual extra:** data-driven teaching post (one market concept explained through today's verified numbers) + BTC chart |
| `reset` | Deliberately start a new rotation from `bot/config.json`; may repeat content. Never enabled automatically at midnight. |
| `preview` | Generate the post and chart, publish nothing, and roll the slot + its side effects back |

The workflow prints the current rotation (`python -m bot.schedule --status`) and a summary card with
the next queued slot, so a run explains itself in the GitHub UI. Locally:

```bash
python -m bot.schedule --status          # current rotation and daily publish count as JSON
python -m bot.schedule --peek --slot 4   # what "slot 4" / a type would resolve to
python -m bot.schedule --due             # would an automatic run post right now? (gap + jitter gate)
SLOT=rapid_alert PREVIEW_ONLY=1 python -m bot.main_signal   # generate without publishing
```

## State files (committed by CI)

| File | Purpose |
| --- | --- |
| `data/schedule_state.json` | Continuous queue: `pending`, `in_flight`, rotation-tagged publish ledger, completed rotation count, last error. Older untagged state migrates without discarding pending slots. |
| `data/pending_run.json` | What the current run mutated (slot, coin, `trade_id`) so a failed publish can undo exactly that |
| `data/publish_receipt.json` | Last publish or quality-skip outcome (mode, attempts, reason) |
| `data/active_trades.json` | Open setups the monitor watches |
| `data/closed_trades.json` | Resolved or expired setups (proof log) |
| `data/monitor_posts.json` | Legacy SL/pressure-post counters; retained but no longer read or updated |
| `data/square_trending.json` | Cached Square attention feed (30 min TTL); safe to delete, it is rebuilt on the next run |
| `data/posted_coins.json` | 24 h per-coin cooldown |
| `data/posted_captions.json` | Recent captions, for the near-duplicate guard |
| `data/performance/posts.csv` | Manual Square metrics log; see `data/performance/README.md` for the feedback loop |

Writes are atomic, and both workflows share the `binance-bot-state-writer` concurrency group so they
never race on the same file or the same push.

## Reliability rules the code enforces

- **No unverified numbers.** Every price comes from Binance REST through `bot/market_data.py`
  (cross-checked klines), and a signal whose price drifts >0.5% between selection and generation is
  rejected. Targets/stops are recomputed from the verified entry with an RR guard.
- **Publish is retried, never blindly.** Media uploads retry with backoff inside a wall-clock budget;
  if the create-post request was *already sent* the publisher stops (no retry, no re-queue) to avoid
  double-posting, and marks the slot `uncertain` for a human to verify.
- **Text fallback.** If images never become ready, the post still ships text-only instead of losing
  the slot, with a `::warning::` annotation and a step-summary note.
- **Duplicate guard.** A caption too similar to a recent one triggers a regeneration (up to
  `caption_regeneration_attempts`) rather than being published anyway.
- **Stale trade TTL.** An `ACTIVE` setup unresolved for more than
  `trading.active_trade_ttl_hours` (72 h) **from its creation time** is archived as `EXPIRED` so it
  stops blocking its coin and its story closes. (The TTL used to measure from
  `last_checked_at`, which let perpetually-scannable trades live for months.)
- **Editorial quality gate.** `assert_post_quality` rejects banned outcome-promising language,
  excessive question marks, and hooks quoting numbers that are not in the verified payload.
  Signal posts fall back to the verified-levels header; overview/meme/explainer posts regenerate
  through the duplicate-guard loop before a slot is at risk.
- **TP-only monitor publishing.** The monitor posts verified TP1/TP2 hits only. Stop-loss hits are
  still closed and saved to `data/closed_trades.json`, but are silent on Binance Square; near-stop
  "under pressure" updates are disabled. Position cards/TP1/TP2 posting are unchanged.
- **Quiet-market skip.** No momentum fallbacks are enabled. When no eligible candidate passes the
  strict momentum/direction/RR/ATR gates, nothing is published and the skipped opportunity is logged.

## Required secrets and variables

| Name | Where | Used for |
| --- | --- | --- |
| `BINANCE_SQUARE_OPENAPI_KEY` | Secret | Posting via the official `binance-skills-hub` scripts (cloned at runtime, patched by `bot/patch_square_*.py`) |
| `GROQ_API_KEY` | Secret | Post copy, signal narrative, market overview, meme |
| `GROQ_MODEL` | Variable | Preferred model (default `openai/gpt-oss-120b`); the engine probes the account and falls back |
| `SQUARE_PUBLISH_ATTEMPTS`, `SQUARE_POLL_*`, `SQUARE_PUBLISH_DEADLINE_SECONDS` | Variable | Media-upload retry tuning |
| `CARD_USERNAME`, `CARD_TIMEZONE`, `BINANCE_REFERRAL_CODE`, `CARD_*` | Variable | Proof-card look; `CARD_USERNAME` also watermarks charts |
| `TARGET_CARD_LEVERAGE` | Variable | Optional override; empty (default) means each card shows the trade's own configured leverage label |
| `MONITOR_CANDLE_INTERVAL`, `MONITOR_MAX_LOOKBACK_HOURS`, `MONITOR_MAX_KLINE_PAGES` | Variable | Scan window tuning |
| `ACTIVE_TRADE_TTL_HOURS` | Variable | Stale-trade expiry override (`0` disables) |

## Workflows

| Workflow | Schedule | Does |
| --- | --- | --- |
| `pacer.yml` — Square Pacer | long-running, self-renewing; `23 * * * *` revive cron | Dispatches only after the 230-minute gap + per-opportunity jitter; retries outages |
| `signal.yml` — Signal Poster | pacer + `0 * * * *` backup | Six-slot rotation with quality skips (no recap post) |
| `monitor.yml` — Live Monitor | `*/10 * * * *` | Candle-aware TP/SL detection, proof cards, state expiry |
| `tests.yml` — Tests | push / PR | Offline unit suites + config validation + compile check |
| `test-card.yml`, `binance-data-test.yml`, `price-consistency-test.yml` | manual | Card rendering check, live-data sanity checks |
| `square-trending-probe.yml` | manual | Read-only check that Binance Square's trending feeds are reachable and the coin extraction finds sensible tickers |

## Development

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest test_schedule_rotation test_trade_state test_slot_cadence test_pacer \
    test_signal_quality_pipeline test_report_updates test_square_publish_resilience test_monitor_narration
```

`bot/schedule.py`, `bot/trade_state.py` and `bot/poster.py` are dependency-light on purpose, so the
state machine can be unit-tested without matplotlib or network access.
