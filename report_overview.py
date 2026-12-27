"""Single source for the Markdown and machine-readable opening conditions."""
from opening_prices import price_band
from institution_v2 import MODELS, ROUTES, MAX_ORDERS, MAX_HOLDINGS

# Fixed historical reference, not the forward paper account.
REFERENCE = {
    # trades, mean, win, total account return, max drawdown, annualized Sharpe
    "strict": (26,3.91,61.54,8.89,1.37,1.32),
    "n5": (66,5.23,66.67,31.60,3.45,2.56),
    "guard": (70,4.70,64.29,30.08,2.93,2.40),
    "balance": (97,3.20,57.73,28.09,8.24,2.02),
    "wide": (108,1.51,56.48,13.33,4.46,1.03),
    "linked": (123,2.76,59.35,30.77,3.53,1.99),
    "interval": (148,2.55,58.78,33.19,5.16,2.01),
}
RULES = {
    "S": ("原席位条件，涨幅 ≥5%，排除首板，5日涨幅 <40%", "平开或高开"),
    "B": ("连续至少两日收盘涨停，允许卖榜有机构", "−3% 至 <0%，守住 T 日成交均价"),
    "W": ("原席位条件，涨幅 <5%，收盘低于成交均价，未收涨跌停", "−3% 至 <0%"),
    "Z": ("三日累计净买，沿用 S 形态，扩展和高频限无单日榜", "平开或高开"),
}
LEGACY = {
    "lh": ("原龙虎榜", "涨幅 ≥5%，合格买额 >2000 万，卖榜无机构", "避开涨跌停", "单股 ≤权益 1/3", "T+2 收盘"),
    "v3": ("V3 动量", "969 池，沪深300 ≥MA20，量价命中 ≥1 项", "−5% 至 +6%", "最多 5 仓", "T+3 开盘"),
    "s2": ("S2 标准5日", "首板后第 7–9 日再启动，市值 <300 亿", "低于 T 收盘×1.0985", "最多 4 仓", "T+2 收盘或止损"),
    "bf": ("BF / G3", "A 档优先，3050 指数 ≥MA20 才可走 BF", "BF ≤+8%，无 BF 再判 G3", "BF 每日 A2/B1，G3 限 1 仓，共 4 仓", "T+2 收盘，涨停最多延 3 日"),
    "fb": ("FB 双档", "中证1000 <MA20，首板成交 ≥1 亿，位置 <1", "C2 −2.5% 至 +5%，C1 −5% 至 −2%", "最多 4 仓，C2 优先", "T+2 收盘"),
}
GAP = {"C1":"−5% 至 −2%", "C2":"−2.5% 至 +5%", "bf":"≤+8%",
       "g3_after_bf":">+8%，全池无 BF", "g3":"全池无 BF，避涨跌停"}
def cell(x):
    return str(x).replace("|","&#124;").replace("\n"," ").replace("<","&lt;").replace(">","&gt;")

def table(head, rows):
    return ["| "+" | ".join(map(cell,r))+" |" for r in [head,["---"]*len(head),*rows]]+[""]

def band_text(row):
    if row["min_fen"] is None:
        return "无有效区间"
    return f'{row["min_fen"]/100:.2f}–{row["max_fen"]/100:.2f}'

def opening_plan(plan, book):
    out = []
    def add(row, key, route, source, gap, priority, exit_rule, status="", **fields):
        band = price_band(route,row)
        low,high = band if band else (None,None)
        out.append(dict(strategy=key,route=route,code=row["code"],name=row["name"],
                        source=source,close=row.get("signal_close_raw",row.get("close")),
                        min_fen=low,max_fen=high,gap_rule=gap,priority=priority,exit=exit_rule,
                        status=status if band else "无有效价",**fields))
    inst = plan.get("institution_v2",{})
    if not (inst.get("error") or inst.get("retry_error")):
        for row in inst.get("candidates",[]):
            tag = row["tag"]
            active,off = [],[]
            for k in row["active"]:
                acct = inst["tracker"]["accounts"][k]
                if row["code"] in acct["positions"] or len(acct["positions"])>=MAX_HOLDINGS:
                    off.append(k)
                else:
                    active.append(k)
            label = "、".join(MODELS[k][0] for k in active)
            no_trade = (["休眠 "+"、".join(MODELS[k][0] for k in row["resting"])] if row["resting"] else [])
            if off:
                no_trade.append("持仓限制 "+"、".join(MODELS[k][0] for k in off))
            reason = " / ".join(no_trade)
            cond = RULES[tag][1]
            if tag=="B":
                cond += f'（均价 {row["vwap"]:.4f}）'
            source = "机构 "+tag+" · "+ROUTES[tag]+(" · "+label if label else "")
            detail = f'净买 {row["net"]/10000:,.0f} 万'
            if reason:
                detail += " / "+reason
            add(row,"institution_v2",tag,source,cond,detail,"T+2 收盘",
                "" if active else "仅跟踪",models=active,resting=row["resting"],held=off)
    for key,(name,_,gap,_,exit_rule) in LEGACY.items():
        section = plan["strategies"].get(key,{})
        if section.get("error") or section.get("retry_error"):
            continue
        meta = section.get("meta",{})
        account = book["accounts"][key]
        pos = account["positions"]
        for rank,row in enumerate(section.get("candidates",[]),1):
            held = row["code"] in pos
            if key=="v3" and held and pos[row["code"]]["due"]<=plan["next_session"]:
                held = False # due V3 positions exit at the auction if tradable
            status = "同股在仓" if held else ""
            if key in ("bf","fb","s2") and len(pos)>=4:
                status = "满仓"
            if key=="v3" and sum(p["due"]>plan["next_session"] for p in pos.values())>=5:
                status = "满仓"
            flag = "暂定，待复核" if section.get("provisional") else ""
            priority = f"第 {rank}"+(" · "+flag if flag else "")
            if key=="bf":
                both = bool(meta.get("market_gate_pass") and row.get("bf_static_ok"))
                category = row["category"]
                if both:
                    add(row,key,"bf","BF · "+category,GAP["bf"],priority,exit_rule,status)
                route = "g3_after_bf" if both else "g3"
                locked = any(p.get("route")=="g3" for p in pos.values())
                add(row,key,route,"G3 · "+category,GAP[route],priority,exit_rule,
                    status or ("G3 在仓" if locked else ""))
            elif key=="fb":
                route = "C2" if row["pos60_med"]<.7 else "C1"
                add(row,key,route,"FB_DUAL · "+route,GAP[route],"同档低开优先",exit_rule,
                    status or ("回撤暂停" if account.get("drawdown_halt") else ""))
            else:
                if key=="lh":
                    name2 = name+" · "+row.get("n3_tag","") if row.get("n3_tag","").startswith(("★","N3")) else name
                elif key=="v3":
                    name2 = name+f' · {row["strength"]} 项'
                else:
                    name2 = name
                add(row,key,key,name2,gap,priority,exit_rule,status)
    return out

def gate_text(inst,n):
    g = inst.get("gates",{}).get(str(n))
    if not g or g["mean"] is None:
        return "待核验"
    return f'近 {n} 笔 {g["mean"]:+.2%} · '+("启用" if g["allow"] else "暂停")

def version_table(inst, rows):
    result = []
    for k,(name,tags,n) in MODELS.items():
        a = inst.get("tracker",{}).get("accounts",{}).get(k)
        count = len({r["code"] for r in rows if k in r.get("models",[]) and not r["status"]})
        open_count = str(len(a["positions"])) if a else "—"
        gate = gate_text(inst,n) if n else "常开"
        if k=="interval":
            gate += "，Z 独立"
        if k=="linked":
            gate += "，Z 同步"
        if inst.get("error") or inst.get("retry_error") or not a:
            gate = "待核验"
        trades,mean,win,total,dd,sharpe=REFERENCE[k]
        result.append([name, "、".join(tags), gate, open_count+f"/{MAX_HOLDINGS}",count if gate != "待核验" else "—",
                       trades,f"{mean:+.2f}%",f"{win:.2f}%",f"{total:+.2f}%",f"−{dd:.2f}%",f"{sharpe:.2f}"])
    return table(["机构版本","来源","新增分支状态","持仓","预选","回测笔数","均笔","胜率","账户收益","回撤","夏普"],result)

def legacy_table(plan,book):
    result=[]
    for key,(name,signal,gap,size,exit_rule) in LEGACY.items():
        section=plan["strategies"][key]
        acct=book["accounts"][key]
        meta=section["meta"]
        flag = "待核验" if section.get("error") or section.get("retry_error") else "暂定" if section.get("provisional") else "已扫"
        if flag=="已扫":
            if key=="fb" and acct.get("drawdown_halt"):
                flag="回撤暂停"
            elif key=="fb" and meta.get("B_MA20", -1)>=0:
                flag="指数拦截"
            elif key=="bf":
                flag="先 BF" if meta.get("market_gate_pass") else "仅 G3"
                if any(p.get("route")=="g3" for p in acct["positions"].values()):
                    flag += "，G3 在仓"
            elif key=="v3" and meta.get("gate_allow") is False:
                flag="指数拦截"
        n="—" if flag=="待核验" else len(section["candidates"])
        result.append([name,signal,gap,size,exit_rule,flag,len(acct["positions"]),n])
    return table(["原策略","盘后条件","次日开盘条件","上限","退出","状态","持仓","初筛"],result)

def rows_table(rows):
    return table(["代码","名称","来源策略 · 分支 / 版本","T 收盘","次日开盘触发区间（元）","触发条件","顺位 / 说明","退出"],
                 [[f'`{r["code"]}`',r["name"],r["source"],f'{r["close"]:.2f}',
                   "**"+band_text(r)+"**",r["gap_rule"],r["priority"],r["exit"]] for r in rows])

def overview(plan,book,notes=""):
    inst = plan.get("institution_v2",{})
    rows = opening_plan(plan,book)
    plan["opening_plan"] = rows
    trade = [r for r in rows if not r["status"]]
    blocked = [r for r in rows if r["status"]]
    codes = lambda rs: len({r["code"] for r in rs})
    v2 = codes(r for r in trade if r["strategy"]=="institution_v2")
    legacy = codes(r for r in trade if r["strategy"]!="institution_v2")
    v2_label = "待核验" if inst.get("error") or inst.get("retry_error") or not inst else f"{v2} 只"
    gaps = plan.get("data_gaps",[])
    data = "部分待核验" if gaps else "已扫描"
    lines = [f'# 盘后策略日报 · {plan["date"]}',"",
             f'> **执行日 {plan["next_session"]}**　｜　机构 V2 **{v2_label}**　｜　原策略 **{legacy} 只**　｜　合计去重 **{codes(trade)} 只**　｜　{data}',""]
    lines += ["[直接查看次日预选](#次日预选) · [当日扫描明细]("+plan["date"]+".json)", ""]
    if notes:
        lines += [f"> {notes}",""]
    if gaps:
        missing = plan["strategies"].get("lh",{}).get("meta",{}).get("data_gaps",[])
        isolated = "龙虎榜已隔离 " + "、".join(r["code"]+" "+r.get("name","") for r in missing) + "。" if missing else ""
        lines += ["> "+isolated+"表内只列已取得的结果。待核验项见下方，不能按零信号处理。",""]
    lines += ["## 策略参数与今日状态","",
              "**机构净买 V2**　主板非 ST，同一披露期内机构净买严格超过 2,000 万元，其他榜期净卖则排除。S 常开。均衡、精选、扩展和高频按不暂停版 B、W 截至当日已平仓的最近 N 笔净收益均值判定，均值 ≤0 时暂停对应分支，转正后恢复。",""]
    lines += version_table(inst,rows)
    lines += [f"各版本每天最多 {MAX_ORDERS} 单、最多 {MAX_HOLDINGS} 仓。持仓和预选为当日数据。右侧历史回测固定为 2024-01-02 至 2026-12-25，含费，回看窗口经过历史筛选。预选按版本去重，版本之间有重合。",""]
    if not (inst.get("error") or inst.get("retry_error")) and inst.get("gates"):
        stats = []
        for n in (5,10):
            g = inst["gates"][str(n)]
            if g["count"] == n:
                stats.append(f'近 {n} 笔均值 **{g["mean"]:+.2%}**、胜率 {g["win"]:.0%}')
        if stats:
            lines += ["B、W 模拟平仓　" + "　｜　".join(stats), ""]
    lines += table(["机构来源","信号日条件","次日开盘条件"],[[tag+" · "+ROUTES[tag],*params] for tag,params in RULES.items()])
    lines += ["原席位条件要求卖榜无机构，深市单席买入超 2,000 万且同席零卖，沪市同披露买榜机构合计超 2,000 万。原宽版在单日榜和三日榜中按合格买额择一。沪市净额仅按公开买卖榜计算，深市双榜相同买卖金额组合只计一次。","",
              "**原策略**　各自独立模拟，N3 和量价仅标注原龙虎榜来源，不重复开仓。",""]
    lines += legacy_table(plan,book)
    lines += ["<details><summary>展开原策略的量价、评分和分档参数</summary>", ""]
    lines += table(["来源","筛选细则"], [
        ["原龙虎榜", "按合格买入额降序。量价标签要求成交量低于前 20 日均量 3 倍，复权收盘低于前 120 日最低价 4 倍。"],
        ["N1 / N3 标签", "原龙虎榜基础上要求有成交，剔除前一日已入基础池和涨幅 ≥7% 且 <9% 的股票。深市只留单机构零卖，N3 还要求换手 >10%。"],
        ["V3", "涨幅 >2% 且成交量 >前 5 日均量 2 倍计 1 项。收盘不低于前 60 日最高收盘且成交量 >前 60 日均量 1.5 倍、1.2 倍分别计 1 项。先按项数，再按涨幅降序。"],
        ["S2", "前 10 日无板，首板涨幅 ≥9.85%、量 ≥前 5 日均量 2 倍。次日涨幅 ≤5%、量 ≥首板 80%。随后 5 日均量 ≤次日 60%、对数成交量斜率为负、收盘守住首板收盘 97%。第 7–9 日首次阳线放量 ≥调整均量 1.5 倍时涨幅须 ≥2%。买入后止损 5%。"],
        ["BF / G3", "收盘 ≥3 元，前 20 日均额 ≥3,000 万，T−6 至 T−2 至少一板。昨日收阴或炸板，今日收盘涨停并反包昨日实体。前述区间恰好一板、均额 ≥2.5 亿、今日未低开各 1 分。A 为 3 分、B 为 2 分。BF 另需均额 ≥2 亿且昨日未炸板。"],
        ["FB_DUAL", "要求在含当日的 120 个交易日窗口首日已上市，首板非涨停开盘。位置为昨日复权收盘除以前 60 日复权收盘中位数。C2 <0.7，C1 ≥0.7 且 <1。"],
    ])
    lines += ["</details>", ""]
    lines += ["## 次日预选","",
              "**09:25 看开盘价，区间两端均可触发**，以 T 日收盘为次日参考前收估算，下限向上取整到分，上限向下取整到分，严格边界另剔除。除权、特殊限价或风险标记变化须重算，停牌及开盘涨跌停跳过。仅按开盘价确认，盘中进入区间不补触发。同股不同条件分行列出，仍须满足仓位与顺序限制。",""]
    if any(r["strategy"]=="fb" for r in trade):
        held = len(book["accounts"]["fb"]["positions"])
        lines += [f"**FB_DUAL 已持 {held}/4 仓，次日最多新增 {4-held} 只。** 优先 C2，再看 C1。同档按开盘涨幅从低到高选取，相同涨幅按代码升序。",""]
    if trade:
        lines += rows_table(trade)
    else:
        lines += ["暂无已确认的可参与预选。" if gaps else "所有策略均无次日预选。",""]
    lines += ["机构 V2 依 S、B、W、Z 顺序，分支内按合格买额排序，B 按净额，原宽版跨榜按合格买额。独立模拟账户各 20 万元，每笔含费上限 2 万元。确认开盘后按开盘价挂单，日低严格低于挂价才记成交，未成交也占名额。T+2 收盘卖，跌停或停牌顺延。",""]
    if any(r["strategy"]=="bf" for r in trade):
        lines += ["BF 与 G3 互斥。全池无可走 BF 的开盘信号才考虑 G3，A 档存在时不回退 B 档。",""]
    if blocked:
        lines += ["### 仅跟踪 · 当日不可参与",""]
        lines += table(["代码","名称","来源","仅供复盘的区间（元）","原因","说明"],[[r["code"],r["name"],r["source"],band_text(r),r["status"],r["priority"]] for r in blocked])
    if inst.get("rejected"):
        lines += ["<details><summary>机构净买过线但形态或席位未通过 · 非预选</summary>",""]
        lines += table(["代码","名称","榜期","净买（万）","未通过原因"],
                       [[r["code"],r["name"],str(r["period"])+" 日",f'{r["net"]/1e4:,.2f}',r["why"]] for r in inst["rejected"]])
        lines += ["</details>",""]
    if inst.get("tracker"):
        lines += ["<details><summary>机构 V2 模拟账本 · 近 10 笔低开交易与在仓情况</summary>","",
                  "只统计不暂停版的 B 和 W。暂停期间继续模拟，最近的记录列在前面。",""]
        lines += table(["平仓日","单笔净收益"],[[d,f"{r:+.2%}"] for d,r in reversed(inst["tracker"]["sample"])])
        for k,a in inst["tracker"]["accounts"].items():
            if a["positions"]:
                lines += [MODELS[k][0]+"在仓　"+"、".join(f'{c} {p["name"]}（{p["entry"]} 买入）' for c,p in a["positions"].items()),""]
        lines += ["</details>",""]
    lines += [f'[当日条件与扫描明细]({plan["date"]}.json) · [原策略模拟台账](signals.csv) · [口径说明](../README.md)',"", "## 数据核验与原策略明细",""]
    return lines
