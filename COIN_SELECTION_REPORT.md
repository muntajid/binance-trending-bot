# Coin Selection Report

Branch: `arena/4a2a357f-binance-trending-bot` (PR #20, https://github.com/muntajid/binance-trending-bot/pull/20)
Date: 2026-12-17
Scope: how the bot chooses the coin for each signal slot, and what changed for Binance Square Trending Topics.

---

## 1. Summary

Each signal slot picks one coin with `select_trending_coin` in `bot/main_signal.py`. The pool is Binance's 24h movers, filtered and scored. Binance Square attention (Trending Topics and trending articles) is used as a ranking signal, and Trending Topic coins can also enter the pool below the normal 5% mover floor.

Before this change, the Square feed produced no coins at all, so the attention signal was effectively off. The change fixes the feed, makes Trending Topics the main attention signal, and lets qualifying Trending Topic coins into the pool. Quality gates are unchanged.

---

## 2. Selection pipeline

Steps run in this order for each slot:

1. **Load Square attention once.** Trending Topics and trending articles are fetched and cached for 30 minutes. If a refresh fails, the last cache is reused. With no cache, every coin gets zero attention.
2. **Build the pool.** Every USDT pair with a 24h move of at least 5% and at least $5M quote volume is kept. Stablecoins, leveraged tokens and `exclude_coins` are removed. The top 60 movers by 24h change are kept.
3. **Admit Trending Topic coins below the floor.** A coin tagged in Trending Topics is added if its absolute 24h move is at least 2% and it clears the $5M volume floor. These coins are appended after the movers, so the top-60 cut never drops them.
4. **Drop blocked coins.**
   - Coins with an open trade.
   - Coins posted in the last 24 hours (`duplicate_filter_hours`).
   - Coins already up more than 15% (chase filter, `trading.max_entry_change_percent`). This runs before scoring and applies to topic coins too.
5. **Score the remaining coins** with the weighted composite in section 3. The highest score is tried first.
6. **Run the quality gates** (direction, risk/reward, ATR and similar). If the coin fails, the next-highest coin is tried.

The production config has no momentum fallback (`min_change_fallbacks` is empty). A quiet market produces no post rather than a weak one.

---

## 3. Scoring

The score is the sum of eight components, each between 0 and 1, multiplied by its weight. Weights are renormalised to 1.0.

| Component | Weight | Formula | Cap or scale |
|---|---|---|---|
| `momentum` | 0.18 | 24h % change ÷ 50 | capped at +50% |
| `volatility` | 0.08 | (24h high − low) ÷ open, in % ÷ 40 | capped at 40% range |
| `liquidity` | 0.06 | 24h quote volume ÷ $100M | capped at $100M |
| `participation` | 0.06 | 24h trade count ÷ 2,000,000 | 0.5 when the trade count is absent |
| `novelty` | 0.06 | days since last posted ÷ 7 | 1.0 if never posted, capped at 1 |
| `tradability` | 0.25 | 1.0 if the move is ≤ 15%, else 0 | binary |
| `square_attention` | 0.06 | article attention, normalised within the fetch | 0 if no data |
| `trending_topic` | 0.25 | Trending Topic strength, normalised within the fetch | 0 if not in Trending Topics |

Weights sum to 1.00.

**Correction to my previous report:** `tradability` is effectively constant in the live path. The chase filter already removes every coin above 15% before scoring, so all scored coins get 1.0. Its 0.25 weight adds the same amount to every coin and does not change the order. The ranking is decided by the other seven components, which carry 0.75 of the weight. The weight is still in the config and its comment still describes it as a selection driver, so the comment and the weight should be updated (see section 8, item 1).

---

## 4. Square Trending Topics (primary attention signal)

Source: the hot-list endpoint behind `binance.com/en/square/trends`.

- Each topic has a rank, a view count and a discussion count. Binance tags each topic with coins, and each tag carries a 24h move.
- For each coin, topic strength = 0.5 × rank score + 0.3 × view score + 0.2 × discussion score. Each score is normalised within the fetch, so the top topic on the list scores highest.
- A coin in more than one topic gets +0.1 per extra topic, up to +0.2 in total.
- Tokenised stocks are excluded: markets `STOCK_*`, tokens with a `stockCode`, and symbols that are not USDT pairs.
- Hashtag text is not parsed for tickers. For example, `#BTCBelow92K` does not become a coin.
- Only the first response is read, which covers the top of the list the page shows. There is no pagination.

---

## 5. Trending articles (secondary attention signal)

Source: the article list (`data.vos`).

- Each coin's attention = views + 25 × likes, normalised to the best-attended coin in the fetch.
- A `$CASHTAG` or a Binance coin tag on the post counts +2.
- A bare word that is also a ticker (for example "one", "at" or "sol") does not count when it appears as ordinary text. Known ambiguous words count only as cashtags.
- Bare words count only when a tradable symbol list is passed. The live call does not pass one, so in practice bare words are ignored.

---

## 6. What was wrong and what changed

**Why coins were missed:**

- Hot-list items use the key `hashtag`, but the code read `hashtagName`.
- The article list is wrapped in `data.vos`, which was not recognised. The whole wrapper was counted as one article with no coins.
- Binance's own coin tags on posts and topics were ignored.
- Attention was checked after the 5% floor. A coin at +2–3% that was trending on Square was dropped before its attention was looked at. BTC and ETH were examples in the 17 Dec sample.

The baseline cache had zero coins, which matches these bugs.

**Changes (PR #20):**

- Trending Topics is the primary attention signal, with the `trending_topic` component at weight 0.25.
- Trending Topic coins with |24h| ≥ 2% and volume ≥ $5M can enter the pool below the 5% floor.
- Stock tokens are excluded.
- The article envelope and key names are fixed.
- A cache without topics is refetched once.
- `bot/config.json` and the README are updated for the new keys.
- The repo report from 17 Dec is included.

Workflows, the schedule and publishing are unchanged.

---

## 7. Testing and verification

- Offline suite: 226 tests pass.
- CI modules: 198 pass.
- 43 new tests in `tests/test_square_attention.py`. 18 of them fail on the pre-change code, so they catch the original bugs.
- **Not verified live.** The sandbox cannot reach Binance, so the feed has only been checked against captured payload shapes.

---

## 8. Risks and open items

1. **Tradability weight is dead weight.** Its 0.25 weight does not change the ranking (section 3). Two options: remove the weight and renormalise, or move the tradability check so it can rank. Fixing this would change the ranking, so it needs a decision.
2. **Bare-word matching changed.** Words like "sol" in articles no longer count in the live path. Only `$CASHTAG` and Binance tags count. The active pool's symbols can be passed in if the old behaviour is wanted.
3. **Topic coins can be posted at 2–5% moves.** Before, the 5% floor kept these out. The downstream gates still apply, but this changes what the bot posts about, so check the first few runs.
4. **Thresholds are untuned.** The 2% topic floor, the 0.25 topic weight and the topic-strength blend are my choices, not fitted to data.
5. **Single hot-list read.** Only the first response is read. If Binance shows more topics than the first page, the rest are ignored.
6. **Watch the logs.** Look for `[Trending Topics]` lines in the next signal runs, or run the Square Trending Probe workflow. It prints the topic table and publishes nothing.

---

## 9. Settings

In `bot/config.json`:

| Key | Value |
|---|---|
| `trending.min_change_percent` | 5 |
| `trending.min_volume_usdt` | 5,000,000 |
| `trending.top_n` | 60 |
| `trending.min_change_fallbacks` | [] (no relaxation) |
| `trending.square_attention.enabled` | true |
| `trending.square_attention.topic_min_abs_change_percent` | 2 |
| `trending.square_attention.cache_minutes` | 30 |
| `trending.score_weights.trending_topic` | 0.25 |
| `trending.score_weights.tradability` | 0.25 |
| `trading.max_entry_change_percent` | 15 |
| `duplicate_filter_hours` | 24 |

---

Connected apps: `google_drive` and `supabase` are off. Turn one on before I use it. I haven't used either.
