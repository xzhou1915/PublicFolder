"""
FX 远期 book：过去一周哪个货币对的净敞口变化最大。

输入：两份交易快照（pandas DataFrame，一周前 / 最新），列为
CobDate|Strategy|Type|Ticker|TradeDT|ValueDT|FixingDT|PS1|CCY1|Amount1|PS2|CCY2|Amount2|StartRate|AIMNr

口径：
- 净敞口 = 货币对下所有"存活"交易的名义金额之和，以 USD 计，PS1=Buy 记正、Sell 记负
  （即多基础货币为正；USD/xxx 用 Amount1，xxx/USD 用 Amount2；
  交叉盘如 EUR/HUF 用 Amount1 × 基础货币兑美元汇率，汇率由 usd_rates 传入，如 {'EUR': 1.08}）。
- 存活 = ValueDT > CobDate；NDF 还要 FixingDT > CobDate（定价后汇率已锁定，不再算 FX 敞口）。
- 变化 = 最新 − 一周前，按绝对值排序；只出现在一份快照里的货币对，另一份记 0。
- 拆解按 AIMNr 对比两份快照：新交易 / 到期交割 / NDF定价 / 提前平掉 / 金额修改 / 其他。

用法（Jupyter 里先 sys.path.append 放 mystyle.py 的文件夹）：
    tbl = exposure_dashboard(latest=df_fwd_latest, week_ago=df_fwd_1W, usd_rates={'EUR': 1.08})
        左：最新净敞口按大小排名；右：一周变化按大小排名。返回各货币对的表（USD）。

    tbl = net_exposure_change(df_prior, df_now, usd_rates)
    top = tbl.index[0]
    trades, cats = explain_change(df_prior, df_now, top)
    plot_change(tbl, top, cats, "out.png")
直接运行本文件则用编的样例数据演示。
"""
import json
import sys
from pathlib import Path

import matplotlib
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

COLUMNS = ["CobDate", "Strategy", "Type", "Ticker", "TradeDT", "ValueDT", "FixingDT",
           "PS1", "CCY1", "Amount1", "PS2", "CCY2", "Amount2", "StartRate", "AIMNr"]
CATEGORIES = ["新交易", "到期交割", "NDF定价", "提前平掉", "金额修改", "其他"]
MN = 1e6


# ---------------------------------------------------------------- 计算
def trade_exposure(df: pd.DataFrame, usd_rates=None) -> pd.DataFrame:
    """每笔交易加两列：Alive（是否还算 FX 敞口）和 ExpUSD（带符号 USD 敞口，不存活为 0）。

    usd_rates  交叉盘基础货币兑美元汇率，1 单位货币 = 多少 USD，如 {'EUR': 1.08}
    """
    d = df.copy()
    for c in ["CobDate", "TradeDT", "ValueDT", "FixingDT"]:
        d[c] = pd.to_datetime(d[c], errors="coerce")  # "None" / None -> NaT
    for c in ["Amount1", "Amount2"]:
        d[c] = pd.to_numeric(d[c])                    # SQL 读进来的 Decimal -> float
    sign = d["PS1"].str.strip().str.lower().map({"buy": 1, "sell": -1})
    if sign.isna().any():
        raise ValueError(f"PS1 不是 Buy/Sell: {d.loc[sign.isna(), 'PS1'].unique()}")
    usd = np.where(d["CCY1"] == "USD", d["Amount1"],
                   np.where(d["CCY2"] == "USD", d["Amount2"], np.nan))
    cross = np.isnan(usd)
    if cross.any():
        rates = usd_rates or {}
        missing = sorted(set(d.loc[cross, "CCY1"]) - set(rates))
        if missing:
            pairs = sorted(d.loc[cross & d["CCY1"].isin(missing), "Ticker"].unique())
            raise ValueError(f"交叉盘 {pairs} 需要基础货币兑美元的汇率（1 单位货币 = 多少 USD），"
                             f"缺 {missing}。例如 usd_rates={{'{missing[0]}': 1.08}}")
        usd = np.where(cross, d["CCY1"].map(rates).astype(float) * d["Amount1"], usd)
    is_ndf = d["Type"].str.upper().eq("NDF")
    d["Alive"] = (d["ValueDT"] > d["CobDate"]) & (~is_ndf | (d["FixingDT"] > d["CobDate"]))
    d["ExpUSD"] = np.where(d["Alive"], sign * usd, 0.0)
    return d


def net_exposure_change(prior: pd.DataFrame, now: pd.DataFrame, usd_rates=None) -> pd.DataFrame:
    """各货币对一周前 / 最新净敞口（USD）和变化，按 |变化| 从大到小排。"""
    p = trade_exposure(prior, usd_rates).groupby("Ticker")["ExpUSD"].sum()
    n = trade_exposure(now, usd_rates).groupby("Ticker")["ExpUSD"].sum()
    t = pd.concat({"一周前": p, "最新": n}, axis=1).fillna(0.0)
    t["变化"] = t["最新"] - t["一周前"]
    return t.loc[t["变化"].abs().sort_values(ascending=False, kind="stable").index]


def load_region_map(region_map):
    """JSON 路径或字典 {地区: [Strategy, ...]} -> (地区顺序, {Strategy: 地区})。"""
    if isinstance(region_map, (str, Path)):
        with open(region_map, encoding="utf-8") as f:
            region_map = json.load(f)
    by_strategy = {}
    for region, strategies in region_map.items():
        for name in strategies:
            name = str(name).strip()
            if by_strategy.get(name, region) != region:
                raise ValueError(f"Strategy {name!r} 同时出现在 {by_strategy[name]} 和 {region}")
            by_strategy[name] = region
    return list(region_map), by_strategy


def region_exposure(df: pd.DataFrame, region_map, usd_rates=None):
    """各货币对 × 地区的净敞口（USD）。映射里没有的 Strategy 记为 'Other'。

    返回 (表, 有敞口却没在映射里的 Strategy 列表)。
    """
    regions, by_strategy = load_region_map(region_map)
    d = trade_exposure(df, usd_rates)
    name = d["Strategy"].astype(str).str.strip()
    d["Region"] = name.map(by_strategy).fillna("Other")
    unmapped = sorted(name[d["Region"].eq("Other") & d["ExpUSD"].ne(0)].unique())
    t = d.pivot_table(index="Ticker", columns="Region", values="ExpUSD", aggfunc="sum", fill_value=0.0)
    order = [r for r in regions if r in t.columns] + (["Other"] if "Other" in t.columns else [])
    t = t[order]
    return t.loc[:, t.ne(0).any()], unmapped


BUCKETS = ["spot–6M", "6M–1Y", "1Y+"]
BP = 1e-4


DV01_TICKER_CCY = {"BRF"}   # DV01 里按 Ticker 单列的货币：USD/BRF 记账时 CCY2 写成 BRL，但利率风险要和 BRL 分开看


def dv01_by_currency(df: pd.DataFrame, usd_rates=None, ticker_ccy=None):
    """每种货币按期限段的 DV01（USD / bp），只算存活交易，所有账户合在一起。

    约定：DV01 = 该货币利率整体上升 1bp 时的盈亏。收到的货币是 rec（负），付出的货币是 pay（正）。
    近似：USD 名义 × 剩余年限 × 1bp，不贴现；剩余年限从 CobDate 算到 ValueDT，NDF 算到 FixingDT。
    期限段：6 个月以内（含）、6 个月到 1 年（含）、1 年以上。
    ticker_ccy 里的货币（默认 DV01_TICKER_CCY = {"BRF"}）按 Ticker 记：USD/BRF 的那条腿记为 BRF，
    即使 CCY2 列写的是 BRL。传 set() 就完全按 CCY1/CCY2 列。

    返回 (表: 货币 × [spot–6M, 6M–1Y, 1Y+, Total]，按 |Total| 从大到小; 逐腿明细)
    """
    d = trade_exposure(df, usd_rates)
    d = d[d["Alive"]].copy()
    is_ndf = d["Type"].str.upper().eq("NDF")
    end = d["FixingDT"].where(is_ndf, d["ValueDT"])
    d["Years"] = (end - d["CobDate"]).dt.days / 365.0
    six = d["CobDate"] + pd.DateOffset(months=6)
    twelve = d["CobDate"] + pd.DateOffset(months=12)
    d["Bucket"] = np.select([end <= six, end <= twelve], BUCKETS[:2], BUCKETS[2])
    leg = d["ExpUSD"] * d["Years"] * BP          # ExpUSD 带符号：买 CCY1 为正
    split = DV01_TICKER_CCY if ticker_ccy is None else set(ticker_ccy)
    parts = d["Ticker"].astype(str).str.split("/", n=1, expand=True).reindex(columns=[0, 1])
    ccy1 = parts[0].where(parts[0].isin(split), d["CCY1"])        # Ticker 里是 BRF 就记 BRF，否则用 CCY 列
    ccy2 = parts[1].where(parts[1].isin(split), d["CCY2"])
    keep = ["AIMNr", "Strategy", "Ticker", "Bucket", "Years"]
    legs = pd.concat([d[keep].assign(CCY=ccy1, DV01=-leg),         # 买入的货币 = rec = 负
                      d[keep].assign(CCY=ccy2, DV01=leg)],         # 卖出的货币 = pay = 正
                     ignore_index=True)
    t = legs.pivot_table(index="CCY", columns="Bucket", values="DV01", aggfunc="sum", fill_value=0.0)
    t = t.reindex(columns=BUCKETS, fill_value=0.0)
    t["Total"] = t.sum(axis=1)
    t = t.loc[t["Total"].abs().sort_values(ascending=False, kind="stable").index]
    t.index.name, t.columns.name = "CCY", None
    return t, legs


CCY_ALIAS = {"CNY": "CNH", "BRF": "BRL"}   # 按货币汇总敞口时并到一起：在岸人民币并入 CNH，BRF 并入 BRL


def currency_exposure(df: pd.DataFrame, usd_rates=None, region_map=None, ccy_alias=None):
    """各货币的最新净敞口（USD），正 = 多该货币。只算存活交易，所有账户合在一起。

    每笔远期拆成两条腿：买入的货币 +USD 名义，卖出的货币 −USD 名义。
    例：多 USD/TRY 2,000 万 = USD +20m、TRY −20m；EUR/HUF 拆成 EUR 和 HUF 两行。
    传了 region_map 就按每笔交易的 Strategy 拆到地区。
    ccy_alias 把几种货币并成一行，默认 CCY_ALIAS（CNY → CNH，BRF → BRL）；传 {} 就不合并。

    返回 (表: 货币 × [Net, 各地区...], 有敞口却没在映射里的 Strategy 列表)
    """
    d = trade_exposure(df, usd_rates)
    d = d[d["Alive"]]
    legs = pd.concat([d.assign(CCY=d["CCY1"], Pos=d["ExpUSD"]),       # 基础货币：买入为正
                      d.assign(CCY=d["CCY2"], Pos=-d["ExpUSD"])],     # 报价货币：方向相反
                     ignore_index=True)
    legs["CCY"] = legs["CCY"].replace(CCY_ALIAS if ccy_alias is None else ccy_alias)
    unmapped = []
    if region_map is None:
        t = legs.groupby("CCY")["Pos"].sum().to_frame("Net")
    else:
        regions, by_strategy = load_region_map(region_map)
        name = legs["Strategy"].astype(str).str.strip()
        legs["Region"] = name.map(by_strategy).fillna("Other")
        unmapped = sorted(name[legs["Region"].eq("Other") & legs["Pos"].ne(0)].unique())
        t = legs.pivot_table(index="CCY", columns="Region", values="Pos", aggfunc="sum", fill_value=0.0)
        order = [r for r in regions if r in t.columns] + (["Other"] if "Other" in t.columns else [])
        t = t[order]
        t = t.loc[:, t.ne(0).any()]
        t.insert(0, "Net", t.sum(axis=1))
    t.columns.name = None
    return t, unmapped


def explain_change(prior: pd.DataFrame, now: pd.DataFrame, ticker: str, usd_rates=None):
    """把一个货币对的变化拆到每笔交易和每个类别。返回 (逐笔表, 类别汇总)。"""
    keep = ["AIMNr", "Strategy", "Type", "Ticker", "TradeDT", "ValueDT", "FixingDT",
            "PS1", "Amount1", "StartRate", "ExpUSD"]
    p = trade_exposure(prior, usd_rates)
    n = trade_exposure(now, usd_rates)
    cob_now = n["CobDate"].max()
    m = p[keep].merge(n[keep], on="AIMNr", how="outer", suffixes=("_前", "_后"), indicator=True)
    m["ExpUSD_前"] = m["ExpUSD_前"].fillna(0.0)
    m["ExpUSD_后"] = m["ExpUSD_后"].fillna(0.0)
    for c in ["Strategy", "Type", "Ticker", "TradeDT", "ValueDT", "FixingDT", "PS1", "StartRate"]:
        m[c] = m[f"{c}_后"].combine_first(m[f"{c}_前"])
    m["变化"] = m["ExpUSD_后"] - m["ExpUSD_前"]
    m = m[(m["Ticker"] == ticker) & (m["变化"] != 0)].copy()

    def category(r):
        fixed = r["Type"] == "NDF" and pd.notna(r["FixingDT"]) and r["FixingDT"] <= cob_now
        if r["_merge"] == "right_only":
            return "新交易"
        if r["_merge"] == "left_only":
            if fixed:
                return "NDF定价"
            return "到期交割" if r["ValueDT"] <= cob_now else "提前平掉"
        # 两份都在
        if r["ExpUSD_前"] != 0 and r["ExpUSD_后"] == 0:
            if fixed:
                return "NDF定价"
            if r["ValueDT"] <= cob_now:
                return "到期交割"
        if r["ExpUSD_前"] != 0 and r["ExpUSD_后"] != 0:
            return "金额修改"
        return "其他"

    m["类别"] = m.apply(category, axis=1)
    m["类别"] = pd.Categorical(m["类别"], CATEGORIES, ordered=True)
    trades = (m.sort_values(["类别", "变化"])
               [["类别", "AIMNr", "Strategy", "Type", "TradeDT", "ValueDT", "FixingDT",
                 "PS1", "StartRate", "ExpUSD_前", "ExpUSD_后", "变化"]]
               .reset_index(drop=True))
    cats = trades.groupby("类别", observed=True)["变化"].sum()
    return trades, cats


# ---------------------------------------------------------------- 画图
def plot_change(tbl: pd.DataFrame, top: str, cats: pd.Series, path) -> None:
    from matplotlib import font_manager
    cjk = "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf"  # 中文字体
    if Path(cjk).exists():
        font_manager.fontManager.addfont(cjk)
    plt.rcParams["font.family"] = ["DejaVu Sans", "Droid Sans Fallback"]  # 英文/数字用 DejaVu，中文回退到 Droid
    plt.rcParams["axes.unicode_minus"] = False
    pos, neg, total, dim = "#2f6db3", "#d9822b", "#7f8c9d", "#c9d2de"
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13, 5.4),
                                   gridspec_kw={"width_ratios": [1, 1.3]})

    # 左：各货币对变化，最大的高亮
    s = tbl["变化"] / MN
    order = list(s.index[::-1])
    ax1.barh(order, s[order],
             color=[(pos if s[t] >= 0 else neg) if t == top else dim for t in order])
    ax1.axvline(0, color="#555", lw=0.8)
    span = s.abs().max() or 1
    for i, t in enumerate(order):
        v = s[t]
        ax1.text(v + (0.02 * span if v >= 0 else -0.02 * span), i, f"{v:+,.0f}",
                 va="center", ha="left" if v >= 0 else "right", fontsize=9)
    ax1.set_xlim(-span * 1.25, span * 1.25)
    ax1.set_title("过去一周净敞口变化（USD 百万）", fontsize=11)
    ax1.set_xlabel("正 = 多 USD 增加 / 负 = 空 USD 增加")

    # 右：最大货币对的瀑布图
    start, end = tbl.loc[top, "一周前"] / MN, tbl.loc[top, "最新"] / MN
    steps = [(k, v / MN) for k, v in cats.items() if v != 0]
    labels = ["一周前"] + [k for k, _ in steps] + ["最新"]
    # 每根柱子：(下沿, 上沿, 数值, 颜色, 标签)；正数标在上沿上方，负数标在下沿下方
    bars = [(min(0, start), max(0, start), start, total, f"{start:+,.0f}")]
    running = start
    for k, v in steps:
        bars.append((min(running, running + v), max(running, running + v), v,
                     pos if v >= 0 else neg, f"{v:+,.0f}"))
        running += v
    bars.append((min(0, end), max(0, end), end, total, f"{end:+,.0f}"))
    lo, hi = min(b[0] for b in bars), max(b[1] for b in bars)
    pad = (hi - lo) * 0.03 or 1
    level = start
    for i, (b0, b1, v, c, txt) in enumerate(bars):
        ax2.bar(i, b1 - b0, bottom=b0, color=c)
        ax2.text(i, b1 + pad if v >= 0 else b0 - pad, txt, ha="center",
                 va="bottom" if v >= 0 else "top", fontsize=9)
        if 0 < i < len(bars):  # 虚线连接上一根柱子的终点
            ax2.plot([i - 1.4, i - 0.4], [level, level], color="#999", lw=0.7, ls=":")
            level += v if i < len(bars) - 1 else 0
    ax2.axhline(0, color="#555", lw=0.8)
    ax2.set_xticks(range(len(labels)), labels)
    ax2.set_ylim(lo - 5 * pad, hi + 5 * pad)
    ax2.set_title(f"{top}：净敞口从 {start:+,.0f} 到 {end:+,.0f}，变化来自哪里（USD 百万）",
                  fontsize=11)

    for ax in (ax1, ax2):
        for sp in ("top", "right"):
            ax.spines[sp].set_visible(False)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


# ---------------------------------------------------------------- 双栏排名图（mystyle 风格）
def _mystyle():
    """找 mystyle.py：先按 sys.path，再找仓库里的 VaRDashboard 文件夹。"""
    try:
        import mystyle
    except ImportError:
        sys.path.append(str(Path(__file__).resolve().parents[2] / "VaRDashboard"))
        try:
            import mystyle
        except ImportError:
            raise ImportError("找不到 mystyle.py。先运行 sys.path.append('放 mystyle.py 的文件夹')") from None
    return mystyle


def _m(ms, usd, signed=True):
    """USD -> '−98m' / '+2.5m'。"""
    v = usd / MN
    return ms.num(v, "m", signed=signed, decimals=0 if abs(v) >= 10 else 1)


def _diverging(ms, ax, labels, values, colours, label_colours):
    """以 0 为中线的横条：正数向右、负数向左，数字标在条的末端。"""
    y = list(range(len(values)))
    ax.barh(y, values, color=colours, height=0.72)
    ax.set_yticks(y)
    ax.set_yticklabels(labels)
    ax.axvline(0, color="#9a9a9a", linewidth=0.8)
    reach = max(abs(values).max(), 1e-9) * 1.35
    ax.set_xlim(-reach, reach)
    ms.label_hbars(ax, y, values, [_m(ms, v * MN) for v in values], label_colours)
    ms.hide_value_axis(ax)
    ax.spines["left"].set_visible(False)


# 地区是并列的类别：用柔和、分得开的色相（青灰、灰绿、沙色……），避开右栏表示变大/变小的红蓝
REGION_COLOURS = ["#5f7488", "#9fb3a5", "#d4c09a", "#a99bb5", "#8fb0c0", "#c4a596"]  # 按 JSON 里的地区顺序用
OTHER_COLOUR = "#dcdfe3"                                                              # 不在映射里的 Strategy


def _text_on(colour):
    """深色底用白字，浅色底用黑字。"""
    r, g, b = matplotlib.colors.to_rgb(colour)
    return "#1f1f1f" if 0.299 * r + 0.587 * g + 0.114 * b > 0.6 else "white"


def _stacked(ms, ax, rows, regions, region_colour, legend=True, ticks=True):
    """按地区分段的横条：正的段往右叠，负的段往左叠；黑色短竖线标净值。没有敞口的行写 '–'。"""
    segs, ends, reach = [], [], 1e-9
    for yy, (_, row) in enumerate(rows.iterrows()):
        pos = neg = 0.0
        for r in regions:
            v = row[f"最新_{r}"] / MN
            if v == 0:
                continue
            start = pos if v > 0 else neg
            ax.barh(yy, v, left=start, color=region_colour[r], height=0.72)
            segs.append((yy, start, v, r))
            pos, neg = (pos + v, neg) if v > 0 else (pos, neg + v)
        ends.append((yy, pos, neg, row["最新"] / MN))
        reach = max(reach, pos, -neg)
    reach *= 1.4
    ax.set_xlim(-reach, reach)
    inner_net = {yy: net for yy, pos, neg, net in ends if pos > 0 and neg < 0}   # 净值竖线落在条中间的行
    for yy, start, v, r in segs:                          # 段够宽、且不和条中间的净值竖线重叠才写数字
        clash = yy in inner_net and abs(inner_net[yy] - (start + v / 2)) < 0.1 * reach
        if abs(v) >= 0.16 * reach and not clash:
            ax.text(start + v / 2, yy, _m(ms, v * MN), ha="center", va="center",
                    fontsize=8.5, color=_text_on(region_colour[r]), fontweight="bold")
    for yy, pos, neg, net in ends:
        if pos == 0 and neg == 0:
            ax.text(0, yy, "  no forward exposure", ha="left", va="center", fontsize=8.5, color=ms.MUTED)
            continue
        if ticks:
            ax.plot([net, net], [yy - 0.46, yy + 0.46], color=ms.INK, linewidth=2, solid_capstyle="butt")
        mixed = pos > 0 and neg < 0
        text = ("net " if mixed else "") + _m(ms, net * MN)
        ax.text(pos if net >= 0 else neg, yy, f" {text} ", va="center",
                ha="left" if net >= 0 else "right", fontsize=9.5, color=ms.INK, fontweight="bold")
    ax.set_yticks(range(len(rows)))
    ax.set_yticklabels(rows.index)
    ax.axvline(0, color="#9a9a9a", linewidth=0.8)
    ms.hide_value_axis(ax)
    ax.spines["left"].set_visible(False)
    shown = [r for r in regions if rows[f"最新_{r}"].ne(0).any()]
    if not legend:
        return
    ax.legend(handles=[plt.Rectangle((0, 0), 1, 1, color=region_colour[r]) for r in shown],
              labels=shown, loc="lower left", bbox_to_anchor=(0, 1), borderaxespad=0.2,
              ncol=max(len(shown), 1), frameon=False,
              fontsize=9, handlelength=1.2, columnspacing=1.2)


def exposure_dashboard(latest, week_ago, usd_rates=None, region_map=None, min_exposure=20e6,
                       min_move=10e6, top_n=None, highlight=3, title=None, source=None,
                       save_to="fx_exposure.png", show=True):
    """左：最新净敞口按大小排名；右：一周变化按大小排名。返回各货币对的表（USD）。

    latest, week_ago  两份交易快照（df_fwd_latest, df_fwd_1W）
    usd_rates         交叉盘基础货币兑美元汇率，1 单位货币 = 多少 USD，如 {'EUR': 1.08}
    region_map        地区映射：JSON 路径或字典 {地区: [Strategy, ...]}。给了就把左栏按地区分段上色，
                      返回的表也多出每个地区的列（最新_SG 等）
    min_exposure      左栏门槛：净敞口绝对值至少这么多 USD 才画（默认 2,000 万；0 = 全画）
    min_move          右栏门槛：一周变化绝对值至少这么多 USD 才画（默认 1,000 万；0 = 全画）
    top_n             每栏只显示前 N 个货币对（None = 全部）
    highlight         左栏给本周变化最大的几个货币对上色，和右栏对应
    title             自己写标题；不传就按数据自动写
    save_to           PNG 路径（None = 不保存）
    """
    ms = _mystyle()
    ms.use()
    tbl = net_exposure_change(week_ago, latest, usd_rates)
    cob_now = pd.to_datetime(latest["CobDate"]).max()
    cob_prior = pd.to_datetime(week_ago["CobDate"]).max()

    regions, unmapped = [], []
    if region_map is not None:
        by_region, unmapped = region_exposure(latest, region_map, usd_rates)
        by_region = by_region.reindex(tbl.index, fill_value=0.0)
        if not np.allclose(by_region.sum(axis=1), tbl["最新"]):
            raise AssertionError("各地区之和不等于净敞口")
        regions = list(by_region.columns)
        for r in regions:
            tbl[f"最新_{r}"] = by_region[r]
        palette = iter(REGION_COLOURS * 3)
        region_colour = {r: OTHER_COLOUR if r == "Other" else next(palette) for r in regions}

    exp_cut, move_cut = _m(ms, min_exposure, signed=False), _m(ms, min_move, signed=False)
    live = tbl[tbl["最新"] != 0]
    now = live[live["最新"].abs() >= min_exposure]
    now = now.loc[now["最新"].abs().sort_values(ascending=False, kind="stable").index]
    moved = tbl[tbl["变化"] != 0]
    moves = moved[moved["变化"].abs() >= min_move]    # 已按 |变化| 排好
    left_out, right_out = len(live) - len(now), len(moved) - len(moves)
    if top_n:
        now, moves = now.head(top_n), moves.head(top_n)

    def colour(t):                                    # 敞口（绝对值）变大 = 红，变小 = 蓝
        a, b = abs(tbl.loc[t, "最新"]), abs(tbl.loc[t, "一周前"])
        return ms.RED if a > b else ms.BLUE if a < b else ms.BASE
    move_colour = {t: colour(t) for t in moves.index}
    lead = list(moves.index[:highlight])

    rows = max(len(now), len(moves), 1)
    fig, (left, right) = plt.subplots(1, 2, figsize=(13, 0.32 * rows + 3.8))
    room = 18 if regions else 0                       # 地区图例放在说明文字下面、条形上面

    def head(ax, title, caption):
        ax.set_title(title, pad=26 + room)
        ax.annotate(caption, xy=(0, 1), xycoords="axes fraction", xytext=(0, 9 + room),
                    textcoords="offset points", ha="left", va="bottom", fontsize=9.5, color=ms.MUTED)

    caption = f"{exp_cut} or more either way, all strategies combined" if min_exposure else \
        "All strategies combined, largest first"
    if regions:
        caption += ". Split by region; black tick = net position"
    elif lead:
        caption += f". Coloured: the {len(lead)} biggest movers this week"
    head(left, "Largest net exposure now", caption)
    if len(now) and regions:
        _stacked(ms, left, now, regions, region_colour)
    elif len(now):
        _diverging(ms, left, now.index, now["最新"] / MN,
                   [move_colour[t] if t in lead else ms.PLAIN for t in now.index],
                   [move_colour[t] if t in lead else ms.INK for t in now.index])
    else:
        ms.empty(left, f"No pair with net exposure of {exp_cut} or more")

    head(right, "Biggest moves this week",
                   (f"Change of {move_cut} or more either way. " if min_move else "Latest minus one week earlier. ")
                   + "Red = exposure grew, blue = shrank")
    if len(moves):
        _diverging(ms, right, moves.index, moves["变化"] / MN,
                   [move_colour[t] for t in moves.index], [move_colour[t] for t in moves.index])
    else:
        ms.empty(right, f"No pair moved by {move_cut} or more")

    for ax in (left, right):
        ax.set_ylim(rows - 0.5, -0.5)                 # 两栏行距一致，最大的在最上面

    if title is None:
        if len(now) and len(moves):
            big, mover = now.index[0], moves.index[0]
            big_txt, move_txt = _m(ms, now.loc[big, "最新"]), _m(ms, moves.loc[mover, "变化"])
            if big == mover:
                title = f"{big} is the largest exposure ({big_txt}) after the week's biggest move ({move_txt})"
            else:
                title = f"{big} is the largest exposure ({big_txt}); {mover} moved most this week ({move_txt})"
        elif len(now):
            title = (f"{now.index[0]} is the largest exposure ({_m(ms, now['最新'].iloc[0])}); "
                     f"no pair moved {move_cut} or more this week")
        elif len(moves):
            title = (f"No pair above {exp_cut}; {moves.index[0]} moved most this week "
                     f"({_m(ms, moves['变化'].iloc[0])})")
        else:
            title = f"No pair above {exp_cut} and no move of {move_cut} or more this week"

    subtitle = (f"Net FX forward exposure by pair, USD millions, + = long the first currency"
                f"  |  {cob_now:%Y-%m-%d} vs {cob_prior:%Y-%m-%d}")

    stats = []
    if len(now):
        stats.append((f"Largest  {now.index[0]} {_m(ms, now['最新'].iloc[0])}", ms.INK))
    if len(moves):
        stats.append((f"Biggest move  {moves.index[0]} {_m(ms, moves['变化'].iloc[0])}",
                      move_colour[moves.index[0]]))
    g_now, g_prior = tbl["最新"].abs().sum(), tbl["一周前"].abs().sum()
    stats.append((f"Gross  {_m(ms, g_now, signed=False)}  ({_m(ms, g_now - g_prior)} on the week)",
                  ms.RED if g_now > g_prior else ms.BLUE if g_now < g_prior else ms.INK))

    notes = []
    if source:
        notes.append(f"Source: {source}.")
    notes.append("Exposure = live trades' first-currency notional in USD, Buy +, Sell " + ms.MINUS +
                 ". Live: ValueDT after CobDate; NDFs also need FixingDT after CobDate. "
                 "Gross = sum of the absolute pair exposures.")
    if unmapped:
        notes.append("Other = strategies not in the region map: " + ", ".join(unmapped) + ".")
    if usd_rates:
        notes.append("Cross pairs converted to USD at " +
                     ", ".join(f"1 {k} = {v:g} USD" for k, v in usd_rates.items()) + ".")
    if left_out or right_out:
        notes.append(f"Left panel leaves out {left_out} pairs under {exp_cut}; "
                     f"right panel leaves out {right_out} that moved less than {move_cut}.")
    if top_n:
        notes.append(f"Showing the top {top_n} pairs in each panel.")
    ms.finish(fig, title, subtitle, stats, notes)

    if save_to:
        fig.savefig(save_to)
    if show:
        plt.show()
    else:
        plt.close(fig)
    return tbl


# ---------------------------------------------------------------- DV01 表格图（mystyle 风格）
def _k(ms, v):
    """USD -> '−10.0k'；接近 0 写 '–'。"""
    return "–" if abs(v) < 0.5 else ms.num(v / 1e3, "k", signed=True, decimals=1)


def dv01_dashboard(latest, usd_rates=None, ticker_ccy=None, min_dv01=5000, title=None, source=None,
                   save_to="fx_dv01.png", show=True):
    """左：每种货币分期限段的 DV01 表；右：合计 DV01 的横条。返回完整的 DV01 表（USD / bp）。

    约定：利率上升 1bp 时的盈亏，rec 为负、pay 为正。算法见 dv01_by_currency。
    min_dv01  只画合计 DV01 绝对值至少这么多 USD/bp 的货币（默认 5k；0 = 全画）。返回的表不受影响。
    """
    ms = _mystyle()
    ms.use()
    t, legs = dv01_by_currency(latest, usd_rates, ticker_ccy)
    cob = pd.to_datetime(latest["CobDate"]).max()
    split = sorted(set(t.index) & (DV01_TICKER_CCY if ticker_ccy is None else set(ticker_ccy)))
    full, t = t, t[t["Total"].abs() >= min_dv01]          # t = 画出来的行；full = 全部
    split = [c for c in split if c in t.index]            # 脚注只解释画出来的行
    cut = ms.num(min_dv01 / 1e3, "k", decimals=0 if min_dv01 % 1000 == 0 else 1)
    n = max(len(t), 1)
    fig, (tab, bar) = plt.subplots(1, 2, figsize=(13, 0.42 * n + 3.6), sharey=True,
                                   gridspec_kw={"width_ratios": [1.25, 1]})
    tab.set_ylim(n - 0.5, -1.1)                       # 第 -1 行放表头
    head_y = -0.8

    # 左：表格
    tab.set_xlim(0, 1)
    tab.axis("off")
    cols = [("Currency", 0.02, "left")] + [(b, x, "right") for b, x in zip(BUCKETS, (0.42, 0.62, 0.81))] \
        + [("Total", 0.99, "right")]
    for name, x, ha in cols:
        tab.text(x, head_y, name, ha=ha, va="center", fontsize=9.5, fontweight="bold", color=ms.MUTED)
    for i, (ccy, row) in enumerate(t.iterrows()):
        tab.text(0.02, i, ccy, ha="left", va="center", fontsize=10.5, color=ms.INK)
        for b, x in zip(BUCKETS, (0.42, 0.62, 0.81)):
            txt = _k(ms, row[b])
            tab.text(x, i, txt, ha="right", va="center", fontsize=10,
                     color=ms.MUTED if txt == "–" else ms.INK)
        tab.text(0.99, i, _k(ms, row["Total"]), ha="right", va="center", fontsize=10.5,
                 fontweight="bold", color=ms.INK)

    if not len(t):
        tab.text(0.5, 0, f"No currency with total DV01 of {cut} or more", ha="center", va="center",
                 fontsize=11, color=ms.MUTED)

    # 右：合计的横条，负 = rec 在左，正 = pay 在右
    if len(t):
        bar.barh(range(len(t)), t["Total"] / 1e3, color=ms.BASE, height=0.6)
        reach = max(t["Total"].abs().max() / 1e3, 1e-9) * 1.15
        bar.set_xlim(-reach, reach)
    bar.axvline(0, color="#9a9a9a", linewidth=0.8)
    ms.hide_value_axis(bar)
    bar.spines["left"].set_visible(False)
    bar.tick_params(axis="y", left=False, labelleft=False)
    bar.text(0.0, head_y, "← rec", transform=bar.get_yaxis_transform(), ha="left", va="center",
             fontsize=9.5, fontweight="bold", color=ms.MUTED)
    bar.text(1.0, head_y, "pay →", transform=bar.get_yaxis_transform(), ha="right", va="center",
             fontsize=9.5, fontweight="bold", color=ms.MUTED)

    for ax in (tab, bar):                             # 表头下一条线，各行之间淡线
        ax.axhline(-0.5, color=(0, 0, 0, 0.3), linewidth=0.8)
        for i in range(n):
            ax.axhline(i + 0.5, color=(0, 0, 0, 0.08), linewidth=0.8)

    if title is None and len(full):
        ccy = full.index[0]
        total = full["Total"].iloc[0]
        side = "receiving" if total < 0 else "paying"
        bucket = full.loc[ccy, BUCKETS].abs().idxmax()
        title = f"Largest rate risk is {side} {ccy} rates, {abs(total) / 1e3:,.1f}k per bp, mostly {bucket}"
    elif title is None:
        title = "No live FX forward rate risk"
    subtitle = (f"FX forward DV01 by currency and tenor, USD per bp, as of {cob:%Y-%m-%d}"
                + (f"; currencies with a total of {cut} or more either way" if min_dv01 else "")
                + ". Negative = rec, positive = pay")

    stats = []
    if len(full):
        ccy, total = full.index[0], full["Total"].iloc[0]
        stats.append((f"Largest  {ccy} {_k(ms, total)} ({'rec' if total < 0 else 'pay'})", ms.INK))
        if "USD" in full.index and ccy != "USD":
            usd = full.loc["USD", "Total"]
            stats.append((f"USD  {_k(ms, usd)} ({'rec' if usd < 0 else 'pay'})", ms.INK))
        beyond = legs.loc[legs["Bucket"] == "1Y+", "AIMNr"].nunique()
        stats.append((f"Beyond 1Y  {beyond} trade{'s' if beyond != 1 else ''}", ms.INK))

    notes = []
    if source:
        notes.append(f"Source: {source}.")
    if len(full) > len(t):
        notes.append(f"Leaves out {len(full) - len(t)} currencies with total DV01 under {cut} either way.")
    notes.append("DV01 = P&L for a +1bp parallel move in that currency's rates. Approximation: USD notional "
                 "× years to ValueDT (NDFs: FixingDT) × 1bp, no discounting.")
    notes.append("Each forward has two legs: the currency bought is rec, the currency sold is pay. "
                 "Buckets: up to 6M, 6M to 1Y, beyond 1Y. Live trades, all strategies combined.")
    if split:
        notes.append("; ".join(f"{c} = trades with {c} in the ticker, shown apart even where the currency "
                               f"column says otherwise" for c in split) + ".")
    if usd_rates:
        notes.append("Cross pairs converted to USD at " +
                     ", ".join(f"1 {k} = {v:g} USD" for k, v in usd_rates.items()) + ".")
    ms.finish(fig, title, subtitle, stats, notes)

    if save_to:
        fig.savefig(save_to)
    if show:
        plt.show()
    else:
        plt.close(fig)
    return full                                       # 完整的表，包括没画出来的货币


# ---------------------------------------------------------------- 样例数据
#  AIMNr  Strategy           Type   Ticker     TradeDT       ValueDT       PS1  CCY1百万 StartRate 出现在
SAMPLE = [
    (72001, "HKD Directional", "DF",  "USD/HKD", "2026-02-11", "2027-02-11", "Buy",  50, 7.7650,  "both"),
    (72002, "HKD Directional", "DF",  "USD/HKD", "2026-06-15", "2026-12-11", "Sell", 30, 7.7820,  "prior"),  # 本周到期
    (72003, "HKD Directional", "DF",  "USD/HKD", "2026-09-01", "2027-03-01", "Buy",  20, 7.7710,  "both"),
    (72004, "HKD Directional", "DF",  "USD/CNH", "2026-10-20", "2027-01-20", "Sell", 15, 7.0850,  "both"),
    (72005, "CNH Directional", "DF",  "USD/CNH", "2026-07-10", "2027-01-12", "Buy",  40, 7.1020,  "both"),
    (72006, "CNH Directional", "DF",  "USD/CNH", "2026-11-03", "2027-05-03", "Sell", 25, 7.0680,  "prior"),  # 本周提前平掉
    (72007, "CNH Directional", "DF",  "USD/CNH", "2026-11-20", "2026-12-10", "Buy",  30, 7.0950,  "prior"),  # 本周到期
    (72008, "CNH Directional", "DF",  "USD/CNH", "2026-12-01", "2027-06-01", "Sell", 10, 7.0420,  "both"),   # 本周改成 18
    (72009, "Asia NDF",        "NDF", "USD/KRW", "2026-09-08", "2026-12-16", "Buy",  20, 1438.50, "both"),   # 12-14 已定价
    (72010, "Asia NDF",        "NDF", "USD/KRW", "2026-10-01", "2027-04-01", "Sell", 15, 1452.00, "both"),
    (72011, "Asia NDF",        "NDF", "USD/TWD", "2026-08-18", "2027-02-18", "Buy",  25, 31.62,   "both"),
    (72012, "Asia NDF",        "NDF", "USD/INR", "2026-11-11", "2027-01-11", "Sell", 10, 89.40,   "both"),
    (72013, "Asia NDF",        "NDF", "USD/TWD", "2026-09-08", "2026-12-10", "Sell", 12, 31.85,   "prior"),  # 一周前当天已定价
    (72014, "G10 Hedge",       "DF",  "USD/JPY", "2026-09-15", "2027-03-15", "Sell", 30, 149.80,  "both"),
    (72015, "G10 Hedge",       "DF",  "USD/SGD", "2026-10-05", "2027-01-05", "Buy",  12, 1.2930,  "both"),
    (72016, "HUF Directional", "DF",  "EUR/HUF", "2026-10-14", "2027-04-14", "Sell", 20, 402.50,  "both"),   # 交叉盘
    (72017, "XOF Hedge",       "DF",  "EUR/XOF", "2026-08-03", "2027-02-03", "Buy",  12, 655.957, "both"),   # 交叉盘
    (72018, "LATAM Macro",     "DF",  "USD/HKD", "2026-11-04", "2027-05-04", "Sell", 15, 7.7710,  "both"),   # 和 HKD 账户方向相反
    (72019, "CNH Directional", "NDF", "USD/CNY", "2026-11-10", "2027-02-10", "Sell", 30, 7.0500,  "both"),   # 按货币汇总时并入 CNH
    (72020, "LATAM Macro",     "NDF", "USD/BRF", "2026-11-20", "2027-01-20", "Buy",  18, 5.4200,  "both"),   # CCY2 记成 BRL；DV01 单列 BRF
    (72021, "LATAM Macro",     "NDF", "USD/BRL", "2026-12-01", "2027-06-01", "Sell", 12, 5.4700,  "both"),
    # FX swap：近端和远端方向相反、金额相同，汇率敞口抵消，但利率风险（DV01）不抵消
    (72201, "HKD Directional", "DF",  "USD/HKD", "2026-12-01", "2027-01-15", "Buy",  100, 7.7700, "both"),   # 近端 1M
    (72202, "HKD Directional", "DF",  "USD/HKD", "2026-12-01", "2027-12-15", "Sell", 100, 7.7350, "both"),   # 远端 1Y
    (72203, "CNH Directional", "DF",  "USD/CNH", "2026-11-25", "2027-03-15", "Sell",  50, 7.0600, "both"),   # 近端 3M
    (72204, "CNH Directional", "DF",  "USD/CNH", "2026-11-25", "2028-06-15", "Buy",   50, 6.9100, "both"),   # 远端 18M
    (72205, "HUF Directional", "DF",  "EUR/HUF", "2026-11-18", "2027-02-15", "Buy",   20, 401.00, "both"),   # 近端 2M
    (72206, "HUF Directional", "DF",  "EUR/HUF", "2026-11-18", "2028-12-15", "Sell",  20, 420.50, "both"),   # 远端 2Y
    # 本周新做
    (72101, "CNH Directional", "DF",  "USD/CNH", "2026-12-10", "2027-03-10", "Sell", 60, 7.0310,  "now"),
    (72102, "CNH Directional", "DF",  "USD/CNH", "2026-12-14", "2027-06-14", "Sell", 35, 7.0150,  "now"),
    (72103, "Asia NDF",        "NDF", "USD/KRW", "2026-12-11", "2027-03-11", "Buy",  25, 1446.00, "now"),
    (72104, "Asia NDF",        "NDF", "USD/INR", "2026-12-09", "2027-02-09", "Buy",   8, 89.95,   "now"),
    (72105, "G10 Hedge",       "DF",  "USD/JPY", "2026-12-11", "2027-03-15", "Buy",  10, 151.20,  "now"),
    (72106, "HKD Directional", "DF",  "USD/HKD", "2026-12-14", "2027-06-14", "Buy",  25, 7.7600,  "now"),
    (72107, "HKD Directional", "DF",  "USD/CNH", "2026-12-15", "2027-01-15", "Sell", 10, 7.0280,  "now"),
    (72108, "HUF Directional", "DF",  "EUR/HUF", "2026-12-11", "2027-03-11", "Sell", 15, 398.20,  "now"),
]
SAMPLE_AMEND_NOW = {72008: 18}  # 最新快照里改了金额（USD 百万）
SAMPLE_USD_RATES = {"EUR": 1.08}  # 编的：1 EUR = 1.08 USD
SAMPLE_BOOKED_CCY = {"BRF": "BRL"}  # 真实数据里 USD/BRF 的 CCY2 列写的是 BRL
SAMPLE_REGION_MAP = {               # 编的；XOF Hedge 故意不放，会归到 Other
    "SG": ["CNH Directional", "Asia NDF"],
    "CH": ["HKD Directional", "G10 Hedge", "HUF Directional"],
    "LATAM": ["LATAM Macro"],
}
COB_PRIOR, COB_NOW = "2026-12-08", "2026-12-15"


def make_sample():
    def row(t, cob, usd_mn):
        aim, book, typ, tic, tdt, vdt, ps, _, rate, _ = t
        ccy1, ccy2 = (SAMPLE_BOOKED_CCY.get(c, c) for c in tic.split("/"))   # 像真实数据：USD/BRF 记成 BRL
        amt1 = usd_mn * MN
        fix = (pd.Timestamp(vdt) - pd.offsets.BDay(2)).strftime("%Y-%m-%d") if typ == "NDF" else None
        return [cob, book, typ, tic, tdt, vdt, fix, ps, ccy1, amt1,
                "Sell" if ps == "Buy" else "Buy", ccy2, round(amt1 * rate, 2), rate, aim]

    prior = [row(t, COB_PRIOR, t[7]) for t in SAMPLE if t[9] in ("both", "prior")]
    now = [row(t, COB_NOW, SAMPLE_AMEND_NOW.get(t[0], t[7])) for t in SAMPLE if t[9] in ("both", "now")]
    return pd.DataFrame(prior, columns=COLUMNS), pd.DataFrame(now, columns=COLUMNS)


if __name__ == "__main__":
    matplotlib.use("Agg")
    out = Path(__file__).resolve().parent
    prior, now = make_sample()
    prior.to_csv(out / "sample_trades_20261208.csv", index=False)
    now.to_csv(out / "sample_trades_20261215.csv", index=False)

    tbl = net_exposure_change(prior, now, SAMPLE_USD_RATES)
    top = tbl.index[0]
    trades, cats = explain_change(prior, now, top, SAMPLE_USD_RATES)
    assert abs(cats.sum() - tbl.loc[top, "变化"]) < 1e-6, "拆解加总不等于总变化"

    pd.set_option("display.width", 200)
    print("== 各货币对净敞口（USD 百万）==")
    print((tbl / MN).round(1).to_string())
    print(f"\n== {top} 按类别 ==")
    print((cats / MN).round(1).to_string())
    print(f"\n== {top} 按 book ==")
    print((trades.groupby("Strategy")["变化"].sum() / MN).round(1).to_string())
    print(f"\n== {top} 逐笔 ==")
    t = trades.copy()
    for c in ["ExpUSD_前", "ExpUSD_后", "变化"]:
        t[c] = (t[c] / MN).round(1)
    for c in ["TradeDT", "ValueDT", "FixingDT"]:
        t[c] = t[c].dt.strftime("%Y-%m-%d").fillna("—")
    print(t.to_string())

    exposure_dashboard(latest=now, week_ago=prior, usd_rates=SAMPLE_USD_RATES,
                       source="made-up sample data", save_to=out / "fx_exposure.png", show=False)
    print(f"\n图: {out / 'fx_exposure.png'}")

    (out / "sample_region_map.json").write_text(json.dumps(SAMPLE_REGION_MAP, indent=2), encoding="utf-8")
    by_region = exposure_dashboard(latest=now, week_ago=prior, usd_rates=SAMPLE_USD_RATES,
                                   region_map=out / "sample_region_map.json",
                                   source="made-up sample data",
                                   save_to=out / "fx_exposure_by_region.png", show=False)
    print("\n== 最新净敞口按地区（USD 百万）==")
    print((by_region.filter(like="最新") / MN).round(1).to_string())
    print(f"图: {out / 'fx_exposure_by_region.png'}")

    dv = dv01_dashboard(now, usd_rates=SAMPLE_USD_RATES, source="made-up sample data",
                        save_to=out / "fx_dv01.png", show=False)
    print("\n== DV01（USD / bp，rec 为负）==")
    print(dv.round(0).to_string())
    print(f"图: {out / 'fx_dv01.png'}")
    plot_change(tbl, top, cats, out / "weekly_exposure_change.png")
    print(f"\n图: {out / 'weekly_exposure_change.png'}")
