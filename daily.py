"""Generate a dated plan, settle yesterday's plan with today's public bars."""
import concurrent.futures
import datetime as dt
import json
from pathlib import Path
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent
CORE = ROOT / "stock_pool/reconstructed"
REPORTS = ROOT / "reports"
sys.path.insert(0, str(CORE))
import market_data
import longhu_independent as lh
from extra import fb_dual, n3_base, n3_candidates
from paper import settle, write_csv
import institution_v2 as inst
import d1_paper
import d60_paper
from report_overview import overview

STRATEGIES = {
    "v3": ("V3 动量突破", "开盘涨幅 −5% 至 +6%，涨跌停及停牌跳过；最多5只"),
    "s2": ("S2 标准5日", "开盘低于信号收盘价×1.0985，停牌或锁板跳过；最多4仓"),
    "bf": ("BF＋G3＋Tail1000（3050）", "开盘先判BF，再判G3；A池存在时不降B池"),
    "lh": ("龙虎榜机构席位", "开盘涨跌停或停牌跳过；单票不超过权益1/3"),
    "n3": ("龙虎榜 N3 强化", "开盘不低于−5%，排除涨停开盘；限价不超过开盘×1.005"),
    "fb": ("FB_DUAL_K4", "C2缺口[−2.5%, +5%]，C1缺口[−5%, −2%]；C2优先"),
}
SINA = "https://quotes.sina.cn/cn/api/jsonp.php/var%20x=/CN_MarketData.getKLineData"


def index(symbol):
    response = requests.get(SINA, params={"symbol": symbol, "scale": 240,
                            "ma": "no", "datalen": 150}, timeout=25)
    response.raise_for_status()
    body = response.text
    return {r["day"]: float(r["close"])
            for r in json.loads(body[body.index("([")+1:body.rindex("])")+1])}


def read(path, default=None):
    return json.loads(path.read_text(encoding="utf8")) if path.exists() else default


def write(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False),
                         encoding="utf8")
    temporary.replace(path)


def bars(day):
    path = market_data.ROOT / (day + ".csv")
    frame = pd.read_csv(path, dtype={"code": str})
    if set(frame.date) != {day} or frame.code.duplicated().any():
        raise ValueError(f"{day}: invalid daily package")
    return frame.set_index("code").to_dict("index")


def package(days):
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        futures = {pool.submit(market_data.package, d): d for d in days}
        failures = {}
        for future in concurrent.futures.as_completed(futures):
            try:
                future.result()
            except Exception as exc:
                failures[futures[future]] = str(exc)
    return failures


def run(script):
    subprocess.run([sys.executable, script], cwd=CORE, check=True, timeout=450)


def market_scans(day, days, add, needed):
    if not needed:
        return
    failures = package(days[-120:] if "fb" in needed else days[-85:])
    window = days[-85:]
    cache = CORE.parent / "reports"
    write(cache / "sessions_85.json", dict(asof=day, dates=window,
                                           missing=[d for d in window if d in failures]))
    stamp = day.replace("-", "")
    if any(d in failures for d in window):
        for key in ("v3", "s2", "bf"):
            if key not in needed:
                continue
            add(key, error=f"通达信日包缺失：{[d for d in window if d in failures]}")
    else:
        def v3():
            run("scan_v3.py")
            data = read(cache / f"v3_prefilter_{stamp}.json")
            gate = data["market_gate"]
            add("v3", data["raw_candidates"] if gate.get("gate_allow") else [],
                meta={**gate, "raw_candidates": data["raw_candidates"],
                      "scan_counts": data["status_counts"]},
                error="沪深300 MA20未核验" if gate["status"] != "ok" else None)

        def s2_bf():
            run("scan_live_tdx.py")
            data = read(cache / f"tdx_prefilter_{stamp}.json")
            unknown = [r for r in data["s2_shape_candidates"] if r["market_cap_status"] == "unverified"]
            add("s2", sorted(data["s2_cap_verified_signals"],
                             key=lambda r: (-r["trigger_pct"], r["code"])),
                meta={"market_cap_unverified": unknown, "scan_counts": data["status_counts"]["s2"]}, provisional=bool(unknown))
            selected = data["bf_selected_pool"]
            if "bf" not in needed:
                return
            meta = {**data["market_gate_3050"], "raw_candidates": data["bf_raw"],
                    "selected_pool": selected, "scan_counts": data["status_counts"]["bf"]}
            if selected:
                run("audit_bf_limits.py")
                audit = read(cache / f"bf_limit_audit_{stamp}.json")
                verified = {r["code"] for r in audit["records"] if r["quote_status"] == "verified"}
                if any(r["code"] not in verified for r in selected):
                    meta["unverified"] = [r["code"] for r in selected if r["code"] not in verified]
                    add("bf", meta=meta, error="反包池存在尚未核验的涨停价，等待复核")
                    return
            add("bf", selected, meta=meta)

        for keys, function in [(("v3",), v3), (("s2", "bf"), s2_bf)]:
            if not needed.intersection(keys):
                continue
            try:
                function()
            except Exception as exc:
                for key in keys:
                    add(key, error=str(exc))
    if "fb" not in needed:
        return
    try:
        if failures:
            raise ValueError(f"120日上市资格窗口有缺失：{list(failures)}")
        csi1000 = index("sh000852")
        rows, meta = fb_dual(days, [csi1000[d] for d in days[-20:]])
        add("fb", rows, meta=meta)
    except Exception as exc:
        add("fb", error=str(exc))


def verified_snapshot(day):
    current = lh.fetch_snapshot(day)
    time.sleep(15)
    confirmed = lh.fetch_snapshot(day)
    if lh.signature(current) != lh.signature(confirmed):
        raise ValueError("两次披露快照不一致")
    return confirmed


def dragon_scans(day, previous, add):
    try:
        confirmed = verified_snapshot(day)
        rows, skipped, audit = lh.screen(day, confirmed)
    except Exception as exc:
        for key in ("lh", "n3"):
            add(key, error=str(exc))
        return
    gaps = [r for r in skipped if r["reason"] not in ("outside 0/6 code scope", "ST excluded")]
    disclosure_meta = {"isolated_rows": skipped, "seat_audit": audit,
                       "data_gaps": gaps, "source_counts": {k: len(v) for k, v in confirmed.items()},
                       "disclosure_note": "两次快照一致不代表交易所当天全部披露已完成"}
    if not rows:
        add("lh", [], meta=disclosure_meta, provisional=bool(gaps))
        add("n3", [])
        return confirmed, skipped
    n3_error = None
    try:
        last = lh.fetch_snapshot(previous)
        market_data.package(previous)
        market_data.package(day)
        base = n3_base(day, confirmed, bars(day))
        before = n3_base(previous, last, bars(previous))
        n3 = {r["code"]: r["label"] for r in n3_candidates(base, before)}
    except Exception as exc:
        n3, n3_error = {}, str(exc)
    for row in rows:
        code = row["code"]
        row["n3_tag"] = ("待核验" if n3_error else n3[code] if code in n3 else
                         "未通过N3基础席位或有效成交条件" if code not in base else
                         "前一交易日已入基础池" if code in before else
                         "涨幅位于[7%, 9%)" if 7 <= base[code]["gain_pct"] < 9 else
                         "换手率未超过10%")
        row["volume_tag"] = "待核验"
    add("lh", rows, meta={**disclosure_meta, "n3_error": n3_error},
        provisional=True)
    # Existing N3 positions continue to settle. New candidates enter only the base flow.
    add("n3", [])
    return confirmed, skipped


def v2_inputs(day, cal, source):
    snapshot, skipped = source
    codes = {str(r["SECURITY_CODE"]) for r in snapshot["buy"]
             if str(r.get("SECURITY_CODE")).startswith(inst.MAIN)
             and str(r.get("OPERATEDEPT_NAME")).strip() == "机构专用"}
    codes.difference_update(r["code"] for r in skipped)
    features = {}
    today = None
    loaded = set()
    history = {c: [] for c in codes}
    # Do not compress known missing market sessions into the 5-day return.
    for span in (10, 30, 120):
        first = cal.session_offset(day, 1-span)
        days = [d.date().isoformat() for d in cal.sessions_in_range(first, day)
                if d.date().isoformat() not in loaded]
        missing = package(days)
        if missing:
            raise ValueError("机构日线缺失 " + ", ".join(sorted(missing)))
        for d in reversed(days):
            quotes = bars(d)
            if d == day:
                today = quotes
            for c, rows in history.items():
                rows.insert(0, quotes.get(c))
        loaded.update(days)
        for c, rows in list(history.items()):
            f = inst.make_features(rows)
            if f:
                features[c] = f
                del history[c]
            elif not inst.usable(rows[-1]) or inst.blocked_name(rows[-1]["name"]):
                del history[c]
        if not history:
            break
    screen = inst.scan(day, snapshot, features, skipped)
    return screen, today


def v2_actions(previous, day, quotes):
    # Only fetch on an ex-right reference change in a held name.
    changed = {c for account in previous["tracker"]["accounts"].values()
               for c, p in account["positions"].items()
               if inst.usable(quotes.get(c)) and abs(p["mark"]-quotes[c]["prev_close"])>.0051}
    if not changed:
        return {}
    try:
        params = {"reportName": "RPT_SHAREBONUS_DET", "columns": "ALL", "pageSize": 500,
                  "pageNumber": 1, "filter": f"(EX_DIVIDEND_DATE='{day}')"}
        response = requests.get(lh.ENDPOINT, params=params, timeout=12)
        response.raise_for_status()
        result = response.json()["result"]
        hits = {}
        for r in result["data"]:
            c = r["SECURITY_CODE"]
            if (c in changed and str(r.get("EX_DIVIDEND_DATE"))[:10]==day
                    and str(r.get("NOTICE_DATE") or "9999")[:10]<=day):
                values = [r.get(k) or 0 for k in ("PRETAX_BONUS_RMB","BONUS_RATIO","IT_RATIO")]
                if all(lh.number(v, True) for v in values) and any(values):
                    hits.setdefault(c, []).append(r)
        return {code: rows[0] for code, rows in hits.items() if len(rows)==1}
    except (requests.RequestException, KeyError, TypeError, ValueError):
        # Incomplete data use the marked reference-price proxy, not a silent zero.
        return {}


def v2_plan(day, cal, source):
    # Always start from an earlier close. A rerun never replays the same fills twice.
    # Recover missing sessions in memory without overwriting old reports.
    if day < inst.ANCHOR:
        raise ValueError("早于机构 V2 起始日")
    previous, missing = None, [day]
    while missing[-1] > inst.ANCHOR:
        d = cal.previous_session(missing[-1]).date().isoformat()
        saved = read(REPORTS / f"{d}.json", {})
        prior = saved.get("institution_v2", {})
        if prior.get("tracker") and not prior.get("error") and prior.get("date")==d:
            previous = prior
            break
        missing.append(d)
    for d in reversed(missing):
        if d == day:
            if source is None:
                raise ValueError("机构披露尚未核验")
            data = source
        else:
            snap = verified_snapshot(d)
            data = snap, lh.screen(d,snap)[1]
        screen, quotes = v2_inputs(d,cal,data)
        if previous is None:
            state, records = inst.initial_state(), {}
        else:
            state, records = inst.advance(previous, d, quotes, v2_actions(previous,d,quotes))
        previous = inst.attach(screen, state, records)
    previous["recovered"] = list(reversed(missing[1:]))
    return previous


def add_volume_tags(section, days, package):
    rows = section.get("candidates", [])
    if not rows:
        return
    window = days[-150:]
    failures = package(window)
    codes = {row["code"] for row in rows}
    panels = []
    for day in window:
        if day in failures:
            continue
        frame = pd.read_csv(market_data.ROOT / (day + ".csv"), dtype={"code": str})
        if set(frame.date) != {day} or frame.code.duplicated().any():
            failures[day] = "日包日期或代码异常"
            continue
        panels.append(frame[frame.code.isin(codes) & frame.open.gt(0) & frame.volume.gt(0)])
    panel = pd.concat(panels) if panels else pd.DataFrame(columns=["code", "date"])
    for row in rows:
        history = panel[panel.code == row["code"]].sort_values("date").tail(121)
        if len(history) < 121 or history.date.iloc[-1] != days[-1] or any(
                day >= history.date.iloc[0] for day in failures):
            row["volume_tag"] = "待核验：有效日线不足或窗口缺档"
            continue
        adjusted = market_data.prepare(history)
        if len(adjusted) != 121:
            row["volume_tag"] = "待核验：复权数据不足"
            continue
        prior, current = adjusted.iloc[:-1], adjusted.iloc[-1]
        mean_volume, low = prior.volume.tail(20).mean(), prior.adj_low.min()
        if mean_volume <= 0 or low <= 0:
            row["volume_tag"] = "待核验：分母无效"
            continue
        ratio, multiple = current.volume / mean_volume, current.adj_close / low
        row["volume_ratio_20"], row["low_multiple_120"] = float(ratio), float(multiple)
        rejected = [label for failed, label in [(ratio >= 3, "量比≥3"), (multiple >= 4, "低点倍数≥4")] if failed]
        row["volume_tag"] = "未通过：" + "、".join(rejected) if rejected else "符合量价"
    section["provisional"] = bool(section["meta"].get("data_gaps") or section["meta"].get("n3_error")) or any(
        row["volume_tag"].startswith("待核验") for row in rows)


def audit_lines(key, section):
    meta = section["meta"]
    if key == "v3" and "raw_candidates" in meta:
        yield "排序：触发项数降序，其次信号日涨幅降序，再按股票代码升序。上方预选表列出通过门控的候选，本节仅展示三项全中及两项前 3。"
        allowed = meta.get("gate_allow")
        gate = "通过" if allowed else "门控待核验" if allowed is None else "门控拦截"
        if allowed is not None:
            yield f"沪深300收盘 {meta['close']:.2f} / MA20 {meta['ma20']:.2f}（偏离 {meta['deviation_pct']:+.2f}%）：{gate}。"
        if not allowed:
            for rank, row in v3_display_rows(meta["raw_candidates"]):
                yield f"- 形态第 {rank}：{row['code']} {row['name']} · {priority(key, row)} · {gate}"
    if key == "fb" and "B_MA20" in meta:
        deviation = meta["B_MA20"]
        decision = "通过" if deviation < 0 else "门控拦截，当日不开新仓"
        yield f"中证1000相对MA20偏离 {deviation:+.4%}。规则要求严格低于MA20：{decision}。"
        if deviation >= 0:
            yield "当前0候选由指数门控直接返回，个股首板形态未继续筛选。"
    if key == "bf":
        yield "BF个股盘后条件：20日均成交额至少2亿元，且前一日没有出现触板未封。前一日触板未封不计入A/B评分，但取消BF资格，保留G3资格。BF还需通过市场门控及次日开盘条件。"
    if key == "bf" and "selected_pool" in meta:
        gate = "通过，次日先判BF" if meta["market_gate_pass"] else "未通过，按原规则走G3"
        yield f"自建指数 {meta['I']:.4f} / MA20 {meta['ma20']:.4f}（偏离 {meta['deviation_pct']:+.2f}%）：{gate}。"
        if section.get("error"):
            for rank, row in enumerate(meta["selected_pool"], 1):
                yield f"- 待核验第 {rank}：{row['code']} {row['name']} · {priority(key, row)}"
        selected = {r["code"] for r in meta["selected_pool"]}
        for row in meta["raw_candidates"]:
            if row["code"] not in selected:
                why = "已有A档，B档不参与" if row["category"] == "B" else "评分不足2分"
                yield f"- 排除：{row['code']} {row['name']} · {why} · {priority(key, row)}"
    if key == "lh":
        for field, label in [("n3_error", "N3"), ("volume_error", "量价")]:
            if meta.get(field):
                yield f"{label}待核验：{meta[field]}"
    if key == "s2" and meta.get("scan_counts"):
        counts = meta["scan_counts"]
        yield f"未触发 {counts.get('no_trigger', 0)} 只，排除 ST {counts.get('excluded_st', 0)} 只，历史日线不全 {counts.get('missing_data', 0)} 只。"
    elif meta.get("scan_counts"):
        yield "扫描状态汇总：" + "、".join(f"{k} {v}" for k, v in meta["scan_counts"].items())


def v3_display_rows(rows):
    two_hits = 0
    for rank, row in enumerate(rows, 1):
        if row["strength"] == 3:
            yield rank, row
        elif row["strength"] == 2 and two_hits < 3:
            yield rank, row
            two_hits += 1


def priority(key, row):
    if key == "lh":
        fields = [f"合格机构买入 {row['qualifying_amount_yuan']/1e8:.2f}亿",
                  f"N3判定：{row.get('n3_tag', '待核验')}", row.get("volume_tag", "待核验")]
        if "volume_ratio_20" in row:
            fields.append(f"量比 {row['volume_ratio_20']:.2f} / 低点倍数 {row['low_multiple_120']:.2f}")
        return " · ".join(fields)
    if key == "v3":
        names = ("涨幅与5日放量", "60日突破且放量1.5倍", "60日突破且放量1.2倍")
        triggers = "、".join(name for name, passed in zip(names, row["conditions"]) if passed)
        return f"触发 {row['strength']} 项（{triggers}），涨幅 {row['gain']:+.2%}"
    if key == "bf":
        blocks = []
        if row["S"] < 2e8:
            blocks.append("20日均额不足2亿")
        if row["previous_broken_limit"]:
            blocks.append("前一日触板未封")
        route = "满足BF个股盘后条件" if not blocks else "BF排除、保留G3资格：" + "、".join(blocks)
        names = ("前6至前2日仅1次涨停", "20日均额≥2.5亿", "信号日未低开")
        points = "、".join(name for name, earned in zip(names, row["score_bits"]) if earned)
        return f"{row['category']}档 {row['score']}分（{points or '无得分项'}），20日均额 {row['S']/1e8:.2f}亿 · {route}"
    if key == "s2":
        return f"首板 {row['first_date']}，信号涨幅 {row['trigger_pct']:+.2f}%，市值已核验"
    kind = "C2" if row["pos60_med"] < .7 else "C1"
    return f"{kind}，位置 {row['pos60_med']:.3f}，同档待开盘缺口排序"


def render(plan, book, note=""):
    gaps = []
    for key, section in plan["strategies"].items():
        meta = section.get("meta", {})
        if section.get("error") or section.get("retry_error"):
            gaps.append(f"{STRATEGIES[key][0]}：{section.get('error') or section['retry_error']}")
        elif section.get("provisional"):
            gaps.append(f"{STRATEGIES[key][0]}：部分数据待核验，候选暂定")
        for row in meta.get("data_gaps", []):
            gaps.append(f"龙虎榜 {row['code']} {row.get('name', '')}：{row['reason']}")
    v2 = plan.get("institution_v2", {})
    if v2.get("error") or v2.get("retry_error"):
        gaps.append("机构 V2 待核验 " + (v2.get("error") or v2["retry_error"]))
    for issue in v2.get("issues", []):
        gaps.append(f"机构 V2 隔离 {issue['code']} · {issue['why']}")
    if v2.get("recovered"):
        gaps.append("机构模拟账本依据历史披露补算 " + "、".join(v2["recovered"]))
    estimates = {x["code"] for record in v2.get("simulation",{}).values()
                 for x in record["exits"] if x.get("adjustment_source")=="参考前收差额估算"}
    if estimates:
        gaps.append("机构除权按参考前收差额估算 " + "、".join(sorted(estimates)))
    overnight = plan.get("d60_paper") or {}
    if overnight.get("error") or overnight.get("retry_error"):
        gaps.append("尾盘 D60 待补算 " + (overnight.get("error") or overnight["retry_error"]))
    plan["data_gaps"] = gaps
    lines = overview(plan,book,note)
    lines += [f"原始扫描时间 {plan['updated_at']}。", ""]
    lines += [f"- {item}" for item in gaps] if gaps else ["当前检查未发现数据缺口。"]
    lines += ["", "龙虎榜快照一致仍可能有迟报，后续定时补扫待核验项。", ""]
    for key in ("lh", "v3", "s2", "bf", "fb"):
        name, rule = STRATEGIES[key]
        section = plan["strategies"][key]
        lines += [f"### {name}", "", f"次日条件为{rule}。", ""]
        if section.get("error"):
            lines += [f"数据待核验：{section['error']}", ""]
        else:
            rows = section["candidates"]
            status = "暂定" if section.get("provisional") else "已扫描"
            if section["meta"].get("market_cap_unverified"):
                lines.append(f"另有 {len(section['meta']['market_cap_unverified'])} 个市值待核验。")
            lines += [f"{status} · {len(rows)} 个候选", ""]
            ranked = v3_display_rows(rows) if key == "v3" else enumerate(rows, 1)
            for rank, row in ranked:
                prefix = "待开盘排序" if key == "fb" else f"第 {rank}"
                lines.append(f"- {prefix}：{row['code']} {row['name']} · {priority(key, row)}")
            lines.append("")
        lines.extend(audit_lines(key, section))
        lines.append("")
        positions = book["accounts"][key]["positions"]
        if positions:
            lines += ["持仓：" + "、".join(f"{code}（{p['due']} 到期）"
                                            for code, p in positions.items()), ""]
    return "\n".join(lines).rstrip()+"\n"


def d1_plan(plan, cal):
    """Walk from the last successful dated close, never from today's retry."""
    day = plan["date"]
    if day < d1_paper.ANCHOR:
        return None
    pending = [plan]
    while True:
        d = cal.previous_session(pending[-1]["date"]).date().isoformat()
        saved = read(REPORTS / f"{d}.json", {"date": d})
        state = saved.get("d1_paper")
        prior = saved.get("institution_v2", {})
        if state and not state.get("error") and state.get("date") == d:
            break
        if d == inst.ANCHOR:
            state = d1_paper.blank(d)
            break
        if d < inst.ANCHOR:
            raise ValueError("找不到机构模拟起点")
        pending.append(saved)
    for item in reversed(pending):
        d = item["date"]
        today = item.get("institution_v2", {})
        if not today.get("tracker") or today.get("error"):
            if d == day:
                raise ValueError("等待机构披露核验")
            snap = verified_snapshot(d)
            today = v2_plan(d, cal, (snap, lh.screen(d, snap)[1]))
        if prior.get("date") != state["date"] or today.get("date") != d:
            raise ValueError("机构快照不连续")
        market_data.package(d)
        quotes = bars(d)
        actions = v2_actions({"tracker":{"accounts":{"d1":state}}}, d, quotes)
        state = d1_paper.advance(state, prior, today, quotes, actions)
        prior = today
    return state


def update_d60(plan, cal):
    day = plan["date"]
    if day < d60_paper.ANCHOR:
        return
    old = plan.get("d60_paper") or {}
    def prior(d):
        return read(REPORTS / f"{d}.json", {}).get("d60_paper")
    try:
        state = d60_paper.run(day, cal, prior, package, market_data.ROOT)
        json.dumps(state, allow_nan=False)
        plan["d60_paper"] = state
    except Exception as exc:
        if old.get("date") == day and old.get("version") == d60_paper.VERSION and not old.get("error"):
            plan["d60_paper"] = dict(old, retry_error=str(exc))
        else:
            plan["d60_paper"] = dict(date=day, error=str(exc))
        print("尾盘 D60 待补算", exc)


def attach_d60(md, plan):
    s = plan.get("d60_paper")
    if not s:
        return md
    try:
        section = d60_paper.render(s)
    except Exception as exc:
        section = f"\n## 尾盘隔夜 D60 模拟仓\n\n展示待核验 · {exc}\n"
    heading = "## 策略参数与今日状态"
    link = "[尾盘隔夜 D60 模拟仓及近半年明细](#尾盘隔夜-d60-模拟仓)"
    return md.replace(heading, link + "\n\n" + heading, 1) + section


def publish(plan, book, note):
    day = plan["date"]
    md = render(plan, book, note)
    if plan.get("d1_paper"):
        md = md.replace("## 策略参数与今日状态", "[精选＋D1 模拟仓及近半年明细](#精选d1-独立模拟仓)\n\n## 策略参数与今日状态", 1)
        md += d1_paper.render(plan)
    md = attach_d60(md, plan)
    (REPORTS / f"{day}.md").write_text(md, encoding="utf8")
    (REPORTS / "latest.md").write_text(md, encoding="utf8")
    write(REPORTS / f"{day}.json", plan)
    write(REPORTS / "book.json", book)
    write_csv(REPORTS / "signals.csv", book, plan)


def main():
    now = dt.datetime.now(ZoneInfo("Asia/Shanghai"))
    if dt.time(15, 5) <= now.time() < dt.time(17, 10):
        print("等待北京时间17:10后开始盘后扫描")
        return
    retry_only = "--retry-missing" in sys.argv
    from exchange_calendars import get_calendar
    cal = get_calendar("XSHG")
    cutoff = now.date() - dt.timedelta(days=int(now.time() < dt.time(15, 5)))
    day = cal.date_to_session(str(cutoff), direction='previous').date().isoformat()
    note = ""
    book = read(REPORTS / "book.json", {"accounts": {
        key: {"cash": 200000, "positions": {}} for key in STRATEGIES},
        "events": [], "last_session": None})
    next_session = cal.next_session(day).date().isoformat()
    plan = read(REPORTS / f"{day}.json", dict(date=day, next_session=next_session,
                                             strategies={}))
    early_report = False
    try:
        stamp = dt.datetime.fromisoformat(plan["updated_at"]).astimezone(ZoneInfo("Asia/Shanghai"))
        early_report = stamp.date().isoformat() != day or stamp.time() < dt.time(17, 10)
    except (KeyError, TypeError, ValueError):
        early_report = True
    if early_report:
        for key in ("lh", "n3"):
            if key in plan["strategies"]:
                plan["strategies"][key]["provisional"] = True
    plan["updated_at"] = now.isoformat()

    def needs(key):
        section = plan["strategies"].get(key)
        return not retry_only or not section or bool(section.get("error") or section.get("provisional")) or (
            key == "lh" and "seat_audit" not in section["meta"])

    def add(key, rows=None, *, meta=None, error=None, provisional=False):
        if not needs(key):
            return
        old = plan["strategies"].get(key, {})
        if error and old.get("error", True) is None:
            old["retry_error"] = error
            return
        plan["strategies"][key] = dict(candidates=rows or [], meta=meta or {},
                                       error=error, provisional=provisional)

    previous = cal.previous_session(day).date().isoformat()
    v2 = plan.get("institution_v2", {})
    refresh_dragon = needs("lh") or not v2.get("tracker") or bool(
        v2.get("error") or v2.get("retry_error") or v2.get("issues"))
    source = dragon_scans(day, previous, add) if refresh_dragon else None
    # Keep the legacy strategy key for paper settlement, with no new N3 entries.
    plan["strategies"]["n3"] = dict(candidates=[], meta={}, error=None, provisional=False)
    needed = {key for key in ("v3", "s2", "bf", "fb") if needs(key)}

    try:
        indices = index("sh000300")
        days = sorted(d for d in indices if d <= day)
        if not days or days[-1] != day:
            raise ValueError("沪深300尚未提供今日收盘日线")
        previous = days[-2]
        market_scans(day, days, add, needed)
        dragon = plan["strategies"].get("lh", {})
        if refresh_dragon and dragon.get("candidates"):
            try:
                add_volume_tags(dragon, days, package)
            except Exception as exc:
                dragon["provisional"] = True
                dragon["meta"]["volume_error"] = str(exc)
    except Exception as exc:
        for key in needed:
            add(key, error=str(exc))

    if refresh_dragon:
        try:
            plan["institution_v2"] = v2_plan(day,cal,source)
        except Exception as exc:
            if v2.get("tracker") and not v2.get("error"):
                v2["retry_error"] = str(exc)
            else:
                plan["institution_v2"] = dict(date=day,error=str(exc),candidates=[])

    # Reprocess a pending market session before advancing past it.
    if book["last_session"] != day:
        try:
            first = book["last_session"] or previous
            for session in cal.sessions_in_range(first, day):
                d = session.date().isoformat()
                if d <= first:
                    continue
                prior = cal.previous_session(d).date().isoformat()
                old = read(REPORTS / f"{prior}.json", {"strategies": {}})
                market_data.package(d)
                settle(book, old, d, cal, bars(d))
                book["last_session"] = d
        except Exception as exc:
            note = f"模拟账本待更新：{exc}"
    try:
        plan["d1_paper"] = d1_plan(plan, cal)
    except Exception as exc:
        plan["d1_paper"] = {"error": str(exc)}
        print("D1 模拟待补算", exc)
    update_d60(plan, cal)
    publish(plan, book, note)


if __name__ == "__main__":
    main()
