"""Independent close-to-open paper book. Never submits orders or infers actual fills."""

import csv
import json
import math
from copy import deepcopy
from pathlib import Path
import numpy as np
import pandas as pd
from d60_engine import Engine

ROOT = Path(__file__).parent
ANCHOR = "2026-12-31"
CAPITAL = 40000
VERSION = "D60.1"


def blank():
    seed = json.loads((ROOT / "d60_seed.json").read_text(encoding="utf8"))
    return dict(
        version=VERSION,
        date=ANCHOR,
        cash=CAPITAL,
        equity=CAPITAL,
        positions={},
        trades=[],
        nav=[],
        amps=seed["amps"],
        through=seed["date"],
        actual_fill="unknown",
        picks=[],
        exits=[],
        recovered=[],
    )


def normalize(day, frame):
    if set(frame.date) != {day} or frame.code.duplicated().any():
        raise ValueError(day + " 日线日期或代码重复异常")
    f = frame.loc[
        frame.code.str.fullmatch(r"(?:000|001|002|003|600|601|603|605)\d{3}")
    ].copy()
    f = f.rename(columns={"prev_close": "pc"})
    cols = ["pc", "open", "close", "high", "low", "amount", "volume"]
    if not np.isfinite(f[cols].values).all() or f.name.isna().any():
        raise ValueError(day + " 行情字段缺失")
    f = f[(f[cols] > 0).all(axis=1)].copy()
    if len(f) < 3000 or not 0.95 < (f.amount / f.volume / f.close).median() < 1.05:
        raise ValueError(day + " 主板覆盖或量额单位异常")
    for k in cols[:5]:
        f[k] = (f[k] * 100).round().astype("int64")
    if (
        (f.high < f[["open", "close"]].max(axis=1))
        | (f.low > f[["open", "close"]].min(axis=1))
    ).any():
        raise ValueError(day + " 高低价异常")
    f["day"] = int(day.replace("-", ""))
    f["num"] = f.code.astype(int)
    f["cup"] = 0  # TDX day packages lack explicit board limits. Infer ordinary ones.
    f["st"] = (
        f.name.str.upper()
        .str.replace(" ", "", regex=False)
        .str.contains(r"ST|退|^[NCS]")
    )
    return f[cols + ["day", "num", "name", "cup", "st"]]


def fee(val, sell=False):
    return max(5.0, val * 0.0003) + val * (0.00001 + 0.0002 + (0.0005 if sell else 0))


def settle(s, day, quotes):
    s["exits"] = []
    for code, p in list(s["positions"].items()):
        q = quotes.get(code)
        if q is None:
            p["hold"] = "停牌或缺价，沿用前值"
            continue
        if p["last"] != q["pc"]:
            p["adj"] *= p["last"] / q["pc"]
            p["changes"] += 1
        p["last"] = q["close"]
        p["mark"] = p["shares"] * p["adj"] * p["last"] / 100
        if q["open"] <= (q["pc"] * 9 + 5) // 10:
            p["hold"] = "开盘跌停，顺延"
            continue
        gross = p["shares"] * p["adj"] * q["open"] / 100
        cost = fee(gross, True)
        s["cash"] += gross - cost
        pnl = gross - cost - p["basis"]
        trade = dict(
            p,
            sell=day,
            sellprice=q["open"] / 100,
            sellfee=cost,
            pnl=pnl,
            net=pnl / p["basis"] * 100,
        )
        s["trades"].append(trade)
        s["exits"].append(trade)
        del s["positions"][code]


def close_day(s, day, info, picks):
    for r in picks:
        code = r["code"]
        if not r["eligible"]:
            r["status"] = "缺口不符" if not r["band"] else "振幅不足"
            continue
        if code in s["positions"] or len(s["positions"]) >= 2:
            r["status"] = "已有持仓或满仓"
            continue
        price = r["price"]
        budget = min(20000, s["cash"])
        qty = int(budget / price / 100) * 100
        while qty > 0 and qty * price + fee(qty * price) > budget:
            qty -= 100
        if qty <= 0:
            r["status"] = "资金不足一手"
            continue
        value = price * qty
        cost = fee(value)
        s["cash"] -= value + cost
        r.update(status="假设收盘买入", shares=qty)
        s["positions"][code] = dict(
            code=code,
            name=r["name"],
            buy=day,
            rank=r["rank"],
            shares=qty,
            price=price,
            last=round(price * 100),
            basis=value + cost,
            mark=value,
            buyfee=cost,
            hold="下次开盘核算",
            adj=1.0,
            changes=0,
            actual_fill="unknown",
        )
    equity = s["cash"] + sum(p["mark"] for p in s["positions"].values())
    check = (
        CAPITAL
        + sum(t["pnl"] for t in s["trades"])
        + sum(p["mark"] - p["basis"] for p in s["positions"].values())
    )
    if s["cash"] < -1e-6 or not math.isclose(equity, check, abs_tol=0.00001):
        raise ValueError("D60 资金对账异常")
    s["nav"].append(dict(date=day, equity=equity))
    s.update(date=day, equity=equity, info=info, picks=picks)


def advance(s, day, engine):
    if day <= s["through"] or len(s["amps"]) != 60:
        raise ValueError("D60 日期重复或振幅窗口不完整")
    ymd = int(day.replace("-", ""))
    info, picks = engine.scan(ymd, s["amps"])
    s["amps"] = (s["amps"] + [r["amp"] for r in picks if r["band"]])[-60:]
    s["through"] = day
    if day <= ANCHOR:  # 12/31 contributes to the rolling cut only.
        return
    q = engine.d.loc[engine.d.day == ymd, ["num", "pc", "open", "close"]].copy()
    q.index = q.num.astype(str).str.zfill(6)
    settle(s, day, q.to_dict("index"))
    close_day(s, day, info, picks)


def run(day, cal, prior, package, prices):
    if day <= ANCHOR:
        return blank()
    cursor = cal.previous_session(day).date().isoformat()
    state = blank()
    while cursor > ANCHOR:
        saved = prior(cursor)
        if (
            saved
            and not saved.get("error")
            and saved.get("version") == VERSION
            and saved.get("date") == saved.get("through") == cursor
        ):
            state = deepcopy(saved)
            state.pop("retry_error", None)
            break
        cursor = cal.previous_session(cursor).date().isoformat()
    first = cal.session_offset(state["through"], -84)
    days = [d.date().isoformat() for d in cal.sessions_in_range(first, day)]
    missing = package(days)
    if missing:
        raise ValueError("日线缺失 " + ", ".join(sorted(missing)[:5]))
    engine = Engine(
        pd.concat(
            [
                normalize(d, pd.read_csv(prices / (d + ".csv"), dtype={"code": str}))
                for d in days
            ],
            ignore_index=True,
        )
    )
    state["recovered"] = []
    for d in days:
        if d > state["through"]:
            advance(state, d, engine)
            if ANCHOR < d < day:
                state["recovered"].append(d)
    return state


def render(s):
    lines = [
        "",
        "## 尾盘隔夜 D60 模拟仓",
        "",
        "**仅作盘后复盘** · 日线终值选股，假设按收盘价足额买入。真实成交未知，未接券商。这里的股票不加入次日买入预选。",
        "",
        "独立本金 4 万元，每笔含费最多 2 万元，最多两仓。下一交易日按开盘价模拟卖出，停牌、缺价或开盘跌停顺延。双边佣金各万三（最低 5 元）、过户费各万零点一、滑点各万二，卖出另扣万五。",
        "",
        "固定历史回放 2026-07-06 至 12-30 · 64 笔 · 收益 +14.06% · 最大回撤 −2.26% · 年化夏普 3.58。该区间参与过选型，历史收益不计入模拟账户。",
        "",
    ]
    if s.get("error"):
        return "\n".join(lines + ["**待补算，未生成本日信号** · " + s["error"], ""])
    if s.get("retry_error"):
        lines += ["本次补扫未完成，保留同日此前结果 · " + s["retry_error"], ""]
    lines += [
        f'**{s["date"]}** · 可用 {s["cash"]:,.2f} 元 · 权益 {s["equity"]:,.2f} 元 · 模拟收益 {s["equity"]/CAPITAL-1:+.2%} · 持仓 {len(s["positions"])}/2 · 已平 {len(s["trades"])} 笔',
        "",
    ]
    if s["recovered"]:
        lines += ["已补算 " + "、".join(s["recovered"]), ""]
    if s["date"] == ANCHOR:
        lines += [
            "2026-12-31 收盘空仓起账，2027-01-04 起按交易日复盘。12 月 31 日只在首次运行时补入因子窗口。",
            "",
        ]
    else:
        i = s["info"]
        lines += [
            f'主板有效样本 {i["universe"]} 只 · 炸板率 {i["broken"]:.2f}%（须低于 40%） · 评分池 {i["pool"]} 只 · 今日振幅下限 {i["bar60"]:.3f}%',
            "",
            "两模型平均分取前二，20 日相对开盘缺口均值须在 0.10%～0.30%，振幅至少达到此前 60 个缺口合格样本的三分之一分位数。未通过不递补。",
            "",
        ]
        if s["picks"]:
            lines += [
                "| 排名 | 股票 | 评分 | 相对缺口 | 振幅 | 收盘价 | 模拟股数 | 结果 |",
                "|---:|---|---:|---:|---:|---:|---:|---|",
            ]
            for r in s["picks"]:
                lines.append(
                    f'| {r["rank"]} | {r["code"]} {r["name"]} | {r["score"]:.4f} | {r["cgg20"]:.3f}% | {r["amp"]:.3f}% | {r["price"]:.2f} | {r.get("shares",0)} | {r["status"]} |'
                )
            lines += [""]
        else:
            lines += [
                (
                    "炸板率达到 40%，暂停新开仓。"
                    if i["broken"] >= 40
                    else "今日无合格候选。"
                ),
                "",
            ]
    for p in s["positions"].values():
        lines.append(
            f'- 模拟持有 {p["code"]} {p["name"]} · {p["buy"]} 收盘 {p["price"]:.2f} 元 × {p["shares"]} 股 · {p["hold"]}'
        )
    for t in s["exits"]:
        lines.append(
            f'- 今日模拟卖出 {t["code"]} {t["name"]} · 开盘 {t["sellprice"]:.2f} 元 · 净盈亏 {t["pnl"]:+.2f} 元（{t["net"]:+.2f}%）'
        )
    if any(t["changes"] for t in [*s["positions"].values(), *s["exits"]]):
        lines += ["", "参考前收发生变化，按比例估算除权影响。"]
    with (ROOT / "d60_history.csv").open(encoding="utf8") as f:
        rows = [dict(t, kind="回放") for t in csv.DictReader(f)]
    rows += [dict(t, kind="模拟") for t in s["trades"]]
    start = (
        (pd.Timestamp(s["date"]).replace(day=1) - pd.DateOffset(months=5))
        .date()
        .isoformat()
    )
    rows = [t for t in rows if start <= t["buy"] <= s["date"]]
    lines += [
        "",
        "### D60 近六个自然月已平仓明细",
        "",
        f"按买入日自 {start} 起，共 {len(rows)} 笔。价格列为原价，净盈亏已扣费及模拟滑点。完整历史见 [64 笔固定回放](../d60_history.csv)。",
        "",
        "| 类型 | 股票 | 买入日 | 收盘价 | 股数 | 卖出日 | 开盘价 | 净盈亏元 | 净收益 |",
        "|---|---|---|---:|---:|---|---:|---:|---:|",
    ]
    for t in reversed(rows):
        lines.append(
            f'| {t["kind"]} | {t["code"]} {t["name"]} | {t["buy"]} | {float(t["price"]):.2f} | {t["shares"]} | {t["sell"]} | {float(t["sellprice"]):.2f} | {float(t["pnl"]):+.2f} | {float(t["net"]):+.2f}% |'
        )
    return "\n".join(lines) + "\n"
