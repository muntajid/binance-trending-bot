# Strategy Research: What Actually Produces 80%+ Win Rate

> **Superseded (target geometry only):** the fast-target rules below were replaced by the
> standard-target model in [STANDARD_TP_MODEL.md](STANDARD_TP_MODEL.md) / `README.md`. Everything
> else in this document (direction, regime, anti-chase, volatility gates) is still shipped. The
> ledger reason for the change: a 0.5-ATR / 1.2% target won often but paid almost nothing, so TP1
> now sits 0.9-1.6 ATR away with a stop sized from it (RR ~1:1.5).

**Branch:** `arena/70453138-binance-trending-bot` · **Commit:** `b47c276` · **Tests:** 174 pass

---

## 1. Open-trade cap — removed ✅

`max_active_trades` and its enforcement in `build_signal_post` are gone. Several setups may now be
open at once again, exactly as before. Nothing else about selection changed.

---

## 2. What strategy am I actually using?

**One strategy, not a stack of indicators.** It is a *fast-target trend-continuation* setup:

> Trade in the direction the 1H/4H structure already points, with a first target **close enough
> that price reaches it before normal noise reaches the stop.**

Every gate serves that single idea:

| Layer | Rule | Source |
|---|---|---|
| Direction | 1H/4H trend + RSI + VWAP must agree (≥3 votes, 4H cannot oppose) | existing |
| Regime | ADX ≥ 20; no trades against ADX ≥ 25 with the DI pair reversed | research (ADX filter: 54%→68%) |
| Anti-chase | 24h change ≤ 15% | your ledger (60.0% vs 43.4%) |
| Volatility | 1H ATR ≤ 4% of price | your ledger, per-regime |
| Target | TP1 = 0.9-1.6 ATR, never under 1.2% (setup conviction decides where) | superseded the old 0.5-ATR / 1.2% cap |
| Stop | ≥ 0.75 ATR, ≥ TP1/1.5, capped at 2.2 ATR, widened to structure only | your ledger |
| Exit | **TP1 banks the trade** | your ledger (the old code gave it all back) |
| Payoff | TP2 ≥ 1.1R for the residual reference | your ledger |

I deliberately did **not** add indicator layers. The research is blunt about why.

---

## 3. The three findings that mattered

### (a) TP1 distance is the edge — and it survives every regime

This is the test that separates a real edge from curve-fitting. Split your 188 analysable trades by
volatility, then by how far TP1 sat from entry:

| 1H ATR as % of price | TP1 ≤ 0.5 ATR | TP1 > 0.5 ATR |
|---|---|---|
| under 1.5% | **88%** (n=8) | 55% (n=22) |
| 1.5–3% | **80%** (n=20) | 48% (n=31) |
| 3% and over | **67%** (n=30) | 38% (n=77) |

The effect holds in **all three regimes**, in the same direction, with reasonable samples. That is
structure, not luck. It also shows where it is strongest: calm coins. Hence the new volatility cap.

Core population: **80.0% → 86.7%** with the 4% ATR cap.

### (b) "Confluence" is mostly fake — and your bot was counting fake confluence

The best source I found is explicit:

> *"True confluence requires signals from different categories (price structure, momentum, volume,
> time) — stacking MACD, Stochastic, and RSI is not confluence because they measure the same
> underlying data… Three factors from three categories outperforms four factors from two."*

Your direction check counts 1H trend + 4H trend + RSI + VWAP. **All four are price-derived.** It
*looks* like 4-factor agreement but carries roughly one factor of information. I left the rule in
place (it works as a sanity guard) but stopped pretending it is confluence, and I tested the genuinely
independent categories rather than assuming.

### (c) One published test killed a filter I was about to build

Funding rates are the obvious "smart" filter. Someone tested it properly on 6.7 years of BTC:

| Condition | Avg 30d return | Win rate |
|---|---|---|
| Normal funding (allowed) | +4.23% | 54.1% |
| High funding, Z > 1.5 (**blocked**) | **+6.95%** | **62.3%** |
| Very high funding, Z > 2.5 | +9.87% | 64.5% |

The filter would have blocked **exactly the best entries**. It is now documented as rejected, and the
production data backs that up anyway — `funding_rate` and `open_interest` are `null` on most trades.

---

## 4. Everything I tested and rejected

This is the part that matters most for honesty. Each of these *looked* good on a slice of data:

| Tested | Headline number | Why rejected |
|---|---|---|
| Volume spike | 55.0% vs 52.4% | n=20, and correlated with the target already |
| Breakout-volume confirmation | 75.0% | n=4 |
| Volume divergence (reversal cue) | 83.3% | n=6 |
| Taker buy/sell order-flow pressure | 84.6% | n=26 but ~all trades in one bucket — no real split |
| Session of day (Asian/EU/US/late) | 81.8% | n=22 / n=11, no gain over core |
| Multi-timeframe alignment count | 86.4% | n=22, inside noise |
| Funding-rate Z-score | — | Published test: blocked the best entries |
| Mean-reversion **regime switch** | — | Published result: win rate *falls* as you leave strong range (74.2% → 54.3% → filtered out), and ADX 20–25 is the worst zone (~54%) |

**On the regime switch specifically:** every source agrees mean reversion wins in range and trend
wins in trend — and that ADX < 20 is where mean reversion gets its 68.9% win rate. But your bot
entries are *continuations*, not reversals, so switching strategy in chop means entering counter-trend
at the exact moment the published data says win rates collapse to ~54%. It would trade the money-losing
half of the regime table. **Not viable for an 80%+ target**, so it is not installed.

---

## 5. Also changed: a wasted-work fix

Previously every candidate paid for a ~15-request research snapshot **and** a model completion before
the gates rejected it. Now a cheap candle-only pre-check (`cheap_setup_failures`) drops over-volatile
or unusable candidates first. With a stricter filter this matters: fewer wasted calls, faster runs,
less chance of hitting the 15-minute workflow timeout.

---

## 6. The honest bottom line

**What I can defend:** the TP1-distance effect is real, consistent across regimes, and mechanically
implemented. Expect a large improvement from 52.7%, probably landing in the 75–87% range.

**What I cannot defend:**
- `n=13` for the fully-shipped gate set at 84.6%. The larger population is 30 trades at 86.7%.
- In-sample only. No out-of-sample test exists.
- At RR 0.67 you need **60%+** to break even — the win rate clears that, but a 5-loss streak costs
  more than "86% win rate" makes it feel.
- No strategy on earth guarantees 80%. Anyone selling you one is selling the backtest, not the edge.

**What I refused to do:** add filters that pushed the *number* up while shrinking the sample to
nothing. A 100% win rate on 3 trades is not a strategy — it is a coincidence with good marketing.

Re-check any time with:

```bash
python -m bot.setup_analysis          # regime, target-distance, momentum, stop buckets
python -m bot.setup_analysis --gates  # old vs shipped vs strict
```
