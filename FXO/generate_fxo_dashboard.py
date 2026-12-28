#!/usr/bin/env python3
"""FX option dashboard from a table of positions (18 columns, one row per trade and CobDate).

In Jupyter, with the positions in a DataFrame df:

    import sys
    sys.path.append("C:/path/to/PublicFolder/FXO")
    from generate_fxo_dashboard import fxo_dashboard

    fxo_dashboard(df)                                # shows the page under the cell
    fxo_dashboard(df, save_to="fxo_dashboard.html")  # and keeps it as a file

From the command line, with a headerless CSV:

    python generate_fxo_dashboard.py positions.csv

The columns are listed in INPUT_COLUMNS. A DataFrame may have them in any order and may
have more of them; P&L history and WoW need the earlier CobDates in it as well.
"""

from __future__ import annotations

import argparse
import html
import itertools
import json
import math
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen

import pandas as pd

from plot_fx_option_greeks_dashboard import (
    GREEK_INPUT_COLUMNS,
    ms,
    net_trades,
    write_html_dashboard,
)


INPUT_COLUMNS = [
    "CobDate",
    "Underlying",
    "Shore",
    "OptionType",
    "Strike",
    "ExpiryDate",
    "Delta",
    "Gamma",
    "ThetaPortCCY",
    "VegaPortCCY",
    "Notional",
    "NotionalCCY",
    "PnL",
    "PositionName",
    "Portfolio",
    "AssetType",
    "TradeDate",
    "UniqueID",
]
NUMERIC_COLUMNS = [
    "Strike",
    *GREEK_INPUT_COLUMNS.values(),
    "PnL",
]
EXCHANGE_RATE_API_URL = "https://open.er-api.com/v6/latest/USD"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate an HTML FXO dashboard from a headerless 18-column CSV."
    )
    parser.add_argument("input_csv", type=Path, help="Headerless FXO position CSV")
    parser.add_argument(
        "--output",
        type=Path,
        help="Standalone HTML path (default: <input>_dashboard.html)",
    )
    return parser.parse_args()


def fetch_exchange_rate_api_spots(
    pairs: list[str],
) -> tuple[dict[str, dict], dict[str, float], str | None, str | None]:
    try:
        request = Request(
            EXCHANGE_RATE_API_URL,
            headers={"User-Agent": "FXO-Dashboard/1.0"},
        )
        with urlopen(request, timeout=15) as response:
            payload = json.load(response)
        if payload.get("result") != "success":
            raise ValueError(
                f"ExchangeRate-API returned {payload.get('error-type', 'an error')}"
            )
        reference_time = str(payload.get("time_last_update_utc", "")).strip()
        raw_rates = payload.get("rates")
        if not reference_time or not isinstance(raw_rates, dict):
            raise ValueError("ExchangeRate-API response is missing rates or timestamp")
        currency_rates = {}
        for currency, rate in raw_rates.items():
            value = float(rate)
            if value <= 0:
                raise ValueError(
                    f"ExchangeRate-API returned a non-positive rate for {currency}"
                )
            currency_rates[str(currency).upper()] = value
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        return {}, {}, None, f"{type(exc).__name__}: {exc}"

    spots = {}
    for pair in sorted(set(pairs)):
        letters = "".join(character for character in pair.upper() if character.isalpha())
        if len(letters) != 6:
            continue
        base, quote = letters[:3], letters[3:]
        if base not in currency_rates or quote not in currency_rates:
            continue
        spots[pair] = {
            "rate": currency_rates[quote] / currency_rates[base],
            "asOf": reference_time,
            "source": "ExchangeRate-API daily indicative rate",
        }
    return spots, currency_rates, reference_time, None


def format_fx_rate(value: float) -> str:
    digits = 5 if value < 1 else 4 if value < 10 else 3 if value < 100 else 2
    return f"{value:.{digits}f}".rstrip("0").rstrip(".")


def print_spot_rate_log(
    pairs: list[str],
    spots: dict[str, dict],
    reference_date: str | None,
    error: str | None,
) -> None:
    print("ExchangeRate-API indicative rates:")
    if error:
        print(f"  [SPOT-ERROR] ExchangeRate-API fetch failed: {error}")
    for pair in sorted(set(pairs)):
        spot = spots.get(pair)
        if spot is None:
            detail = (
                "rate fetch unavailable"
                if error
                else "exact currency code not published by provider"
            )
            print(f"  [SPOT-MISSING] {pair} | {detail}")
        else:
            print(
                f"  [SPOT] {pair}={format_fx_rate(float(spot['rate']))} | "
                f"updated {reference_date}"
            )


def arrange_columns(positions: pd.DataFrame) -> pd.DataFrame:
    """A copy with exactly INPUT_COLUMNS, found by name, or by position when there are no names."""

    def key(name: object) -> str:
        return "".join(character for character in str(name).lower() if character.isalnum())

    wanted = {key(name): name for name in INPUT_COLUMNS}
    if any(key(name) in wanted for name in positions.index.names if name is not None):
        positions = positions.reset_index()
    found = {key(name): name for name in positions.columns}
    missing = [name for name in INPUT_COLUMNS if key(name) not in found]
    if not missing:
        trades = positions[[found[name] for name in wanted]].copy()
    elif len(positions.columns) == len(INPUT_COLUMNS) and not any(
        key(name) in wanted and wanted[key(name)] != expected
        for name, expected in zip(positions.columns, INPUT_COLUMNS)
    ):
        trades = positions.copy()
        renamed = [
            f"{name} as {expected}"
            for name, expected in zip(positions.columns, INPUT_COLUMNS)
            if isinstance(name, str) and expected in missing
        ]
        if renamed:
            print(f"Columns read by position: {', '.join(renamed)}")
    else:
        raise ValueError(
            f"Missing columns: {', '.join(missing)}. "
            f"The data has {len(positions.columns)}: {', '.join(map(str, positions.columns))}"
        )
    trades.columns = INPUT_COLUMNS
    # Snapshots joined with concat repeat their index; the code below needs it unique.
    return trades.reset_index(drop=True)


def prepare_positions(
    positions: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.Timestamp]:
    """Checked history, the latest snapshot and its CobDate."""
    if positions.empty:
        raise ValueError("There are no positions in the data")
    trades = arrange_columns(positions)

    for column in ("CobDate", "ExpiryDate", "TradeDate"):
        trades[column] = pd.to_datetime(trades[column], errors="raise")
        if trades[column].isna().any():
            raise ValueError(f"{column} contains blank values")

    trades["OptionType"] = trades["OptionType"].astype(str).str.strip().str.title()
    invalid_types = sorted(set(trades["OptionType"]) - {"Call", "Put"})
    if invalid_types:
        raise ValueError(f"OptionType must be Call or Put; found: {invalid_types}")

    for column in NUMERIC_COLUMNS:
        trades[column] = pd.to_numeric(trades[column], errors="raise")
        if trades[column].isna().any():
            raise ValueError(f"{column} contains blank values")
    trades["Notional"] = pd.to_numeric(trades["Notional"], errors="raise")

    trades["UniqueID"] = trades["UniqueID"].astype("string").str.strip()
    if trades["UniqueID"].isna().any() or trades["UniqueID"].eq("").any():
        raise ValueError("UniqueID contains blank values")

    trades["Pair"] = (
        trades["Underlying"]
        .astype(str)
        .str.strip()
        .str.replace(" Curncy", "", regex=False)
    )
    if trades["Pair"].eq("").any():
        raise ValueError("Underlying contains blank values")
    trades["Portfolio"] = (
        trades["Portfolio"].astype("string").fillna("").str.strip()
    )
    trades.loc[trades["Portfolio"].eq(""), "Portfolio"] = "Unassigned"

    duplicate = trades.duplicated(["CobDate", "UniqueID"], keep=False)
    if duplicate.any():
        example = trades.loc[duplicate, ["CobDate", "UniqueID"]].iloc[0]
        raise ValueError(
            "UniqueID must occur once per CobDate; duplicate found for "
            f"{example['UniqueID']} on {example['CobDate']:%Y-%m-%d}"
        )

    pair_counts = trades.groupby("UniqueID")["Pair"].nunique()
    if pair_counts.gt(1).any():
        unique_id = pair_counts[pair_counts.gt(1)].index[0]
        raise ValueError(f"UniqueID {unique_id} appears under multiple currency pairs")

    latest_cob = trades["CobDate"].max()
    current = trades.loc[trades["CobDate"].eq(latest_cob)].copy()
    return trades, current, latest_cob


def build_ytd_pnl_streams(
    trades: pd.DataFrame,
    latest_cob: pd.Timestamp,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    history = trades.loc[trades["CobDate"].dt.year.eq(latest_cob.year)].copy()
    history = history.sort_values(["CobDate", "UniqueID"])

    state: dict[str, tuple[str, str, float]] = {}
    snapshots: list[
        tuple[pd.Timestamp, dict[str, float], dict[str, float]]
    ] = []
    for cob_date, day in history.groupby("CobDate", sort=True):
        for row in day.itertuples():
            state[str(row.UniqueID)] = (
                str(row.Pair),
                str(row.Portfolio),
                float(row.PnL),
            )

        pair_totals: defaultdict[str, float] = defaultdict(float)
        portfolio_totals: defaultdict[str, float] = defaultdict(float)
        for pair, portfolio, pnl in state.values():
            pair_totals[pair] += pnl
            portfolio_totals[portfolio] += pnl
        snapshots.append(
            (pd.Timestamp(cob_date), dict(pair_totals), dict(portfolio_totals))
        )

    if not snapshots:
        raise ValueError(f"No positions found for {latest_cob.year}")

    pairs = sorted(
        {pair for _, pair_totals, _ in snapshots for pair in pair_totals}
    )
    portfolios = sorted(
        {
            portfolio
            for _, _, portfolio_totals in snapshots
            for portfolio in portfolio_totals
        }
    )
    first_pair_totals = snapshots[0][1]
    first_portfolio_totals = snapshots[0][2]
    opening_book = sum(first_pair_totals.values())

    book_rows = []
    pair_rows = []
    portfolio_rows = []
    for cob_date, pair_totals, portfolio_totals in snapshots:
        book_rows.append(
            {
                "CobDate": cob_date,
                "YtdPnL": sum(pair_totals.values()) - opening_book,
            }
        )
        for pair in pairs:
            pair_rows.append(
                {
                    "CobDate": cob_date,
                    "Pair": pair,
                    "YtdPnL": pair_totals.get(pair, 0.0)
                    - first_pair_totals.get(pair, 0.0),
                }
            )
        for portfolio in portfolios:
            portfolio_rows.append(
                {
                    "CobDate": cob_date,
                    "Portfolio": portfolio,
                    "YtdPnL": portfolio_totals.get(portfolio, 0.0)
                    - first_portfolio_totals.get(portfolio, 0.0),
                }
            )

    return (
        pd.DataFrame(book_rows),
        pd.DataFrame(pair_rows),
        pd.DataFrame(portfolio_rows),
    )


def build_wow_summary(
    book_history: pd.DataFrame,
    pair_history: pd.DataFrame,
) -> tuple[pd.Timestamp | None, float, float | None, list[tuple[str, float, float]]]:
    latest_date = pd.Timestamp(book_history["CobDate"].max())
    current_pnl = float(
        book_history.loc[book_history["CobDate"].eq(latest_date), "YtdPnL"].iloc[0]
    )
    comparison_dates = book_history.loc[
        book_history["CobDate"].le(latest_date - pd.Timedelta(days=7)), "CobDate"
    ]
    if comparison_dates.empty:
        return None, current_pnl, None, []

    comparison_date = pd.Timestamp(comparison_dates.max())
    previous_pnl = float(
        book_history.loc[
            book_history["CobDate"].eq(comparison_date), "YtdPnL"
        ].iloc[0]
    )
    wow_change = current_pnl - previous_pnl

    latest_pairs = pair_history.loc[
        pair_history["CobDate"].eq(latest_date)
    ].set_index("Pair")["YtdPnL"]
    previous_pairs = pair_history.loc[
        pair_history["CobDate"].eq(comparison_date)
    ].set_index("Pair")["YtdPnL"]

    contributors = []
    for pair in latest_pairs.index:
        current = float(latest_pairs.loc[pair])
        change = current - float(previous_pairs.loc[pair])
        if change != 0:
            contributors.append((str(pair), current, change))
    contributors.sort(key=lambda item: abs(item[2]), reverse=True)

    contribution_total = sum(item[2] for item in contributors)
    tolerance = max(1e-6, abs(wow_change) * 1e-12)
    if abs(contribution_total - wow_change) > tolerance:
        raise RuntimeError("Currency WoW contributions do not match whole-book WoW")

    return comparison_date, current_pnl, wow_change, contributors


def format_money(value: float, signed: bool = True) -> str:
    sign = "+" if signed and value > 0 else ms.MINUS if value < 0 else ""
    amount = abs(value)
    if amount >= 1_000_000:
        scaled = amount / 1_000_000
        digits = 0 if scaled >= 100 else 1
        return f"{sign}${scaled:,.{digits}f}m"
    if amount >= 1_000:
        scaled = amount / 1_000
        digits = 0 if scaled >= 100 else 1
        return f"{sign}${scaled:,.{digits}f}k"
    return f"{sign}${amount:,.0f}"


def value_class(value: float) -> str:
    """P&L only: blue for a gain, red for a loss. Greeks stay in the text colour."""
    return "good" if value > 0 else "bad" if value < 0 else ""


def day(date: pd.Timestamp, year: bool = False) -> str:
    return f"{date.day} {date:%b %Y}" if year else f"{date.day} {date:%b}"


def choose_date_ticks(dates: list[pd.Timestamp], maximum: int = 6) -> list[pd.Timestamp]:
    if len(dates) <= maximum:
        return dates
    indexes = {
        round(index * (len(dates) - 1) / (maximum - 1))
        for index in range(maximum)
    }
    return [dates[index] for index in sorted(indexes)]


def money_ticks(low: float, high: float, want: int = 5) -> list[tuple[float, str]]:
    """Round axis values between low and high, all written in one unit."""
    raw = (high - low) / want
    power = 10 ** math.floor(math.log10(raw))
    step = next(k * power for k in (1, 2, 2.5, 5, 10) if k * power >= raw * 0.999)
    values = [
        index * step
        for index in range(math.ceil(low / step - 1e-9), math.floor(high / step + 1e-9) + 1)
    ]
    size = max(abs(low), abs(high))
    unit, suffix = (1e6, "m") if size >= 1e6 else (1e3, "k") if size >= 1e3 else (1, "")
    digits = next((d for d in range(3) if abs(step / unit * 10**d - round(step / unit * 10**d)) < 1e-6), 3)
    return [
        (value, "0" if value == 0 else ("" if value > 0 else ms.MINUS) + f"${abs(value) / unit:,.{digits}f}{suffix}")
        for value in values
    ]


def spread_labels(wanted: list[float], gap: float, low: float, high: float) -> list[float]:
    """Move label positions apart until none overlap, keeping their order."""
    order = sorted(range(len(wanted)), key=lambda index: wanted[index])
    placed = [0.0] * len(wanted)
    previous = low - gap
    for index in order:
        previous = placed[index] = max(wanted[index], previous + gap)
    following = high + gap
    for index in reversed(order):
        following = placed[index] = min(placed[index], following - gap)
    return placed


def line_chart_svg(
    series: list[tuple[str, list[tuple[pd.Timestamp, float]]]],
    aria_label: str,
    width: int,
) -> str:
    """The first series is the point (deep blue), the rest is context (grey).

    Each line carries its name and last value at its end; hovering over a line or its
    label highlights it.
    """
    dates = sorted({date for _, points in series for date, _ in points})
    if len(dates) == 1:
        return f'<p class="cap">Only one CobDate ({day(dates[0], True)}), so there is no history yet.</p>'
    several = len(series) > 1
    weight = ' style="stroke-width:1.1"' if len(dates) > 100 else ""

    def short(name: str) -> str:
        return name if len(name) <= 18 else name[:17] + "…"

    ends = [(short(name) if several else "", format_money(points[-1][1])) for name, points in series]
    gap = 15
    top, bottom, left = 10, 24, 54
    right = 14 + max(6.6 * len(name) + (5 if name else 0) + 7.8 * len(value) for name, value in ends)
    height = max(300, top + bottom + gap * len(series))
    end, floor = width - right, height - bottom

    values = [value for _, points in series for _, value in points] + [0.0]
    low, high = min(values), max(values)
    padding = (high - low) * 0.06 or max(abs(low) * 0.2, 1.0)
    low, high = low - padding, high + padding
    span = max((dates[-1] - dates[0]).total_seconds(), 1.0)

    def x_position(date: pd.Timestamp) -> float:
        return left + 4 + (date - dates[0]).total_seconds() / span * (end - left - 8)

    def y_position(value: float) -> float:
        return top + (high - value) / (high - low) * (floor - top)

    parts = [
        f'<svg viewBox="0 0 {width} {height}" style="--w:{width}px;max-width:{width * 1.15:.0f}px" role="img" '
        f'aria-label="{html.escape(aria_label)}">'
    ]
    for value, label in money_ticks(low, high):
        y = y_position(value)
        kind = "zero" if value == 0 else "g"
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{end:.1f}" y2="{y:.1f}" class="{kind}"/>')
        parts.append(f'<text x="{left - 7}" y="{y + 4:.1f}" text-anchor="end">{label}</text>')
    parts.append(f'<line x1="{left}" y1="{top}" x2="{left}" y2="{floor}" class="ax"/>')
    parts.append(f'<line x1="{left}" y1="{floor}" x2="{end:.1f}" y2="{floor}" class="ax"/>')
    ticks = choose_date_ticks(dates, max(2, int((end - left) // 62)))
    for index, date in enumerate(ticks):
        anchor = "middle" if 0 < index < len(ticks) - 1 else "start" if index == 0 else "end"
        parts.append(
            f'<text x="{x_position(date):.1f}" y="{height - 7}" text-anchor="{anchor}">{day(date)}</text>'
        )

    label_y = spread_labels(
        [y_position(points[-1][1]) for _, points in series], gap, top + 4, floor - 2
    )
    lines = []
    for index, (name, points) in enumerate(series):
        spots = [(x_position(date), y_position(value), date, value) for date, value in points]
        path = " ".join(
            f"{'L' if position else 'M'}{x:.1f} {y:.1f}" for position, (x, y, _, _) in enumerate(spots)
        )
        x, y = spots[-1][:2]
        label, amount = ends[index]
        text = f"{html.escape(label)} " if label else ""
        # Wide invisible dots carry the hover text for every date.
        hits = "".join(
            f'<circle cx="{px:.1f}" cy="{py:.1f}" r="7" class="hit" '
            f'data-tip="{html.escape(f"{name}, {day(date, True)}: {format_money(value)}")}"/>'
            for px, py, date, value in spots
        )
        lines.append(
            f'<g class="ln{"" if index else " on"}"><path d="{path}"{weight if index else ""}/>'
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{3 if several else 4}"/>'
            + (
                f'<line x1="{x + 4:.1f}" y1="{y:.1f}" x2="{end + 8:.1f}" y2="{label_y[index]:.1f}"/>'
                if abs(label_y[index] - y) > 2
                else ""
            )
            + f'<text x="{end + 11:.1f}" y="{label_y[index] + 4:.1f}">{text}<tspan>{amount}</tspan></text>'
            f"{hits}</g>"
        )
    parts.extend(reversed(lines))  # the blue line is drawn last, on top
    parts.append("</svg>")
    return "\n".join(parts)


def infer_leg_side(row: pd.Series) -> tuple[int, str]:
    """Infer long/short from signed risks without using PositionName."""
    gamma = float(row["Gamma"])
    vega = float(row["VegaPortCCY"])
    delta = float(row["Delta"])
    option_type = str(row["OptionType"])

    if gamma != 0:
        side = 1 if gamma > 0 else -1
        source = "Gamma"
    elif vega != 0:
        side = 1 if vega > 0 else -1
        source = "Vega"
    elif delta != 0:
        side = (1 if delta > 0 else -1) * (1 if option_type == "Call" else -1)
        source = "Delta"
    else:
        return 1, "Low"

    expected_delta = side if option_type == "Call" else -side
    delta_consistent = delta == 0 or (1 if delta > 0 else -1) == expected_delta
    vega_consistent = vega == 0 or (1 if vega > 0 else -1) == side
    confidence = (
        "High"
        if source == "Gamma" and delta_consistent and vega_consistent
        else "Medium"
    )
    return side, confidence


def notional_ratio_label(legs: list[dict]) -> str:
    ordered = sorted(legs, key=lambda leg: (leg["strike"], leg["optionType"]))
    notionals = [leg["notional"] for leg in ordered]
    if any(value is None or value <= 0 for value in notionals):
        return "—"
    minimum = min(notionals)
    ratios = [value / minimum for value in notionals]

    def format_ratio(value: float) -> str:
        rounded = round(value)
        if abs(value - rounded) <= 0.05:
            return str(int(rounded))
        return f"{value:.1f}".rstrip("0").rstrip(".")

    return " : ".join(format_ratio(value) for value in ratios)


def notionals_are_equal(legs: list[dict]) -> bool | None:
    values = [leg["notional"] for leg in legs]
    if any(value is None or value <= 0 for value in values):
        return None
    return max(values) / min(values) <= 1.10


def candidate_confidence(legs: list[dict]) -> str:
    sides_are_clear = all(leg["sideConfidence"] == "High" for leg in legs)
    ratios_are_clear = all(
        leg["notional"] is not None and leg["notional"] > 0 for leg in legs
    )
    if sides_are_clear and ratios_are_clear:
        return "High"
    return "Medium"


def classify_leg_combination(indices: tuple[int, ...], legs: list[dict]) -> dict | None:
    selected = [legs[index] for index in indices]
    ordered = sorted(selected, key=lambda leg: leg["strike"])
    option_types = [leg["optionType"] for leg in ordered]
    sides = [leg["side"] for leg in ordered]

    if len(selected) == 2:
        first, second = ordered
        if first["strike"] == second["strike"]:
            return None
        if first["optionType"] == second["optionType"] and first["side"] != second["side"]:
            equal = notionals_are_equal(selected)
            ratio = equal is False
            option_type = first["optionType"]
            if option_type == "Call":
                direction = "Long" if first["side"] == 1 else "Short"
            else:
                direction = "Long" if second["side"] == 1 else "Short"
            kind = f"{'Ratio ' if ratio else ''}{option_type} Spread"
            return {
                "indices": indices,
                "type": kind,
                "direction": direction,
                "score": 44 if not ratio else 42,
                "confidence": candidate_confidence(selected),
            }

        if set(option_types) == {"Call", "Put"} and first["side"] != second["side"]:
            call = next(leg for leg in selected if leg["optionType"] == "Call")
            put = next(leg for leg in selected if leg["optionType"] == "Put")
            direction = "Long" if call["side"] == 1 and put["side"] == -1 else "Short"
            return {
                "indices": indices,
                "type": "Risk Reversal",
                "direction": direction,
                "score": 43,
                "confidence": candidate_confidence(selected),
            }
        return None

    if len(selected) == 3:
        if len(set(leg["strike"] for leg in selected)) < 2:
            return None
        if len(set(option_types)) == 1:
            option_type = option_types[0]
            equal = notionals_are_equal(selected)
            if sides in ([1, -1, 1], [-1, 1, -1]):
                values = [leg["notional"] for leg in ordered]
                butterfly_ratio = (
                    all(value is not None and value > 0 for value in values)
                    and abs(values[0] - values[2]) / min(values[0], values[2]) <= 0.10
                    and abs(values[1] / values[0] - 2) <= 0.20
                )
                if butterfly_ratio:
                    return {
                        "indices": indices,
                        "type": f"{option_type} Butterfly",
                        "direction": "Long" if sides[0] == 1 else "Short",
                        "score": 64,
                        "confidence": candidate_confidence(selected),
                    }
            if sides.count(1) in {1, 2} and sides[0] != sides[-1]:
                if option_type == "Call":
                    direction = "Long" if ordered[0]["side"] == 1 else "Short"
                else:
                    direction = "Long" if ordered[-1]["side"] == 1 else "Short"
                return {
                    "indices": indices,
                    "type": f"{option_type} Ladder",
                    "direction": direction,
                    "score": 60 if equal is not None else 57,
                    "confidence": candidate_confidence(selected),
                }
            return None

        counts = {kind: option_types.count(kind) for kind in set(option_types)}
        if sorted(counts.values()) == [1, 2]:
            repeated_type = next(kind for kind, count in counts.items() if count == 2)
            repeated = [leg for leg in selected if leg["optionType"] == repeated_type]
            if repeated[0]["side"] != repeated[1]["side"]:
                singleton = next(
                    leg for leg in selected if leg["optionType"] != repeated_type
                )
                if singleton["optionType"] == "Call":
                    direction = "Long" if singleton["side"] == 1 else "Short"
                else:
                    direction = "Long" if singleton["side"] == -1 else "Short"
                return {
                    "indices": indices,
                    "type": "Seagull",
                    "direction": direction,
                    "score": 62,
                    "confidence": candidate_confidence(selected),
                }

    if len(selected) == 4:
        calls = sorted(
            (leg for leg in selected if leg["optionType"] == "Call"),
            key=lambda leg: leg["strike"],
        )
        puts = sorted(
            (leg for leg in selected if leg["optionType"] == "Put"),
            key=lambda leg: leg["strike"],
        )
        if (
            len(calls) == 2
            and len(puts) == 2
            and calls[0]["strike"] != calls[1]["strike"]
            and puts[0]["strike"] != puts[1]["strike"]
            and calls[0]["side"] != calls[1]["side"]
            and puts[0]["side"] != puts[1]["side"]
        ):
            call_direction = "Long" if calls[0]["side"] == 1 else "Short"
            put_direction = "Long" if puts[1]["side"] == 1 else "Short"
            if call_direction != put_direction:
                return {
                    "indices": indices,
                    "type": "Risk Reversal",
                    "direction": call_direction,
                    "score": 96,
                    "confidence": candidate_confidence(selected),
                }
    return None


def build_structure_candidates(legs: list[dict]) -> list[dict]:
    candidates = []
    for size in (2, 3, 4):
        for indices in itertools.combinations(range(len(legs)), size):
            candidate = classify_leg_combination(indices, legs)
            if candidate is not None:
                candidates.append(candidate)
    return candidates


def best_bucket_partition(legs: list[dict]) -> tuple[list[dict | None], bool]:
    if len(legs) > 14:
        return [None for _ in legs], True

    candidates = build_structure_candidates(legs)

    def deterministic_key(
        solution: tuple[tuple[int, tuple[int, ...]], ...],
    ) -> tuple[tuple[str, tuple[str, ...]], ...]:
        parts = []
        for candidate_index, indices in solution:
            label = (
                "Standalone"
                if candidate_index == -1
                else (
                    f"{candidates[candidate_index]['direction']} "
                    f"{candidates[candidate_index]['type']}"
                )
            )
            member_ids = tuple(sorted(legs[index]["uniqueId"] for index in indices))
            parts.append((label, member_ids))
        return tuple(sorted(parts))

    @lru_cache(maxsize=None)
    def solve(
        mask: int,
    ) -> tuple[int, int, tuple[tuple[int, tuple[int, ...]], ...]]:
        if mask == 0:
            return 0, 0, ()
        first = next(index for index in range(len(legs)) if mask & (1 << index))
        remainder_score, remainder_grouped, remainder_solution = solve(
            mask & ~(1 << first)
        )
        options = [
            (
                remainder_score,
                remainder_grouped,
                ((-1, (first,)),) + remainder_solution,
            )
        ]
        for candidate_index, candidate in enumerate(candidates):
            indices = candidate["indices"]
            candidate_mask = sum(1 << index for index in indices)
            if first not in indices or mask & candidate_mask != candidate_mask:
                continue
            score, grouped, solution = solve(mask & ~candidate_mask)
            options.append(
                (
                    score + int(candidate["score"]),
                    grouped + len(indices),
                    ((candidate_index, indices),) + solution,
                )
            )

        def rank(
            option: tuple[int, int, tuple[tuple[int, tuple[int, ...]], ...]],
        ) -> tuple[int, int, tuple[int, ...]]:
            score, grouped, solution = option
            structure_sizes = tuple(
                sorted(
                    (
                        len(indices)
                        for candidate_index, indices in solution
                        if candidate_index != -1
                    ),
                    reverse=True,
                )
            )
            return score, grouped, structure_sizes

        best_rank = max(rank(option) for option in options)
        tied = [option for option in options if rank(option) == best_rank]
        # Equal scores choose maximum coverage, then larger structures, then a
        # stable trade-ID ordering instead of rejecting the entire bucket.
        return min(tied, key=lambda option: deterministic_key(option[2]))

    best_score, _, solution = solve((1 << len(legs)) - 1)
    if best_score == 0 and len(legs) > 1:
        return [None for _ in legs], True

    result = []
    for candidate_index, indices in solution:
        if candidate_index == -1:
            result.append(
                {
                    "indices": indices,
                    "type": f"Vanilla {legs[indices[0]]['optionType']}",
                    "direction": "Long" if legs[indices[0]]["side"] == 1 else "Short",
                    "score": 0,
                    "confidence": (
                        legs[indices[0]]["sideConfidence"]
                        if len(legs) == 1
                        and legs[indices[0]]["notional"] is not None
                        else "Medium"
                    ),
                }
            )
        else:
            result.append(candidates[candidate_index])
    return result, False


def payoff_configuration(legs: list[dict], pair: str) -> tuple[str, str, list[float]]:
    letters = "".join(character for character in pair.upper() if character.isalpha())
    base = letters[:3] if len(letters) == 6 else ""
    quote = letters[3:] if len(letters) == 6 else ""
    actual = bool(base and quote)
    weights = []
    for leg in legs:
        notional = leg["notional"]
        currency = leg["notionalCcy"].upper()
        if notional is None or notional <= 0 or currency not in {base, quote}:
            actual = False
            break
        weights.append(
            notional if currency == base else notional / max(leg["strike"], 1e-12)
        )
    if actual:
        return "Actual", quote, weights

    available = [
        leg["notional"]
        for leg in legs
        if leg["notional"] is not None and leg["notional"] > 0
    ]
    scale = min(available) if available else 1.0
    weights = [
        (leg["notional"] / scale)
        if leg["notional"] is not None and leg["notional"] > 0
        else 1.0
        for leg in legs
    ]
    return "Normalized", "normalized units", weights


def infer_option_structures(trades: pd.DataFrame) -> list[dict]:
    working = trades.copy()
    legs_by_index: dict[int, dict] = {}
    for index, row in working.iterrows():
        side, side_confidence = infer_leg_side(row)
        notional = None if pd.isna(row["Notional"]) else abs(float(row["Notional"]))
        legs_by_index[index] = {
            "rowIndex": int(index),
            "uniqueId": str(row["UniqueID"]),
            "pair": str(row["Pair"]),
            "optionType": str(row["OptionType"]),
            "strike": float(row["Strike"]),
            "side": side,
            "sideLabel": "Long" if side == 1 else "Short",
            "sideConfidence": side_confidence,
            "notional": notional,
            "notionalCcy": str(row["NotionalCCY"]).strip(),
            "delta": float(row["Delta"]),
            "gamma": float(row["Gamma"]),
            "vega": float(row["VegaPortCCY"]),
            "theta": float(row["ThetaPortCCY"]),
            "pnl": float(row["PnL"]),
            "expiry": pd.Timestamp(row["ExpiryDate"]).strftime("%Y-%m-%d"),
            "shore": str(row["Shore"]),
        }

    group_columns = [
        "Pair",
        "ExpiryDate",
        "Shore",
        "NotionalCCY",
    ]
    structures = []
    for _, bucket in working.groupby(group_columns, dropna=False, sort=True):
        bucket_legs = [legs_by_index[index] for index in bucket.index]
        partition, ambiguous = best_bucket_partition(bucket_legs)
        if ambiguous:
            partition = [
                {
                    "indices": (index,),
                    "type": "Unclassified Leg",
                    "direction": "Long" if leg["side"] == 1 else "Short",
                    "score": 0,
                    "confidence": "Ambiguous",
                }
                for index, leg in enumerate(bucket_legs)
            ]

        for candidate in partition:
            selected = [bucket_legs[index] for index in candidate["indices"]]
            selected.sort(key=lambda leg: (leg["strike"], leg["optionType"]))
            mode, payout_currency, weights = payoff_configuration(
                selected, selected[0]["pair"]
            )
            for leg, weight in zip(selected, weights):
                leg["payoffWeight"] = weight
            structures.append(
                {
                    "pair": selected[0]["pair"],
                    "type": candidate["type"],
                    "direction": candidate["direction"],
                    "label": f"{candidate['direction']} {candidate['type']}",
                    "confidence": candidate["confidence"],
                    "expiry": selected[0]["expiry"],
                    "shore": selected[0]["shore"],
                    "strikes": " / ".join(f"{leg['strike']:g}" for leg in selected),
                    "ratio": notional_ratio_label(selected),
                    "pnl": sum(leg["pnl"] for leg in selected),
                    "delta": sum(leg["delta"] for leg in selected),
                    "gamma": sum(leg["gamma"] for leg in selected),
                    "vega": sum(leg["vega"] for leg in selected),
                    "theta": sum(leg["theta"] for leg in selected),
                    "payoffMode": mode,
                    "payoutCurrency": payout_currency,
                    "legs": selected,
                }
            )

    structures.sort(
        key=lambda item: (
            item["pair"],
            item["expiry"],
            item["label"],
            item["strikes"],
        )
    )
    for index, structure in enumerate(structures, start=1):
        structure["id"] = f"S{index:03d}"
    return structures


def combine_structures_by_pair(components: list[dict]) -> list[dict]:
    by_pair: defaultdict[str, list[dict]] = defaultdict(list)
    for component in components:
        by_pair[component["pair"]].append(component)

    combined = []
    confidence_rank = {"High": 0, "Medium": 1, "Low": 2, "Ambiguous": 3}
    for pair in sorted(by_pair):
        pair_components = by_pair[pair]
        if len(pair_components) == 1:
            structure = dict(pair_components[0])
            structure["legs"] = [dict(leg) for leg in pair_components[0]["legs"]]
            structure["componentCount"] = 1
            structure["componentLabels"] = [structure["label"]]
        else:
            label_counts: defaultdict[str, int] = defaultdict(int)
            legs = []
            for component in pair_components:
                label_counts[component["label"]] += 1
                for leg in component["legs"]:
                    copied_leg = dict(leg)
                    copied_leg["componentLabel"] = component["label"]
                    legs.append(copied_leg)
            legs.sort(
                key=lambda leg: (
                    leg["expiry"],
                    leg["optionType"],
                    leg["strike"],
                    leg["uniqueId"],
                )
            )

            component_labels = [
                (f"{count}× {label}" if count > 1 else label)
                for label, count in sorted(label_counts.items())
            ]
            mode, payout_currency, weights = payoff_configuration(legs, pair)
            for leg, weight in zip(legs, weights):
                leg["payoffWeight"] = weight
            confidence = max(
                (component["confidence"] for component in pair_components),
                key=lambda value: confidence_rank.get(value, confidence_rank["Ambiguous"]),
            )
            structure = {
                "pair": pair,
                "type": "Combined Structure",
                "direction": "Combined",
                "label": "Combined: " + " + ".join(component_labels),
                "confidence": confidence,
                "expiry": " / ".join(
                    sorted({component["expiry"] for component in pair_components})
                ),
                "shore": " / ".join(
                    sorted({component["shore"] for component in pair_components})
                ),
                "strikes": " / ".join(
                    f"{leg['optionType'][0]} {leg['strike']:g}" for leg in legs
                ),
                "ratio": notional_ratio_label(legs),
                "pnl": sum(component["pnl"] for component in pair_components),
                "delta": sum(component["delta"] for component in pair_components),
                "gamma": sum(component["gamma"] for component in pair_components),
                "vega": sum(component["vega"] for component in pair_components),
                "theta": sum(component["theta"] for component in pair_components),
                "payoffMode": mode,
                "payoutCurrency": payout_currency,
                "legs": legs,
                "componentCount": len(pair_components),
                "componentLabels": component_labels,
            }
        structure["id"] = f"S{len(combined) + 1:03d}"
        combined.append(structure)
    return combined


def leg_group_key(leg: dict) -> tuple[str, str, str, str]:
    return (
        leg["pair"],
        leg["expiry"],
        leg["shore"],
        leg["notionalCcy"],
    )


def limited_join(items: list[str], limit: int = 6) -> str:
    if len(items) <= limit:
        return "; ".join(items)
    return "; ".join(items[:limit]) + f"; +{len(items) - limit} more"


def candidate_log_label(candidate: dict, legs: list[dict]) -> str:
    member_ids = ",".join(
        legs[index]["uniqueId"] for index in candidate["indices"]
    )
    return f"{candidate['direction']} {candidate['type']} [{member_ids}]"


def pair_rejection_reason(first: dict, second: dict) -> str:
    reasons = []
    if first["side"] == second["side"]:
        reasons.append(f"same inferred side ({first['sideLabel']})")
    if (
        first["optionType"] == second["optionType"]
        and first["strike"] == second["strike"]
    ):
        reasons.append("same option type and strike")
    return " and ".join(reasons) or "not selected in the best full-bucket partition"


def explain_not_grouped_leg(
    leg: dict,
    status: str,
    all_legs: list[dict],
) -> str:
    same_pair = [
        other
        for other in all_legs
        if other["pair"] == leg["pair"] and other["uniqueId"] != leg["uniqueId"]
    ]
    bucket = [other for other in all_legs if leg_group_key(other) == leg_group_key(leg)]
    reasons = []

    if len(bucket) > 14:
        reasons.append(
            f"classification bucket has {len(bucket)} trades, above the 14-trade limit"
        )
    elif len(bucket) == 1:
        reasons.append("only trade sharing all four grouping fields")
    else:
        candidates = build_structure_candidates(bucket)
        leg_index = next(
            index
            for index, bucket_leg in enumerate(bucket)
            if bucket_leg["uniqueId"] == leg["uniqueId"]
        )
        matching_candidates = [
            candidate for candidate in candidates if leg_index in candidate["indices"]
        ]
        if matching_candidates:
            candidate_labels = sorted(
                {
                    candidate_log_label(candidate, bucket)
                    for candidate in matching_candidates
                }
            )
            reasons.append(
                "valid candidate existed but the highest-ranked full-bucket "
                "partition left this trade standalone; candidate matches: "
                + limited_join(candidate_labels)
            )
        else:
            rejected = [
                f"{other['uniqueId']} ({pair_rejection_reason(leg, other)})"
                for other in bucket
                if other["uniqueId"] != leg["uniqueId"]
            ]
            reasons.append(
                "no supported combination with other trades in the bucket: "
                + limited_join(rejected)
            )

    excluded = []
    for other in same_pair:
        if leg_group_key(other) == leg_group_key(leg):
            continue
        differences = []
        if other["expiry"] != leg["expiry"]:
            differences.append(f"ExpiryDate={other['expiry']}")
        if other["shore"] != leg["shore"]:
            differences.append(f"Shore={other['shore']}")
        if other["notionalCcy"] != leg["notionalCcy"]:
            differences.append(f"NotionalCCY={other['notionalCcy']}")
        excluded.append(f"{other['uniqueId']} ({', '.join(differences)})")
    if excluded:
        reasons.append(
            "same-pair trades excluded by grouping fields: " + limited_join(excluded)
        )
    elif not same_pair:
        reasons.append("no other latest-snapshot trades for this currency pair")

    return "; ".join(reasons)


def print_structure_grouping_log(structures: list[dict]) -> None:
    grouped_trades = 0
    single_trades = 0
    unclassified_trades = 0

    print("Option structure grouping:")
    print(
        "  Status key: GROUPED=multi-leg structure; "
        "SINGLE=standalone vanilla; UNCLASSIFIED=no confident match"
    )
    all_legs = [leg for structure in structures for leg in structure["legs"]]
    for structure in structures:
        legs = structure["legs"]
        member_ids = ",".join(leg["uniqueId"] for leg in legs)
        currencies = ",".join(
            sorted({leg["notionalCcy"] or "(blank)" for leg in legs})
        )
        if structure["type"] == "Unclassified Leg":
            status = "UNCLASSIFIED"
            unclassified_trades += len(legs)
        elif len(legs) == 1:
            status = "SINGLE"
            single_trades += 1
        else:
            status = "GROUPED"
            grouped_trades += len(legs)

        for leg in legs:
            companions = ",".join(
                member["uniqueId"]
                for member in legs
                if member["uniqueId"] != leg["uniqueId"]
            ) or "none"
            print(
                f"  [{status}] ID={leg['uniqueId']} | "
                f"{leg['optionType']} K={leg['strike']:g} | "
                f"Pair={structure['pair']} | Expiry={structure['expiry']} | "
                f"Shore={structure['shore']} | NotionalCCY={currencies} | "
                f"Structure={structure['label']} | "
                f"Members={member_ids} | Companions={companions}"
            )
            if status != "GROUPED":
                print(
                    "    Reason: "
                    + explain_not_grouped_leg(leg, status, all_legs)
                )

    multi_leg_structures = sum(
        len(structure["legs"]) > 1
        and structure["type"] != "Unclassified Leg"
        for structure in structures
    )
    standalone_label = "trade" if single_trades == 1 else "trades"
    print(
        "Structure grouping summary: "
        f"{grouped_trades} grouped trades in {multi_leg_structures} "
        f"multi-leg structures; {single_trades} standalone {standalone_label}; "
        f"{unclassified_trades} unclassified trades"
    )


def build_headline(
    book_history: pd.DataFrame,
    pair_history: pd.DataFrame,
    netted: pd.DataFrame,
    as_of: pd.Timestamp,
) -> dict:
    """The page title states the result; the key numbers follow in one row."""
    comparison_date, current, change, contributors = build_wow_summary(book_history, pair_history)
    colour = {"good": ms.BLUE, "bad": ms.RED, "": ms.INK}
    stats = [(f"YTD P&amp;L {format_money(current)}", colour[value_class(current)])]
    if change is None:
        title = f"Book YTD P&L {format_money(current)}"
        stats.append(("WoW n/a <small>no earlier CobDate</small>", ms.MUTED))
    else:
        since = day(comparison_date)
        if change == 0:
            title = f"Book flat since {since}, YTD P&L {format_money(current)}"
        else:
            leader = max((item for item in contributors if item[2] * change > 0), key=lambda item: abs(item[2]))
            title = (
                f"Book {'up' if change > 0 else 'down'} {format_money(abs(change), signed=False)} since {since}, "
                f"led by {leader[0]} ({format_money(leader[2])})"
            )
        stats.append((f"WoW {format_money(change)} <small>vs {since}</small>", colour[value_class(change)]))
    for greek in ("Delta", "Gamma", "Vega", "Theta"):
        stats.append((f"{greek} {format_money(float(netted[f'Net{greek}'].sum()))}", ms.INK))
    start = pd.Timestamp(book_history["CobDate"].min())
    return {
        "title": title,
        "subtitle": f"FX options | YTD P&L from {day(start, True)}, payoffs and net Greeks by pair, USD | "
        f"as of {day(as_of, True)}",
        "stats": stats,
    }


def add_to_page(output: Path, css: str, section: str, notes: str, script: str = "") -> None:
    """Append one section to the page, with its style, its notes at the bottom and its script."""
    document = output.read_text(encoding="utf-8")
    for hook, text in (
        ("</style>", css + "</style>"),
        ("<!--SECTIONS-->", section + "\n<!--SECTIONS-->"),
        ("<!--NOTES-->", notes + "\n<!--NOTES-->"),
        ("</body>", script + "</body>"),
    ):
        if hook not in document:
            raise RuntimeError(f"Could not locate the page hook {hook}")
        document = document.replace(hook, text, 1)
    output.write_text(document, encoding="utf-8")


def inject_structure_analysis(
    output: Path,
    trades: pd.DataFrame,
    spot_rates: dict[str, dict] | None = None,
    usd_rates: dict[str, float] | None = None,
    rate_as_of: str | None = None,
) -> list[dict]:
    components = infer_option_structures(trades)
    structures = combine_structures_by_pair(components)
    spot_rates = spot_rates or {}
    usd_rates = {
        str(currency).upper(): float(rate)
        for currency, rate in (usd_rates or {}).items()
    }
    for structure in structures:
        spot = spot_rates.get(structure["pair"])
        structure["spotRate"] = None if spot is None else float(spot["rate"])
        structure["spotAsOf"] = None if spot is None else str(spot["asOf"])
        structure["spotSource"] = None if spot is None else str(spot["source"])
        letters = "".join(
            character
            for character in structure["pair"].upper()
            if character.isalpha()
        )
        base = letters[:3] if len(letters) == 6 else ""
        quote = letters[3:] if len(letters) == 6 else ""
        structure["usdPayoffMode"] = None
        structure["usdQuotePerUsd"] = None
        structure["usdConversionAsOf"] = None
        structure["usdConversionSource"] = None
        structure["usdPayoffUnavailableReason"] = None
        if structure["payoffMode"] != "Actual":
            structure["usdPayoffUnavailableReason"] = (
                "valid notionals in the base or quote currency are required"
            )
        elif quote == "USD":
            structure["usdPayoffMode"] = "direct"
        elif base == "USD":
            structure["usdPayoffMode"] = "terminal"
        elif quote in usd_rates:
            structure["usdPayoffMode"] = "spot"
            structure["usdQuotePerUsd"] = usd_rates[quote]
            structure["usdConversionAsOf"] = rate_as_of
            structure["usdConversionSource"] = (
                "ExchangeRate-API daily indicative rate"
            )
        else:
            structure["usdPayoffUnavailableReason"] = (
                f"a {quote or 'quote-currency'} per USD conversion rate is unavailable"
            )

    def money_cells(item: dict) -> str:
        kind = f" {value_class(item['pnl'])}" if value_class(item["pnl"]) else ""
        return f'<td class="num{kind}">{format_money(item["pnl"])}</td>' + "".join(
            f'<td class="num">{format_money(item[greek])}</td>'
            for greek in ("delta", "gamma", "vega", "theta")
        )

    def notional_text(leg: dict) -> str:
        if leg["notional"] is None:
            return "N/A"
        return f"{leg['notional']:,.0f} {html.escape(leg['notionalCcy'])}"

    def list_cell(text: str, separator: str, summary=None) -> str:
        """A list wraps between its items; more than four become a summary, with the list in the hover text."""
        items = text.split(separator)
        if len(items) > 4 and summary:
            full = html.escape("\n".join(items))
            return f'<td class="many" data-tip="{full}">' + " ".join(
                f"<span>{html.escape(part)}</span>" for part in summary(items)
            ) + "</td>"
        return '<td class="many">' + separator.join(f"<span>{html.escape(item)}</span>" for item in items) + "</td>"

    def strike_range(legs: list[dict]) -> list[str]:
        strikes = [leg["strike"] for leg in legs]
        return [f"{len(strikes)} strikes,", f"{min(strikes):g} to {max(strikes):g}"]

    rows = []
    for structure in structures:
        leg_rows = "".join(
            "<tr>"
            f"<td>{html.escape(leg.get('componentLabel', structure['label']))}</td>"
            f"<td>{html.escape(leg['uniqueId'])}</td>"
            f"<td>{html.escape(leg['sideLabel'])} {html.escape(leg['optionType'])}</td>"
            f'<td class="num">{leg["strike"]:g}</td>'
            f'<td class="num">{notional_text(leg)}</td>'
            f"<td>{html.escape(leg['expiry'])}</td>"
            f"<td>{html.escape(leg['shore'])}</td>"
            f"{money_cells(leg)}</tr>"
            for leg in structure["legs"]
        )
        rows.append(
            f'<tr class="structure-row" data-structure-id="{structure["id"]}" '
            'tabindex="0" role="button" aria-expanded="false">'
            f'<td>{html.escape(structure["label"])}</td>'
            f'<td>{html.escape(structure["pair"])}</td>'
            f"{list_cell(structure['expiry'], ' / ', lambda items: [f'{len(items)} dates,', items[0], f'to {items[-1]}'])}"
            f"{list_cell(structure['strikes'], ' / ', lambda items: strike_range(structure['legs']))}"
            f"{list_cell(structure['ratio'].replace(' : ', ':'), ':', lambda items: ['see legs'])}"
            f"{money_cells(structure)}"
            f'<td class="conf {structure["confidence"].lower()}">{html.escape(structure["confidence"])}</td>'
            "</tr>"
            f'<tr class="legs" data-structure-detail="{structure["id"]}" hidden>'
            '<td colspan="11"><div class="wrap"><table><thead><tr><th>Component</th><th>Unique ID</th><th>Leg</th>'
            '<th class="num">Strike</th><th class="num">Notional</th><th>Expiry</th><th>Shore</th>'
            '<th class="num">P&amp;L</th><th class="num">Delta</th><th class="num">Gamma</th>'
            f'<th class="num">Vega</th><th class="num">Theta</th></tr></thead><tbody>{leg_rows}</tbody></table></div></td></tr>'
        )

    if not rows:
        rows.append(
            '<tr><td colspan="11">No current option positions are available for structure inference.</td></tr>'
        )

    css = """
.payoffs{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,1fr);gap:34px 40px;align-items:start;margin-top:12px}
.payoffs>*{min-width:0}
.pick{position:sticky;top:16px}
.payoffs>.wrap>table{font-size:13px}
.payoffs th,.payoffs td{padding-left:6px;padding-right:6px}
.structure-row{cursor:pointer}
.structure-row td:first-child,.many{white-space:normal}
.structure-row td:first-child{min-width:120px}
.many span{white-space:nowrap}
.structure-row.selected,.structure-row.selected:hover{background:var(--wash)}
.structure-row.selected td:first-child{font-weight:700;color:var(--accent)}
.structure-row:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}
.structure-row td:first-child,.payoffs>.wrap>table>thead th:first-child{padding-left:6px}
.legs:hover{background:none}
.legs .wrap{contain:inline-size}
.legs>td{padding:2px 0 14px 18px;white-space:normal;border-bottom-color:var(--axis)}
.legs table{font-size:12px}
.legs th,.legs td{padding-top:5px;padding-bottom:5px}
.legs th{box-shadow:inset 0 -1px 0 var(--grid)}
.conf{color:var(--muted)}.conf.medium{color:var(--ink)}.conf.low{color:var(--ink);font-weight:700}.conf.ambiguous{color:var(--red);font-weight:700}
#payoffChart{max-width:760px}
#payoffChart svg{overflow:hidden}
#payoffChart .k{stroke:var(--plain);stroke-dasharray:4 3}
#payoffChart .spot{stroke:var(--ink);stroke-width:1.5;stroke-dasharray:6 4}
#payoffChart .line{fill:none;stroke:var(--accent);stroke-width:2.4;stroke-linejoin:round}
#payoffChart .st{fill:var(--ink);font-weight:700}
#payoffChart .none{min-height:240px;display:flex;align-items:center;color:var(--muted)}
@media(max-width:1200px){.payoffs{grid-template-columns:minmax(0,1fr)}.pick{position:static}}
"""
    section = f"""
<section class="part">
  <header><h2>Option payoffs by currency pair</h2></header>
  <p class="cap">One combined structure per pair. Click a row for its legs and payoff</p>
  <div class="payoffs">
    <div class="wrap"><table><thead><tr><th>Structure</th><th>Pair</th><th>Expiry</th><th>Strikes</th><th>Ratio</th><th class="num">P&amp;L</th><th class="num">Delta</th><th class="num">Gamma</th><th class="num">Vega</th><th class="num">Theta</th><th>Confidence</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>
    <div class="pick"><h2 id="payoffTitle">Terminal payoff</h2><p class="cap" id="payoffMeta">Select a structure</p><div id="payoffChart"></div></div>
  </div>
</section>"""
    notes = (
        "<p>Structures: components are inferred using pair, expiry, shore, notional currency, option type, signed risks, "
        "strikes and notionals, then consolidated into one payoff per currency pair.</p>"
        "<p>Payoffs: terminal intrinsic payoff before premium, in USD. USD-base pairs are converted at each scenario "
        "terminal rate; cross-currency quote payoffs use the latest indicative quote-currency per USD rate. Current MTM "
        "P&amp;L is shown separately and is not added to the curve. When expiries differ, this is a combined terminal-rate "
        "scenario rather than a same-date expiry payoff. Spot and conversion rates: indicative daily rates by "
        '<a href="https://www.exchangerate-api.com" target="_blank" rel="noopener noreferrer">Exchange Rate API</a>'
        f"{', updated ' + html.escape(rate_as_of) if rate_as_of else ''}.</p>"
    )
    safe_json = json.dumps(structures, ensure_ascii=False).replace("</", "<\\/")
    script = r"""
<script>
const FXO_STRUCTURES=__STRUCTURE_JSON__;
(function(){
  let current=null;
  const $=id=>document.getElementById(id);
  // Round axis values between low and high
  function ticks(low,high,want){
    const raw=(high-low)/want,power=10**Math.floor(Math.log10(raw));
    const step=[1,2,2.5,5,10].map(k=>k*power).find(s=>s>=raw*.999),out=[];
    for(let i=Math.ceil(low/step-1e-9);i<=high/step+1e-9;i+=1)out.push(i*step);
    return {step,out};
  }
  function money(value,step,size){
    if(Math.abs(value)<step/1e6)return "0";
    const [unit,suffix]=size>=1e9?[1e9,"bn"]:size>=1e6?[1e6,"m"]:size>=1e3?[1e3,"k"]:[1,""];
    const digits=[0,1,2].find(d=>Math.abs(step/unit*10**d-Math.round(step/unit*10**d))<1e-6)??3;
    return (value<0?"\u2212":"")+"$"+(Math.abs(value)/unit).toFixed(digits)+suffix;
  }
  function formatRate(value){
    const digits=value<1?5:value<10?4:value<100?3:2;
    return value.toFixed(digits).replace(/0+$/,"").replace(/\.$/,"");
  }
  function dayOf(text){
    const date=new Date(text);
    return isNaN(date)?text:date.toLocaleDateString("en-GB",{day:"numeric",month:"short",year:"numeric",timeZone:"UTC"});
  }
  function renderPayoff(){
    const structure=FXO_STRUCTURES.find(item=>item.id===current),chart=$("payoffChart");
    if(!structure)return;
    const hasSpot=Number.isFinite(structure.spotRate)&&structure.spotRate>0;
    $("payoffTitle").textContent=structure.pair+", "+structure.label;
    if(!structure.usdPayoffMode){
      $("payoffMeta").textContent="Expiry "+structure.expiry.replaceAll(" / ",", ");
      chart.innerHTML='<div class="none"></div>';
      chart.firstChild.textContent="USD payoff unavailable: "+structure.usdPayoffUnavailableReason+".";
      return;
    }
    const conversion=structure.usdPayoffMode==="terminal"?"; "+structure.payoutCurrency+" converted at each terminal rate":
      structure.usdPayoffMode==="spot"?"; converted at "+formatRate(structure.usdQuotePerUsd)+" "+structure.payoutCurrency+" per USD ("+dayOf(structure.usdConversionAsOf)+")":"";
    const expiries=structure.expiry.split(" / ");
    $("payoffMeta").textContent="Payoff in USD, "+(expiries.length>1?expiries.length+" expiries from "+expiries[0]+" to "+expiries[expiries.length-1]:"expiry "+structure.expiry)+conversion+(hasSpot?". Spot as of "+dayOf(structure.spotAsOf):". Spot rate unavailable");
    const strikes=structure.legs.map(leg=>leg.strike),anchors=hasSpot?strikes.concat([structure.spotRate]):strikes;
    const minimum=Math.min(...anchors),maximum=Math.max(...anchors),span=Math.max(maximum-minimum,Math.abs(minimum)*.12,.01);
    const low=Math.max(0,minimum-span*.75),high=maximum+span*.75,points=[];
    for(let index=0;index<=120;index+=1){
      const terminal=low+(high-low)*index/120;let quotePayoff=0;
      structure.legs.forEach(leg=>{
        const intrinsic=leg.optionType==="Call"?Math.max(terminal-leg.strike,0):Math.max(leg.strike-terminal,0);
        quotePayoff+=leg.side*leg.payoffWeight*intrinsic;
      });
      const payoff=structure.usdPayoffMode==="direct"?quotePayoff:structure.usdPayoffMode==="terminal"?(terminal>0?quotePayoff/terminal:null):quotePayoff/structure.usdQuotePerUsd;
      if(Number.isFinite(payoff))points.push([terminal,payoff]);
    }
    const values=points.map(point=>point[1]).concat([0]);let minY=Math.min(...values),maxY=Math.max(...values);
    const pad=Math.max((maxY-minY)*.08,1e-9);minY-=pad;maxY+=pad;
    const width=Math.max(chart.clientWidth,300),left=58,right=10,x=value=>left+(value-low)/(high-low)*(width-left-right);
    // Strike and spot labels share the top; close ones move to the next line
    const marks=Array.from(new Set(strikes)).map(k=>({at:x(k),text:"K "+formatRate(k)}));
    if(hasSpot)marks.push({at:x(structure.spotRate),text:"Spot "+formatRate(structure.spotRate),spot:true});
    marks.sort((a,b)=>a.at-b.at);const lanes=[];
    marks.forEach(mark=>{
      const half=mark.text.length*3.5+4;mark.tx=Math.min(Math.max(mark.at,half),width-half);
      let lane=lanes.findIndex(edge=>edge<=mark.tx-half);if(lane<0)lane=lanes.length;
      lanes[lane]=mark.tx+half;mark.lane=lane;
    });
    const top=8+lanes.length*15,bottom=42,height=top+290+bottom,floor=height-bottom,y=value=>top+(maxY-value)/(maxY-minY)*290;
    const svg=['<svg viewBox="0 0 '+width+' '+height+'" height="'+height+'" role="img" aria-label="Terminal payoff in USD against terminal FX rate">'];
    const vertical=ticks(minY,maxY,6),size=Math.max(Math.abs(minY),Math.abs(maxY));
    vertical.out.forEach(v=>{
      svg.push('<line class="'+(Math.abs(v)<vertical.step/1e6?"zero":"g")+'" x1="'+left+'" y1="'+y(v)+'" x2="'+(width-right)+'" y2="'+y(v)+'"/>');
      svg.push('<text x="'+(left-7)+'" y="'+(y(v)+4)+'" text-anchor="end">'+money(v,vertical.step,size)+'</text>');
    });
    const across=ticks(low,high,Math.max(3,Math.floor((width-left)/85)));
    across.out.forEach(v=>svg.push('<text x="'+x(v)+'" y="'+(floor+17)+'" text-anchor="middle">'+formatRate(v)+'</text>'));
    svg.push('<line class="ax" x1="'+left+'" y1="'+top+'" x2="'+left+'" y2="'+floor+'"/><line class="ax" x1="'+left+'" y1="'+floor+'" x2="'+(width-right)+'" y2="'+floor+'"/>');
    marks.forEach(mark=>{
      const from=12+mark.lane*15;
      svg.push('<line class="'+(mark.spot?"spot":"k")+'" x1="'+mark.at+'" y1="'+(from+4)+'" x2="'+mark.at+'" y2="'+floor+'"/>');
    });
    marks.forEach(mark=>svg.push('<text class="halo'+(mark.spot?" st":"")+'" x="'+mark.tx+'" y="'+(12+mark.lane*15)+'" text-anchor="middle">'+mark.text+'</text>'));
    svg.push('<path class="line" d="'+points.map((point,index)=>(index?"L":"M")+x(point[0]).toFixed(1)+" "+y(point[1]).toFixed(1)).join(" ")+'"/>');
    svg.push('<text x="'+((left+width-right)/2)+'" y="'+(height-6)+'" text-anchor="middle">'+structure.pair+' at expiry</text></svg>');
    chart.innerHTML=svg.join("");
  }
  function selectStructure(row){
    document.querySelectorAll(".structure-row").forEach(item=>{item.classList.toggle("selected",item===row);item.setAttribute("aria-expanded",item===row)});
    document.querySelectorAll(".legs").forEach(item=>{item.hidden=item.dataset.structureDetail!==row.dataset.structureId});
    current=row.dataset.structureId;renderPayoff();
  }
  document.querySelectorAll(".structure-row").forEach(row=>{
    row.addEventListener("click",()=>selectStructure(row));
    row.addEventListener("keydown",event=>{if(event.key==="Enter"||event.key===" "){event.preventDefault();selectStructure(row)}});
  });
  window.addEventListener("resize",renderPayoff);
  const first=document.querySelector(".structure-row");if(first)selectStructure(first);
})();
</script>
""".replace("__STRUCTURE_JSON__", safe_json)
    add_to_page(output, css + "#payoffChart .halo{paint-order:stroke;stroke:#fff;stroke-width:4px}\n", section, notes, script)
    return components


def inject_ytd_pnl(
    output: Path,
    book_history: pd.DataFrame,
    pair_history: pd.DataFrame,
    portfolio_history: pd.DataFrame,
    netted: pd.DataFrame,
) -> None:
    book_points = [
        (pd.Timestamp(row.CobDate), float(row.YtdPnL))
        for row in book_history.itertuples()
    ]
    comparison_date, current_pnl, wow_change, contributors = build_wow_summary(
        book_history, pair_history
    )
    greek_metrics = [
        ("Delta", "NetDelta"),
        ("Gamma", "NetGamma"),
        ("Vega", "NetVega"),
        ("Theta", "NetTheta"),
    ]
    greek_columns = [column for _, column in greek_metrics]
    greeks_by_pair = netted.groupby("Pair")[greek_columns].sum()
    book_greeks = greeks_by_pair.sum()

    latest_date = book_points[-1][0]
    latest_portfolios = portfolio_history.loc[
        portfolio_history["CobDate"].eq(latest_date)
    ].set_index("Portfolio")["YtdPnL"]
    if comparison_date is None:
        previous_portfolios = None
    else:
        previous_portfolios = portfolio_history.loc[
            portfolio_history["CobDate"].eq(comparison_date)
        ].set_index("Portfolio")["YtdPnL"]

    portfolio_performance = []
    for portfolio in latest_portfolios.index:
        current = float(latest_portfolios.loc[portfolio])
        change = (
            None
            if previous_portfolios is None
            else current - float(previous_portfolios.loc[portfolio])
        )
        portfolio_performance.append((str(portfolio), current, change))
    portfolio_performance.sort(
        key=lambda item: abs(item[2] if item[2] is not None else item[1]),
        reverse=True,
    )

    portfolio_current_total = sum(item[1] for item in portfolio_performance)
    current_tolerance = max(1e-6, abs(current_pnl) * 1e-12)
    if abs(portfolio_current_total - current_pnl) > current_tolerance:
        raise RuntimeError("Portfolio current P&L does not match whole-book P&L")
    if wow_change is not None:
        portfolio_wow_total = sum(
            item[2] for item in portfolio_performance if item[2] is not None
        )
        wow_tolerance = max(1e-6, abs(wow_change) * 1e-12)
        if abs(portfolio_wow_total - wow_change) > wow_tolerance:
            raise RuntimeError("Portfolio WoW P&L does not match whole-book WoW")

    def change_cell(change: float | None, column: list[float], bar: bool = True) -> str:
        """A bar from zero with its value at the end; column holds all changes, for the scale."""
        if change is None:
            return "<td>N/A</td>"
        low, high = min([0.0, *column]), max([0.0, *column])
        span = (high - low) or 1.0
        zero, end = -low / span * 100, (change - low) / span * 100 if bar else -low / span * 100
        colour = "var(--red)" if change < 0 else "var(--blue)" if change > 0 else "var(--muted)"
        side = f"right:calc({100 - end:.1f}% + 5px)" if change < 0 else f"left:calc({end:.1f}% + 5px)"
        strip = (
            f'<i style="left:{min(zero, end):.1f}%;width:{abs(end - zero):.1f}%;background:{colour}"></i>'
            if bar
            else ""
        )
        # The labels hang over the ends of the scale, into the margins.
        return (
            f'<td class="chg"><span class="bar{"" if bar else " sum"}" '
            f'style="--z:{zero:.1f}%;margin-left:{66 if low < 0 else 0}px">'
            f'{strip}<s style="{side};color:{colour}">{format_money(change)}</s></span></td>'
        )

    def money_cell(value: float, coloured: bool = True) -> str:
        kind = f" {value_class(value)}" if coloured and value_class(value) else ""
        return f'<td class="num{kind}">{format_money(value)}</td>'

    def greek_cells(pair: str | None = None) -> str:
        if pair is None:
            values = book_greeks
        elif pair in greeks_by_pair.index:
            values = greeks_by_pair.loc[pair]
        else:
            values = None
        return "".join(
            money_cell(0.0 if values is None else float(values[column]), coloured=False)
            for _, column in greek_metrics
        )

    def expiry_cell(pair: str) -> str:
        expiries = sorted(
            {
                pd.Timestamp(value)
                for value in netted.loc[netted["Pair"].eq(pair), "ExpiryDate"]
            }
        )
        dates = [day(date, True) for date in expiries]
        if len(dates) <= 2:
            return f'<td class="exp">{", ".join(f"<span>{date}</span>" for date in dates) or "—"}</td>'
        everything = "\n".join(dates)
        return (
            f'<td class="exp" data-tip="{everything}">'
            f"{len(dates)} dates, <span>{dates[0]}</span> <span>to {dates[-1]}</span></td>"
        )

    if wow_change is None:
        comparison_label = "no CobDate at least a week earlier to compare with"
        contribution_rows = '<tr><td colspan="8">No 1-week comparison date is available.</td></tr>'
        pair_total = portfolio_total = change_cell(None, [])
    else:
        comparison_label = f"WoW against {day(comparison_date, True)}"
        by_pair = [item[2] for item in contributors]
        contribution_rows = "".join(
            f"<tr><td>{html.escape(pair)}</td>{money_cell(current)}{change_cell(change, by_pair)}"
            f"{greek_cells(pair)}{expiry_cell(pair)}</tr>"
            for pair, current, change in contributors
        ) or '<tr><td colspan="8">No currency-pair P&amp;L changes in this window.</td></tr>'
        pair_total = change_cell(wow_change, by_pair, bar=False)
        portfolio_total = change_cell(wow_change, [item[2] for item in portfolio_performance], bar=False)
    portfolio_rows = "".join(
        f"<tr><td>{html.escape(portfolio)}</td>{money_cell(current)}"
        f"{change_cell(change, [item[2] for item in portfolio_performance if item[2] is not None])}</tr>"
        for portfolio, current, change in portfolio_performance
    )

    def history(frame: pd.DataFrame, column: str) -> list[tuple[str, list[tuple[pd.Timestamp, float]]]]:
        """Histories by name, the largest latest P&L first."""
        series = [
            (str(name), [(pd.Timestamp(row.CobDate), float(row.YtdPnL)) for row in rows.itertuples()])
            for name, rows in frame.sort_values("CobDate").groupby(column)
        ]
        return sorted(series, key=lambda item: abs(item[1][-1][1]), reverse=True)

    pair_series = history(pair_history, "Pair")
    portfolio_series = history(portfolio_history, "Portfolio")
    book_svg = line_chart_svg([("Whole book", book_points)], "Whole-book YTD P&L history", 390)
    pair_svg = line_chart_svg(pair_series, "YTD P&L history by currency pair", 465)
    portfolio_svg = line_chart_svg(portfolio_series, "YTD P&L history by portfolio", 465)

    css = """
.pnl{display:grid;grid-template-columns:minmax(0,1.75fr) minmax(0,1fr);gap:34px 52px}
.lines{display:grid;grid-template-columns:minmax(0,390fr) minmax(0,465fr) minmax(0,465fr);gap:34px 32px;margin-top:40px}
.pnl>*,.lines>*{min-width:0}
.chg{min-width:200px;width:30%}
.pnl tbody td:first-child{white-space:normal}
.exp span{white-space:nowrap}
.bar{position:relative;display:block;height:18px;margin-right:62px}
.bar::before{content:"";position:absolute;left:var(--z);top:-7px;bottom:-7px;border-left:1px solid var(--axis)}
.bar.sum::before{display:none}
.bar i{position:absolute;top:3px;height:12px}
.bar s{position:absolute;top:0;line-height:18px;font-size:13px;font-weight:700;text-decoration:none}
.exp{color:var(--muted);white-space:normal;min-width:100px}
tfoot td{font-weight:700;border-top:1px solid var(--axis);border-bottom:0}
svg .zero{stroke:var(--muted)}
svg .ln path{fill:none;stroke:var(--plain);stroke-width:1.6;stroke-linejoin:round}
svg .ln line{stroke:var(--plain);stroke-width:.8}
svg .ln circle{fill:var(--plain)}
svg .ln tspan{font-size:12.5px;font-weight:700;fill:var(--ink)}
svg .ln .hit{fill:transparent}
svg .ln.on path,svg .ln:hover path{stroke:var(--accent);stroke-width:2.4}
svg .ln.on circle:not(.hit),svg .ln:hover circle:not(.hit){fill:var(--accent)}
svg .ln.on text,svg .ln.on tspan,svg .ln:hover text,svg .ln:hover tspan{fill:var(--accent)}
@media(max-width:1240px){.pnl{grid-template-columns:minmax(0,1fr)}.pnl>div:last-child{max-width:640px}.lines{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:800px){.lines{grid-template-columns:minmax(0,1fr)}}
"""

    def lead(series: list[tuple[str, list[tuple[pd.Timestamp, float]]]]) -> str:
        if len(series[0][1]) == 1:
            return "No history yet"
        return f"{html.escape(series[0][0])} is the largest. Hover over a line to highlight it"

    section = f"""
<section class="pnl">
  <div><h2>P&amp;L by currency pair</h2><p class="cap">Only pairs that changed; {comparison_label}</p>
    <div class="wrap"><table><thead><tr><th>Pair</th><th class="num">YTD P&amp;L</th><th>WoW</th><th class="num">Delta</th><th class="num">Gamma</th><th class="num">Vega</th><th class="num">Theta</th><th>Expiry</th></tr></thead><tbody>{contribution_rows}</tbody><tfoot><tr><td>Whole book</td>{money_cell(current_pnl)}{pair_total}{greek_cells()}<td></td></tr></tfoot></table></div></div>
  <div><h2>P&amp;L by portfolio</h2><p class="cap">All portfolios, largest change first</p>
    <div class="wrap"><table><thead><tr><th>Portfolio</th><th class="num">YTD P&amp;L</th><th>WoW</th></tr></thead><tbody>{portfolio_rows}</tbody><tfoot><tr><td>Whole book</td>{money_cell(current_pnl)}{portfolio_total}</tr></tfoot></table></div></div>
</section>
<section class="lines">
  <div><h2>Whole book, YTD P&amp;L</h2><p class="cap">Since {day(book_points[0][0], True)}</p><div class="chart">{book_svg}</div></div>
  <div><h2>By currency pair, YTD P&amp;L</h2><p class="cap">{lead(pair_series)}</p><div class="chart">{pair_svg}</div></div>
  <div><h2>By portfolio, YTD P&amp;L</h2><p class="cap">{lead(portfolio_series)}</p><div class="chart">{portfolio_svg}</div></div>
</section>"""
    notes = (
        "<p>P&amp;L: rebased to the first available CobDate. The last observed trade P&amp;L is carried forward by "
        "UniqueID after the trade disappears. WoW compares with the latest CobDate at least 7 days earlier. "
        "Blue is a gain, red is a loss.</p>"
    )
    add_to_page(output, css, section, notes)


def build_dashboard(positions: pd.DataFrame, output: Path, log: bool = True) -> None:
    """Write the page to output. log prints the rates used and how the trades were grouped."""
    if output.suffix.lower() != ".html":
        raise ValueError("Output path must use the .html extension")
    history, trades, as_of = prepare_positions(positions)
    netted = net_trades(trades)
    if netted.empty:
        raise ValueError("The latest CobDate contains no trades to plot")

    book_history, pair_history, portfolio_history = build_ytd_pnl_streams(
        history, as_of
    )
    headline = build_headline(book_history, pair_history, netted, as_of)
    write_html_dashboard(trades, netted, output, as_of, **headline)
    inject_ytd_pnl(
        output, book_history, pair_history, portfolio_history, netted
    )
    pairs = sorted(trades["Pair"].astype(str).unique().tolist())
    spot_rates, usd_rates, spot_reference_date, spot_error = (
        fetch_exchange_rate_api_spots(pairs)
    )
    structures = inject_structure_analysis(
        output,
        trades,
        spot_rates,
        usd_rates,
        spot_reference_date,
    )

    if not log:
        if spot_error:
            print(f"No spot rates, so payoffs have no spot line and crosses no USD payoff: {spot_error}")
        return
    print(f"Latest CobDate: {as_of:%Y-%m-%d}")
    print(
        f"YTD P&L range: {book_history['CobDate'].min():%Y-%m-%d} "
        f"to {book_history['CobDate'].max():%Y-%m-%d}"
    )
    print(f"Portfolios: {portfolio_history['Portfolio'].nunique()}")
    print(f"Dashboard HTML: {output.resolve()}")
    print(
        f"{len(trades)} latest-snapshot trades -> "
        f"{len(netted)} bubbles per Greek panel"
    )
    print_spot_rate_log(pairs, spot_rates, spot_reference_date, spot_error)
    print_structure_grouping_log(structures)


def fxo_dashboard(
    df: pd.DataFrame,
    save_to: str | Path | None = None,
    height: int = 900,
    log: bool = False,
) -> None:
    """Show the dashboard for the positions in df under the notebook cell. df is not changed.

    save_to   also keep the page as this .html file (None = do not save)
    height    height of the page in the notebook, in pixels; it scrolls inside
    log       print the spot rates used and how the trades were grouped into structures
    """
    from IPython.display import HTML, display

    with TemporaryDirectory() as folder:
        output = Path(save_to) if save_to else Path(folder) / "fxo_dashboard.html"
        build_dashboard(df, output, log)
        page = output.read_text(encoding="utf-8")
    # A frame of its own keeps the page's style and the notebook's style apart.
    display(
        HTML(
            f'<div><iframe srcdoc="{html.escape(page)}" title="FX options dashboard" '
            f'style="width:100%;height:{int(height)}px;border:0"></iframe></div>'
        )
    )


def main() -> None:
    args = parse_args()
    if not args.input_csv.is_file():
        raise FileNotFoundError(f"CSV file not found: {args.input_csv}")
    output = args.output or args.input_csv.with_name(
        f"{args.input_csv.stem}_dashboard.html"
    )
    build_dashboard(pd.read_csv(args.input_csv, header=None), output)


if __name__ == "__main__":
    main()
