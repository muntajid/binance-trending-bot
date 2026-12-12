# Binance Trending Bot — Full Repo Report

**Date:** 2026-12-12 · **Branch:** `arena/58c61f26-binance-trending-bot` (from `2209cc2` on `main`) · **Auditor:** Arena Agent
**Repo:** `muntajid/binance-trending-bot` · public · created 2026-08-06 · ~44 MB working tree (16 MB of that is fonts)

This supersedes the earlier `REPO_REPORT.md` (2026-11-30). Everything below was measured from the
checked-out code and the committed `data/*.json` ledgers, plus the live GitHub Actions history.

---

## 1. Executive summary

| Verdict | Detail |
| --- | --- |
| **Code health: good** | 22 modules / ~11,375 LOC, compiles clean, **191 tests pass** (92 subtests) in 3.4 s, no secrets, no `eval/exec`, no TODOs. |
| **Test coverage: solid but uneven** | 17 test files / ~3,800 LOC. Best covered: `schedule` (7 files), `market_data`, `main_signal`, `indicators`. Zero direct tests: `card_generator`, `meme_card_generator`, `monitor_runner`, `patch_square_utf8`. |
| **Automation reliability: good** | 100-run window: 95 success, 4 failure, 1 in-flight. All 4 failures are the *same* step — `Commit generated state` (exit 128) in `signal.yml`, i.e. a git push race, not a signal error. |
| **Publishing cadence: on target** | Last 14 days ≈ **4.0 posts/day** (target 6; 32 `skipped` opportunities in the ledger explain the gap). Rotation is at #31, 240 ledger entries, no `uncertain` publishes. |
| **Strategy performance: the real problem** | Ledger since 2026-08: **27.5 % win rate, −0.41 R per trade** at the documented TP1 exit. Even the last 23 trades (new gates) are **+56.5 % win / −0.15 R**. The documented "87.5 % win rate" model is **not reproducing in live trades**. |
| **Docs: excellent** | README is unusually honest and matches the code. But it now describes intended behaviour that the ledger contradicts (see §7). |
| **Top fixes** | (1) `max_tp1_atr_fraction` boundary bug, (2) direction-consensus gate starving 4-of-6 slots, (3) git push race, (4) `closed_trades.json` bloat, (5) win-rate claim vs. live result. |

---

## 2. What this repo is

An autonomous **Binance Square content engine**. It scans Binance spot movers, builds a verified
trade setup with Groq LLMs, renders a dark-mode chart card, publishes to Binance Square, then a
separate monitor watches the open setups and posts proof when a target is hit. **GitHub Actions is the
runtime; `data/*.json` committed back to the repo is the database.**

```
pacer.yml  (5-min checks, 230-min gap + 3–40-min jitter) ──> signal.yml ──> bot.main_signal
                                                                          └─> bot.square_publisher
monitor.yml (every 10 min) ──> bot.monitor_runner ──> data/*.json committed back (the DB)
```

---

## 3. Repository map

| Path | Contents |
| --- | --- |
| `bot/` | 22 modules, **11,375 LOC** |
| `bot/config.json` | Single source of truth: 6-slot plan, cadence, scoring weights, trade gates (126 lines, heavily commented) |
| `.github/workflows/` | 7 workflows: `signal`, `monitor`, `pacer`, `tests`, `test-card`, `binance-data-test`, `price-consistency-test` |
| `data/` | Live state, **5.6 MB** (dominated by `closed_trades.json`, 5.5 MB) |
| `test_*.py` + `tests/` | 17 files, **3,816 LOC**, 191 tests |
| `assets/` | 16 MB (15 MB is 44 Inter font files), 3 images, `generate_assets.py` |
| `charts/` | Generated output (cleaned each run); holds `MEME_CARD.png` |
| `docs/` | `visual-strategy.md` |
| Root docs | `README.md` (21 KB), `REPO_REPORT.md` (old), `SIGNAL_QUALITY_CHANGES.md`, `STRATEGY_RESEARCH.md` |

`.git` is **shallow** (`128` objects, 7.4 MB) — normal for this sandbox checkout, not a repo defect.

### Module sizes (largest first)

| Module | LOC | Role |
| --- | --- | --- |
| `signal_generator.py` | 2,094 | Trending scan, topic scoring, direction/level gates, all post-type generators |
| `poster.py` | 1,194 | Post templates, quality gates, duplicate guard |
| `schedule.py` | 1,194 | Continuous 6-slot queue, gap+jitter cadence, in-flight healing, rollback |
| `chart_generator.py` | 939 | Verified-data chart rendering (mplfinance) |
| `main_signal.py` | 700 | Orchestrator |
| `monitor.py` | 694 | 1m-candle TP/SL scanner, TTL expiry |
| `indicators.py` | 655 | EMA/RSI/MACD/VWAP/ATR/Bollinger |
| `market_data.py` | 597 | Binance REST, cross-checked klines, drift rejection |
| `card_generator.py` | 513 | TP-hit proof cards |
| `square_publisher.py` | 423 | Retry-aware publish (media retry, no-retry-after-send, text fallback) |
| `futures_data.py` | 404 | OI/funding context, degrades gracefully |
| `setup_analysis.py` | 312 | Setup research snapshot |
| `market_context.py` | 302 | BTC/ETH discovery context |
| `pacer.py` | 298 | Long-running dispatcher, leader election |
| `analyze_performance.py` | 261 | Manual-metrics analyzer |
| `patch_square_upload.py` | 188 | Poll-window patch for official scripts |
| `trade_state.py` | 172 | Shared trade rules |
| `meme_card_generator.py` | 120 | Meme card |
| `content_quality.py` | 105 | Hook clipping, sanitizers |
| `visual_strategy.py` | 84 | Topic→visual routing |
| `patch_square_utf8.py` | 76 | Fixes emoji mojibake |
| `monitor_runner.py` | 50 | Monitor entry point |

---

## 4. Code-quality audit

### Green

- **Compiles clean**: `python -m compileall bot` → OK on 3.11.
- **Tests**: `191 passed, 92 subtests passed in 3.41s` with `pytest`; CI runs the same suites via `unittest`.
- **No secrets committed**, no `eval`/`exec`, no `TODO/FIXME/HACK` markers anywhere in `bot/`, workflows or config.
- **No bare `except:`** — all 72 handlers catch `Exception` explicitly (defensible for a bot that must not die on a bad feed; only 1 of them is followed by a bare `pass`).
- **Defensive data layer**: every price comes from Binance REST via `market_data.py` with cross-checked klines and a >0.5 % drift rejection between selection and generation.
- **Concurrency hygiene**: both state-committing workflows share the `binance-bot-state-writer` concurrency group; atomic JSON writes; push-rebase-retry loops.
- **Honest documentation**: the README explicitly says the LLM's `confidence` is *not* trusted as a filter and that missing futures feeds are **not** restored — rare and welcome.

### Yellow / orange

| # | Finding | Evidence | Impact |
| --- | --- | --- | --- |
| Y1 | **`signal_generator.py` carries too much** — 2,094 LOC mixing trending scan, scoring, gates, LLM prompts, and 4 post-type generators | file size; 3 test files reference it | Hard to review or change one gate without touching a monolith |
| Y2 | **Untested card/narration paths** — `card_generator` (513 LOC), `meme_card_generator`, `monitor_runner`, `patch_square_utf8` have **0** direct tests | per-module grep | A rendering regression would ship silently; only caught by visual inspection |
| Y3 | **STATE schema drift** — `data/slot_state.json` still exists and is written but **is not documented** in README's state-table; `data/monitor_posts.json` is documented as legacy but now **0 references in `bot/`** | `grep monitor_posts bot/` → empty | Stale files accumulate; a reader can't tell which is authoritative |
| Y4 | **`closed_trades.json` is 5.5 MB** (~9 KB/trade × 472) with full LLM research blobs per trade, committed every monitor run | `du`, avg bytes/trade = 9,035 | Git history grows ~40 MB/year; each run rewrites a 5.5 MB file |
| Y5 | **No lint/format/type config** — no ruff, flake8, pyproject, pre-commit, editorconfig | root listing | Style consistency relies on discipline |
| Y6 | **`requirements.txt` unpinned transitives**, no `requirements.lock` / hash pinning | file contents | A dependency yank can break CI (low risk: all direct deps pinned) |
| Y7 | **`test_binance_data.py` / `test_price_consistency.py` / `test_chart_data_consistency.py` / `test_indicators.py`** live in the repo root but are excluded from CI (they hit live Binance) | `tests.yml` module list | They can rot; no scheduled live smoke test |
| Y8 | **CI checkout is shallow for a repo whose DB is git history** | `actions/checkout@v4` uses `fetch-depth: 0` in signal/monitor — *good* — but `pacer.yml` is default-depth | Minor: pacer reads state via API, so OK |

---

## 5. Correctness bugs found (highest value section)

### B1 — `max_tp1_atr_fraction` is unreachable: the gate's own boundary fails

`_derive_levels` targets **exactly** `max_tp1_atr_fraction` (0.5 ATR):

```python
tp1_atr = max_tp1_atr          # signal_generator.py ~L889
tp1_distance = atr * tp1_atr
```

…and `_level_quality_failures` then rejects that same distance:

```python
if atr_distance - 1e-12 > thresholds["max_tp1_atr_fraction"]:
    failures.append(f"TP1 distance {atr_distance:.2f} ATR > {max:.2f} ATR")
```

Floating-point noise (`0.5 + 1.6e-16`) plus `_round_level` rounding pushes the computed distance
**just past** the ceiling. This is visible in the production ledger:

```
API3: setup failed the high-win-rate level gates after deterministic derivation:
      TP1 distance 0.50 ATR > 0.50 ATR
API3: … same failure …
```

A "0.50 > 0.50" rejection is a bug, not a market judgement: the deterministic derivation produced a
**valid** setup that the gate threw away. It costs real posts. Fix: derive to
`max_tp1_atr * (1 - 1e-6)` and/or compare with a relative tolerance, e.g.
`atr_distance > max_tp1_atr * (1 + 1e-6)`.

### B2 — Direction consensus is the dominant reason slots go empty

Of **32 skipped opportunities** in `schedule_state.json`, **26** mention direction consensus
(some also hit the chase/volatility gate). Example from the last skip:

```
ALGO: No rule-based direction consensus: {'1h_trend': 0, '4h_trend': 1, 'rsi': -1, 'vwap_side': -1}
inputs: 1h_trend='sideways' 4h_trend='uptrend' rsi=43.29 vwap=0.1018 price=0.0978 min_votes=2
```

The vote table shows `RSI 43.3` counting as **−1** even though the documented threshold is
"RSI ≥ 55 bullish, ≤ 45 bearish" — i.e. 43.3 *is* bearish, so the "no consensus" label is at least
debatable when 1H is sideways and 4H is up. More important: the gate is doing what it was told and
still starving the rotation. With `min_change_percent: 5` + `max_entry_change_percent: 15` +
`max_atr_percent: 4` + 24 h cooldown, **the eligible universe is tiny**, so one disagreement kills
the slot.

### B3 — Git push race is the only failing step, and it is not retried at the run level

All 4 failures in the last 100 runs are `Commit generated state` → **exit 128** in `signal.yml`.
The step itself retries 3×, but when it finally gives up it `exit 1`s **after** an actual post may
already have been published. Consequence: the published post exists on Square but its
`publish_receipt`/`schedule_state` write may be lost until the next run. The step even says
"the next run will retry the push" — but the commit lives on an ephemeral runner and is **gone**.
Fix: `git push` with a longer backoff, or hand the state write to a dedicated `workflow_run` job
that checks out fresh `main` and re-applies the state artifact.

### B4 — "No postable trending coin found" is a first-class outcome, not an error

Skip notes always end with `no postable trending coin: all N candidates excluded … 6 already ran >15% (chase filter)`.
This is *by design* (README: "quiet market → no post"), but it means the 6-slot plan can only be
filled on days with ≥ 6 eligible movers. Observed: **avg 4.0 posts/day**, with 3 days in the window
producing only 3.

### B5 — Excluded markets were traded *after* the exclusion list was added

`exclude_coins` correctly contains PAXG/XAUT/tokenized stocks, but the ledger shows these coins
traded on **2026-11-16/17/18**: `NVDAB, TQQQB, SOXLB, SOXSB, MSTRB, GOOGLB, KORUB, SPCXB, PAXG, XAUT,
SNXXB, SNDKB` — 27 such trades total, all resolved. Either the exclusion landed later than the
README implies, or a code path (e.g. context calls) bypassed it. Worth confirming the current
`get_trending_coins` is the only entry point.

---

## 6. Live state snapshot

### Rotation / schedule

| Field | Value |
| --- | --- |
| `schedule_state.pending` | `[4, 5]` (Setup 3, Setup 4) |
| `in_flight` | `null` (clean) |
| `rotations` completed | 30 (currently #31) |
| Ledger entries | 240 (205 `image`, 32 `skipped`, 3 `text`, **0 `uncertain`**) |
| Last publish | 2026-12-12 08:40 UTC — `meme_community` |
| Rotation plan signature | 6 slots, `min_gap_minutes: 230`, jitter 3–40 min — as designed |

### Posts per day (last 14 days)

| Date | Published | Skipped |
| --- | --- | --- |
| 11-29 | 5 | 1 |
| 11-30 | 7 | 2 |
| 12-01 | 5 | 0 |
| 12-02 | 3 | 3 |
| 12-03 | 3 | 2 |
| 12-04 | 3 | 3 |
| 12-05 | 3 | 3 |
| 12-06 | 5 | 0 |
| 12-07 | 5 | 1 |
| 12-08 | 3 | 2 |
| 12-09 | 4 | 2 |
| 12-10 | 3 | 3 |
| 12-11 | 4 | 1 |
| 12-12 | 3 | 0 |
| **avg** | **4.0** | **1.6** |

### Open trades

| Coin | Side | Entry | TP1 | SL | Opened |
| --- | --- | --- | --- | --- | --- |
| LTC | LONG | 38.43 | 38.80 | 37.74 | 2026-12-12 00:16 |
| XPL | LONG | 0.0262 | 0.026527 | 0.025732 | 2026-12-12 04:27 |

### Closed-trade ledger

| Status | Count |
| --- | --- |
| `SL_HIT` | 333 |
| `TP2_HIT` | 124 |
| `TP1_HIT` | 6 |
| `SUPERSEDED` | 5 |
| `EXPIRED` | 4 |
| **Total** | **472** |

---

## 7. Strategy performance — the number that matters

I recomputed the traded ledger from the stored entry/TP/SL, applying the repo's documented
"TP1 is the win" rule (TP1/TP2 = win, SL = −1 R):

| Cohort | n | Win rate | Avg TP1 R | **EV / trade** |
| --- | --- | --- | --- | --- |
| Whole ledger (Aug 1 →) | 472 | **27.5 %** | 1.58 | **−0.410 R** |
| Nov 1 → | 169 | 36.1 % | 1.89 | −0.285 R |
| Nov 26 → (new gates) | 40 | 40.0 % | 1.12 | −0.309 R |
| **Dec 1 →** | 23 | **56.5 %** | **0.52** | **−0.151 R** |
| Dec 6 → | 14 | 50.0 % | 0.50 | −0.260 R |

**Interpretation.** The new gates *are* working on the metric they were designed for: win rate rose
from 27.5 % → 56.5 % and average TP1 R collapsed from 1.58 → 0.52, exactly the reshaped geometry
(tight target, wide stop). But the **expected value is still negative**, because at a 0.52 R target
you need ~66 % of trades to hit TP1 to break even. The documented model claimed 87.5 %; live is
56.5 % on a 23-trade sample. Either the gate that produces 87.5 % is not the one shipping (see B1 —
the derivation is being rejected at the boundary, so the setups that *do* ship may be the survivors
of a mismatched distribution), or the sample is too small/lucky to trust in either direction.

Additional observations:

- **Direction skew**: 429 LONG vs 43 SHORT. LONG wins 26 %, SHORT wins 44 %. A bot that is ~91 %
  long in a market it only buys strength into is structurally exposed.
- **TP2 exit** for comparison: whole-ledger EV ≈ **−0.02 R** (i.e. roughly break-even), Dec cohort
  ≈ −0.26 R. The README's claim that TP1 is the better exit is **not supported by the ledger as a
  whole** — TP2 was break-even and TP1 lost 0.41 R. Worth re-testing before trusting the doc.
- **Confidence field**: values in `closed_trades.json` are mostly `0`/`1`/`78`, not the 0–100 score
  the README discusses. The normalization writes something different from what the analysis assumes.

> **Recommendation:** before changing any more gates, fix B1 and re-run one week with the boundary
> bug fixed, then recompute EV with the same script (it is 15 lines — put it in
> `bot/analyze_performance.py` as a ledger-EV command). Do not optimise on 23 trades.

---

## 8. GitHub Actions health

| Workflow | Last 100 runs | Notes |
| --- | --- | --- |
| Signal Poster | 43 ok / 4 fail | All failures = `Commit generated state`, exit 128 (git race) |
| Square Pacer | 39 ok / 1 in-flight | Runs ~5 h 30 m per invocation, hands off at 330 min as designed |
| Live Monitor | 13 ok | 36–54 s per run; `*/10` cron is honoured |

- Every signal/monitor job shares `binance-bot-state-writer` (no overlapping state writes).
- `signal.yml` has `fetch-depth: 0` and retry-rebase — good, but see B3 for why it still loses state.
- Node 20 deprecation annotation appears on all runs; `actions/checkout@v4` / `setup-node@v4` /
  `setup-python@v5` are forced onto Node 24. Harmless today, will break when GitHub drops the shim.

---

## 9. Security

| Check | Result |
| --- | --- |
| Committed secrets | **None found** (grep for `gsk_`, `api_key = "…"`, long hex literals) |
| `eval` / `exec` | None |
| Shell injection in workflows | Inputs are `choice`-typed and passed via `env:`, not interpolated into `run: |` — correct pattern |
| Third-party code executed at runtime | `git clone https://github.com/binance/binance-skills-hub` (**official Binance repo**) then patched locally. This is the biggest supply-chain surface in the repo. |
| Token scope | `GITHUB_TOKEN` with `contents: write` in state-committing workflows; `actions: write` only in pacer — tight enough |
| Private data | Repo is **public**; the ledger, posted captions and open trades are all world-readable. Make sure that is intended (the `CARD_USERNAME` watermark is exposed, which is fine). |

---

## 10. Prioritised recommendations

**P0 — correctness (do first, small diffs)**
1. Fix the TP1-ceiling boundary so `0.50 ATR > 0.50 ATR` can never be printed (B1). Add a regression
   test that asserts the *derived* setup passes `_level_quality_failures`.
2. Make the state commit survive a push loss (B3): either longer exponential backoff + `pull --rebase`
   in a loop with more attempts, or upload the state as an artifact and have a `workflow_run` job
   re-apply it to fresh `main`.

**P1 — the strategy question**
3. Add a `--ev` mode to `bot/analyze_performance.py` that prints the cohort table in §7. Then run it
   weekly. Stop tuning gates against win rate alone; tune against EV, and only on ≥ 100 trades.
4. Re-read `_normalize_signal`'s confidence handling — the stored values (0/1/78) don't match the doc.
5. Decide whether the direction-consensus gate is the right lever for an intentionally narrow universe
   (B2). If 4 of 6 slots are meant to be setups, either widen the universe (`min_change_percent` 5 → 3)
   or accept the lower cadence and update the README's "six opportunities" claim.

**P2 — maintainability**
6. Split `signal_generator.py` (2,094 LOC) into `scan/`, `gates/`, `generate/`. Keep the gate functions
   pure — they already are, which makes the split cheap.
7. Add direct tests for `card_generator` and `meme_card_generator` (image size, pixel sampling, no
   crash on weird numbers), and a `monitor_runner` smoke test with mocked klines.
8. Rotate `closed_trades.json`: keep the last N in-repo and archive older months to
   `data/archive/closed_trades-YYYY-MM.json` (or document the growth as accepted). 5.5 MB rewriting on
   every monitor run is the main repo-weight cost.
9. Delete `monitor_posts.json` (0 references) and document/retire `slot_state.json`.
10. Add `ruff` + a minimal `pyproject.toml` with `line-length = 100` and run it in `tests.yml`.
    Also add a weekly scheduled run of the live-data scripts so they don't rot.
11. Bump action versions when GitHub stops shimming Node 24 (track the deprecation notice).

---

## 11. Bottom line

This is a **well-engineered automation repo** — defensive data handling, honest docs, a real test
suite, and a CI history that is 95 % green with a single, well-understood failure mode. The
engineering has largely outrun the strategy: the ledger says the bot has lost **0.41 R per trade on
472 trades**, and the newest cohort, while much better on win rate, is **still negative EV** because
the target was shrunk without the win rate reaching the break-even point. The immediate actions are
a two-line boundary fix, a durable state-commit, and an EV report you actually run every week.
