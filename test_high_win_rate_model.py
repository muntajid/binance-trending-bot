"""Tests for the high-win-rate setup model.

The gates themselves are simple; what needs guarding is that each one is
actually *connected* and that the defaults stay where the ledger fits them.
Every test here is offline: no network, no LLM, no state files.
"""

from __future__ import annotations

import unittest
from unittest import mock

from bot import indicators, signal_generator as sg
from bot.setup_analysis import analyze, realized_r, tp1_win, trade_features


def _research(
    *,
    atr: float = 2.0,
    rsi: float = 58.0,
    vwap: float = 99.0,
    trend: str = "bullish",
    adx: dict | None = None,
) -> dict:
    snapshot = {
        "timeframe_trends": {"1h": trend, "4h": trend},
        "indicators_1h": {"atr": atr, "rsi": rsi, "vwap": vwap},
    }
    if adx is not None:
        snapshot["indicators_1h"]["adx"] = adx
    return snapshot


def _draft(**overrides):
    return {
        "direction": "LONG",
        "tp1": 101.0,
        "tp2": 101.8,
        "sl": 98.57,
        "why_now": "The hourly close reclaimed resistance while measured participation expanded.",
        "rapid_reason": "Price is above VWAP with both measured trend readings bullish.",
        "hook_line": "ETH holds its reclaim as measured momentum improves",
        **overrides,
    }


def _normalize(payload=None, *, snapshot=None, change=6.0, live_price=100.0, **options):
    return sg._normalize_signal(
        _draft() if payload is None else payload,
        coin="ETH",
        live_price=live_price,
        change=change,
        trending_bonus="BTC",
        model="offline",
        research=_research() if snapshot is None else snapshot,
        **options,
    )


class ShippedGateDefaultsTests(unittest.TestCase):
    def test_config_ships_the_standard_target_window(self):
        thresholds = sg._trading_quality_settings()
        self.assertEqual(thresholds["min_tp1_atr_fraction"], 0.9)
        self.assertEqual(thresholds["max_tp1_atr_fraction"], 1.6)
        self.assertEqual(thresholds["min_tp1_percent"], 0.012)
        self.assertEqual(thresholds["max_tp1_percent"], 0.035)
        self.assertEqual(thresholds["min_stop_atr_fraction"], 0.75)
        self.assertEqual(thresholds["max_stop_atr_fraction"], 2.2)
        self.assertEqual(thresholds["min_rr_tp1"], 1.1)
        self.assertEqual(thresholds["min_rr_tp2"], 2.2)
        self.assertEqual(thresholds["target_rr_tp1"], 1.5)
        self.assertEqual(thresholds["max_entry_change_percent"], 15.0)
        self.assertEqual(thresholds["min_adx"], 20.0)

    def test_non_config_defaults_match_the_shipped_standard_target(self):
        # A deployment with no config.json at all must not fall back to a
        # scalp target: 1.2% floor, 0.9-1.6 ATR window, RR floor above 1.
        thresholds = sg._trading_quality_settings({})
        self.assertEqual(thresholds["min_tp1_atr_fraction"], 0.9)
        self.assertEqual(thresholds["max_tp1_atr_fraction"], 1.6)
        self.assertEqual(thresholds["min_tp1_percent"], 0.012)
        self.assertGreater(thresholds["min_rr_tp1"], 1.0)
        self.assertGreater(thresholds["min_rr_tp2"], 2.0)

    def test_every_derived_target_is_a_standard_target(self):
        for price, atr in ((100.0, 2.0), (0.0589, 0.0012), (118_000.0, 900.0)):
            for direction in ("LONG", "SHORT"):
                with self.subTest(price=price, direction=direction):
                    tp1, tp2, sl = sg._derive_levels(
                        direction, price, {"indicators_1h": {"atr": atr}}
                    )
                    thresholds = sg._trading_quality_settings()
                    nearest, furthest = sg._tp1_distance_window(price, atr, thresholds)
                    distance = abs(tp1 - price)
                    risk = abs(price - sl)
                    self.assertGreater(risk, 0)
                    self.assertGreaterEqual(distance, nearest - 1e-9)
                    self.assertLessEqual(distance, furthest + 1e-9)
                    # A target a reader can actually bank: never a scalp.
                    self.assertGreaterEqual(distance / price, 0.012 - 1e-9)
                    self.assertGreaterEqual(risk / atr, 0.75 - 1e-9)
                    self.assertLessEqual(risk / atr, 2.2 + 1e-9)
                    self.assertGreaterEqual(distance / risk, 1.1 - 1e-9)
                    self.assertGreaterEqual(abs(tp2 - price) / risk, 2.2 - 1e-9)
                    self.assertGreaterEqual(
                        abs(tp2 - price), distance * 1.8 - 1e-9
                    )

    def test_percent_floor_wins_on_calm_majors_and_atr_wins_on_wild_tokens(self):
        thresholds = sg._trading_quality_settings()
        # BTC/ETH: one ATR is a fraction of a percent, so the 1.2% floor is
        # what keeps the target tradeable.
        nearest, furthest = sg._tp1_distance_window(100.0, 0.6, thresholds)
        self.assertAlmostEqual(nearest, 1.2, places=9)
        self.assertGreaterEqual(furthest, nearest)
        # A sub-cent token whose ATR is several percent: the ATR window wins,
        # because a fixed percent cap would sit inside one candle of noise.
        nearest, furthest = sg._tp1_distance_window(100.0, 5.0, thresholds)
        self.assertAlmostEqual(nearest, 4.5, places=9)
        self.assertAlmostEqual(furthest, 4.5, places=9)  # window collapses, never inverted

    def test_chasing_is_rejected_before_any_repair(self):
        with self.assertRaisesRegex(sg.SignalQualityError, "entry momentum"):
            _normalize(change=15.01)
        # Exactly on the boundary is allowed.
        self.assertTrue(_normalize(change=15.0)["tp1"])

    def test_scalp_and_tiny_stop_both_fail_the_gates(self):
        research = _research()
        thresholds = sg._trading_quality_settings()
        far = sg._level_quality_failures(100.0, 107.0, 112.0, 96.5, research, thresholds)
        self.assertTrue(any("setup can justify" in failure for failure in far), far)
        scalp = sg._level_quality_failures(100.0, 100.4, 101.0, 99.1, research, thresholds)
        self.assertTrue(any("standard target" in failure for failure in scalp), scalp)
        tight = sg._level_quality_failures(100.0, 102.5, 105.0, 99.6, research, thresholds)
        self.assertTrue(any("stop distance" in failure for failure in tight), tight)
        # The shipped shape passes cleanly: 1.25 ATR target, 0.85 ATR stop.
        self.assertEqual(
            sg._level_quality_failures(100.0, 102.5, 105.0, 98.3, research, thresholds), []
        )


class AdaptiveTargetTests(unittest.TestCase):
    """TP1 must scale with the setup, not with a single fixed number."""

    def _levels(self, research, *, change=6.0, price=100.0, atr=2.0):
        return sg._derive_levels(
            "LONG",
            price,
            {**research, "indicators_1h": {**research["indicators_1h"], "atr": atr}},
            sg._trading_quality_settings(),
            change=change,
        )

    def test_conviction_orders_weak_and_strong_setups(self):
        weak = _research(adx={"adx": 15.0, "plus_di": 18.0, "minus_di": 24.0}, rsi=51.0)
        strong = _research(adx={"adx": 34.0, "plus_di": 32.0, "minus_di": 10.0}, rsi=66.0)
        weak_score = sg._setup_conviction("LONG", weak, 14.0)
        strong_score = sg._setup_conviction("LONG", strong, 6.0)
        self.assertGreater(strong_score, weak_score)
        self.assertGreaterEqual(weak_score, 0.0)
        self.assertLessEqual(strong_score, 1.0)

    def test_stronger_setups_earn_a_farther_target_and_a_proportional_stop(self):
        weak = _research(adx={"adx": 15.0, "plus_di": 18.0, "minus_di": 24.0}, rsi=51.0)
        strong = _research(adx={"adx": 34.0, "plus_di": 32.0, "minus_di": 10.0}, rsi=66.0)
        weak_tp1, _, weak_stop = self._levels(weak, change=14.0)
        strong_tp1, _, strong_stop = self._levels(strong, change=6.0)
        self.assertGreater(abs(strong_tp1 - 100.0), abs(weak_tp1 - 100.0))
        # The stop follows the target so the advertised RR stays honest.
        for tp1, stop in ((weak_tp1, weak_stop), (strong_tp1, strong_stop)):
            risk = abs(100.0 - stop)
            self.assertGreaterEqual(abs(tp1 - 100.0) / risk, 1.1 - 1e-9)
            self.assertLessEqual(abs(tp1 - 100.0) / risk, 1.6 + 1e-9)
            self.assertGreaterEqual(risk / 2.0, 0.75 - 1e-9)

    def test_missing_research_inputs_keep_the_middle_of_the_window(self):
        neutral = sg._setup_conviction("LONG", {}, None)
        self.assertGreater(neutral, 0.3)
        self.assertLess(neutral, 0.8)
        tp1, tp2, sl = sg._derive_levels("LONG", 100.0, {"indicators_1h": {"atr": 2.0}})
        self.assertTrue(sl < 100.0 < tp1 < tp2)

    def test_derived_levels_always_pass_their_own_gates(self):
        """Property check: the derivation must never produce a gate failure.

        Rounding, the ATR floor on calm coins and the percent floor all pull
        against each other; a single unlucky combination would silently turn
        every candidate into "no signal".
        """

        import random

        random.seed(20261221)
        thresholds = sg._trading_quality_settings()
        for _ in range(400):
            price = 10 ** random.uniform(-8, 5.2)
            atr = price * random.uniform(0.10, 6.0) / 100.0
            direction = random.choice(["LONG", "SHORT"])
            research = {
                "indicators_1h": {"atr": atr, "close": price},
                "timeframe_trends": {
                    "4h": random.choice(["bullish", "bearish", "sideways"])
                },
            }
            if random.random() < 0.5:
                research["indicators_1h"]["adx"] = {
                    "adx": random.uniform(10, 40),
                    "plus_di": random.uniform(5, 35),
                    "minus_di": random.uniform(5, 35),
                }
            change = random.uniform(0.0, 14.0)
            tp1, tp2, sl = sg._derive_levels(
                direction, price, research, thresholds, change=change
            )
            failures = [
                failure
                for failure in sg._level_quality_failures(
                    price, tp1, tp2, sl, research, thresholds, change=change
                )
                if "too volatile" not in failure
            ]
            self.assertEqual(failures, [], (price, atr, direction, tp1, tp2, sl))

    def test_calm_major_gets_a_target_worth_taking(self):
        # BTC-like: 1H ATR is 0.6% of price, so the old model produced 0.4%
        # targets. The floor must lift it to a standard 1.2% and keep RR > 1.
        tp1, tp2, sl = sg._derive_levels(
            "SHORT", 118_000.0, {"indicators_1h": {"atr": 708.0}},
            sg._trading_quality_settings(), change=6.0,
        )
        self.assertGreaterEqual((118_000.0 - tp1) / 118_000.0 * 100.0, 1.2 - 1e-6)
        self.assertGreaterEqual((118_000.0 - tp1) / (sl - 118_000.0), 1.1 - 1e-9)
        self.assertGreater(tp1, tp2)


class TrendStrengthTests(unittest.TestCase):
    def setUp(self):
        self.thresholds = sg._trading_quality_settings()

    def test_chop_blocks_continuation_entries(self):
        chop = _research(adx={"adx": 12.0, "plus_di": 22.0, "minus_di": 20.0})
        self.assertTrue(sg._trend_strength_failures("LONG", chop, self.thresholds))

    def test_confirmed_opposite_trend_is_vetoed_on_the_right_side_only(self):
        bearish = _research(adx={"adx": 34.0, "plus_di": 9.0, "minus_di": 31.0})
        self.assertTrue(sg._trend_strength_failures("LONG", bearish, self.thresholds))
        self.assertEqual(sg._trend_strength_failures("SHORT", bearish, self.thresholds), [])

    def test_aligned_trend_and_missing_adx_never_block(self):
        trending = _research(adx={"adx": 34.0, "plus_di": 31.0, "minus_di": 9.0})
        self.assertEqual(sg._trend_strength_failures("LONG", trending, self.thresholds), [])
        self.assertEqual(sg._trend_strength_failures("LONG", _research(), self.thresholds), [])
        # A zero ADX means "unknown", never "weak".
        self.assertEqual(
            sg._trend_strength_failures(
                "LONG",
                _research(adx={"adx": 0.0, "plus_di": 0.0, "minus_di": 0.0}),
                self.thresholds,
            ),
            [],
        )


class AdxIndicatorTests(unittest.TestCase):
    def _trending_klines(self, count: int = 80):
        rows = []
        price = 100.0
        for index in range(count):
            price += 0.6
            rows.append(
                {
                    "open": price - 0.5,
                    "high": price + 0.2,
                    "low": price - 0.7,
                    "close": price,
                    "volume": 1000,
                }
            )
        return rows

    def test_adx_is_high_in_a_clean_trend(self):
        reading = indicators.calculate_adx(self._trending_klines())
        self.assertGreater(reading["adx"], 25)
        self.assertGreater(reading["plus_di"], reading["minus_di"])
        self.assertIn(reading["trend_strength"], {"strong", "very_strong"})

    def test_adx_is_low_and_neutral_in_chop(self):
        rows = []
        for index in range(80):
            price = 100.0 + (0.4 if index % 2 else -0.4)
            rows.append(
                {"open": price, "high": price + 0.3, "low": price - 0.3, "close": price, "volume": 1000}
            )
        reading = indicators.calculate_adx(rows)
        self.assertLess(reading["adx"], 25)
        self.assertIn(reading["trend_strength"], {"weak", "developing"})

    def test_insufficient_candles_return_unknown(self):
        reading = indicators.calculate_adx(self._trending_klines(5))
        self.assertEqual(reading["adx"], 0.0)
        self.assertEqual(reading["trend_strength"], "unknown")
        self.assertEqual(indicators.calculate_adx([])["adx"], 0.0)

    def test_all_indicators_exposes_adx(self):
        bundle = indicators.calculate_all_indicators(self._trending_klines())
        self.assertIn("adx", bundle)
        self.assertIn("trend_strength", bundle["adx"])


class AnalysisToolTests(unittest.TestCase):
    def _trade(self, *, status, tp1_hit=False, tp1_atr=1.3, stop_atr=1.0, change=8.0):
        atr = 2.0
        entry = 100.0
        risk = stop_atr * atr
        return {
            "status": status,
            "tp1_hit": tp1_hit,
            "entry_price": entry,
            "tp1": entry + tp1_atr * atr,
            "tp2": entry + risk * 1.6,
            "sl": entry - risk,
            "change": change,
            "volatility_assessment": {"atr_1h": atr},
        }

    def test_tp1_before_a_later_stop_counts_as_a_win(self):
        trade = self._trade(status="SL_HIT", tp1_hit=True)
        self.assertTrue(tp1_win(trade))
        features = trade_features(trade)
        self.assertIsNotNone(features)
        self.assertEqual(realized_r(trade, features, 1.0), features["rr1"])

    def test_unreached_tp1_is_a_full_loss(self):
        trade = self._trade(status="SL_HIT", tp1_hit=False)
        self.assertFalse(tp1_win(trade))
        self.assertEqual(realized_r(trade, trade_features(trade), 1.0), -1.0)

    def test_trades_without_atr_are_excluded_not_guessed(self):
        self.assertIsNone(trade_features({"entry_price": 1, "tp1": 2, "tp2": 3, "sl": 0.5}))

    def test_analyze_reports_gates_and_buckets(self):
        trades = [
            self._trade(status="TP1_HIT", tp1_hit=True),
            self._trade(status="SL_HIT", tp1_hit=False),
            self._trade(status="SL_HIT", tp1_hit=False, tp1_atr=1.2, change=30.0),
        ]
        report = analyze(trades, partial=1.0)
        self.assertEqual(report["analyzed"], 3)
        self.assertEqual(report["baseline"]["n"], 3)
        shipped_key = next(
            key for key in report["gates"] if key.startswith("standard target (")
        )
        self.assertIn("<=15%", shipped_key)
        shipped = report["gates"][shipped_key]
        self.assertEqual(shipped["n"], 2)
        self.assertEqual(shipped["win_tp1_pct"], 50.0)


if __name__ == "__main__":
    unittest.main()


class SelectionAlignmentTests(unittest.TestCase):
    """The scorer must not promote coins the setup gates will reject.

    Run #754 selected the biggest movers in the pool (+52%, +22%, +49% ATR),
    every one of them was rejected by the momentum/volatility gates, and the
    scheduled slot published nothing. Selection has to agree with the gates.
    """

    def _pool(self):
        return [
            {"coin": "WILD", "change": 52.0, "volume": 9e7, "price": 1.0,
             "high": 1.4, "low": 0.8, "open": 0.9},
            {"coin": "CALM", "change": 6.0, "volume": 4e7, "price": 1.0,
             "high": 1.05, "low": 0.98, "open": 0.99},
        ]

    def test_chase_filter_drops_coins_that_already_ran(self):
        from bot import main_signal

        cfg = main_signal.load_config()
        ceiling = cfg["trading"]["max_entry_change_percent"]
        with mock.patch.object(main_signal, "get_trending_coins", return_value=self._pool()), \
             mock.patch.object(main_signal, "_read_json_list", return_value=[]), \
             mock.patch.object(main_signal, "get_active_coins", return_value=set()), \
             mock.patch.object(main_signal.trade_state, "in_cooldown", return_value=False):
            selected, _pool, _threshold = main_signal.select_trending_coin(cfg)
        self.assertEqual(selected["coin"], "CALM")
        self.assertLessEqual(selected["change"], ceiling)

    def test_weights_include_tradability_and_still_sum_to_one(self):
        import json
        from pathlib import Path

        weights = json.loads(Path("bot/config.json").read_text())["trending"]["score_weights"]
        self.assertIn("tradability", weights)
        self.assertAlmostEqual(sum(weights.values()), 1.0, places=6)

    def test_tradability_penalises_an_unusable_move(self):
        from bot.signal_generator import score_trending_candidates

        ranked = score_trending_candidates(
            self._pool(), [], max_entry_change_percent=15.0
        )
        parts = {row["coin"]: row["score_parts"] for row in ranked}
        self.assertEqual(parts["WILD"]["tradability"], 0.0)
        self.assertEqual(parts["CALM"]["tradability"], 1.0)
