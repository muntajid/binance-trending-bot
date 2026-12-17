"""Offline tests for the Binance Square attention feed (bot/square_trending.py)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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


# ---------------------------------------------------------------------------
# Trending Topics (hot-list) and the article envelope.
#
# The payloads below copy the field names and nesting of Binance's live
# responses (hot-list ``data.data[]`` with ``hashtag`` and ``preview.tokens``;
# article list ``data.vos[]`` with ``tradingPairsV2``). Values come from a
# captured snapshot, so they are illustrative, not live prices.
# ---------------------------------------------------------------------------

def _token(code: str, market: str, change: str, *, bridge: str = "USDT", stock_code: str = "") -> dict:
    symbol = f"{code}USDT" if bridge == "USDT" else code
    return {
        "market": "SPOT",
        "bridge": bridge,
        "code": code,
        "symbol": symbol,
        "marketV2": market,
        "priceChange": change,
        "displayCode": code,
        "stockCode": stock_code,
    }


def _topic(name: str, views: int, contents: int, tokens: list[dict]) -> dict:
    return {
        "hashtag": f"#{name}",
        "hashtagNormalized": f"#{name.lower()}",
        "contentCount": contents,
        "viewCount": views,
        "status": 0,
        "title": "",
        "tags": ["HOT"],
        "preview": {"type": "TOKEN", "tokens": tokens},
    }


HOT_LIST = {
    "code": "000000",
    "data": {
        "data": [
            _topic("WhenWillBitcoinBuyersReturn", 496_129, 4_252,
                   [_token("BTC", "SPOT", "2.63")]),
            _topic("AnthropicRanks7thGloballyByMarketCap", 137_481, 1_494,
                   [_token("ANT", "FUTURES_UM", "2.02")]),
            _topic("MicronQ2GuideAndAIMemoryDemandInFocus", 340_268, 2_813,
                   [_token("MU", "FUTURES_UM", "8.40")]),
            _topic("NDXRebalanceMeetsOptionsExpiry", 1_803, 4,
                   [_token("ANT", "FUTURES_UM", "2.02"),
                    _token("GM", "STOCK_US", "0.01", bridge="USD", stock_code="GM")]),
            _topic("ECBAndBOJRateOutlook", 535_399, 3_263,
                   [_token("BTC", "SPOT", "2.63")]),
            _topic("NvidiaStockHalvesWithin50TradingDays", 69_301, 662,
                   [_token("NVDA", "FUTURES_UM", "6.84"),
                    _token("NVDA.US", "STOCK_US", "5.10", bridge="USD", stock_code="NVDA"),
                    _token("NVDAB", "SPOT", "6.70")]),
            _topic("AppleAndMicronSign8.5BUSDMemoryDeal", 7_933, 51,
                   [_token("MU", "FUTURES_UM", "8.36"),
                    _token("AAPL", "FUTURES_UM", "-0.22")]),
        ]
    },
}


def _article(title: str, views: int, likes: int, pairs: list[dict] | None = None) -> dict:
    return {
        "title": None,
        "content": title,
        "viewCount": views,
        "likeCount": likes,
        "tradingPairsV2": pairs or [],
        "tradingPairs": [],
    }


class TopicParsingTests(unittest.TestCase):
    def test_topics_keep_binance_rank_order_and_read_the_hashtag_key(self):
        topics = st.parse_topics(st._walk_items(HOT_LIST))
        self.assertEqual([t["rank"] for t in topics], list(range(1, 8)))
        self.assertEqual(topics[0]["hashtag"], "WhenWillBitcoinBuyersReturn")
        self.assertEqual(topics[0]["views"], 496_129)
        self.assertEqual(topics[0]["content_count"], 4_252)

    def test_a_topic_without_a_readable_name_is_skipped_not_counted(self):
        topics = st.parse_topics([{"hashtag": "", "title": "", "viewCount": 9}])
        self.assertEqual(topics, [])

    def test_coin_tags_are_crypto_usdt_markets_only(self):
        nvidia = st.parse_topics(st._walk_items(HOT_LIST))[5]
        self.assertEqual(sorted(tag["coin"] for tag in nvidia["coins"]), ["NVDA", "NVDAB"])
        gold = _topic("GoldFlow", 10, 1, [_token("XAU", "STOCK_US", "1.0", bridge="USD", stock_code="XAU")])
        self.assertEqual(st.coin_tags(gold), [])

    def test_article_envelope_is_read_and_never_counted_as_one_item(self):
        posts = [_article("$SOL is moving", 10, 1)]
        self.assertEqual(len(st._walk_items({"data": {"vos": posts}})), 1)
        self.assertEqual(st._walk_items({"data": {"unknown": 1}}), [])

    def test_bare_tokens_need_a_known_symbol_but_cashtags_do_not(self):
        self.assertEqual(st.extract_coin_mentions("SOL looks strong", set()), {})
        self.assertEqual(st.extract_coin_mentions("$SOL looks strong", set()), {"SOL": 2})


class TopicSummaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.topics = st.summarize_topics(st.parse_topics(st._walk_items(HOT_LIST)))

    def test_btc_leads_on_rank_views_and_two_topics(self):
        btc = self.topics["BTC"]
        self.assertEqual(btc["topics"], 2)
        self.assertEqual(btc["best_rank"], 1)
        self.assertEqual(btc["hashtags"][0], "#WhenWillBitcoinBuyersReturn")
        self.assertAlmostEqual(btc["topic_attention"], min(1.0, btc["strength"] + 0.1), places=4)

    def test_priority_follows_attention_order(self):
        scores = {coin: row["topic_attention"] for coin, row in self.topics.items()}
        self.assertGreater(scores["BTC"], scores["MU"])
        self.assertGreater(scores["MU"], scores["AAPL"])
        self.assertTrue(all(0.0 <= value <= 1.0 for value in scores.values()))

    def test_stock_tokens_never_appear(self):
        self.assertNotIn("GM", self.topics)
        self.assertNotIn("NVDA.US", self.topics)

    def test_empty_topic_list_yields_no_coins(self):
        self.assertEqual(st.summarize_topics([]), {})


class FetchWithTopicsTests(unittest.TestCase):
    def test_fetch_reads_topics_and_articles_from_their_envelopes(self):
        article_payload = {"data": {"vos": [
            _article("Bullish on $SOL", 1_000, 50),
            _article("ETH and BTC context", 500, 5,
                     pairs=[{"code": "ETH", "symbol": "ETHUSDT", "marketV2": "SPOT",
                             "priceChange": "3.07", "displayCode": "ETH"}]),
        ]}}

        def fake_get_json(url, *, params=None):
            if "article/list" in url:
                return article_payload
            return HOT_LIST

        with mock.patch.object(st, "_get_json", side_effect=fake_get_json), \
             mock.patch.object(st.time, "sleep", return_value=None):
            payload = st.fetch_square_attention(tradable={"SOL", "ETH", "BTC", "MU"})

        self.assertEqual(payload["articles_seen"], 2)
        self.assertEqual(payload["topics_seen"], 7)
        self.assertIn("SOL", payload["coins"])
        self.assertIn("ETH", payload["coins"])
        self.assertIn("BTC", payload["topics"])
        self.assertEqual(len(payload["topic_list"]), 7)

    def test_article_explicit_tags_are_intent_like_a_cashtag(self):
        posts = [_article("market update", 100, 0,
                          pairs=[{"code": "ETH", "symbol": "ETHUSDT", "marketV2": "SPOT"}])]
        coins = st.summarize_attention(posts, [], tradable={"ETH"})
        self.assertEqual(coins["ETH"]["views"], 100.0)

    def test_old_cache_without_topics_is_refetched_once(self):
        calls: list[int] = []

        def fetcher(**_kwargs):
            calls.append(1)
            return {
                "fetched_utc": st._utc_now().isoformat(),
                "coins": {},
                "topics": {"BTC": {"topic_attention": 0.9, "hashtags": ["#X"], "best_rank": 1}},
            }

        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "attention.json"
            cache.write_text(json.dumps({
                "fetched_utc": st._utc_now().isoformat(),
                "coins": {"OLD": {"attention": 1.0, "views": 1.0}},
            }), encoding="utf-8")
            topics: dict = {}
            st.load_attention(cache_file=cache, fetcher=fetcher, topics_out=topics)
            again: dict = {}
            st.load_attention(cache_file=cache, fetcher=fetcher, topics_out=again)
        self.assertEqual(len(calls), 1)
        self.assertIn("BTC", topics)
        self.assertIn("BTC", again)

    def test_label_topics_attaches_strength_and_tags(self):
        labelled = st.label_topics(
            [{"coin": "BTC"}, {"coin": "XYZ"}],
            {"BTC": {"topic_attention": 0.8, "hashtags": ["#A", "#B"], "best_rank": 1}},
        )
        self.assertEqual(labelled[0]["topic_attention"], 0.8)
        self.assertEqual(labelled[0]["topic_hashtags"], ["#A", "#B"])
        self.assertEqual(labelled[1]["topic_attention"], 0.0)


class TopicPoolTests(unittest.TestCase):
    """get_trending_coins admits Trending Topic coins below the mover floor."""

    @staticmethod
    def _row(symbol: str, change: float, volume: float = 30_000_000.0) -> dict:
        return {
            "symbol": symbol,
            "priceChangePercent": str(change),
            "quoteVolume": str(volume),
            "lastPrice": "1.0",
            "highPrice": "1.05",
            "lowPrice": "0.98",
            "openPrice": "1.0",
            "count": "1000",
        }

    def _tickers(self) -> list[dict]:
        return [
            self._row("MOVERUSDT", 9.0),
            self._row("TOPICUSDT", 2.5),
            self._row("TOPICNEGUSDT", -3.0),
            self._row("QUIETTOPICUSDT", 0.5),
            self._row("THINTOPICUSDT", 4.0, volume=1_000_000.0),
        ]

    def _run(self, **kwargs):
        from bot import signal_generator as sg

        with mock.patch.object(sg, "get_ticker_24h_all", return_value=self._tickers()):
            return sg.get_trending_coins(exclude_coins=[], **kwargs)

    def test_without_topics_the_result_is_the_mover_list_unchanged(self):
        rows = self._run(top_n=10, min_change=5.0, min_volume=5_000_000)
        self.assertEqual([row["coin"] for row in rows], ["MOVER"])
        self.assertFalse(rows[0]["topic_only"])

    def test_topic_coins_join_above_the_floor_and_only_when_they_clear_both_filters(self):
        rows = self._run(
            top_n=10, min_change=5.0, min_volume=5_000_000,
            topic_coins=["TOPIC", "TOPICNEG", "QUIETTOPIC", "THINTOPIC"],
            topic_min_abs_change=2.0,
        )
        coins = [row["coin"] for row in rows]
        # Topic-only rows follow the movers, largest absolute move first.
        self.assertEqual(coins, ["MOVER", "TOPICNEG", "TOPIC"])
        self.assertTrue(rows[1]["topic_only"])
        self.assertTrue(rows[2]["topic_only"])

    def test_topic_coins_survive_top_n_truncation(self):
        rows = self._run(
            top_n=1, min_change=5.0, min_volume=5_000_000,
            topic_coins=["TOPIC"], topic_min_abs_change=2.0,
        )
        self.assertEqual([row["coin"] for row in rows], ["MOVER", "TOPIC"])


class TopicPriorityTests(unittest.TestCase):
    """The Trending Topic component must out-rank a generic mover of similar gate status."""

    @staticmethod
    def _candidate(coin: str, change: float, topic: float = 0.0) -> dict:
        return {
            "coin": coin,
            "change": change,
            "volume": 40_000_000.0,
            "price": 1.0,
            "high": 1.0 + change / 100,
            "low": 1.0 - change / 200,
            "open": 1.0,
            "trade_count": 500_000,
            "topic_attention": topic,
        }

    def test_a_top_topic_coin_beats_a_bigger_generic_mover(self):
        pool = [
            self._candidate("MOVER", 10.0),
            self._candidate("TOPIC", 2.5, topic=0.9),
        ]
        ranked = score_trending_candidates(pool, [], max_entry_change_percent=15.0)
        self.assertEqual(ranked[0]["coin"], "TOPIC")

    def test_the_priority_comes_from_the_topic_weight_not_the_other_components(self):
        pool = [
            self._candidate("MOVER", 10.0),
            self._candidate("TOPIC", 2.5, topic=0.9),
        ]
        ranked = score_trending_candidates(
            pool, [], max_entry_change_percent=15.0,
            weights={"trending_topic": 0.0},
        )
        self.assertEqual(ranked[0]["coin"], "MOVER")

    def test_default_and_config_weights_include_trending_topic_and_sum_to_one(self):
        config = json.loads(Path("bot/config.json").read_text(encoding="utf-8"))
        weights = config["trending"]["score_weights"]
        self.assertIn("trending_topic", weights)
        self.assertAlmostEqual(sum(weights.values()), 1.0, places=6)
        self.assertAlmostEqual(sum(DEFAULT_TOPIC_WEIGHTS.values()), 1.0, places=6)
        self.assertGreaterEqual(weights["trending_topic"], weights["square_attention"])


class SelectTopicIntegrationTests(unittest.TestCase):
    """End to end through select_trending_coin with the real pool builder."""

    def _select(self, *, enabled: bool, topic_attention: float = 0.9, extra_config: dict | None = None):
        from bot import main_signal
        from bot import signal_generator as sg

        tickers = [
            {"symbol": "MOVERUSDT", "priceChangePercent": "9.0", "quoteVolume": "40000000",
             "lastPrice": "1.0", "highPrice": "1.05", "lowPrice": "0.98", "openPrice": "1.0", "count": "900000"},
            {"symbol": "TOPICUSDT", "priceChangePercent": "2.5", "quoteVolume": "40000000",
             "lastPrice": "1.0", "highPrice": "1.03", "lowPrice": "0.99", "openPrice": "1.0", "count": "900000"},
            {"symbol": "CHASEUSDT", "priceChangePercent": "20.0", "quoteVolume": "40000000",
             "lastPrice": "1.0", "highPrice": "1.2", "lowPrice": "0.99", "openPrice": "1.0", "count": "900000"},
        ]
        topics_payload = {"TOPIC": {"topic_attention": topic_attention, "hashtags": ["#TopicNow"], "best_rank": 1}}
        topics_payload_chase = {"CHASE": {"topic_attention": 1.0, "hashtags": ["#Chase"], "best_rank": 1}}
        topics_payload.update(topics_payload_chase)

        def fake_load_attention(*, max_age_minutes=30.0, topics_out=None, **_kwargs):
            if topics_out is not None:
                topics_out.update(topics_payload)
            return {}

        config = {
            "trending": {
                "min_change_percent": 5,
                "min_volume_usdt": 5_000_000,
                "exclude_coins": [],
                "square_attention": {"enabled": enabled, "topic_min_abs_change_percent": 2.0},
            },
            "duplicate_filter_hours": 24,
            "trading": {"max_entry_change_percent": 15.0},
            **(extra_config or {}),
        }
        with mock.patch.object(sg, "get_ticker_24h_all", return_value=tickers), \
             mock.patch.object(main_signal, "load_attention", side_effect=fake_load_attention), \
             mock.patch.object(main_signal, "_read_json_list", return_value=[]), \
             mock.patch.object(main_signal, "get_active_coins", return_value=set()), \
             mock.patch.object(main_signal.trade_state, "in_cooldown", return_value=False):
            selected, _pool, _threshold = main_signal.select_trending_coin(config)
        return selected

    def test_a_topic_coin_below_the_mover_floor_is_selected_over_a_bigger_mover(self):
        selected = self._select(enabled=True)
        self.assertEqual(selected["coin"], "TOPIC")
        self.assertTrue(selected["topic_only"])

    def test_with_attention_disabled_the_same_market_picks_the_mover(self):
        selected = self._select(enabled=False)
        self.assertEqual(selected["coin"], "MOVER")

    def test_a_coin_that_already_ran_is_still_blocked_even_when_topped(self):
        from bot import main_signal
        from bot import signal_generator as sg

        tickers = [
            {"symbol": "CHASEUSDT", "priceChangePercent": "20.0", "quoteVolume": "40000000",
             "lastPrice": "1.0", "highPrice": "1.2", "lowPrice": "0.99", "openPrice": "1.0", "count": "900000"},
            {"symbol": "MOVERUSDT", "priceChangePercent": "9.0", "quoteVolume": "40000000",
             "lastPrice": "1.0", "highPrice": "1.05", "lowPrice": "0.98", "openPrice": "1.0", "count": "900000"},
        ]

        def fake_load_attention(*, max_age_minutes=30.0, topics_out=None, **_kwargs):
            if topics_out is not None:
                topics_out.update({"CHASE": {"topic_attention": 1.0, "hashtags": ["#Chase"], "best_rank": 1}})
            return {}

        config = {
            "trending": {"min_change_percent": 5, "min_volume_usdt": 5_000_000, "exclude_coins": [],
                         "square_attention": {"enabled": True, "topic_min_abs_change_percent": 2.0}},
            "duplicate_filter_hours": 24,
            "trading": {"max_entry_change_percent": 15.0},
        }
        with mock.patch.object(sg, "get_ticker_24h_all", return_value=tickers), \
             mock.patch.object(main_signal, "load_attention", side_effect=fake_load_attention), \
             mock.patch.object(main_signal, "_read_json_list", return_value=[]), \
             mock.patch.object(main_signal, "get_active_coins", return_value=set()), \
             mock.patch.object(main_signal.trade_state, "in_cooldown", return_value=False):
            selected, _pool, _threshold = main_signal.select_trending_coin(config)
        self.assertEqual(selected["coin"], "MOVER")


if __name__ == "__main__":
    unittest.main()
