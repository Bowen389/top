"""Independent TOP V2 watch lists. Never append these plans to strategies.lh."""
import math
import numpy as np
from collections import defaultdict
from copy import deepcopy
from decimal import Decimal
from opening_prices import board_limits, price_band
from opening_prices import cents as tick

DAILY={'137001002001001','137001002002001','137001004001','137001001','137012','137013','137014','137015'}
THREE={'137001002001002','137001002002002','137001004002','137016','137017'}
MAIN=('000','001','002','003','600','601','603','605')
def cents(v):
    if isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) or v<0:
        raise ValueError('无有效金额')
    u=Decimal(str(v))*100
    if abs(u-round(u))>Decimal('0.01'):raise ValueError('席位金额精度异常')
    return int(round(u))
def key(row,d):
    if row['TRADE_DATE'][:10]!=d:raise ValueError('交易日冲突')
    fields=['SECURITY_CODE','TRADE_ID','CHANGE_TYPE','EXPLANATION']
    if any(row.get(f) is None or not str(row[f]).strip() for f in fields): raise ValueError('披露标识不全')
    return tuple(str(row[f]).strip() for f in fields)
def totals(code,buys,sells):
    """Do not add top-list NET columns. SZ shares one BUY+SELL pair across rankings.
    SH has no opposite amounts: explicitly report the visible-side difference only.
    """
    def pairs(seq,side):
        arr=[]
        for x in seq:
            if code.startswith('0'):
                pair=cents(x['BUY']),cents(x['SELL'])
                if x.get('NET') is not None and (not math.isfinite(x['NET']) or abs(x['NET']-(pair[0]-pair[1])/100)>.011):
                    raise ValueError('披露净额不一致')
            else:
                pair=(cents(x['BUY']),0) if side=='buy' else (0,cents(x['SELL']))
            arr.append(pair)
        if len(set(arr))!=len(arr):raise ValueError('同榜匿名金额完全重复')
        return set(arr)
    b,s=pairs(buys,'buy'),pairs(sells,'sell')
    union=b|s if code.startswith('0') else list(b)+list(s)
    buy=sum(x for x,y in union)
    sell=sum(y for x,y in union)
    qualified=max((x for x,y in b if y==0),default=0) if code.startswith('0') else sum(x for x,y in b)
    return dict(buy=buy/100,sell=sell/100,net=(buy-sell)/100,overlap=len(b&s) if code.startswith('0') else 0,
                n_buy=len(b),n_sell=len(s),positive_rows=sum(x>y for x,y in b),
                balance=(buy-sell)/(buy+sell) if buy+sell else 0,old_amount=qualified/100,
                method='深市双榜去重' if code.startswith('0') else '沪市榜内差额')
def audit_day(d,snap,excluded=()):
    if not snap.get('overview'):raise ValueError('龙虎榜概览缺失')
    groups={};detail={k:defaultdict(list) for k in ['buy','sell']}
    bad=defaultdict(list);sold=set();rows=[];flags=[]
    def eligible(r):
        c = str(r.get('SECURITY_CODE') or '').strip()
        return c.startswith(MAIN) and c not in excluded
    for r in snap['overview']:
        if not eligible(r):
            continue
        k=key(r,d)
        if k in groups:bad[k[0]].append('重复概览')
        groups[k]=r
    for side in detail:
        for r in snap[side]:
            if not eligible(r) or str(r.get('OPERATEDEPT_NAME')).strip()!='机构专用':continue
            k=key(r,d)
            if k not in groups:bad[k[0]].append('无对应概览')
            detail[side][k].append(r)
            if side=='sell':sold.add(k[0])
    for k,r in groups.items():
        c,tid,ct,reason=k
        if not c.startswith(('0','6')):continue
        period=1 if ct in DAILY else 3 if ct in THREE else 0
        name=str(r.get('SECURITY_NAME_ABBR') or '').strip()
        if not name: bad[c].append('披露证券名称缺失'); continue
        if period==0:
            flags.append(dict(date=d,code=c,trade_id=tid,why='非标准披露期'))
            continue
        try:
            for side in detail:
                mask=r.get(side.upper()+'_SEAT_NEW')
                mask=str(mask if mask is not None else r.get(side.upper()+'_SEAT'))
                if not mask or set(mask)-set('123') or mask.count('3')!=len(detail[side][k]):
                    raise ValueError('机构席位数量不符')
            summary=totals(c,detail['buy'][k],detail['sell'][k])
            if not r.get('ACCUM_AMOUNT') or not math.isfinite(r['ACCUM_AMOUNT']) or r['ACCUM_AMOUNT']<=0:raise ValueError('缺榜期成交额')
            if not r['CLOSE_PRICE'] or not math.isfinite(r['CHANGE_RATE']):raise ValueError('缺少行情')
            rows.append(dict(date=d,code=c,name=name,trade_id=tid,period=period,reason=reason,
                      gain=r['CHANGE_RATE'],disclosed_close=r['CLOSE_PRICE'],turn=r['TURNOVERRATE'],
                      board_amount=r['ACCUM_AMOUNT'],share=summary['net']/r['ACCUM_AMOUNT'],
                      any_sold=c in sold,main=c.startswith(MAIN),**summary))
        except (ValueError,TypeError,KeyError) as e:
            bad[c].append(str(e))
    for c,errors in bad.items():
        flags.append(dict(date=d,code=c,trade_id='',why='、'.join(sorted(set(errors)))))
    return [r for r in rows if r['code'] not in bad],flags

# Shared B/W paper history. Archived through the seed close, no open positions.
ANCHOR = "2026-12-25"
MODELS = {
    "guard": ("均衡", "SBW", 10),
    "n5": ("精选", "SBW", 5),
    "strict": ("严格", "S", 0),
    "balance": ("不暂停", "SBW", 0),
    "wide": ("原宽版", "SZ", 0),
    "linked": ("扩展", "SBWZ", 10),
    "interval": ("高频", "SBWZ", 10),
}
ROUTES = {"S":"严格单日", "B":"连板低开", "W":"未封板低开", "Z":"三日累计"}
MAX_ORDERS, MAX_HOLDINGS, TICKET = 2, 5, 20000

def initial_state():
    return {"date": ANCHOR, "sample": [
        ["2026-07-27", -.047289132066478], ["2026-07-29", -.036324248406715],
        ["2026-09-02", .066410438053933], ["2026-09-03", -.018759044766625],
        ["2026-09-07", .085419988306390], ["2026-10-20", .108557634746809],
        ["2026-10-28", .106642732240663], ["2026-11-02", -.008401257018064],
        ["2026-12-04", .075325923340811], ["2026-12-21", .122375350661652]],
        "accounts": {k: {"positions": {}, "cash": 200000.0} for k in MODELS}}

def usable(q):
    return bool(q and all(q.get(k,0)>0 and math.isfinite(q[k])
                          for k in ("open","prev_close","close","volume")))

def blocked_name(name):
    name = name.upper().replace(" ", "")
    return "ST" in name or "退" in name or name.startswith(("N","C"))

def make_features(history):
    # Supplied in trading-date order, last observation must be T.
    bars = [r for r in history if usable(r)]
    if len(bars) < 6 or not usable(history[-1]):
        return None
    t, p = bars[-1], bars[-2]
    if not t.get("amount", 0) > 0 or not math.isfinite(t["amount"]):
        return None
    def hit(x):
        return tick(x["close"]) == tick(Decimal(str(x["prev_close"]))*Decimal("1.1"))
    return dict(name=t["name"], close=t["close"], prev_close=t["prev_close"],
                amount=t["amount"], volume=t["volume"], age=len(bars), hit=hit(t),
                prev_hit=hit(p), ret5=math.prod(x["close"]/x["prev_close"] for x in bars[-5:])-1)

def scan(day, snapshot, features, skipped=()):
    """Only T information. Never rely on legacy LH hits to find B and W."""
    excluded = {r["code"] for r in skipped}
    rows, flags = audit_day(day, snapshot, excluded)
    grouped = defaultdict(list)
    for r in rows:
        if r["main"] and r["code"] not in excluded:
            grouped[r["code"]].append(r)
    candidates, rejected = [], []
    issues = [f for f in flags if f["why"] != "非标准披露期" and f["code"].startswith(MAIN)
              and f["code"] not in excluded]
    for code, rs in sorted(grouped.items()):
        if not any(r["net"]>2e7 and r["n_buy"] for r in rs):
            continue
        if any(len({(r["buy"],r["sell"],r["n_buy"],r["n_sell"]) for r in rs if r["period"]==n})>1
               for n in (1,3)):
            issues.append(dict(code=code,why="同榜期披露冲突"))
            continue
        f = features.get(code)
        if not f or f["age"]<=5 or any(abs(f["close"]-r["disclosed_close"])>=.0051 for r in rs):
            issues.append(dict(code=code,why="缺有效日线或收盘价不一致"))
            continue
        if blocked_name(f["name"]):
            continue
        if any(r["net"]<0 for r in rs):
            continue
        chosen = {}
        for r in sorted(rs, key=lambda r:r["trade_id"]):
            chosen.setdefault(r["period"],r)
        first = f["hit"] and not f["prev_hit"]
        down = tick(f["close"]) <= board_limits(code, f["prev_close"])[0]
        old = lambda r: not r["any_sold"] and r["old_amount"]>2e7
        vwap = f["amount"]/f["volume"]
        wide = min((r for r in chosen.values() if old(r)),key=lambda r:(-r["old_amount"],r["trade_id"]),default=None)
        for period,r in chosen.items():
            if r["net"]<=2e7 or not r["n_buy"]:
                continue
            def add(tag, models):
                if not models:
                    return
                candidates.append(dict(code=code,name=f["name"],tag=tag,models=models,
                    close=f["close"],gain_pct=r["gain"],amount=f["amount"],volume=f["volume"],
                    vwap=vwap,net=r["net"],period=period,trade_id=r["trade_id"],ret5=f["ret5"],
                    rank_amount=r["net"] if tag=="B" else r["old_amount"]))
            common = old(r) and r["gain"]>=5 and not first and f["ret5"]<.4
            before = len(candidates)
            if period==1:
                if common:
                    add("S",[k for k in MODELS if k!="wide" or wide is r])
                if f["hit"] and f["prev_hit"]:
                    add("B",[k for k in MODELS if "B" in MODELS[k][1]])
                if old(r) and r["gain"]<5 and not (down or f["hit"]) and f["close"]<vwap:
                    add("W",[k for k in MODELS if "W" in MODELS[k][1]])
            elif wide is r and common:
                add("Z",["wide"]+([] if 1 in chosen else ["linked","interval"]))
            if len(candidates)==before:
                why = ("首板" if first else "收盘跌停" if down else
                       "卖榜有机构" if r["any_sold"] else "未过原买榜金额或零卖门槛" if not old(r)
                       else "未满足形态、五日涨幅或披露期条件")
                rejected.append(dict(code=code,name=f["name"],period=period,net=r["net"],why=why))
    candidates.sort(key=lambda r:("SBWZ".index(r["tag"]),-r["rank_amount"],r["code"]))
    return dict(date=day,candidates=candidates,issues=issues,rejected=rejected)

def gate(state, window):
    values = [r for d,r in state["sample"][-window:] if d<=state["date"]]
    return {"count":len(values), "mean":sum(values)/len(values) if values else None,
            "win":sum(r>0 for r in values)/len(values) if values else None,
            "allow":len(values)<window or sum(values)>0}

def enabled(model, tag, gates):
    n = MODELS[model][2]
    return (not n or tag=="S" or (tag=="Z" and model=="interval")
            or gates[str(n)]["allow"])

def money(x):
    return round(x+1e-9,2)

def fee(value,sell=False):
    return money(max(value*.0003,5)+(value*.0005 if sell else 0))

def settle_model(acct, rows, day, quotes, actions=None):
    """Preselect by auction, never backfill unfilled bids. Sell after buys."""
    positions = acct["positions"]
    room = min(MAX_ORDERS, MAX_HOLDINGS-len(positions))
    free = acct["cash"]
    orders, exits = [], []
    for r in rows:
        if len(orders)>=room:
            break
        c = r["code"]
        q = quotes.get(c)
        if c in positions or not q or blocked_name(q["name"]) or q["open"]<=0 or q["prev_close"]<=0:
            continue
        band = price_band(r["tag"],r,q["prev_close"])
        if not band or not band[0]<=tick(q["open"])<=band[1]:
            continue
        price, budget = float(np.round(round(q["open"],2)*1.001,4)), min(free,TICKET)
        size = int(budget/price/100)*100
        while size:
            gross = money(price*size)
            cost = money(gross+fee(gross))
            if cost<=budget:
                break
            size -= 100
        if not size:
            continue
        free = money(free-cost)
        orders.append(dict(code=c,name=r["name"],tag=r["tag"],entry=day,
                           price=q["open"],cost=cost,size=size))
    for order in orders:
        c = order["code"]
        q = quotes[c]
        order["filled"] = bool(usable(q) and 0<q["low"]<order["price"]-.005)
        if order["filled"]:
            acct["cash"] = money(acct["cash"]-order["cost"])
            positions[c] = dict(**order,mark=q["close"],adjustment=0.0)
    for code,p in list(positions.items()):
        q = quotes.get(code)
        if p["entry"]>=day or not usable(q):
            continue
        # The same ex-date convention as the study: dividends stay outside buying power.
        action = (actions or {}).get(code, {})
        if (str(action.get("EX_DIVIDEND_DATE"))[:10]==day
                and str(action.get("NOTICE_DATE") or "9999")[:10]<=day
                and action.get("SECURITY_CODE")==code):
            rate = ((action.get("BONUS_RATIO") or 0)+(action.get("IT_RATIO") or 0))/10
            p["adjustment"] += money((action.get("PRETAX_BONUS_RMB") or 0)*p["size"]*.08)
            p["size"] = round(p["size"]*(1+rate))
            p["adjustment_source"] = "已公告分配"
        elif abs(p["mark"]-q["prev_close"])>.0051:
            p["adjustment"] += money((p["mark"]-q["prev_close"])*p["size"])
            p["adjustment_source"] = "参考前收差额估算"
        p["mark"] = q["close"]
        if tick(q["close"])<=board_limits(code,q["prev_close"])[0]:
            continue
        gross = money(float(np.round(q["close"]*.999,4))*p["size"])
        received = money(gross-fee(gross,True))
        acct["cash"] = money(acct["cash"]+received)
        pnl = money(received+p["adjustment"]-p["cost"])
        exits.append(dict(code=code,name=p["name"],entry=p["entry"],exit=day,
                          tag=p["tag"],ret=pnl/p["cost"],pnl=pnl,
                          adjustment=p["adjustment"],adjustment_source=p.get("adjustment_source")))
        del positions[code]
    return dict(orders=orders,exits=exits)

def advance(previous, day, quotes, actions=None):
    """Each run rebuilds from yesterday's published snapshot, even on a retry."""
    state = deepcopy(previous["tracker"])
    if state["date"]!=previous["date"] or day<=state["date"]:
        raise ValueError("机构模拟日期不连续")
    if previous.get("error"):
        raise ValueError("前一日机构预选缺失，需按日期恢复")
    records = {}
    for model in MODELS:
        queue = [r for r in previous["candidates"] if model in r["active"]]
        if model=="wide":
            queue.sort(key=lambda r:(-r["rank_amount"],r["code"]))
        records[model] = settle_model(state["accounts"][model],queue,day,quotes,actions)
    done = [r for r in records["balance"]["exits"] if r["tag"] in ("B","W")]
    for r in sorted(done,key=lambda x:(x["entry"],x["code"])):
        state["sample"].append([day,r["ret"]])
    state["sample"] = state["sample"][-10:]
    state["date"] = day
    return state,records

def attach(screen, state, records=None):
    if screen["date"]!=state["date"] or any(d>state["date"] for d,_ in state["sample"]):
        raise ValueError("机构模拟账本日期错误")
    view = deepcopy(screen)
    gates = {str(n):gate(state,n) for n in (5,10)}
    view.update(tracker=state,gates=gates,simulation=records or {})
    for r in view["candidates"]:
        r["active"] = [k for k in r["models"] if enabled(k,r["tag"],gates)]
        r["resting"] = [k for k in r["models"] if k not in r["active"]]
    return view
