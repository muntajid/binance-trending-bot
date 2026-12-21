"""Offline win-rate / expectancy analysis over the closed-trade ledger.

This is the tool that produced the current gate values, kept in the repo so
the claim can be re-checked (and re-fitted) as new trades close.

    python -m bot.setup_analysis                 # overall + ATR buckets
    python -m bot.setup_analysis --gates         # simulate the shipped gates
    python -m bot.setup_analysis --json          # machine-readable summary

Two definitions of "win" are reported, because they answer different
questions and it is easy to fool yourself with just one:

``tp1`` win
    TP1 was reached at any point (including before a later stop). This is
    what the bot banks, because the position is closed at TP1.

``tp2`` win
    The trade ran all the way to TP2. Reported for history: it is the old
    headline number and it is much lower.

Expectancy uses partial banking: a configurable share of the position is
assumed taken at TP1 and the remainder carried to TP2 or the stop. With
``--partial 1.0`` the whole position is banked at TP1, which matches the
current exit rule.

Everything here is read-only. No network calls, no state writes.
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Iterable

ROOT_DIR = Path(__file__).resolve().parents[1]
CLOSED_TRADES_FILE = ROOT_DIR / "data" / "closed_trades.json"

BUCKETS: tuple[tuple[float, float, str], ...] = (
    (0.0, 0.5, "TP1 < 0.5 ATR"),
    (0.5, 1.0, "TP1 0.5-1.0 ATR"),
    (1.0, 1.5, "TP1 1.0-1.5 ATR"),
    (1.5, 2.5, "TP1 1.5-2.5 ATR"),
    (2.5, float("inf"), "TP1 > 2.5 ATR"),
)
TP1_PERCENT_BUCKETS: tuple[tuple[float, float, str], ...] = (
    (0.0, 1.0, "TP1 < 1% (scalp)"),
    (1.0, 2.0, "TP1 1-2% (standard)"),
    (2.0, 3.5, "TP1 2-3.5% (standard)"),
    (3.5, float("inf"), "TP1 > 3.5% (swing)"),
)
CHANGE_BUCKETS: tuple[tuple[float, float, str], ...] = (
    (0.0, 10.0, "24h change 5-10%"),
    (10.0, 20.0, "24h change 10-20%"),
    (20.0, 40.0, "24h change 20-40%"),
    (40.0, float("inf"), "24h change 40%+"),
)


def load_closed(path: Path = CLOSED_TRADES_FILE) -> list[dict[str, Any]]:
    """Read the closed-trade ledger; a missing file is an empty ledger."""

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return [item for item in payload if isinstance(item, dict)] if isinstance(payload, list) else []


def _number(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed == parsed and abs(parsed) != float("inf") else None


def tp1_win(trade: dict[str, Any]) -> bool:
    """A trade is a win once TP1 was reached, whatever happened afterwards."""

    return bool(trade.get("tp1_hit")) or str(trade.get("status", "")).upper() in {
        "TP1_HIT",
        "TP2_HIT",
    }


def tp2_win(trade: dict[str, Any]) -> bool:
    return str(trade.get("status", "")).upper() == "TP2_HIT"


def trade_features(trade: dict[str, Any]) -> dict[str, float] | None:
    """Return the ATR-normalised geometry of one trade, or None.

    Trades closed before the ATR snapshot was stored cannot be analysed
    this way; they are counted separately so the sample size is honest.
    """

    entry = _number(trade.get("entry_price"))
    tp1 = _number(trade.get("tp1"))
    tp2 = _number(trade.get("tp2"))
    stop = _number(trade.get("sl"))
    volatility = trade.get("volatility_assessment")
    atr = _number(volatility.get("atr_1h")) if isinstance(volatility, dict) else None
    if not all(value and value > 0 for value in (entry, tp1, tp2, stop)) or not atr:
        return None
    risk = abs(entry - stop)
    if risk <= 0:
        return None
    change = _number(trade.get("change"))
    return {
        "entry": entry,
        "risk": risk,
        "tp1_atr": abs(tp1 - entry) / atr,
        "stop_atr": risk / atr,
        "tp1_pct": abs(tp1 - entry) / entry * 100.0,
        "rr1": abs(tp1 - entry) / risk,
        "rr2": abs(tp2 - entry) / risk,
        "atr_pct": atr / entry * 100.0,
        "change": change if change is not None else 0.0,
        "atr": atr,
    }


def realized_r(trade: dict[str, Any], features: dict[str, float], partial: float = 1.0) -> float:
    """Realised R-multiple with ``partial`` of the position banked at TP1."""

    partial = max(0.0, min(1.0, partial))
    rr1 = features["rr1"]
    rr2 = features["rr2"]
    status = str(trade.get("status", "")).upper()

    if status == "TP2_HIT":
        # tp1_hit tells us whether the split fills were actually exercised.
        return rr1 * partial + rr2 * (1 - partial) if trade.get("tp1_hit") else rr2
    if status == "SL_HIT":
        return rr1 * partial - 1.0 * (1 - partial) if trade.get("tp1_hit") else -1.0
    if tp1_win(trade):
        return rr1 * partial
    return 0.0


def _bucket(value: float, edges: Iterable[tuple[float, float, str]]) -> str:
    for low, high, label in edges:
        if low <= value < high:
            return label
    return "other"


def summarize(rows: list[tuple[dict[str, Any], dict[str, float]]], partial: float = 1.0) -> dict[str, Any]:
    if not rows:
        return {"n": 0, "win_tp1_pct": 0.0, "win_tp2_pct": 0.0, "expectancy_r": 0.0, "total_r": 0.0}
    wins = sum(1 for trade, _ in rows if tp1_win(trade))
    tp2 = sum(1 for trade, _ in rows if tp2_win(trade))
    r_values = [realized_r(trade, features, partial) for trade, features in rows]
    return {
        "n": len(rows),
        "win_tp1_pct": round(wins / len(rows) * 100.0, 1),
        "win_tp2_pct": round(tp2 / len(rows) * 100.0, 1),
        "expectancy_r": round(sum(r_values) / len(rows), 3),
        "total_r": round(sum(r_values), 1),
    }


GATE_PRESETS: dict[str, Callable[[dict[str, float]], bool]] = {
    "old fast target (TP1<=0.5 ATR, <=1.2%, stop>=0.65)": lambda f: (
        f["tp1_atr"] <= 0.5 and f["tp1_pct"] <= 1.2 and f["stop_atr"] >= 0.65
    ),
    "standard target (>=1.2%, RR>=1.1, stop 0.75-2.2 ATR, <=15%, ATR<=4%)": lambda f: (
        f["tp1_pct"] >= 1.2
        and f["rr1"] >= 1.1
        and 0.75 <= f["stop_atr"] <= 2.2
        and f["change"] <= 15.0
        and f["atr_pct"] <= 4.0
    ),
    "standard target without the momentum cap": lambda f: (
        f["tp1_pct"] >= 1.2 and f["rr1"] >= 1.1 and 0.75 <= f["stop_atr"] <= 2.2
    ),
    "wider standard (>=2%, RR>=1.1)": lambda f: (
        f["tp1_pct"] >= 2.0 and f["rr1"] >= 1.1 and f["atr_pct"] <= 4.0
    ),
}


def analyze(closed: list[dict[str, Any]], partial: float = 1.0) -> dict[str, Any]:
    analyzed: list[tuple[dict[str, Any], dict[str, float]]] = []
    skipped = 0
    for trade in closed:
        features = trade_features(trade)
        if features is None:
            skipped += 1
            continue
        analyzed.append((trade, features))

    by_tp1_atr: dict[str, list] = defaultdict(list)
    by_tp1_percent: dict[str, list] = defaultdict(list)
    by_change: dict[str, list] = defaultdict(list)
    by_stop_atr: dict[str, list] = defaultdict(list)
    by_volatility: dict[str, list] = defaultdict(list)
    for row in analyzed:
        by_tp1_atr[_bucket(row[1]["tp1_atr"], BUCKETS)].append(row)
        by_tp1_percent[_bucket(row[1]["tp1_pct"], TP1_PERCENT_BUCKETS)].append(row)
        by_change[_bucket(row[1]["change"], CHANGE_BUCKETS)].append(row)
        by_volatility[
            "ATR < 1.5% of price"
            if row[1]["atr_pct"] < 1.5
            else "ATR 1.5-3%"
            if row[1]["atr_pct"] < 3.0
            else "ATR >= 3%"
        ].append(row)
        by_stop_atr[
            "stop < 0.75 ATR"
            if row[1]["stop_atr"] < 0.75
            else "stop 0.75-2.0 ATR"
            if row[1]["stop_atr"] < 2.0
            else "stop >= 2.0 ATR"
        ].append(row)

    gates = {
        name: summarize([row for row in analyzed if predicate(row[1])], partial)
        for name, predicate in GATE_PRESETS.items()
    }
    return {
        "closed_total": len(closed),
        "analyzed": len(analyzed),
        "skipped_without_atr": skipped,
        "baseline": summarize(analyzed, partial),
        "by_tp1_atr": {
            label: summarize(by_tp1_atr[label], partial)
            for _, _, label in BUCKETS
            if by_tp1_atr.get(label)
        },
        "by_tp1_percent": {
            label: summarize(by_tp1_percent[label], partial)
            for _, _, label in TP1_PERCENT_BUCKETS
            if by_tp1_percent.get(label)
        },
        "by_change": {
            label: summarize(by_change[label], partial)
            for _, _, label in CHANGE_BUCKETS
            if by_change.get(label)
        },
        "by_stop_atr": {
            label: summarize(rows, partial) for label, rows in by_stop_atr.items()
        },
        "by_volatility": {
            label: summarize(rows, partial) for label, rows in by_volatility.items()
        },
        "gates": gates,
        "partial": partial,
    }


def _print_table(title: str, data: dict[str, dict[str, Any]]) -> None:
    print(f"\n### {title}")
    print(f"{'group':<46}{'n':>5}{'TP1 win':>9}{'TP2 win':>9}{'EV (R)':>9}")
    for label, stats in data.items():
        print(
            f"{label:<46}{stats['n']:>5}{stats['win_tp1_pct']:>8.1f}%"
            f"{stats['win_tp2_pct']:>8.1f}%{stats['expectancy_r']:>+9.3f}"
        )


def _median_hold_hours(closed: Iterable[dict[str, Any]]) -> float | None:
    import datetime as _dt

    holds: list[float] = []
    utc = _dt.timezone.utc
    for trade in closed:
        try:
            created = _dt.datetime.fromisoformat(str(trade["created_at"]).replace("Z", "+00:00"))
            closed_at = _dt.datetime.fromisoformat(str(trade["closed_at"]).replace("Z", "+00:00"))
        except (KeyError, TypeError, ValueError):
            continue
        # Legacy records mix naive and aware stamps; normalise both to UTC.
        if created.tzinfo is None:
            created = created.replace(tzinfo=utc)
        if closed_at.tzinfo is None:
            closed_at = closed_at.replace(tzinfo=utc)
        holds.append((closed_at - created).total_seconds() / 3600.0)
    return statistics.median(holds) if holds else None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--partial",
        type=float,
        default=1.0,
        help="share of the position banked at TP1 (1.0 = full exit, the current rule)",
    )
    parser.add_argument("--gates", action="store_true", help="only print the gate comparison")
    parser.add_argument("--json", action="store_true", help="print the summary as JSON")
    args = parser.parse_args()

    closed = load_closed()
    report = analyze(closed, partial=args.partial)

    if args.json:
        print(json.dumps(report, indent=2))
        return

    print(f"Closed trades: {report['closed_total']} | analysed: {report['analyzed']} "
          f"| missing ATR: {report['skipped_without_atr']}")
    median_hold = _median_hold_hours(closed)
    if median_hold is not None:
        print(f"Median hold: {median_hold:.1f}h | banking {args.partial:.0%} at TP1")

    baseline = report["baseline"]
    print(f"\nBaseline: {baseline['win_tp1_pct']}% TP1 win, {baseline['win_tp2_pct']}% TP2 win, "
          f"{baseline['expectancy_r']:+.3f}R per trade")

    if not args.gates:
        _print_table("Win rate by TP1 distance (ATR)", report["by_tp1_atr"])
        _print_table("Win rate by TP1 distance (%)", report["by_tp1_percent"])
        _print_table("Win rate by 24h change at entry", report["by_change"])
        _print_table("Win rate by stop distance (ATR)", report["by_stop_atr"])
        _print_table("Win rate by volatility regime", report["by_volatility"])

    _print_table("Gate comparison", report["gates"])
    print(
        "\nThese are in-sample numbers from one ledger. Small buckets are hints, "
        "not verdicts; re-run after every ~50 closed trades."
    )


if __name__ == "__main__":
    main()
