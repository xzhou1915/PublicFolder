"""Weekly PnL change by currency: which currencies made or lost more than 100k this week.

On your PC, with your own DataFrame (columns CCY and PnLChange, in USD; other columns are ignored):

    from pnl_dashboard import plot_pnl_change
    plot_pnl_change(df_pnl, as_of='2026-12-16', source='PnL report')

Keep pnl_dashboard.py, mystyle.py and mystyle.mplstyle in the same folder.
The headline is written from the data; pass title='...' to say it your own way.
Running this file directly draws the chart from made-up sample data.
"""
import matplotlib.pyplot as plt
import pandas as pd

import mystyle as ms


def money(v, signed=True):
    """USD -> '+420k' / '−1.25m'."""
    if abs(v) >= 1e6:
        text = f"{v / 1e6:+,.2f}m" if signed else f"{v / 1e6:,.2f}m"
    else:
        text = f"{v / 1e3:+,.0f}k" if signed else f"{v / 1e3:,.0f}k"
    return text.replace('-', ms.MINUS)


def plot_pnl_change(df, min_change=100_000, as_of=None, title=None, source=None,
                    save_to='pnl_change.png', show=True):
    """Bar of each currency's PnL change this week, biggest move first.

    Keeps currencies whose |PnLChange| is more than min_change (USD).
    Red = lost money this week, blue = made money.
    """
    ms.use()
    d = df.copy()
    d['PnLChange'] = pd.to_numeric(d['PnLChange'])        # Decimal from SQL -> float
    shown = d[d['PnLChange'].abs() > min_change]
    shown = shown.reindex(shown['PnLChange'].abs().sort_values(ascending=False, kind='stable').index)
    cut = money(min_change, signed=False)
    colour = [ms.RED if v < 0 else ms.BLUE for v in shown['PnLChange']]

    n = max(len(shown), 1)
    fig, ax = plt.subplots(figsize=(11, 0.42 * n + 3.2))
    if len(shown):
        values = shown['PnLChange'] / 1e3
        y = list(range(len(shown)))
        ax.barh(y, values, color=colour, height=0.6)
        ax.set_yticks(y)
        ax.set_yticklabels(shown['CCY'])
        reach = values.abs().max() * 1.3
        ax.set_xlim(-reach, reach)
        ms.label_hbars(ax, y, values, [money(v) for v in shown['PnLChange']], colour)
        for i in range(n):                                # faint lines between rows
            ax.axhline(i + 0.5, color=(0, 0, 0, 0.08), linewidth=0.8)
    else:
        ms.empty(ax, f'No currency moved more than {cut} this week')
    ax.set_ylim(n - 0.5, -0.5)
    ax.axvline(0, color='#9a9a9a', linewidth=0.8)
    ms.hide_value_axis(ax)
    ax.spines['left'].set_visible(False)

    worst, best = d.loc[d['PnLChange'].idxmin()], d.loc[d['PnLChange'].idxmax()]
    if title is None:
        parts = []
        if worst['PnLChange'] < -min_change:
            parts.append(f"{worst['CCY']} lost {money(-worst['PnLChange'], signed=False)} this week")
        if best['PnLChange'] > min_change:
            parts.append(f"{best['CCY']} made {money(best['PnLChange'], signed=False)}")
        title = ', '.join(parts) if parts else f'No currency moved more than {cut} this week'
        title = title[0].upper() + title[1:]

    subtitle = f'Weekly PnL change by currency, USD; moves of more than {cut} either way'
    if as_of:
        subtitle += f'  |  as of {as_of}'

    total = d['PnLChange'].sum()
    stats = [(f'Total this week  {money(total)}', ms.RED if total < 0 else ms.BLUE)]
    if worst['PnLChange'] < 0:
        stats.append((f"Biggest loss  {worst['CCY']} {money(worst['PnLChange'])}", ms.RED))
    if best['PnLChange'] > 0:
        stats.append((f"Biggest gain  {best['CCY']} {money(best['PnLChange'])}", ms.BLUE))

    notes = []
    if source:
        notes.append(f'Source: {source}.')
    notes.append(f'Leaves out {len(d) - len(shown)} currencies whose weekly change was {cut} or less. '
                 f'Total covers all currencies.')
    ms.finish(fig, title, subtitle, stats, notes)

    if save_to:
        fig.savefig(save_to)
    if show:
        plt.show()
    return fig


def sample_data():
    """Made-up numbers in the same shape as your table, in USD."""
    rows = [
        ('TRY', 1_850_000, 2_270_000), ('BRL', 940_000, 630_000), ('ZAR', -310_000, -45_000),
        ('CLP', 520_000, 290_000), ('MXN', 1_210_000, 1_020_000), ('JPY', -760_000, -605_000),
        ('IDR', 410_000, 260_000), ('COP', 180_000, 320_000), ('CNH', 2_340_000, 2_212_000),
        ('KRW', -95_000, 17_000), ('EUR', 660_000, 565_000), ('GBP', 120_000, 180_000),
        ('HUF', 75_000, 35_000), ('INR', 230_000, 255_000), ('AUD', -40_000, -52_000),
        ('PLN', 15_000, 23_000), ('CAD', 88_000, 83_000), ('CHF', -150_000, -120_000),
    ]
    df = pd.DataFrame(rows, columns=['CCY', 'PnL_latest', 'PnL_1W'])
    df['PnLChange'] = df['PnL_latest'] - df['PnL_1W']
    return df


if __name__ == '__main__':
    plot_pnl_change(sample_data(), as_of='2026-12-16', source='made-up sample data')
