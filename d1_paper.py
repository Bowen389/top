"""Separate TOP paper account. All prices in CNY. No broker interface."""
import csv
from copy import deepcopy
from datetime import date
from pathlib import Path

import institution_v2 as inst
from opening_prices import price_band, cents

ANCHOR = "2026-12-30"
CAPITAL = 200000.0


def blank(day):
    return dict(date=day, cash=CAPITAL, positions={}, watch=[], trades=[], orders=[], exits=[])


def qualified(r, q):
    if not q or q["prev_close"] <= 0 or q["open"] <= 0:
        return False
    band = price_band(r["tag"], r, q["prev_close"])
    return bool(band and band[0] <= cents(q["open"]) <= band[1])


def plans(state, screen):
    primary = [dict(r, origin=screen["date"], source="精选"+r["tag"])
               for r in screen["candidates"] if "n5" in r["active"]]
    delayed = []
    for w in state["watch"]:
        if -.03 <= round(w["level"]-1, 7) <= 0:
            tag = "D1-"+str(w["age"])
            delayed.append(dict(w, tag=tag, source=tag+"·"+w["branch"]))
    delayed.sort(key=lambda r:(r["age"], "SBWZ".index(r["branch"]), -r["rank_amount"], r["code"]))
    return primary, delayed


def advance(previous, prior, today, quotes, actions=None):
    day = today["date"]
    if previous["date"] != prior["date"] or day <= prior["date"]:
        raise ValueError("D1 账本日期错位")
    if not today.get("tracker") or today.get("error") or set(today.get("simulation", {})) != set(inst.MODELS):
        raise ValueError("七版机构记录尚未完整")
    state = deepcopy(previous)
    primary, delayed = plans(previous, prior)
    eligible = {r["code"] for r in prior["candidates"]
                if r["active"] and qualified(r, quotes.get(r["code"]))}
    # A fresh T+2 qualification excludes this event. A qualified T+3
    # gap consumes its T+4 retry even when the limit order never fills.
    drop = set()
    queue = {}
    for r in primary:
        if qualified(r, quotes.get(r["code"])):
            queue.setdefault(r["code"], r)
    for r in delayed:
        c = r["code"]
        q = quotes.get(c)
        if c in eligible:
            continue
        if r["age"] == 2 and q and q["open"] > q["prev_close"] > 0:
            drop.add((c, r["origin"]))
        if qualified(r, q):
            queue.setdefault(c, r)
    old = deepcopy(state["positions"])
    result = inst.settle_model(state, list(queue.values()), day, quotes, actions)
    for o in result["orders"]:
        r = queue[o["code"]]
        o.update(origin=r["origin"], source=r["source"], buy_price=round(o["price"]*1.001, 4))
        if o["filled"]:
            state["positions"][o["code"]].update(o)
    for x in result["exits"]:
        order = old[x["code"]]
        x.update(T=order["origin"], source=order["source"], buy_price=order["buy_price"],
                 buy_qty=order["size"], cost=order["cost"],
                 sell_price=round(quotes[x["code"]]["close"]*.999, 4))
        state["trades"].append(x)
    busy = set(old) | set(state["positions"])
    for model, rec in today["simulation"].items():
        busy.update(today["tracker"]["accounts"][model]["positions"])
        busy.update(x["code"] for x in rec["exits"])
    watch = []
    for w in previous["watch"]:
        c = w["code"]
        q = quotes.get(c)
        if (w["age"] >= 3 or c in busy or (c,w["origin"]) in drop
                or (w["age"] == 1 and c in eligible)
                or not inst.usable(q) or inst.blocked_name(q["name"])):
            continue
        watch.append(dict(w, age=w["age"]+1, close=q["close"],
                          peak=max(w["peak"],w["level"]*q["close"]/q["prev_close"]),
                          level=w["level"]*q["close"]/q["prev_close"]))
    seen = set()
    for r in prior["candidates"]:
        c = r["code"]
        q = quotes.get(c)
        if ("interval" not in r["models"] or c in seen or c in busy
                or not inst.usable(q) or inst.blocked_name(q["name"])):
            continue
        seen.add(c)
        watch.append(dict(code=c, name=r["name"], age=1, origin=prior["date"],
                          branch=r["tag"], rank_amount=r["rank_amount"], close=q["close"],
                          peak=q["close"]/q["prev_close"],level=q["close"]/q["prev_close"]))
    state.update(date=day, watch=watch, **result)
    return state


def render(plan):
    s = plan.get("d1_paper")
    if not s:
        return ""
    lines = ["", "## 精选D1 独立模拟仓", ""]
    if s.get("error"):
        return "\n".join(lines+["暂缓更新，待补算："+s["error"],""])
    positions = s["positions"]
    equity = s["cash"] + sum(o["size"]*o["mark"]+o["adjustment"] for o in positions.values())
    # Closed dividends are tracked outside buying power by the V2 matcher.
    equity += sum(t["adjustment"] for t in s["trades"])
    lines += [f'截至 {s["date"]} · 现金 {s["cash"]:,.2f} 元 · 权益 {equity:,.2f} 元 · 模拟收益 {equity/CAPITAL-1:+.2%} · 持仓 {len(positions)}/5 · 已平 {len(s["trades"])} 笔', "",
              "2026-12-30 收盘独立起账 20 万元。历史回放截至 12-25，123 笔，收益 +47.15%，回撤 −3.89%，夏普 3.14。历史盈亏不计入模拟本金。", "",
              "精选优先。七版漏单观察 1～3 日，累计 −3%～0% 后严格高开。次日原七版命中优先，同股不重复。每笔最多 2 万元，每天最多 2 单。按开盘价挂单，日低严格跌破才成交，下一交易日收盘退出，跌停或停牌顺延。", "",
              "### 下次开盘核对", "", "| 代码 · 名称 | 来源 | 上榜日 | 预计开盘区间（元） |", "|---|---|---|---|"]
    primary, delayed = plans(s, plan["institution_v2"])
    for r in primary+delayed:
        band = price_band(r["tag"], r)
        if band:
            lines.append(f'| {r["code"]} {r["name"]} | {r["source"]} | {r["origin"]} | {band[0]/100:.2f}～{band[1]/100:.2f} |')
    if lines[-1].startswith("|---"):
        lines.append("| 暂无 | — | — | — |")
    lines += ["", "按当日收盘估算，次日按参考前收重算。候选可与原策略重合。", ""]
    for w in s["watch"]:
        lines.append(f'- 观察第 {w["age"]} 日 · {w["code"]} {w["name"]} · {w["origin"]} {w["branch"]} · 累计 {w["level"]-1:+.2%}' + (" · 曾收高 ≥7%，留意回落" if w["peak"] >= 1.07 else ""))
    for o in s["orders"]:
        lines.append(f'- 今日委托 {o["source"]} {o["code"]} {o["name"]} {o["price"]:.2f} 元 · '+("成交" if o["filled"] else "未成交"))
    for o in positions.values():
        lines.append(f'- 持有 {o["code"]} {o["name"]} · {o["entry"]} 买入 · {o["size"]} 股 · 成本 {o["cost"]:.2f} 元')
    for x in s["exits"]:
        lines.append(f'- 今日平仓 {x["code"]} {x["name"]} · {x["pnl"]:+.2f} 元')
    day = date.fromisoformat(s["date"])
    # Current month and the five preceding calendar months.
    month = day.year*12+day.month-1-5
    start = f"{month//12:04}-{month%12+1:02}-01"
    with Path(__file__).with_name("d1_history.csv").open(encoding="utf8") as file:
        rows = [dict(r,kind="回放") for r in csv.DictReader(file)]
    rows.extend(dict(r,kind="模拟") for r in s["trades"])
    rows = [r for r in rows if start <= r["entry"] <= s["date"]]
    lines += ["","### 近六个自然月已平仓明细", "",
              f'按买入日自 {start} 起，共 {len(rows)} 笔。价格含单边千一滑点，净盈亏已扣双边万三佣金（最低 5 元）及卖出万五印花税。', "",
              "| 类型 | 上榜 | 来源 | 代码 · 名称 | 买入 | 买价 | 股数 | 卖出 | 卖价 | 盈亏元 | 净收益 |",
              "|---|---|---|---|---|---:|---:|---|---:|---:|---:|"]
    for r in reversed(rows):
        lines.append(f'| {r["kind"]} | {r["T"]} | {r["source"]} | {r["code"]} {r["name"]} | {r["entry"]} | {float(r["buy_price"]):.4f} | {r["buy_qty"]} | {r["exit"]} | {float(r["sell_price"]):.4f} | {float(r["pnl"]):+.2f} | {float(r["ret"]):+.2%} |')
    return "\n".join(lines)+"\n"
