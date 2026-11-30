# Binance Trending Bot — Full Repo Audit Report

**Date:** 2026-11-30 · **Branch:** `arena/70453138-binance-trending-bot` (from `d3c6b6f` on `main`) · **Auditor:** Arena Agent

---

## 1. What this repo is

An **autonomous Binance Square content engine**. It scans Binance spot movers, builds a verified trade setup with Groq LLMs, renders a dark-mode chart card, publishes to Binance Square, then a separate monitor tracks open setups and posts proof when a target is hit. GitHub Actions is the runtime; `data/*.json` committed back to the repo **is** the database.

```
Square Pacer ──> checks every 5m; dispatches after gap + jitter (pacer.yml → bot.pacer)
signal.yml   ──> bot.main_signal (topic score → research → hook + verified levels → post + chart)
                 └─> bot.square_publisher (retry-aware publish via official Square scripts)
GitHub Actions cron ──> bot.monitor_runner (1m candle scan → TP1/TP2 proof cards only;
                                  │           SL/near-SL events recorded silently, never posted)
                                  └──> data/*.json committed back (the database)
```

## 2. Repository structure

| Path | Contents |
|---|---|
| `bot/` | 22 Python modules, ~10,540 LOC (see §3) |
| `bot/config.json` | Single source of truth: 6-slot plan, cadence, scoring weights, trading gates |
| `.github/workflows/` | 7 workflows: `signal`, `monitor`, `pacer`, `tests`, `test-card`, `binance-data-test`, `price-consistency-test` |
| `data/` | Live state: schedule, active/closed trades, cooldowns, captions, performance log |
| `tests/` + `test_*.py` | 14 test files, ~3,400 LOC, 148 tests |
| `assets/` | Master card assets + Inter font family (28 weights) + generator script |
| `docs/` | `visual-strategy.md` (topic→visual routing) |
| `charts/` | Generated output (cleaned each run) |
| `README.md` | 15.6 KB — thorough, matches code |

## 3. Module-by-module (bot/)

| Module | LOC | Role |
|---|---|---|
| `signal_generator.py` | 1,737 | Groq LLM engine: trending scan, topic scoring, direction/RR validation, all post-type generators |
| `poster.py` | 1,194 | Post templates (4 modes + scorecard + TP-hit), quality gates, duplicate guard, mojibake checks |
| `schedule.py` | 1,193 | Continuous 6-slot queue, gap+jitter cadence, in-flight healing, rollback, plan-signature rotation |
| `chart_generator.py` | 939 | Verified-data chart rendering (mplfinance/matplotlib), visual-format selection |
| `main_signal.py` | 701 | Orchestrator: resolves slot → generates → records trade → writes state |
| `monitor.py` | 662 | 1m-candle TP/SL scanner (catches touches that retraced between runs), TTL expiry |
| `indicators.py` | 566 | EMA/RSI/MACD/VWAP/ATR/Bollinger — defensive, malformed-input-safe |
| `market_data.py` | 552 | Binance REST layer, cross-checked klines, price-drift rejection |
| `card_generator.py` | 513 | TP-hit proof cards (948×1299) |
| `square_publisher.py` | 423 | Retry-aware Square publish: media retry w/ backoff, no-retry-after-send, text fallback |
| `futures_data.py` | 404 | Derivatives context (OI, funding) — gracefully degrades when unavailable |
| `market_context.py` | 302 | BTC/ETH discovery context only |
| `pacer.py` | 298 | Long-running dispatcher: 5m checks, 230m gap + 3–40m jitter, 330m handoff, leader election |
| `analyze_performance.py` | 261 | Engagement analyzer over manual `posts.csv` log |
| `patch_square_upload.py` | 188 | Patches official Square scripts: async-upload poll window |
| `trade_state.py` | 172 | Shared trade-file rules for signal engine + monitor |
| `meme_card_generator.py` | 120 | Meme card rendering |
| `content_quality.py` | 105 | Hook clipping, reason validation (≥6 words), sanitizers |
| `visual_strategy.py` | 84 | Topic→visual plan routing + asset validation |
| `patch_square_utf8.py` | 76 | Fixes emoji mojibake in Square clients |
| `monitor_runner.py` | 50 | Monitor entry point (thin wrapper) |

**Design strengths:** `schedule.py`, `trade_state.py`, `poster.py` are dependency-light for offline testing; atomic JSON writes; shared `binance-bot-state-writer` concurrency group prevents signal/monitor races; push-rebase-retry in both state-committing workflows.

## 4. The six-slot rotation (config.json)

| Slot | UTC | Type |
|---|---|---|
| 0 | 00 | `market_overview` (BTC outlook) |
| 1 | 04 | `explained_setup` |
| 2 | 08 | `explained_setup` |
| 3 | 12 | `meme_community` (labelled fictional humor) |
| 4 | 16 | `explained_setup` |
| 5 | 20 | `explained_setup` |

Cadence: `min_gap_minutes: 230` + stable 3–40m jitter → ~6 scheduled posts/day. Quality skips (no strong setup after 5 candidates) advance the queue without posting. Manual extras (`rapid_alert`, `scorecard`, `educational_explainer`) bypass cadence. Weekly Sunday 18:17 UTC scorecard summarizes wins **and** losses.

Quality gates enforced in code: direction needs ≥3 agreeing inputs (1H/4H trend, RSI ≥55/≤45, VWAP ±0.1%) with 4H not opposing; TP1 RR ≥1.0, TP2 RR ≥2.0, TP1 ≥0.6×ATR; price drift >0.5% between selection and generation rejects; 24h per-coin cooldown; caption similarity ≤0.82 with regeneration.

## 5. Live state (as of audit)

| Metric | Value |
|---|---|
| Schedule | Rotation #20, 4/6 published today, next: slot 4 `explained_setup` (Setup 3) |
| Today (2026-11-30) | 5 published (overview + 3 setups + meme), 0 skipped |
| Lifetime published | 194 (98 explained, 55 rapid_alert, 20 overview, 19 meme, 2 scorecard) |
| Active trades | **0** |
| Closed trades | **447** (Aug 7 → Nov 30, 2026) |
| Cooldowns / captions | 100 coins / 50 captions tracked |
| Performance log | **Empty** — `posts.csv` has header only |

### Trade outcomes (447 closed)

| Status | Count | Share |
|---|---|---|
| TP2_HIT | 116 | 26.0% |
| SL_HIT | 322 | 72.0% |
| SUPERSEDED | 5 | 1.1% |
| EXPIRED | 4 | 0.9% |

- Direction: **405 LONG (91%) / 42 SHORT (9%)** — heavy long bias.
- Median hold: **2.0 hours** (mean 28.3h, skewed by a few long-lived trades, max ~85 days).
- Monthly volume: Aug 115, Sep 91, Oct 94, Nov 147.
- Most-posted coins: ZEC, ONE (9 each), BMT, ACE (8 each).

> ⚠️ **Win-rate note:** 26% TP2 hit rate vs 72% SL hit rate. With TP2 RR ≥2.0 and TP1 RR ≥1.0 gates, this is roughly break-even-to-negative expectancy depending on TP1 partials — worth a strategy review (see §8). The weekly scorecard exists precisely to surface this.

## 6. CI/CD & operations

| Workflow | Trigger | Purpose |
|---|---|---|
| `signal.yml` | Pacer + hourly backup + Sun 18:17 scorecard + manual | Generate + publish next slot |
| `monitor.yml` | Every 10m + manual | TP/SL scan, proof cards, TTL expiry |
| `pacer.yml` | Hourly revive cron + manual | Long-running (≤350m) dispatcher, self-handoff at 330m |
| `tests.yml` | Push/PR to main | Config validation + 148 unit tests + compile check |
| `test-card`, `binance-data-test`, `price-consistency-test` | Manual | Live-data sanity checks |

Secrets required: `BINANCE_SQUARE_OPENAPI_KEY`, `GROQ_API_KEY`. Optional vars: `GROQ_MODEL`, `CARD_USERNAME`, `TARGET_CARD_LEVERAGE`, monitor tuning, publish retry tuning. **No secrets found in code** — all via env; tests explicitly blank the keys.

## 7. Test health ✅

```
Ran 148 tests in 2.0s — OK
```

All suites pass (schedule rotation, trade state, slot cadence, pacer, signal quality pipeline, report updates, Square publish resilience, monitor narration, performance analyzer, chart generator). `compileall` clean. Note: tests require `pip install -r requirements.txt` (matplotlib/requests) — they fail on a bare checkout, which is expected but worth documenting for new contributors.

## 8. Findings & recommendations

### 🔴 High
1. **Performance log is empty** (`data/performance/posts.csv` — header only). The entire "one-week measurement loop" in the README cannot run until you log views/likes/replies ~24h after each post. This is the #1 gap between the system's design and its operation.
2. **Win-rate / expectancy review.** 26% TP2 vs 72% SL with 91% LONG bias. Consider: tighter entry filters, LONG/SHORT balance, or TP1-partial accounting in the scorecard so expectancy is visible, not just hit counts.

### 🟡 Medium
3. **`data/closed_trades.json` is 4.8 MB and growing** (~115–147 trades/month). Every monitor run loads/writes the whole file. Plan a rotation/archive (e.g., monthly shards) before it slows the 10-minute monitor loop.
4. **No `TP1_HIT` terminal status** — TP1 touches are recorded as events but trades only close on TP2/SL/EXPIRED/SUPERSEDED. Confirm this is intentional (it matches the README) — it means "win rate" stats undercount partial wins.
5. **Long-tail holds:** max hold ~85 days despite the 72h TTL (legacy trades from before the TTL fix, or TTL disabled via env). Only 4 EXPIRED total — verify `ACTIVE_TRADE_TTL_HOURS` isn't set to `0` in repo vars.
6. **Single-commit git history** — `git log` shows only `d3c6b6f` (squash/shallow clone). You lose blame/history for the state files. Consider whether that's acceptable for auditability.

### 🟢 Low / hygiene
7. `assets/` contains 3 stray images (`23077.jpeg`, `IMG_20260811_*.jpg/png`) — likely accidental uploads; consider removing.
8. `data/monitor_posts.json` is legacy (retained, no longer read) — safe to delete or document.
9. `charts/MEME_CARD.png` is committed output — fine, but it's the only file there; the clean step wipes it each run.
10. 160 `print()` calls, no logging framework — acceptable for Actions stdout, but structured logging would help debugging pacer/monitor runs.
11. No `TODO/FIXME` markers anywhere — clean.
12. README is excellent and accurate; `docs/visual-strategy.md` covers the visual pipeline well.

## 9. Verdict

**Healthy, production-running system.** The code is well-structured, heavily tested (148 passing), defensively written, and the reliability design (no double-post, slot rollback, text fallback, silent SLs) is sound. The two things that matter most right now are operational, not code: **(1) start filling the performance log** so the feedback loop actually closes, and **(2) review the 26% TP2 hit rate** — the bot is publishing consistently, but the setup quality/expectancy question is open.

---
*Audit method: static review of all 22 bot modules, 7 workflows, config, state files, and test suite; live `schedule --status/--due` check; full test run.*
