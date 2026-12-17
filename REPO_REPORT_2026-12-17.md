# Binance Trending Bot — Full Repo Report

**Date:** 2026-12-17 (UTC) · **Repo:** `muntajid/binance-trending-bot` (public)
**Branch:** `arena/4a2a357f-binance-trending-bot` (from `9ae3b44` on `main`)
**Scope:** static review of the checked-out code, the committed `data/*.json` state, the offline test suites (run in a clean venv with `requirements.txt`), a randomized check of the trade-level gates, and the last 100 GitHub Actions runs.
**Relation to earlier reports:** this supersedes `REPO_REPORT_2026-12-12.md`. Each earlier finding was re-checked against the current code; the status of each is in §9.

---

## 1. Executive summary

| Area | Verdict | Detail |
| --- | --- | --- |
| **Code health** | Good | 23 bot modules, 11,881 LOC, compiles clean. No secrets in the repo, no `eval`/`exec`/`shell=True`. Secrets are read from env only. |
| **Tests** | Green, with gaps | All 176 tests in the CI module list pass. 28 more offline tests also pass (204 total offline). Four modules have zero direct test references, and three offline test files are not run in CI. |
| **Automation** | Mostly healthy | Last 100 runs: Signal 43 ok / 3 failed, Monitor 12/12 ok, Pacer 37 ok / 1 running. All 3 Signal failures are the same step: `Commit generated state`. |
| **Publishing cadence** | On target | Last 13 full UTC days: **5.7 scheduled posts/day** (target 6). The 12-12 report measured 4.0/day. |
| **Strategy performance** | Still the core problem | 486 closed trades. Whole ledger: **29.0% TP1-or-better, −0.375 R per trade** (my approximation, see §5). Recent cohorts look better, but samples are small (18–37 trades). |
| **Known bugs still open** | 2 | (1) TP1 boundary bug: derived setups are rejected by the gate they were built to pass. (2) Git push race in the state-commit step. |

**Top priorities**

1. Fix the TP1 ceiling boundary (§6, B1). It is a two-line change plus a regression test.
2. Make the state commit survive push races (§6, B2). Three failures in the last six days have already hit this path.
3. Put the three untested-in-CI offline suites into `tests.yml`, and add direct tests for `card_generator`/`meme_card_generator`.
4. Keep a regular EV report (§5) and judge gate changes on ≥100 trades, not on win rate alone.

---

## 2. What the repo is

An autonomous **Binance Square content engine**. It scans Binance spot movers, scores topics, asks Groq-hosted LLMs for a setup, checks the levels against measured 1H ATR, renders a chart card, and publishes to Binance Square through the official Square scripts. A separate monitor scans 1-minute candles for TP1/TP2 touches and publishes proof cards. **GitHub Actions is the runtime. The `data/*.json` files committed back to the repo are the database.**

```
pacer.yml (cron :23, 5-min checks, 230-min gap + 3–40-min jitter, 330-min handoff)
   └──> signal.yml ──> bot.main_signal (topic score → research → levels gate → post + chart)
                         └──> bot.square_publisher (retry-aware publish via official Square scripts)

monitor.yml (cron */10) ──> bot.monitor_runner (1m candle scan → TP1/TP2 cards only;
                              SL/near-SL events are recorded silently)
                              └──> data/*.json committed back to the repo
```

Both state-writing workflows share the concurrency group `binance-bot-state-writer`, so a signal run and a monitor run never write `data/` at the same time.

---

## 3. Repository map

| Path | Contents |
| --- | --- |
| `bot/` | 23 modules, **11,881 LOC** (§4) |
| `bot/config.json` | Single source of truth: 6-slot plan, cadence, scoring weights, trading gates |
| `.github/workflows/` | 8 workflows (§7) |
| `data/` | Live state, **5.9 MB** (`closed_trades.json` is 5.9 MB of that) |
| `tests/` + `test_*.py` | 18 files, ~4,060 LOC, 212 test functions (4 files hit live Binance and are manual-only) |
| `assets/` | 16 MB (≈15 MB is 44 Inter font files), 3 images, `generate_assets.py` |
| `charts/` | Generated output, cleared each signal run |
| `docs/` | `visual-strategy.md` (topic → visual routing) |
| Root docs | `README.md`, `SIGNAL_QUALITY_CHANGES.md`, `STRATEGY_RESEARCH.md`, `REPO_REPORT.md` (2026-11-30), `REPO_REPORT_2026-12-12.md`, this file |
| `requirements.txt` | 10 direct deps, all pinned with `==` (Python 3.11 in CI) |

### Module sizes

| Module | LOC | Role |
| --- | --- | --- |
| `signal_generator.py` | 2,142 | Trending scan, topic scoring, LLM prompts, direction and level gates, all post-type generators |
| `poster.py` | 1,194 | Post templates, quality gates, duplicate guard |
| `schedule.py` | 1,194 | Continuous 6-slot queue, gap + jitter cadence, in-flight healing, rollback, plan-signature rotation |
| `chart_generator.py` | 939 | Verified-data chart rendering (mplfinance/matplotlib) |
| `main_signal.py` | 730 | Orchestrator: resolve slot → generate → record trade → write state |
| `monitor.py` | 694 | 1-minute candle TP/SL scanner, TTL expiry |
| `indicators.py` | 655 | EMA / RSI / MACD / VWAP / ATR / Bollinger |
| `market_data.py` | 597 | Binance REST layer, cross-checked klines, drift rejection, 418/429 backoff |
| `card_generator.py` | 513 | TP-hit proof cards (948×1299) |
| `square_trending.py` | 428 | Square attention feed (trending articles/hashtags), best-effort |
| `square_publisher.py` | 423 | Retry-aware publish: media retry with backoff, no retry after send, text fallback |
| `futures_data.py` | 404 | Open interest and funding context; degrades gracefully |
| `setup_analysis.py` | 312 | Research snapshot for a candidate |
| `market_context.py` | 302 | BTC/ETH context |
| `pacer.py` | 298 | Long-running dispatcher: 5-min checks, gap + jitter, handoff, leader election |
| `analyze_performance.py` | 261 | Analyzer over the manual `posts.csv` log |
| `patch_square_upload.py` | 188 | Widens the official helper's poll window |
| `trade_state.py` | 172 | Shared trade-file rules for signal engine and monitor |
| `meme_card_generator.py` | 120 | Community meme card |
| `content_quality.py` | 105 | Hook clipping, reason validation (≥ 6 words), sanitizers |
| `visual_strategy.py` | 84 | Topic → visual plan routing + asset validation |
| `patch_square_utf8.py` | 76 | Fixes emoji mojibake in the Square client |
| `monitor_runner.py` | 50 | Monitor entry point |

**Design strengths:** atomic JSON writes; dependency-light modules (`schedule`, `trade_state`, `poster`) that test offline; push-rebase-retry in both state-committing workflows; a silent SL rule that keeps losses off the feed; a skipped opportunity advances the queue instead of forcing a weak post.

---

## 4. Posting model (`bot/config.json` → `schedule`)

| Slot | UTC hour | Type | Name |
| --- | --- | --- | --- |
| 0 | 00 | `market_overview` | BTC outlook |
| 1 | 04 | `explained_setup` | Setup 1 |
| 2 | 08 | `explained_setup` | Setup 2 |
| 3 | 12 | `meme_community` | Community (labelled fictional humour) |
| 4 | 16 | `explained_setup` | Setup 3 |
| 5 | 20 | `explained_setup` | Setup 4 |

- **Cadence:** `min_gap_minutes: 230` plus a stable per-slot delay of 3–40 minutes. Changing the slot list starts a new rotation and keeps the ledger. Midnight does not reset an unfinished queue.
- **Quality skip:** after up to 5 candidates, no strong setup means no post. The opportunity is recorded as `skipped`, the queue advances, and no chart, trade or cooldown is created.
- **Retries:** failed API, generation or publish runs return the slot to the front of the queue. At most 3 dispatches per hour.
- **Extras:** `rapid_alert` and `educational_explainer` are manual only. TP-hit cards are additional to the six slots. The weekly scorecard recap is removed; `slot: scorecard` now fails loudly.

---

## 5. Trading model and gates

### Config values (`bot/config.json` → `trading`)

| Gate | Key | Value | Purpose |
| --- | --- | --- | --- |
| Entry momentum | `max_entry_change_percent` | 15 | Do not chase a coin that already ran |
| TP1 floor | `min_tp1_atr_fraction` | 0.3 | Target closer than this pays nothing |
| TP1 ceiling | `max_tp1_atr_fraction` | 0.5 | Strongest predictor on the ledger |
| TP1 percent cap | `max_tp1_percent` | 1.2 | Keeps TP1 a scalp |
| Stop floor | `min_stop_atr_fraction` | 0.65 | Outside ordinary 1H noise (derivation uses ×1.1) |
| TP2 payoff | `min_rr_tp2` | 1.1 | Winners must fund losers |
| TP1 RR floor | `min_rr_tp1` | 0.3 | Consistency with the ATR window |
| Trend strength | `min_adx` | 20 | ADX < 20 is chop |
| Volatility cap | `max_atr_percent` | 4.0 | A fast target on a violent coin is a coin flip |
| Direction votes | `min_direction_votes` | 2 | 2 of 4 inputs (1H trend, 4H trend, RSI, VWAP side) must agree, and 4H may not oppose |
| Active trade TTL | `active_trade_ttl_hours` | 72 | Open setups expire |
| Trending pool | `trending.min_change_percent` / `min_volume_usdt` | 5 / 5,000,000 | Eligible movers |

The shipped geometry is a tight target (≈0.5 ATR) and a wide stop (≈0.715 ATR), so TP1 RR is about 0.6. The `high_win_rate_comment` in the config says this was fitted on the repo's own ledger.

### Ledger performance (recomputed this session)

Method: a trade counts as a win if `status` is `TP1_HIT` or `TP2_HIT`. Its payoff is +|TP1 − entry| / |entry − SL| R, because the README's "TP1 is the win" rule applies. `SL_HIT` is −1 R. `EXPIRED` and `SUPERSEDED` are 0 R. This ignores fees, slippage and funding, and it understates TP2 trades slightly.

| Cohort | n | Win rate | EV / trade (R) |
| --- | --- | --- | --- |
| Whole ledger (Aug 7 →) | 486 | 29.0% | **−0.375** |
| LONG | 443 | 27.5% | −0.41 |
| SHORT | 43 | 44.2% | −0.015 |
| Since Nov 1 | 183 | 39.3% | −0.24 |
| Since Dec 1 | 37 | 64.9% | −0.03 |
| Since Dec 10 | 18 | 72.2% | +0.06 |

Raw status counts: `SL_HIT` 336 (69.1%), `TP2_HIT` 128 (26.3%), `TP1_HIT` 13 (2.7%), `SUPERSEDED` 5, `EXPIRED` 4.

**Reading this:** the gates have moved the win rate up, from about 27% to about 65–72% in recent cohorts. The average payoff has shrunk to roughly 0.5 R, so break-even needs a win rate of about two-thirds. The recent cohorts are at or near that line, on samples of 18–37 trades. These numbers do not support a conclusion yet. The README's "87.5% model" is still not reproduced in live trades. Bug B1 (§6) is a plausible contributor, because it blocks some of the setups the gates were fitted to produce.

**Display note:** the latest post reads `RR 1:0.50`. That matches the design, but readers may take a sub-1 RR as a bad setup.

---

## 6. Correctness findings

### B1 — TP1 ceiling rejects its own derived levels (confirmed, still open)

`_derive_levels` sets TP1 to exactly `max_tp1_atr_fraction` (signal_generator.py ≈L936–939). `_level_quality_failures` then rejects anything above that ceiling, using a 1e-12 tolerance (≈L726). `_round_level` rounds TP1 afterward, and the rounding can push the distance just over the limit.

I ran a randomized check: 20,000 synthetic prices from 1e-6 to 1e4, with ATR of 0.2–4% of price, LONG and SHORT.

- **10,010 of 20,000 (50.0%)** derived setups failed the TP1 ceiling check. Every failure was on the upper side. Examples: `TP1 distance 0.50 ATR > 0.50 ATR`.
- The same derivation path is what runs when the model's levels fail the gates (`signal_generator.py` ≈L1085–1110). Those candidates are then rejected outright.

**Fix:** derive to `max_tp1_atr * (1 − 1e-6)`, or compare with a relative tolerance. Add a regression test that asserts the derived setup passes `_level_quality_failures`.

### B2 — State-commit push race (still open)

The `Commit generated state` step in `signal.yml` failed in 3 of the last 100 runs (2026-12-13, 12-15, 12-16). These are the same failures as the 12-12 report. The step retries the push three times with rebases and then `exit 1`s. By that point the post may already be live on Square, and the state is stranded on an ephemeral runner. `monitor.yml` uses the same pattern.

**Fix:** longer exponential backoff with more attempts, or upload the state as an artifact and let a `workflow_run` job re-apply it on fresh `main`.

### Other notes

- **Stray-asset claim corrected.** The 12-12 report called three files in `assets/` stray uploads. `card_generator.py` uses `23077.jpeg` (profile picture) and `IMG_20260811_163137.png` (QR code). `IMG_20260811_163112.jpg` has no reference in the code I searched.
- **Runtime supply chain.** Two workflows clone `binance/binance-skills-hub` at `--depth 1` with **no commit pin**, then patch it with regex scripts before running it. This is the largest supply-chain surface in the repo.
- **Public data.** The repo is public, so the ledger, open trades, captions and cooldown state are all world-readable. Make sure that is intended.

---

## 7. Automation and CI

### Workflows

| Workflow | Trigger | Purpose |
| --- | --- | --- |
| `signal.yml` | cron `0 * * * *`, pacer dispatch, manual (`slot`, `reset`, `preview`, `paced`) | Generate and publish the next queued post |
| `pacer.yml` | cron `23 * * * *`, manual | Long-running dispatcher (≤ 350 min), 5-min checks, handoff at 330 min |
| `monitor.yml` | cron `*/10 * * * *`, manual | TP/SL scan, proof cards, TTL expiry |
| `tests.yml` | push to `main`, PRs, manual | `schedule --peek`, 11 unittest modules, `compileall` |
| `square-trending-probe.yml` | manual | Read-only check of the Square trending feeds |
| `test-card.yml`, `binance-data-test.yml`, `price-consistency-test.yml` | manual | Live-data sanity checks |

Secrets used: `BINANCE_SQUARE_OPENAPI_KEY`, `GROQ_API_KEY`. Everything else comes from optional `vars`. The test workflow blanks both keys so a test cannot publish.

### Recent run health (last 100 workflow runs, about 2026-12-11 → 12-17)

| Workflow | Result |
| --- | --- |
| Signal Poster | 43 success, **3 failure** (all `Commit generated state`) |
| Live Monitor | 12 success |
| Square Pacer | 37 success, 1 in progress |
| Tests | 3 success |
| Square Trending Probe | 1 success |

### Test results (run this session)

- **CI module list (11 modules, 176 tests):** all pass, in about 1.7 s.
- **All offline suites (adds `test_high_win_rate_model`, `test_market_data_analysis`, `tests/test_visual_strategy`; 204 total):** all pass.
- **Excluded by design:** `test_binance_data`, `test_price_consistency`, `test_chart_data_consistency`, `test_indicators` hit live Binance.
- **Sandbox note:** the first run failed with 13 errors, all `ModuleNotFoundError: requests`. That was the sandbox environment. Installing `requirements.txt` into a venv outside the repo resolved it.

### Test coverage gaps

| Module | Direct test references |
| --- | --- |
| `card_generator.py` (513 LOC) | **0** |
| `meme_card_generator.py` | **0** |
| `monitor_runner.py` | **0** |
| `patch_square_utf8.py` | **0** |

Three offline suites that pass are not in the CI list: `test_high_win_rate_model.py` (the gate-model tests, by name and docstring), `test_market_data_analysis.py`, and `tests/test_visual_strategy.py`. Adding them to CI would stop regressions from landing unnoticed.

Note on B1: `test_high_win_rate_model.py` does call `_derive_levels`, but it checks the result against a 1e-6 tolerance on three hand-picked price/ATR pairs. It never runs `_level_quality_failures` on that output, and the gate itself uses a 1e-12 tolerance. That is why the test passes while the randomized sweep in §6 fails about half the time.

---

## 8. Live state (as of the last data commit, 2026-12-17 ~09:00 UTC)

| Item | Value |
| --- | --- |
| Rotation | #36 in progress; 35 completed |
| Pending slots | `[2, 3, 4, 5]`; slots 0 and 1 done today |
| In flight / last error | none / none |
| Today's posts | `market_overview` (slot 0), then Setup 1: **ENA LONG** at 06:31 UTC (entry 0.1084, TP1 0.1092, TP2 0.1103, SL 0.1068) |
| Scheduled posts per day (12-04 → 12-16, 13 days) | **5.7 avg** (range 5–6) |
| Lifetime published entries | 240: `explained_setup` 141, `rapid_alert` 36, `market_overview` 31, `meme_community` 30, `scorecard` 2 (historical) |
| Open trades | **0** |
| Closed trades | **486** (Aug 7 → Dec 17): Aug 127, Sep 84, Oct 92, Nov 146, Dec 37 |
| Direction | 443 LONG / 43 SHORT |
| Most-traded coins | ZEC 10, ONE 9, ACE 8, BMT 8 |
| Performance log `data/performance/posts.csv` | **Header only.** No engagement data recorded. |

---

## 9. Status of earlier findings

| 12-12 finding | Status today |
| --- | --- |
| B1 TP1 ceiling boundary | **Still open** (confirmed, §6) |
| B2 direction consensus starving slots | Gate is still in place. Cadence improved to 5.7/day. Not re-measured in detail. |
| B3 git push race | **Still open** (§6) |
| B4 "no postable coin" as a normal outcome | Behaviour unchanged, by design |
| B5 excluded markets traded in November | Not re-checked this session |
| Y3 `monitor_posts.json` unused | **Still true:** 0 references in `bot/` |
| Y3 `slot_state.json` undocumented | **Corrected:** it is a documented legacy mirror, kept in sync by `schedule.py` |
| Y4 `closed_trades.json` size | **Worse:** 5.9 MB, 486 trades, rewritten every 10 min |
| Finding 4: no `TP1_HIT` terminal status | **Resolved:** `TP1_HIT` is written by `monitor.py` and listed in `trade_state.py`. The ledger has 13 entries, all from December. |
| Finding 7: stray images in `assets/` | **Corrected:** two of the three are used by `card_generator.py` (§6) |
| Y2 untested card/narration paths | **Still true** (§7) |
| Confidence field values (0/1/78) | Not re-checked |

---

## 10. Prioritised recommendations

**P0 — correctness**

1. Fix the TP1 ceiling boundary (B1). Derive to `max_tp1_atr * (1 − 1e-6)`, or give `_level_quality_failures` the same 1e-6 relative tolerance that `test_high_win_rate_model` already uses. Add a regression test that runs `_level_quality_failures` on the output of `_derive_levels` over many price/ATR pairs. Re-run the 20,000-case sweep; expect 0 failures.
2. Make the state commit durable (B2): longer backoff, or artifact handoff to a `workflow_run` job.

**P1 — strategy and measurement**

3. Add an `--ev` mode to `bot/analyze_performance.py` that prints the §5 cohort table. Run it weekly. Judge gate changes on EV and on ≥ 100 trades.
4. Start filling `data/performance/posts.csv`. The engagement loop the README describes has no data.
5. Confirm that the TP1-only exit is working as documented. The monitor closes trades as `TP1_HIT` (monitor.py ≈L556–565), and the ledger shows that status only in December: 13 `TP1_HIT` against 11 `TP2_HIT`. Earlier months have 128 `TP2_HIT` closes in total, from before the change. Check that the December `TP2_HIT` closes are legacy or gap-through cases and not a scan-order problem.

**P2 — maintainability and safety**

6. Add the three offline suites (`test_high_win_rate_model`, `test_market_data_analysis`, `tests/test_visual_strategy`) to `tests.yml`.
7. Add direct tests for `card_generator`, `meme_card_generator` and `monitor_runner`.
8. Pin the `binance-skills-hub` clone to a commit SHA, and verify it before patching.
9. Rotate `closed_trades.json`: keep recent trades in the repo and move older months to `data/archive/`. It is the main repo-weight and runtime cost.
10. Delete `data/monitor_posts.json`. Its only purpose was legacy reads that no longer exist.
11. Split `signal_generator.py` (2,142 LOC) into scan, gate and generation modules. The gate functions are already pure, which makes this cheap.
12. Add `ruff` with a minimal `pyproject.toml` (there is no lint or format config). There are 181 `print()` calls in `bot/` and no logging framework.
13. Move the root-level report files into `docs/reports/`, and keep only the latest report at the root.

---

## 11. Bottom line

This is a **well-engineered automation system** with defensive data handling, honest documentation and a real test suite. Posting cadence is back near target (5.7 per day), and the state and CI are mostly green. Two defects are still open: the TP1 boundary bug, which rejects a large share of the setups the gates were designed to produce, and the state-commit race, which can strand a published post's bookkeeping.

The strategy question is still open. The gates have raised the win rate, but the payoff has shrunk, so the expected value is still negative over the full ledger. The recent improvement is encouraging but rests on too few trades to call. Fix B1 first, then judge the next few weeks on EV, not on win rate.

---

*Method: static review of `bot/`, workflows, config and `data/*.json`; offline test suites in a `/tmp` venv with the pinned `requirements.txt` (not committed to the repo); randomized check of `_derive_levels` + `_level_quality_failures` with the shipped thresholds (seed 1, 20,000 cases); recomputed ledger EV from `data/closed_trades.json`; `gh run list` / `gh run view` on the last 100 runs. No code was changed.*
