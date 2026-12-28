"""Personal chart style: the palette plus the editorial layout
(headline, subtitle, key numbers on top, source notes at the bottom).

    import matplotlib.pyplot as plt
    import mystyle as ms

    ms.use()                                   # load mystyle.mplstyle from this folder
    fig, ax = plt.subplots()
    ... draw, using ms.BASE / ms.PLAIN / ms.ACCENT / ms.ACCENT2 / ms.RED / ms.BLUE ...
    ms.finish(fig, title='The conclusion, in one line',
              subtitle='What is measured, units | as of date',
              stats=[('Key number 1', ms.INK)], notes=['Source: ...'])

Keep mystyle.py and mystyle.mplstyle in the same folder.
"""
from pathlib import Path

import matplotlib.pyplot as plt

# Colour has a job: grey is context, one colour is the point.
# Everything stays in cool blues and greys; red is the only warm colour.
INK = '#1f1f1f'      # titles and main text
MUTED = '#6b6b6b'    # subtitles, notes, axis text
BASE = '#5f7488'     # the data, when nothing needs highlighting
PLAIN = '#b9c3cd'    # context: everything that is not the point
ACCENT = '#1f4e79'   # the one thing the chart is about: deep blue
ACCENT2 = '#7393b3'  # a second series beside ACCENT, lighter in the same blue
RED = '#d1362f'      # bad news: loss, risk up
BLUE = '#2b7bcb'     # good news: gain, risk down

MINUS = '−'     # a real minus sign, not a hyphen


def use():
    plt.style.use(Path(__file__).with_name('mystyle.mplstyle'))


def num(x, unit='', signed=False, decimals=0):
    """253 -> '253k', -5 -> '−5k' with signed=True -> '−5k', 64 -> '+64k'."""
    text = f'{x:+,.{decimals}f}' if signed else f'{x:,.{decimals}f}'
    return text.replace('-', MINUS) + unit


def panel_title(ax, title, caption=None):
    """Bold panel title with an optional grey caption line under it."""
    ax.set_title(title, pad=26 if caption else 10)
    if caption:
        ax.annotate(caption, xy=(0, 1), xycoords='axes fraction', xytext=(0, 9),
                    textcoords='offset points', ha='left', va='bottom', fontsize=9.5, color=MUTED)


def label_hbars(ax, y, values, texts, colours):
    """Write each value at the end of its horizontal bar, in the bar's colour."""
    for yy, v, t, c in zip(y, values, texts, colours):
        ax.text(v, yy, f' {t} ', va='center',
                ha='left' if v >= 0 else 'right', fontsize=9.5, color=c, fontweight='bold')


def hide_value_axis(ax, axis='x'):
    """When every bar carries its own label, the value axis is clutter."""
    if axis == 'x':
        ax.set_xticks([])
        ax.spines['bottom'].set_visible(False)
    else:
        ax.set_yticks([])
        ax.spines['left'].set_visible(False)
    ax.grid(False)


def empty(ax, message):
    """Say so, instead of showing a blank panel."""
    ax.set_xticks([])
    ax.set_yticks([])
    ax.grid(False)
    ax.text(0.5, 0.5, message, transform=ax.transAxes, ha='center', va='center',
            fontsize=11, color=MUTED)


def finish(fig, title, subtitle=None, stats=None, notes=None, margin=0.25):
    """Headline, subtitle and a row of key numbers on top; notes at the bottom.

    title     the conclusion, not a description
    subtitle  what is measured, units, as-of date
    stats     list of (text, colour) pairs, spread across the width like a scoreboard
    notes     list of lines for the bottom: source, definitions, what was left out
    margin    outer margin in inches
    """
    width, height = fig.get_size_inches()
    x = margin / width
    y = height - margin                      # inches from the bottom, moving down

    fig.text(x, y / height, title, ha='left', va='top', fontsize=19, fontweight='bold', color=INK)
    y -= 0.50
    if subtitle:
        fig.text(x, y / height, subtitle, ha='left', va='top', fontsize=11, color=MUTED)
        y -= 0.34
    if stats:
        y -= 0.10
        step = (1 - 2 * x) / len(stats)
        for i, (text, colour) in enumerate(stats):
            fig.text(x + i * step, y / height, text, ha='left', va='top',
                     fontsize=12.5, fontweight='bold', color=colour)
        y -= 0.24
    top = (y - 0.05) / height

    notes = notes or []
    line = 0.19
    for i, text in enumerate(reversed(notes)):
        fig.text(x, (0.10 + i * line) / height, text, ha='left', va='bottom', fontsize=8.5, color=MUTED)
    bottom = (0.10 + line * len(notes) + 0.15) / height

    fig.tight_layout(rect=(x, bottom, 1 - x, top))
