#!/usr/bin/env python3
"""Create one FX-option dashboard with four Greek charts and raw trade details."""

from __future__ import annotations

import argparse
import html
import math
import sys
from pathlib import Path

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.lines import Line2D


GREEK_INPUT_COLUMNS = {
    "Delta": "Delta",
    "Gamma": "Gamma",
    "Theta": "ThetaPortCCY",
    "Vega": "VegaPortCCY",
}
REQUIRED_COLUMNS = {
    "Underlying",
    "OptionType",
    "ExpiryDate",
    *GREEK_INPUT_COLUMNS.values(),
}
USD_MILLION = 1_000_000


def load_mystyle():
    """The personal chart style (colours, number format), kept in PublicFolder/VaRDashboard."""
    try:
        import mystyle
    except ImportError:
        sys.path.append(str(Path(__file__).resolve().parents[1] / "VaRDashboard"))
        try:
            import mystyle
        except ImportError:
            raise ImportError("Cannot find mystyle.py, expected in PublicFolder/VaRDashboard") from None
    return mystyle


ms = load_mystyle()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Plot Delta, Gamma, Theta and Vega with the raw trades below."
    )
    parser.add_argument("input_csv", type=Path, help="CSV containing FX-option trades")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("fx_options_greeks_dashboard.png"),
        help="Combined dashboard PNG (default: fx_options_greeks_dashboard.png)",
    )
    parser.add_argument(
        "--html-output",
        type=Path,
        default=None,
        help="Standalone HTML path (default: same name as --output with .html)",
    )
    parser.add_argument(
        "--as-of",
        default=pd.Timestamp.today().strftime("%Y-%m-%d"),
        help="Report date in YYYY-MM-DD format (default: today)",
    )
    return parser.parse_args()


def load_trades(path: Path) -> pd.DataFrame:
    trades = pd.read_csv(path)
    missing = REQUIRED_COLUMNS - set(trades.columns)
    if missing:
        raise ValueError(f"Missing required columns: {', '.join(sorted(missing))}")

    trades = trades.copy()
    trades["ExpiryDate"] = pd.to_datetime(trades["ExpiryDate"], errors="raise")
    trades["OptionType"] = trades["OptionType"].astype(str).str.strip().str.title()
    invalid_types = sorted(set(trades["OptionType"]) - {"Call", "Put"})
    if invalid_types:
        raise ValueError(f"OptionType must be Call or Put; found: {invalid_types}")

    for column in GREEK_INPUT_COLUMNS.values():
        trades[column] = pd.to_numeric(trades[column], errors="raise")
        if trades[column].isna().any():
            raise ValueError(f"{column} contains blank values")

    trades["Pair"] = (
        trades["Underlying"].astype(str).str.strip().str.replace(" Curncy", "", regex=False)
    )
    return trades


def net_trades(trades: pd.DataFrame) -> pd.DataFrame:
    aggregation = {
        f"Net{display_name}": (input_column, "sum")
        for display_name, input_column in GREEK_INPUT_COLUMNS.items()
    }
    aggregation["Positions"] = ("Underlying", "size")
    return (
        trades.groupby(["Pair", "ExpiryDate", "OptionType"], as_index=False)
        .agg(**aggregation)
    )


def common_pair_order(netted: pd.DataFrame) -> list[str]:
    return (
        netted.groupby("Pair")["NetDelta"]
        .sum()
        .sort_values(ascending=True)
        .index.tolist()
    )


def draw_panel(
    ax: plt.Axes,
    netted: pd.DataFrame,
    greek: str,
    pair_order: list[str],
    as_of: pd.Timestamp,
    x_min: pd.Timestamp,
    x_max: pd.Timestamp,
) -> None:
    metric = f"Net{greek}"
    y_lookup = {pair: i for i, pair in enumerate(pair_order)}
    data = netted.assign(Y=netted["Pair"].map(y_lookup))
    max_abs = max(data[metric].abs().max(), 1)
    styles = {
        "Call": ("#2463eb", "C", 0.14),
        "Put": ("#8b58c7", "P", -0.14),
    }

    ax.axvline(as_of, color="#657588", linewidth=0.9, linestyle="--")
    ax.axvspan(
        as_of,
        as_of + pd.Timedelta(days=30),
        color="#f3b65c",
        alpha=0.12,
    )

    for option_type, (color, letter, offset) in styles.items():
        subset = data[data["OptionType"].eq(option_type)]
        for row in subset.itertuples():
            raw_value = getattr(row, metric)
            bubble_size = 100 + 430 * abs(raw_value) / max_abs
            displayed_value = int(round(raw_value / USD_MILLION))
            y = row.Y + offset
            ax.scatter(
                row.ExpiryDate,
                y,
                s=bubble_size,
                marker="o",
                color=color,
                alpha=0.9,
                edgecolor="white",
                linewidth=1.2,
                zorder=3,
            )
            ax.annotate(
                letter,
                (row.ExpiryDate, y),
                ha="center",
                va="center",
                fontsize=8.5,
                weight="bold",
                color="white",
                zorder=4,
            )
            count_text = f"\n{row.Positions} trades netted" if row.Positions > 1 else ""
            ax.annotate(
                f"{displayed_value:+d}m{count_text}",
                (row.ExpiryDate, y),
                xytext=(np.sqrt(bubble_size) / 2 + 8, 0),
                textcoords="offset points",
                ha="left",
                va="center",
                fontsize=9.2,
                weight="bold",
                color="#26384a",
                bbox={
                    "boxstyle": "round,pad=0.15",
                    "facecolor": "white",
                    "edgecolor": "none",
                    "alpha": 0.88,
                },
                arrowprops={
                    "arrowstyle": "-",
                    "color": color,
                    "linewidth": 0.65,
                    "shrinkA": 1,
                    "shrinkB": 4,
                },
                zorder=5,
            )

    totals = data.groupby("Pair")[metric].sum().reindex(pair_order) / USD_MILLION
    for y, total in enumerate(totals):
        rounded_total = int(round(total))
        ax.text(
            1.008,
            y,
            f"Σ {rounded_total:+d}m",
            transform=ax.get_yaxis_transform(),
            ha="left",
            va="center",
            fontsize=10.05,
            weight="bold",
            color="#14866d" if total >= 0 else "#d84b5b",
            clip_on=False,
        )

    ax.set_title(greek, loc="left", fontsize=13, weight="bold", pad=9)
    ax.set_xlim(x_min, x_max)
    ax.set_yticks(range(len(pair_order)), pair_order)
    ax.invert_yaxis()
    ax.xaxis.set_major_locator(mdates.MonthLocator(interval=2))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b\n%Y"))
    ax.grid(axis="x", alpha=0.15)
    ax.grid(axis="y", alpha=0.09)
    ax.tick_params(axis="y", labelsize=7.5, length=0, pad=5)
    ax.tick_params(axis="x", labelsize=7, length=0, pad=5)
    ax.spines[["top", "right", "left", "bottom"]].set_visible(False)


def format_trade_table(trades: pd.DataFrame) -> tuple[list[str], list[list[str]]]:
    preferred = [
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
    columns = [column for column in preferred if column in trades.columns]
    display_names = {
        "ThetaPortCCY": "Theta",
        "VegaPortCCY": "Vega",
    }
    headers = [display_names.get(column, column) for column in columns]
    rows: list[list[str]] = []
    for _, trade in trades[columns].iterrows():
        row: list[str] = []
        for column in columns:
            value = trade[column]
            if column == "Notional" and pd.isna(value):
                row.append("—")
            elif column in {"CobDate", "ExpiryDate", "TradeDate"}:
                row.append(pd.Timestamp(value).strftime("%Y-%m-%d"))
            elif column in GREEK_INPUT_COLUMNS.values() or column in {"Notional", "PnL"}:
                row.append(f"{float(value):,.0f}")
            elif column == "Strike":
                row.append(f"{float(value):,.4f}".rstrip("0").rstrip("."))
            else:
                row.append(str(value))
        rows.append(row)
    return headers, rows


def draw_dashboard(
    trades: pd.DataFrame,
    netted: pd.DataFrame,
    output: Path,
    as_of: pd.Timestamp,
) -> None:
    pair_order = common_pair_order(netted)
    x_min = min(as_of, netted["ExpiryDate"].min()) - pd.Timedelta(days=12)
    x_max = max(as_of + pd.Timedelta(days=30), netted["ExpiryDate"].max()) + pd.Timedelta(days=50)
    table_height = max(3.8, min(20, 0.32 * len(trades) + 1.4))
    figure_height = 11.2 + table_height

    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "figure.facecolor": "#f4f7fb",
            "axes.facecolor": "white",
            "text.color": "#172433",
            "xtick.color": "#526273",
            "ytick.color": "#526273",
        }
    )
    fig = plt.figure(figsize=(22, figure_height))
    grid = fig.add_gridspec(
        3,
        2,
        height_ratios=[5, 5, table_height],
        hspace=0.34,
        wspace=0.40,
    )
    axes = [
        fig.add_subplot(grid[0, 0]),
        fig.add_subplot(grid[0, 1]),
        fig.add_subplot(grid[1, 0]),
        fig.add_subplot(grid[1, 1]),
    ]
    for ax, greek in zip(axes, GREEK_INPUT_COLUMNS):
        draw_panel(ax, netted, greek, pair_order, as_of, x_min, x_max)

    table_ax = fig.add_subplot(grid[2, :])
    table_ax.axis("off")
    table_ax.set_title(
        f"Original trades — {len(trades)} rows (unnetted, raw input amounts)",
        loc="left",
        fontsize=12,
        weight="bold",
        pad=10,
    )
    headers, rows = format_trade_table(trades)
    column_widths = {
        "Underlying": 0.105,
        "Shore": 0.075,
        "OptionType": 0.065,
        "Strike": 0.06,
        "ExpiryDate": 0.085,
        "Delta": 0.09,
        "Gamma": 0.09,
        "Theta": 0.09,
        "Vega": 0.09,
        "Notional": 0.105,
        "NotionalCCY": 0.075,
        "PnL": 0.085,
    }
    widths = [column_widths.get(header, 1 / len(headers)) for header in headers]
    width_total = sum(widths)
    widths = [width / width_total for width in widths]
    table = table_ax.table(
        cellText=rows,
        colLabels=headers,
        cellLoc="left",
        colLoc="left",
        colWidths=widths,
        bbox=[0, 0, 1, 0.96],
    )
    table.auto_set_font_size(False)
    table.set_fontsize(max(5.2, 7.2 - max(0, len(trades) - 20) * 0.035))
    for (row, column), cell in table.get_celld().items():
        cell.set_edgecolor("#e1e7ee")
        cell.set_linewidth(0.45)
        if row == 0:
            cell.set_facecolor("#173151")
            cell.get_text().set_color("white")
            cell.get_text().set_weight("bold")
        else:
            cell.set_facecolor("white" if row % 2 else "#f7f9fc")

    fig.suptitle(
        "FX Options — Netted Greeks by Expiry and Type",
        x=0.045,
        y=0.992,
        ha="left",
        fontsize=23,
        weight="bold",
    )
    fig.text(
        0.045,
        0.974,
        "Bubble label = net Greek in whole USD m  •  Bubble size = absolute net Greek  •  "
        "Σ = total by currency pair  •  Yellow band = expires within 30 calendar days  •  "
        "Pairs ordered by total net Delta, smallest to largest",
        fontsize=9.5,
        color="#687789",
    )
    legend = [
        Line2D([0], [0], marker="o", color="white", label="Call (C)", markerfacecolor="#2463eb", markersize=9),
        Line2D([0], [0], marker="o", color="white", label="Put (P)", markerfacecolor="#8b58c7", markersize=9),
        Line2D([0], [0], color="#657588", linestyle="--", label=f"As of {as_of:%d %b %Y}"),
    ]
    fig.legend(
        handles=legend,
        frameon=False,
        ncol=3,
        loc="upper right",
        bbox_to_anchor=(0.96, 0.989),
    )
    fig.subplots_adjust(top=0.94, bottom=0.025, left=0.055, right=0.90)
    output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output, dpi=170, bbox_inches="tight")
    plt.close(fig)


def month_ticks(start: pd.Timestamp, end: pd.Timestamp, most: int = 6) -> list[tuple[pd.Timestamp, str]]:
    """First-of-month ticks, as many as fit; the year is written once per year."""
    months = pd.date_range(start.normalize().replace(day=1), end, freq="MS")
    months = [month for month in months if month >= start]
    for step in (1, 2, 3, 6, 12, 24, 60):
        ticks = [m for m in months if (m.year * 12 + m.month - 1) % step == 0]
        if len(ticks) <= most:
            break
    labels, year = [], None
    for tick in ticks:
        labels.append((tick, f"{tick:%b}" if tick.year == year else f"{tick:%b %Y}"))
        year = tick.year
    return labels


def greek_label(value: float) -> str:
    """Whole USD m, or USD k below 1m, so that a small Greek is not shown as zero."""
    if abs(value) >= 0.9995 * USD_MILLION:
        return ms.num(value / USD_MILLION, "m", signed=True)
    return "0" if abs(value) < 500 else ms.num(value / 1000, "k", signed=True)


def svg_panel_markup(
    netted: pd.DataFrame,
    greek: str,
    pair_order: list[str],
    as_of: pd.Timestamp,
) -> str:
    """One row per pair: a bubble per expiry (calls above puts) and the pair total on the right."""
    metric = f"Net{greek}"
    width, step = 660, 44
    left, right, top, bottom = 74, 66, 24, 26
    label_room = 112  # the value label of the last expiry
    height = top + len(pair_order) * step + bottom
    end = width - right
    x_min = min(as_of, netted["ExpiryDate"].min()) - pd.Timedelta(days=6)
    x_max = max(as_of + pd.Timedelta(days=30), netted["ExpiryDate"].max())
    span_seconds = max((x_max - x_min).total_seconds(), 1)

    def x_position(value: pd.Timestamp) -> float:
        return left + 6 + (value - x_min).total_seconds() / span_seconds * (end - label_room - left - 6)

    floor = height - bottom
    band_x = x_position(as_of)
    band_width = x_position(as_of + pd.Timedelta(days=30)) - band_x
    parts = [
        f'<svg viewBox="0 0 {width} {height}" style="--w:{width}px;max-width:{width * 1.3:.0f}px" role="img" '
        f'aria-label="{greek} by currency pair and expiry">',
        f'<rect x="{band_x:.1f}" y="{top}" width="{band_width:.1f}" height="{floor - top}" class="soon"/>',
        f'<text x="{width}" y="{top - 9}" text-anchor="end" class="t">Total</text>',
    ]
    for tick, label in month_ticks(x_min, x_max):
        x = x_position(tick)
        parts.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{floor}" class="g"/>')
        parts.append(f'<text x="{x:.1f}" y="{height - 8}" text-anchor="middle" class="t">{label}</text>')
    parts.append(f'<line x1="0" y1="{top}" x2="{width}" y2="{top}" class="ax"/>')
    parts.append(f'<line x1="{band_x:.1f}" y1="{top}" x2="{band_x:.1f}" y2="{floor}" class="now"/>')

    max_abs = max(float(netted[metric].abs().max()), 1)
    totals = netted.groupby("Pair")[metric].sum()
    for index, pair in enumerate(pair_order):
        middle = top + index * step + step / 2
        parts.append(f'<line x1="0" y1="{middle + step / 2}" x2="{width}" y2="{middle + step / 2}" class="g"/>')
        parts.append(f'<text x="0" y="{middle + 4.5}" class="p">{html.escape(pair)}</text>')
        parts.append(
            f'<text x="{width}" y="{middle + 4.5}" text-anchor="end" class="v">'
            f"{greek_label(float(totals.loc[pair]))}</text>"
        )
        rows = netted.loc[netted["Pair"].eq(pair)]
        both = rows["OptionType"].nunique() > 1
        for option_type, offset in (("Call", -10.5), ("Put", 10.5)):
            lane = rows.loc[rows["OptionType"].eq(option_type)].sort_values("ExpiryDate")
            y = middle + (offset if both else 0)
            bubbles = []
            for row in lane.itertuples():
                value = float(getattr(row, metric))
                bubbles.append(
                    (x_position(pd.Timestamp(row.ExpiryDate)), 3 + 7.5 * math.sqrt(abs(value) / max_abs), value, row)
                )
            labels, circles, used = [], [], left
            for position, (x, radius, value, row) in enumerate(bubbles):
                tooltip = html.escape(
                    f"{pair} {option_type}, {row.ExpiryDate:%d %b %Y}\n"
                    f"Net {greek.lower()} {ms.num(value, signed=True)} USD\n"
                    f"{row.Positions} trade{'s' if row.Positions > 1 else ''} netted"
                )
                circles.append(
                    (radius, f'<circle cx="{x:.1f}" cy="{y}" r="{radius:.1f}" class="{option_type.lower()}" data-tip="{tooltip}"/>')
                )
                # The label goes right of its bubble, else left, else only into the tooltip.
                limit = bubbles[position + 1][0] - bubbles[position + 1][1] - 4 if position + 1 < len(bubbles) else end - 2
                text = greek_label(value)
                count = f" · {row.Positions} trades" if row.Positions > 1 else ""
                room, wide = 7.2 * len(text) + 5, 5.7 * len(count)
                if x + radius + 5 + room + wide <= limit:
                    labels.append((x + radius + 5, "start", text, count))
                    used = x + radius + 5 + room + wide
                elif x + radius + 5 + room <= limit:
                    labels.append((x + radius + 5, "start", text, ""))
                    used = x + radius + 5 + room
                elif x - radius - 5 - room >= used + 9:
                    labels.append((x - radius - 5, "end", text, ""))
                    used = x + radius
                else:
                    used = x + radius
            # Large bubbles first, so that a small one is never hidden under them.
            parts.extend(circle for _, circle in sorted(circles, key=lambda item: -item[0]))
            for x, anchor, text, count in labels:
                small = f'<tspan class="n">{count}</tspan>' if count else ""
                parts.append(f'<text x="{x:.1f}" y="{y + 4.5}" text-anchor="{anchor}" class="v">{text}{small}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


PAGE_CSS = """
:root{--ink:__INK__;--muted:__MUTED__;--plain:__PLAIN__;--accent:__ACCENT__;--accent2:__ACCENT2__;--red:__RED__;--blue:__BLUE__;--grid:#e8e8e8;--axis:#9a9a9a;--wash:#edf2f7}
*{box-sizing:border-box}
body{margin:0;background:#fff;color:var(--ink);font:14px/1.5 Arial,Helvetica,"Microsoft YaHei",sans-serif}
main{max-width:1440px;margin:0 auto;padding:34px 28px 40px}
h1{margin:0;font-size:28px;line-height:1.3}
h2{margin:0;font-size:17.5px;line-height:1.35}
.sub{margin:10px 0 0;color:var(--muted);font-size:15.5px}
.stats{display:flex;flex-wrap:wrap;justify-content:space-between;gap:6px 28px;margin:22px 0 34px;font-size:17.5px;font-weight:700}
.stats small{font-size:13.5px;font-weight:400;color:var(--muted)}
.cap{margin:2px 0 10px;color:var(--muted);font-size:13.5px}
.key{display:inline-block;width:10px;height:10px;margin:0 5px 0 0}
.key.dot{border-radius:50%}
.cap .key:not(:first-child){margin-left:16px}
.part{margin-top:48px;padding-top:26px;border-top:1px solid var(--axis)}
.part>header{display:flex;justify-content:space-between;align-items:flex-end;flex-wrap:wrap;gap:4px 24px}
.part>header h2{font-size:22px}
.two{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:34px 52px;margin-top:14px}
.two>*{min-width:0}
svg{display:block;width:100%;height:auto;overflow:visible;font-family:inherit}
svg text{font-size:12px;fill:var(--muted)}
svg .p{font-size:13px;fill:var(--ink)}
svg .v{font-size:12.5px;font-weight:700;fill:var(--ink);paint-order:stroke;stroke:#fff;stroke-width:4px;stroke-linejoin:round}
svg .n{font-size:11.5px;font-weight:400;fill:var(--muted)}
svg .g{stroke:var(--grid)}svg .ax{stroke:var(--axis)}svg .now{stroke:var(--muted);stroke-dasharray:4 3}
svg .soon{fill:var(--wash)}
svg .call{fill:var(--accent)}svg .put{fill:var(--accent2)}
svg circle.call,svg circle.put{stroke:#fff;stroke-width:1}
.wrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:13.5px;font-variant-numeric:tabular-nums}
th{padding:8px;color:var(--muted);font-weight:700;text-align:left;white-space:nowrap;box-shadow:inset 0 -1px 0 var(--axis)}
td{padding:7px 8px;border-bottom:1px solid var(--grid);white-space:nowrap}
th.num,td.num{text-align:right}
th:first-child,td:first-child{padding-left:0}
tbody tr:hover{background:#f6f8fa}
.good{color:var(--blue)}.bad{color:var(--red)}
.box{max-height:560px;overflow:auto;border-bottom:1px solid var(--grid)}
.box table{font-size:12.5px}
.box th{position:sticky;top:0;background:#fff;cursor:pointer;user-select:none}
.box th:hover{color:var(--ink)}
.box th[aria-sort=ascending]::after{content:" ↑"}.box th[aria-sort=descending]::after{content:" ↓"}
.box th:first-child,.box td:first-child{padding-left:8px}
input{width:240px;margin-bottom:8px;padding:6px 9px;border:1px solid var(--plain);border-radius:3px;font:inherit}
input:focus-visible,th:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}
.notes{margin-top:36px;color:var(--muted);font-size:12.5px}
.notes p{margin:4px 0}
.notes a{color:inherit}
#tip{position:fixed;z-index:9;display:none;pointer-events:none;padding:6px 9px;background:#fff;border:1px solid var(--plain);font-size:12.5px;line-height:1.45;white-space:pre}
@media(max-width:1000px){.two{grid-template-columns:minmax(0,1fr)}.stats{justify-content:flex-start}}
@media(max-width:620px){main{padding:22px 16px 30px}h1{font-size:22px}.sub{font-size:14px}.chart{overflow-x:auto}.chart svg{min-width:calc(var(--w)*.76)}}
@media print{main{max-width:none;padding:0}.box{max-height:none;overflow:visible}input{display:none}}
"""


def write_html_dashboard(
    trades: pd.DataFrame,
    netted: pd.DataFrame,
    output: Path,
    as_of: pd.Timestamp,
    title: str | None = None,
    subtitle: str | None = None,
    stats: list[tuple[str, str]] | None = None,
) -> None:
    """title, subtitle and stats (text, colour) go on top; without them the Greeks supply the headline."""
    pair_order = common_pair_order(netted)
    totals = {greek: float(netted[f"Net{greek}"].sum()) for greek in GREEK_INPUT_COLUMNS}
    if title is None:
        deltas = netted.groupby("Pair")["NetDelta"].sum()
        largest = deltas.abs().idxmax()
        title = f"Net delta {greek_label(totals['Delta'])} USD, largest in {largest} ({greek_label(float(deltas[largest]))})"
    if subtitle is None:
        subtitle = f"FX options | netted Greeks by expiry, USD | as of {as_of:%d %b %Y}"
    if stats is None:
        stats = [(f"{greek} {greek_label(total)}", ms.INK) for greek, total in totals.items()]
    # The stat text may carry <small>; everything in it comes from this code, not from the input file.
    stats_html = "".join(f'<span style="color:{colour}">{text}</span>' for text, colour in stats)
    charts = "".join(
        f'<div><h2>{greek} {greek_label(totals[greek])}</h2>'
        f'<div class="chart">{svg_panel_markup(netted, greek, pair_order, as_of)}</div></div>'
        for greek in GREEK_INPUT_COLUMNS
    )

    headers, rows = format_trade_table(trades)
    numeric = {"Strike", "Delta", "Gamma", "Theta", "Vega", "Notional", "PnL"}
    header_html = "".join(
        f'<th{" class=num" if header in numeric else ""} tabindex="0" onclick="sortTable({index})" '
        f"onkeydown=\"if(event.key==='Enter')sortTable({index})\">{html.escape(header)}</th>"
        for index, header in enumerate(headers)
    )
    row_html = []
    for row in rows:
        cells = "".join(
            f'<td class="num" data-value="{html.escape(value.replace(",", ""))}">'
            f'{html.escape(value.replace("-", ms.MINUS))}</td>'
            if header in numeric
            else f'<td data-value="{html.escape(value)}">{html.escape(value)}</td>'
            for header, value in zip(headers, row)
        )
        row_html.append(f"<tr>{cells}</tr>")

    css = PAGE_CSS
    for name in ("INK", "MUTED", "PLAIN", "ACCENT2", "ACCENT", "RED", "BLUE"):
        css = css.replace(f"__{name}__", getattr(ms, name))

    template = r'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>FX Options Dashboard</title>
<style>__CSS__</style>
</head>
<body><main>
<h1>__TITLE__</h1>
<p class="sub">__SUBTITLE__</p>
<div class="stats">__STATS__</div>
<!--SECTIONS-->
<section class="part">
  <header><h2>Netted Greeks by expiry</h2></header>
  <p class="cap"><span class="key dot" style="background:var(--accent)"></span>Call<span class="key dot" style="background:var(--accent2)"></span>Put<span class="key" style="background:var(--wash)"></span>Expires within 30 days. USD, bubble size = net Greek, pairs ordered by total delta. Dashed line = as-of date</p>
  <div class="two">__CHARTS__</div>
</section>
<section class="part">
  <header><div><h2>Original trades, __COUNT__ rows</h2><p class="cap">Unnetted, raw input amounts. Click a heading to sort</p></div><input id="search" type="search" placeholder="Filter trades" aria-label="Filter trades" oninput="filterTrades()"></header>
  <div class="box"><table id="tradeTable"><thead><tr>__HEADERS__</tr></thead><tbody>__ROWS__</tbody></table></div>
</section>
<section class="notes"><!--NOTES-->
<p>Greeks: the latest snapshot, summed by pair, expiry and option type. ThetaPortCCY and VegaPortCCY are shown as Theta and Vega. Hover over a bubble for the exact amount; a label that does not fit is only in the hover text.</p>
</section>
</main>
<div id="tip"></div>
<script>
let sorted=-1,direction=1;
function filterTrades(){const q=document.getElementById('search').value.toLowerCase().replaceAll('\u2212','-');document.querySelectorAll('#tradeTable tbody tr').forEach(r=>r.style.display=r.textContent.replaceAll('\u2212','-').toLowerCase().includes(q)?'':'none')}
function sortTable(c){const b=document.querySelector('#tradeTable tbody'),r=Array.from(b.rows);direction=c===sorted?-direction:1;sorted=c;r.sort((x,y)=>{const a=x.cells[c].dataset.value,d=y.cells[c].dataset.value,an=Number(a),dn=Number(d);return(a!==''&&d!==''&&Number.isFinite(an)&&Number.isFinite(dn)?an-dn:a.localeCompare(d))*direction});r.forEach(x=>b.appendChild(x));document.querySelectorAll('#tradeTable th').forEach((h,i)=>i===c?h.setAttribute('aria-sort',direction>0?'ascending':'descending'):h.removeAttribute('aria-sort'))}
(function(){const tip=document.getElementById('tip');
document.addEventListener('mousemove',e=>{const t=e.target.closest&&e.target.closest('[data-tip]');if(!t){tip.style.display='none';return}
tip.textContent=t.dataset.tip;tip.style.display='block';const over=e.clientX+tip.offsetWidth+20>innerWidth;
tip.style.left=(over?e.clientX-tip.offsetWidth-12:e.clientX+14)+'px';tip.style.top=Math.min(e.clientY+14,innerHeight-tip.offsetHeight-6)+'px'})})();
</script></body></html>
'''
    document = (
        template.replace("__CSS__", css)
        .replace("__TITLE__", html.escape(title))
        .replace("__SUBTITLE__", html.escape(subtitle))
        .replace("__STATS__", stats_html)
        .replace("__COUNT__", str(len(trades)))
        .replace("__CHARTS__", charts)
        .replace("__HEADERS__", header_html)
        .replace("__ROWS__", "\n".join(row_html))
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(document, encoding="utf-8")


def main() -> None:
    args = parse_args()
    as_of = pd.to_datetime(args.as_of, format="%Y-%m-%d", errors="raise")
    trades = load_trades(args.input_csv)
    netted = net_trades(trades)
    if netted.empty:
        raise ValueError("The input contains no trades to plot")

    draw_dashboard(trades, netted, args.output, as_of)
    html_output = args.html_output or args.output.with_suffix(".html")
    write_html_dashboard(trades, netted, html_output, as_of)
    netted_output = args.output.with_name(f"{args.output.stem}_netted.csv")
    netted.to_csv(netted_output, index=False, date_format="%Y-%m-%d")
    print(f"Dashboard image: {args.output.resolve()}")
    print(f"Dashboard HTML: {html_output.resolve()}")
    print(f"Netted data: {netted_output.resolve()}")
    print(f"{len(trades)} original trades -> {len(netted)} bubbles per Greek panel")


if __name__ == "__main__":
    main()
