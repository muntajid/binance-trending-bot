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
    def test_config_ships_the_fitted_window(self):
        thresholds = sg._trading_quality_settings()
        self.assertEqual(thresholds["min_tp1_atr_fraction"], 0.3)
        self.assertEqual(thresholds["max_tp1_atr_fraction"], 0.5)
        self.assertEqual(thresholds["min_stop_atr_fraction"], 0.65)
        self.assertEqual(thresholds["max_entry_change_percent"], 15.0)
        self.assertEqual(thresholds["max_tp1_percent"], 0.012)
        self.assertEqual(thresholds["min_adx"], 20.0)

    def test_non_config_defaults_match_the_ledger_fit(self):
        # A deployment with no config.json at all must not fall back to the
        # old 1:1 swing rules.
        thresholds = sg._trading_quality_settings({})
        self.assertLess(thresholds["min_tp1_atr_fraction"], 0.5)
        self.assertLess(thresholds["min_rr_tp1"], 1.0)
        self.assertEqual(thresholds["min_stop_atr_fraction"], 0.65)

    def test_widest_allowed_target_is_used_and_round_trips_the_gates(self):
        for price, atr in ((100.0, 2.0), (0.0589, 0.0012), (118_000.0, 900.0)):
            for direction in ("LONG", "SHORT"):
                with self.subTest(price=price, direction=direction):
                    tp1, tp2, sl = sg._derive_levels(
                        direction, price, {"indicators_1h": {"atr": atr}}
                    )
                    risk = abs(price - sl)
                    self.assertGreater(risk, 0)
                    self.assertLessEqual(abs(tp1 - price) / atr, 0.5 + 1e-6)
                    self.assertGreaterEqual(abs(tp1 - price) / atr, 0.29)
                    self.assertGreaterEqual(risk / atr, 0.65 - 1e-6)
                    self.assertGreaterEqual(abs(tp2 - price) / risk, 1.1 - 1e-6)

    def test_percent_cap_relaxes_only_when_it_would_be_unsatisfiable(self):
        thresholds = sg._trading_quality_settings()
        # A normal altcoin: one ATR is small, so the 1.2% cap is real.
        self.assertAlmostEqual(sg._effective_tp1_percent_cap(100.0, 2.0, thresholds), 0.012)
        # A sub-cent token: one ATR is several percent, so the cap would make
        # the ATR window impossible; it must be dropped instead.
        tiny = sg._effective_tp1_percent_cap(0.00000036, 0.00000002, thresholds)
        self.assertEqual(tiny, float("inf"))

    def test_chasing_is_rejected_before_any_repair(self):
        with self.assertRaisesRegex(sg.SignalQualityError, "entry momentum"):
            _normalize(change=15.01)
        # Exactly on the boundary is allowed.
        self.assertTrue(_normalize(change=15.0)["tp1"])

    def test_far_target_and_tight_stop_both_fail_the_gates(self):
        research = _research()
        thresholds = sg._trading_quality_settings()
        far = sg._level_quality_failures(100.0, 104.0, 108.0, 98.6, research, thresholds)
        self.assertTrue(any("ATR >" in failure for failure in far), far)
        tight = sg._level_quality_failures(100.0, 100.6, 102.0, 99.6, research, thresholds)
        self.assertTrue(any("stop distance" in failure for failure in tight), tight)
        # The shipped shape passes cleanly.
        self.assertEqual(
            sg._level_quality_failures(100.0, 101.0, 101.8, 98.57, research, thresholds), []
        )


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
    def _trade(self, *, status, tp1_hit=False, tp1_atr=0.4, stop_atr=0.8, change=8.0):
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
        shipped_key = next(key for key in report["gates"] if key.startswith("shipped gates"))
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
