"""FX VaR dashboard: which currencies carry the most VaR now, and whose VaR moved most this week.

On your PC, with your own DataFrame (columns CCY, Var_Latest, Var_1W, VarChange):

    from var_dashboard import plot_var_dashboard
    plot_var_dashboard(df, as_of='2026-12-16', source='Risk system')

Keep var_dashboard.py, mystyle.py and mystyle.mplstyle in the same folder.

The headline is written from the data. To say it your own way, pass title='...'.

The cutoffs are in the same units as your DataFrame. The defaults (100 and 50, labelled 'k')
assume your VaR columns are in thousands, as in TRY|253|258|-5. If they are in plain units,
pass min_var=100_000, min_change=50_000, unit=''.

Running this file directly draws the dashboard from made-up sample data.
"""
import matplotlib.pyplot as plt
import pandas as pd

import mystyle as ms


def plot_var_dashboard(df, min_var=100, min_change=50, unit='k', as_of=None, title=None,
                       source=None, save_to='var_dashboard.png', show=True):
    """Left: currencies with Var_Latest >= min_var, largest first.
    Right: currencies with |VarChange| >= min_change, largest move first (up or down).
    A currency that made the right panel keeps its red/blue colour in the left panel too.
    """
    ms.use()
    now = df[df['Var_Latest'] >= min_var].sort_values('Var_Latest', ascending=False)
    big = df[df['VarChange'].abs() >= min_change]
    moves = big.reindex(big['VarChange'].abs().sort_values(ascending=False).index)
    colour_of = {ccy: ms.RED if chg > 0 else ms.BLUE
                 for ccy, chg in zip(moves['CCY'], moves['VarChange'])}
    var_cut, chg_cut = ms.num(min_var, unit), ms.num(min_change, unit)

    rows = max(len(now), len(moves), 1)
    fig, (left, right) = plt.subplots(1, 2, figsize=(13, 0.32 * rows + 3.6))

    # Left panel: where the risk is now
    ms.panel_title(left, 'Largest VaR now',
                   f'VaR of {var_cut} or more. Coloured if it also moved {chg_cut}+ this week')
    if len(now):
        y = list(range(len(now)))
        colours = [colour_of.get(c, ms.PLAIN) for c in now['CCY']]
        left.barh(y, now['Var_Latest'], color=colours, height=0.72)
        left.set_yticks(y)
        left.set_yticklabels(now['CCY'])
        ms.label_hbars(left, y, now['Var_Latest'], [ms.num(v, unit) for v in now['Var_Latest']],
                       [colour_of.get(c, ms.INK) for c in now['CCY']])
        left.set_xlim(0, now['Var_Latest'].max() * 1.15)
        ms.hide_value_axis(left)
    else:
        ms.empty(left, f'No currency with VaR of {var_cut} or more')

    # Right panel: where the risk moved
    ms.panel_title(right, 'Biggest moves this week',
                   f'Change vs one week earlier, {chg_cut} or more either way')
    if len(moves):
        y = list(range(len(moves)))
        chg = moves['VarChange']
        colours = [colour_of[c] for c in moves['CCY']]
        right.barh(y, chg, color=colours, height=0.72)
        right.set_yticks(y)
        right.set_yticklabels(moves['CCY'])
        right.axvline(0, color='#9a9a9a', linewidth=0.8)
        reach = chg.abs().max() * 1.3
        right.set_xlim(-reach, reach)
        ms.label_hbars(right, y, chg, [ms.num(c, unit, signed=True) for c in chg], colours)
        ms.hide_value_axis(right)
        right.spines['left'].set_visible(False)
    else:
        ms.empty(right, f'No currency moved by {chg_cut} or more')

    for ax in (left, right):
        ax.set_ylim(rows - 0.5, -0.5)        # same row spacing in both panels, largest on top

    subtitle = 'FX VaR by currency' + (' (thousands)' if unit == 'k' else '')
    subtitle += ', latest vs one week earlier'
    if as_of:
        subtitle += f'  |  as of {as_of}'

    notes = []
    if source:
        notes.append(f'Source: {source}.')
    notes.append(f'Left panel leaves out {len(df) - len(now)} currencies with VaR below {var_cut}; '
                 f'right panel leaves out {len(df) - len(moves)} that moved less than {chg_cut}. '
                 f'VarChange = Var_Latest {ms.MINUS} Var_1W.')

    ms.finish(fig, title or _headline(moves, now, chg_cut), subtitle, _stats(df, unit), notes)

    if save_to:
        fig.savefig(save_to)
    if show:
        plt.show()
    return fig


def _names(ccys):
    ccys = list(ccys)
    if len(ccys) > 3:
        return ', '.join(ccys[:3]) + f' and {len(ccys) - 3} more'
    if len(ccys) > 1:
        return ', '.join(ccys[:-1]) + ' and ' + ccys[-1]
    return ccys[0]


def _headline(moves, now, chg_cut):
    ups = moves[moves['VarChange'] > 0]['CCY']
    downs = moves[moves['VarChange'] < 0]['CCY']
    if len(ups) and len(downs):
        return f'{_names(ups)} VaR up {chg_cut}+ on the week; {_names(downs)} down'
    if len(ups):
        return f'{_names(ups)} VaR up {chg_cut}+ on the week'
    if len(downs):
        return f'{_names(downs)} VaR down {chg_cut}+ on the week'
    if len(now):
        return f'No big VaR moves this week; {now.iloc[0]["CCY"]} still carries the most'
    return 'No currency above the VaR cutoffs'


def _stats(df, unit):
    """Scoreboard: largest VaR, biggest rise, biggest fall."""
    top = df.loc[df['Var_Latest'].idxmax()]
    stats = [(f'Largest VaR  {top["CCY"]} {ms.num(top["Var_Latest"], unit)}', ms.INK)]
    rise = df.loc[df['VarChange'].idxmax()]
    if rise['VarChange'] > 0:
        stats.append((f'Biggest rise  {rise["CCY"]} {ms.num(rise["VarChange"], unit, signed=True)}', ms.RED))
    fall = df.loc[df['VarChange'].idxmin()]
    if fall['VarChange'] < 0:
        stats.append((f'Biggest fall  {fall["CCY"]} {ms.num(fall["VarChange"], unit, signed=True)}', ms.BLUE))
    return stats


def sample_data():
    """Made-up numbers in the same shape as your table, in thousands."""
    rows = [
        ('TRY', 253, 258), ('BRL', 231, 168), ('ZAR', 214, 220), ('MXN', 188, 171),
        ('JPY', 176, 112), ('CNH', 165, 150), ('KRW', 142, 149), ('EUR', 138, 140),
        ('GBP', 127, 109), ('HUF', 119, 124), ('INR', 104, 101), ('IDR', 98, 155),
        ('AUD', 95, 92), ('PLN', 88, 85), ('CLP', 84, 31), ('COP', 79, 83),
        ('CAD', 66, 70), ('CHF', 58, 72), ('TWD', 51, 49), ('SGD', 34, 36),
    ]
    df = pd.DataFrame(rows, columns=['CCY', 'Var_Latest', 'Var_1W'])
    df['VarChange'] = df['Var_Latest'] - df['Var_1W']
    return df


if __name__ == '__main__':
    plot_var_dashboard(sample_data(), as_of='2026-12-16', source='made-up sample data')
