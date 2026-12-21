# Standard TP model

**What was wrong:** every signal post showed a target that was technically correct and practically
useless. TP1 was capped at 0.5 ATR and 1.2%, so on calm majors it landed at **0.3-0.6%** from entry:

```
ETH SHORT | Entry CMP $1495.63 | TP1 $1489.61 (-0.40%) | TP2 $1482.08 (-0.90%) | SL $1506.92 (+0.75%) | RR 1:0.53
BTC LONG  | TP1 +0.32%  | TP2 +0.72%  | SL +0.60%
SOL LONG  | TP1 +0.38%  | TP2 +1.22%  | SL +1.04%
```

At 3x-5x leverage that is 1-2% before fees, and it reads as a non-signal in the post itself.

**What ships now:** a standard target that adapts to the setup, with the stop sized *from* the
target instead of the other way round.

```
ETH SHORT | Entry CMP $1495.63 | TP1 $1475.92 (-1.32%) | TP2 $1460.15 (-2.37%) | SL $1508.77 (+0.88%) | RR 1:1.50
```

## The rules

| Rule | Config key | Value |
| --- | --- | --- |
| TP1 ATR window | `min_tp1_atr_fraction` / `max_tp1_atr_fraction` | 0.9 / 1.6 ATR |
| TP1 percent floor | `min_tp1_percent` | 1.2% |
| TP1 percent ceiling | `max_tp1_percent` | 3.5% |
| Stop floor / ceiling | `min_stop_atr_fraction` / `max_stop_atr_fraction` | 0.75 / 2.2 ATR |
| Stop sizing | `target_rr_tp1` | TP1 / 1.5 (so RR is real) |
| TP1 RR floor | `min_rr_tp1` | 1.1 |
| TP2 | `min_rr_tp2` / `tp2_extension_factor` | 2.2R or 1.8x TP1, whichever is further |
| Exit | unchanged | TP1 hit = `TP1_HIT` win; TP2 gap-through = `TP2_HIT` |

Where inside the 0.9-1.6 ATR window TP1 lands is decided by `_setup_conviction()` in
`bot/signal_generator.py`: ADX trend strength (0.30), DI alignment (0.10), 4H agreement (0.20), RSI
positioning (0.15), 24h momentum not overextended (0.15), volatility regime (0.10). A trending,
aligned, not-yet-run setup earns the far edge; a marginal one gets the near edge. Missing inputs
score **neutral**, never zero.

## The window, when the two promises collide

`_tp1_distance_window()` resolves the ATR window and the percent window:

* **Calm majors (BTC/ETH):** one ATR is smaller than the 1.2% floor, so the floor wins and the ATR
  ceiling relaxes. A 0.4% target is not a trade, however good its hit rate looks.
* **Violent sub-cent tokens:** one ATR is larger than the 3.5% ceiling, so the ATR window wins. A
  fixed percent cap there would put TP1 inside a single candle of noise.

## What it costs

A farther target is reached less often. From this repo's own ledger (241 trades with a recorded 1H
ATR): TP1 under 0.5 ATR won **69.4%** (n=111), 0.5-1.0 ATR **48.4%** (n=64), 1.0-1.5 ATR **38.5%**
(n=39). The model pays for that with RR ~1:1.5 instead of 1:0.53, which is what keeps expectancy
positive at a 40-50% hit rate. Expect **fewer, bigger** TP-hit proof posts.

Re-check as trades close:

```bash
python -m bot.setup_analysis          # buckets by ATR and by percent + gate comparison
python -m bot.setup_analysis --gates  # old fast-target vs standard-target gates
```

## What did not change

Selection, direction rules, the anti-chase and volatility gates, the chart card, the monitor, the
TP-hit/SL-silent behaviour, and the six-slot cadence are untouched. Trades already open keep the
levels they were published with; the new geometry applies to new signals.
