"""Weekly PnL change by currency: which currencies made or lost more than 100k this week,
and, if you pass the FX forward trades, each of those currencies' net forward exposure now.

On your PC, with your own DataFrames (df_pnl: CCY and PnLChange in USD; df_fx_fwd: the forward trades):

    import sys
    sys.path.append('VaRDashboard')            # this file, mystyle.py, mystyle.mplstyle
    sys.path.append('WeeklyExposureChange')    # weekly_exposure_change.py (only needed with fwd=)

    from pnl_dashboard import plot_pnl_change
    fig = plot_pnl_change(df_pnl, fwd=df_fx_fwd, usd_rates={'EUR': 1.08},
                          region_map='region_map.json', as_of='2026-12-16', source='PnL report')

Without fwd= the chart shows the PnL change only.
The headline is written from the data; pass title='...' to say it your own way.
Running this file directly draws the chart from made-up sample data.
"""
import sys
from pathlib import Path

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


def _fwd_module():
    """Find weekly_exposure_change.py: on sys.path first, then in the repo next to this folder."""
    try:
        import weekly_exposure_change
    except ImportError:
        sys.path.append(str(Path(__file__).resolve().parents[1] / 'FX_Forward' / 'WeeklyExposureChange'))
        try:
            import weekly_exposure_change
        except ImportError:
            raise ImportError("Can't find weekly_exposure_change.py. Run "
                              "sys.path.append('<folder with weekly_exposure_change.py>') first.") from None
    return weekly_exposure_change


def plot_pnl_change(df, fwd=None, usd_rates=None, region_map=None, ccy_alias=None, min_change=100_000,
                    as_of=None, title=None, source=None, save_to='pnl_change.png', show=True):
    """Left: each currency's PnL change this week, biggest move first (red = loss, blue = gain).
    Right (only with fwd=): the same currencies' net FX forward exposure now, + = long the currency,
    split by region if region_map is given.

    df          CCY, PnLChange (USD); other columns are ignored
    fwd         FX forward trades, latest snapshot (same columns as df_fwd_latest)
    usd_rates   cross-pair base currency rates, 1 unit = X USD, e.g. {'EUR': 1.08}
    region_map  JSON path or dict {region: [Strategy, ...]}
    ccy_alias   currencies merged into one exposure row; default {'CNY': 'CNH', 'BRF': 'BRL'}, {} = no merge
    min_change  keep currencies whose |PnLChange| is more than this (USD)
    """
    ms.use()
    d = df.copy()
    d['PnLChange'] = pd.to_numeric(d['PnLChange'])        # Decimal from SQL -> float
    shown = d[d['PnLChange'].abs() > min_change]
    shown = shown.reindex(shown['PnLChange'].abs().sort_values(ascending=False, kind='stable').index)
    cut = money(min_change, signed=False)
    colour = [ms.RED if v < 0 else ms.BLUE for v in shown['PnLChange']]

    n = max(len(shown), 1)
    if fwd is None:
        fig, left = plt.subplots(figsize=(11, 0.42 * n + 3.2))
        right = None
    else:
        fig, (left, right) = plt.subplots(1, 2, figsize=(13, 0.42 * n + 3.8))

    # Left: PnL change this week
    if len(shown):
        values = shown['PnLChange'] / 1e3
        y = list(range(len(shown)))
        left.barh(y, values, color=colour, height=0.6)
        left.set_yticks(y)
        left.set_yticklabels(shown['CCY'])
        reach = values.abs().max() * 1.3
        left.set_xlim(-reach, reach)
        ms.label_hbars(left, y, values, [money(v) for v in shown['PnLChange']], colour)
    else:
        ms.empty(left, f'No currency moved more than {cut} this week')
    left.axvline(0, color='#9a9a9a', linewidth=0.8)
    ms.hide_value_axis(left)
    left.spines['left'].set_visible(False)

    # Right: net FX forward exposure of the same currencies
    unmapped, regions = [], []
    if right is not None:
        w = _fwd_module()
        alias = w.CCY_ALIAS if ccy_alias is None else ccy_alias
        expo, unmapped = w.currency_exposure(fwd, usd_rates, region_map, alias)
        in_book = set(fwd['CCY1']) | set(fwd['CCY2'])
        merged = [(src, dst) for src, dst in alias.items() if src in in_book]
        expo = expo.reindex(shown['CCY']).fillna(0.0)
        if region_map is not None:
            regions = [c for c in expo.columns if c != 'Net']
            palette = iter(w.REGION_COLOURS * 3)
            region_colour = {r: w.OTHER_COLOUR if r == 'Other' else next(palette) for r in regions}
        else:
            regions, region_colour = ['Net'], {'Net': ms.BASE}
        rows = pd.DataFrame({'最新': expo['Net']}, index=expo.index)   # the layout _stacked expects
        for r in regions:
            rows[f'最新_{r}'] = expo[r]
        if len(shown):
            w._stacked(ms, right, rows, regions, region_colour,
                       legend=region_map is not None, ticks=region_map is not None)
            right.tick_params(axis='y', labelleft=False)
        else:
            ms.empty(right, 'No currency to show')

    # Panel heads: room for the region legend between the caption and the bars
    room = 18 if region_map is not None and right is not None else 0

    def head(ax, title_text, caption):
        ax.set_title(title_text, pad=26 + room)
        ax.annotate(caption, xy=(0, 1), xycoords='axes fraction', xytext=(0, 9 + room),
                    textcoords='offset points', ha='left', va='bottom', fontsize=9.5, color=ms.MUTED)

    if right is not None:
        head(left, 'PnL change this week', f'More than {cut} either way. Red = loss, blue = gain')
        head(right, 'Net FX forward exposure now',
             'USD, + = long the currency' + ('. Split by region; black tick = net position'
                                             if region_map is not None else ''))

    for ax in [a for a in (left, right) if a is not None]:
        ax.set_ylim(n - 0.5, -0.5)
        for i in range(len(shown)):                       # faint lines between rows
            ax.axhline(i + 0.5, color=(0, 0, 0, 0.08), linewidth=0.8)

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
    if right is not None:
        cob = pd.to_datetime(fwd['CobDate']).max()
        notes.append(f'Exposure: live FX forwards only as of {cob:%Y-%m-%d}, all strategies; other products in '
                     f"the PnL are not included.")
        if merged:
            notes.append('; '.join(f'{dst} includes {src}' for src, dst in merged) + '.')
        if unmapped:
            notes.append('Other = strategies not in the region map: ' + ', '.join(unmapped) + '.')
        if usd_rates:
            notes.append('Cross pairs converted to USD at ' +
                         ', '.join(f'1 {k} = {v:g} USD' for k, v in usd_rates.items()) + '.')
    ms.finish(fig, title, subtitle, stats, notes)

    if save_to:
        fig.savefig(save_to)
    if show:
        plt.show()
    return fig


def sample_data():
    """Made-up numbers in the same shape as your table, in USD.
    Most currencies also appear in the sample forward book; TRY and BRL do not."""
    rows = [
        ('CNH', 2_340_000, 2_760_000), ('HKD', 940_000, 630_000), ('TRY', -310_000, -45_000),
        ('HUF', 520_000, 290_000), ('KRW', 1_210_000, 1_020_000), ('JPY', -760_000, -605_000),
        ('BRL', 410_000, 260_000), ('TWD', 180_000, 320_000), ('EUR', 660_000, 532_000),
        ('INR', -95_000, 17_000), ('SGD', 120_000, 180_000), ('XOF', 75_000, 35_000),
        ('ZAR', 230_000, 255_000), ('MXN', -40_000, -52_000), ('PLN', 15_000, 23_000),
    ]
    df = pd.DataFrame(rows, columns=['CCY', 'PnL_latest', 'PnL_1W'])
    df['PnLChange'] = df['PnL_latest'] - df['PnL_1W']
    return df


if __name__ == '__main__':
    import matplotlib
    matplotlib.use('Agg')
    w = _fwd_module()
    _, fwd_now = w.make_sample()
    plot_pnl_change(sample_data(), as_of='2026-12-16', source='made-up sample data',
                    save_to='pnl_change_sample.png', show=False)
    plot_pnl_change(sample_data(), fwd=fwd_now, usd_rates=w.SAMPLE_USD_RATES, region_map=w.SAMPLE_REGION_MAP,
                    as_of='2026-12-16', source='made-up sample data',
                    save_to='pnl_change_with_exposure_sample.png', show=False)
    print('saved pnl_change_sample.png and pnl_change_with_exposure_sample.png')
