"""Offline tests for the Binance Square attention feed (bot/square_trending.py)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from bot import square_trending as st
from bot.signal_generator import (
    DEFAULT_TOPIC_WEIGHTS,
    _resolved_topic_weights,
    score_trending_candidates,
)


def _tradable(*symbols: str) -> set[str]:
    return set(symbols)


class ExtractMentionsTests(unittest.TestCase):
    def test_cashtag_counts_double_a_bare_symbol(self):
        tradable = _tradable("PUMP", "SOL")
        found = st.extract_coin_mentions("$PUMP is next, pump is not a ticker here", tradable)
        self.assertEqual(found.get("PUMP"), 2)

    def test_bare_symbol_counts_when_it_is_not_an_ordinary_word(self):
        found = st.extract_coin_mentions("SOL looks strong today", _tradable("SOL"))
        self.assertEqual(found.get("SOL"), 1)

    def test_ambiguous_words_need_the_cashtag(self):
        tradable = _tradable("SHELL", "THE", "ONE", "AT", "AI")
        prose = st.extract_coin_mentions("THE market is ONE step away AT the shell", tradable)
        self.assertEqual(prose, {})
        tagged = st.extract_coin_mentions("$SHELL $ONE", tradable)
        self.assertEqual(tagged.get("SHELL"), 2)
        self.assertEqual(tagged.get("ONE"), 2)

    def test_symbols_outside_the_tradable_set_are_ignored(self):
        found = st.extract_coin_mentions("$PUMP and $NOTLISTED", _tradable("PUMP"))
        self.assertEqual(found, {"PUMP": 2})

    def test_two_letter_tokens_never_count(self):
        self.assertEqual(st.extract_coin_mentions("AT IN ON", _tradable("AT", "IN", "ON")), {})


class SummarizeTests(unittest.TestCase):
    def test_views_and_likes_are_aggregated_per_coin(self):
        articles = [
            {"title": "$PUMP to the moon", "viewCount": 1000, "likeCount": 10},
            # PUMP is also an ordinary word, so the second post must cashtag it.
            {"title": "$PUMP again", "viewCount": 500, "likeCount": 0},
            {"title": "nothing relevant", "viewCount": 9999},
        ]
        coins = st.summarize_attention(articles, [], tradable=_tradable("PUMP"))
        self.assertEqual(coins["PUMP"]["views"], 1500)
        self.assertEqual(coins["PUMP"]["likes"], 10)
        self.assertEqual(coins["PUMP"]["posts"], 2)
        # Engagement is weighted above raw views so a passive viral post is not
        # automatically the strongest attention signal.
        self.assertEqual(coins["PUMP"]["attention"], 1500 + 25 * 10)

    def test_hashtag_hot_list_contributes(self):
        tags = [{"hashtagName": "SOL", "viewCount": 50000, "likeCount": 700}]
        coins = st.summarize_attention([], tags, tradable=_tradable("SOL"))
        self.assertEqual(coins["SOL"]["views"], 50000)

    def test_unknown_envelope_shape_is_walked(self):
        payload = {"code": "000000", "data": {"list": [{"title": "$SOL", "viewCount": 5}]}}
        items = st._walk_items(payload)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "$SOL")


class LabelTests(unittest.TestCase):
    def test_normalises_against_the_best_attended_coin(self):
        candidates = [{"coin": "AAA"}, {"coin": "BBB"}, {"coin": "CCC"}]
        coins = {
            "AAA": {"attention": 50.0, "views": 100.0},
            "BBB": {"attention": 100.0, "views": 400.0},
        }
        labelled = {row["coin"]: row for row in st.label_attention(candidates, coins)}
        self.assertEqual(labelled["BBB"]["square_attention"], 1.0)
        self.assertEqual(labelled["AAA"]["square_attention"], 0.5)
        self.assertEqual(labelled["CCC"]["square_attention"], 0.0)
        self.assertEqual(labelled["BBB"]["square_views"], 400.0)

    def test_empty_feed_leaves_everything_at_zero(self):
        labelled = st.label_attention([{"coin": "AAA"}], {})
        self.assertEqual(labelled[0]["square_attention"], 0.0)


class RankingTests(unittest.TestCase):
    @staticmethod
    def _pool() -> list[dict]:
        # Same momentum/volume; the only difference is Square attention.
        return [
            {"coin": "QUIET", "change": 7.0, "volume": 20_000_000, "price": 1.0,
             "high": 1.05, "low": 0.98, "open": 0.99, "trade_count": 100_000},
            {"coin": "TALKED", "change": 7.0, "volume": 20_000_000, "price": 1.0,
             "high": 1.05, "low": 0.98, "open": 0.99, "trade_count": 100_000},
        ]

    def test_attention_can_promote_a_coin_within_the_same_band(self):
        pool = st.label_attention(
            self._pool(),
            {"TALKED": {"attention": 900.0, "views": 1000.0}},
        )
        ranked = score_trending_candidates(pool, [], max_entry_change_percent=15.0)
        self.assertEqual(ranked[0]["coin"], "TALKED")
        self.assertEqual(ranked[0]["score_parts"]["square_attention"], 1.0)
        self.assertEqual(ranked[1]["score_parts"]["square_attention"], 0.0)

    def test_equal_attention_preserves_the_measured_ordering(self):
        pool = self._pool()
        pool[0]["change"] = 12.0  # QUIET is the bigger (still legal) move
        pool[0]["square_attention"] = 0.5
        pool[1]["square_attention"] = 0.5
        ranked = score_trending_candidates(pool, [], max_entry_change_percent=15.0)
        self.assertEqual(ranked[0]["coin"], "QUIET")


class WeightTests(unittest.TestCase):
    def test_default_weights_sum_to_one(self):
        self.assertAlmostEqual(sum(DEFAULT_TOPIC_WEIGHTS.values()), 1.0, places=6)

    def test_config_weights_sum_to_one_and_include_attention(self):
        config = json.loads(Path("bot/config.json").read_text(encoding="utf-8"))
        weights = config["trending"]["score_weights"]
        self.assertIn("square_attention", weights)
        self.assertAlmostEqual(sum(weights.values()), 1.0, places=6)

    def test_disabling_a_source_renormalises_instead_of_shrinking_the_band(self):
        resolved = _resolved_topic_weights({"square_attention": 0.0})
        self.assertAlmostEqual(sum(resolved.values()), 1.0, places=6)
        self.assertEqual(resolved["square_attention"], 0.0)
        self.assertGreater(resolved["momentum"], DEFAULT_TOPIC_WEIGHTS["momentum"])

    def test_partial_config_still_renormalises(self):
        resolved = _resolved_topic_weights({"momentum": 2.0, "novelty": 1.0})
        self.assertAlmostEqual(sum(resolved.values()), 1.0, places=6)


class LoadAttentionTests(unittest.TestCase):
    def test_fresh_cache_avoids_a_second_fetch(self):
        calls: list[int] = []

        def fetcher(**_kwargs):
            calls.append(1)
            return {
                "fetched_utc": st._utc_now().isoformat(),
                "coins": {"PUMP": {"attention": 10.0, "views": 100.0, "likes": 1.0,
                                   "mentions": 2.0, "posts": 1.0}},
            }

        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "attention.json"
            first = st.load_attention(cache_file=cache, fetcher=fetcher)
            second = st.load_attention(cache_file=cache, fetcher=fetcher)
            forced = st.load_attention(cache_file=cache, fetcher=fetcher, force_refresh=True)

        self.assertEqual(len(calls), 2)  # cached read skipped the second fetch
        self.assertEqual(first, second)
        self.assertIn("PUMP", forced)

    def test_a_failing_feed_degrades_to_an_empty_map(self):
        def fetcher(**_kwargs):
            raise RuntimeError("square is down")

        with tempfile.TemporaryDirectory() as tmp:
            result = st.load_attention(cache_file=Path(tmp) / "none.json", fetcher=fetcher)
        self.assertEqual(result, {})

    def test_a_failing_refresh_reuses_the_stale_cache(self):
        stale = {
            "fetched_utc": "2020-01-01T00:00:00+00:00",
            "coins": {"SOL": {"attention": 5.0, "views": 5.0, "likes": 0.0,
                              "mentions": 1.0, "posts": 1.0}},
        }

        def fetcher(**_kwargs):
            raise RuntimeError("blocked")

        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "attention.json"
            cache.write_text(json.dumps(stale), encoding="utf-8")
            result = st.load_attention(cache_file=cache, fetcher=fetcher)
        self.assertIn("SOL", result)


class CliTests(unittest.TestCase):
    def _run(self, argv, coins):
        import contextlib
        import io
        from unittest import mock

        buffer = io.StringIO()
        with mock.patch.object(st, "load_attention", return_value=coins), \
             contextlib.redirect_stdout(buffer):
            code = st.main(argv)
        return code, buffer.getvalue()

    def test_annotate_emits_one_single_line_notice(self):
        coins = {"PUMP": {"attention": 10.0, "views": 1234.0, "likes": 56.0,
                          "mentions": 2.0, "posts": 1.0}}
        code, out = self._run(["--annotate", "--top", "5"], coins)
        self.assertEqual(code, 0)
        notices = [line for line in out.splitlines() if line.startswith("::notice")]
        self.assertEqual(len(notices), 1)
        self.assertIn("PUMP 1234v/56l", notices[0])

    def test_summary_markdown_is_written(self):
        coins = {"SOL": {"attention": 5.0, "views": 42.0, "likes": 7.0,
                         "mentions": 1.0, "posts": 1.0}}
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "summary.md"
            code, _out = self._run(["--summary-md", str(target)], coins)
            text = target.read_text(encoding="utf-8")
        self.assertEqual(code, 0)
        self.assertIn("Square attention probe", text)
        self.assertIn("| SOL | 42 | 7 | 1 |", text)

    def test_empty_feed_warns_and_still_writes_a_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "summary.md"
            code, out = self._run(["--summary-md", str(target), "--annotate"], {})
            text = target.read_text(encoding="utf-8")
        self.assertEqual(code, 0)
        self.assertIn("::warning::", out)
        self.assertIn("::notice", out)
        self.assertIn("No coin mentions found", text)


class SelectCoinIntegrationTests(unittest.TestCase):
    def test_attention_is_only_used_when_enabled(self):
        from unittest import mock

        from bot import main_signal

        pool = [
            {"coin": "AAA", "change": 6.0, "volume": 10_000_000, "price": 1.0},
            {"coin": "BBB", "change": 9.0, "volume": 10_000_000, "price": 1.0},
        ]
        config = {
            "trending": {
                "score_weights": {"momentum": 0.0, "square_attention": 1.0},
                "square_attention": {"enabled": True, "cache_minutes": 30},
            },
            "duplicate_filter_hours": 24,
            "trading": {"max_entry_change_percent": 15.0},
        }
        with mock.patch.object(main_signal, "get_trending_coins", return_value=pool), \
             mock.patch.object(main_signal, "_read_json_list", return_value=[]), \
             mock.patch.object(main_signal, "get_active_coins", return_value=set()), \
             mock.patch.object(main_signal.trade_state, "in_cooldown", return_value=False), \
             mock.patch.object(main_signal, "load_attention",
                               return_value={"AAA": {"attention": 10.0, "views": 99.0}}) as loader:
            selected, _pool, _threshold = main_signal.select_trending_coin(config)

        loader.assert_called_once()
        self.assertEqual(selected["coin"], "AAA")

    def test_disabled_attention_never_calls_the_feed(self):
        from unittest import mock

        from bot import main_signal

        pool = [{"coin": "AAA", "change": 6.0, "volume": 10_000_000, "price": 1.0}]
        config = {
            "trending": {"square_attention": {"enabled": False}},
            "duplicate_filter_hours": 24,
            "trading": {"max_entry_change_percent": 15.0},
        }
        with mock.patch.object(main_signal, "get_trending_coins", return_value=pool), \
             mock.patch.object(main_signal, "_read_json_list", return_value=[]), \
             mock.patch.object(main_signal, "get_active_coins", return_value=set()), \
             mock.patch.object(main_signal.trade_state, "in_cooldown", return_value=False), \
             mock.patch.object(main_signal, "load_attention") as loader:
            selected, _pool, _threshold = main_signal.select_trending_coin(config)

        loader.assert_not_called()
        self.assertEqual(selected["coin"], "AAA")


if __name__ == "__main__":
    unittest.main()
