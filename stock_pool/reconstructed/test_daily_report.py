"""Daily report, opening thresholds and paper-account continuity. No network I/O."""
import datetime as dt
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import daily
import institution_v2 as v
import report_overview as report
from opening_prices import price_band
from paper import evaluate_open
from scripts.postclose_guard import KEYS, needs_scan

D = v.ANCHOR
NEXT = "2026-12-28"
CODE = "002467"


def quote(price=10.0, low=9.9, ref=10.0):
    return dict(name="样例", open=price, close=price, low=low, prev_close=ref, volume=10000)


def screen(net=30_000_000):
    ident = dict(TRADE_DATE=D, TRADE_ID="1", CHANGE_TYPE="137001001",
                 SECURITY_CODE=CODE, EXPLANATION="单日榜")
    over = dict(**ident, SECURITY_NAME_ABBR="样例", CHANGE_RATE=10.04, CLOSE_PRICE=7.45,
                TURNOVERRATE=5, ACCUM_AMOUNT=3e9, BUY_SEAT_NEW="3", SELL_SEAT_NEW="3")
    seat = dict(**ident, BUY=net+1e6, SELL=1e6, NET=net, OPERATEDEPT_NAME="机构专用")
    snap = dict(overview=[over], buy=[seat], sell=[seat.copy()])
    features = {CODE: dict(name="样例", close=7.45, age=20, amount=2889469206.62,
                           volume=400923993, hit=True, prev_hit=True, prev_close=6.77, ret5=.33)}
    legacy, skipped, _ = daily.lh.screen(D, snap)
    assert not legacy and not skipped
    snap["overview"].extend([dict(SECURITY_CODE="300001"), dict(SECURITY_CODE="600001")])
    return v.scan(D, snap, features, [dict(code="600001")])


def fixture():
    book = dict(accounts={k: dict(positions={}, cash=200000) for k in KEYS})
    plan = dict(date=D, next_session=NEXT, updated_at=D+"T17:25:00+08:00",
                strategies={k: dict(candidates=[], meta={}, error=None) for k in KEYS},
                institution_v2=v.attach(screen(), v.initial_state()))
    return plan, book


class Prices(unittest.TestCase):
    def test_tick_rounding(self):
        r = dict(code=CODE, close=10, volume=1000, amount=9710.1)
        cases = dict(S=(1000,1099), Z=(1000,1099), W=(970,999), B=(972,999),
                     C1=(950,980), C2=(975,1050), v3=(950,1060),
                     bf=(901,1080), g3=(901,1099), g3_after_bf=(1081,1099))
        for key, expected in cases.items():
            with self.subTest(key=key):
                self.assertEqual(price_band(key,r), expected)
        self.assertEqual(price_band("lh",dict(code="688101",close=10)), (801,1199))
        self.assertEqual(price_band("s2",dict(code=CODE,signal_close_raw=20)), (1801,2196))
        self.assertEqual(price_band("C1",dict(code=CODE,close=8.36)), (795,819))
        self.assertEqual(price_band("B",r,ref=8), (777,799))
        self.assertIsNone(price_band("B",dict(r, amount=10000)))

    def test_published_boundaries_match_original_account(self):
        for key, route, pos in [("v3","v3",0),("fb","C1",.7),("fb","C2",.69),
                                ("s2","s2",0),("lh","lh",0)]:
            for close in (2.63, 7.45, 8.36, 10.0, 20.0, 21.02, 33.33):
                signal = dict(code=CODE,signal_close_raw=close,pos60_med=pos)
                lo,hi = price_band(route,signal)
                for tick, expected in [(lo-1,False),(lo,True),(hi,True),(hi+1,False)]:
                    with self.subTest(route=route,close=close,tick=tick):
                        result = evaluate_open(key,signal,quote(tick/100,ref=close))
                        self.assertEqual(result[0] is None,expected)


class Institutions(unittest.TestCase):
    def test_net_buy_dedup_and_legacy_zero(self):
        self.assertFalse(screen(20_000_000)["candidates"])
        row, = screen()["candidates"]
        self.assertEqual((row["tag"],row["net"]), ("B",30_000_000))
        self.assertEqual(price_band("B",row), (723,744))

    def test_gates_and_display(self):
        plan, book = fixture()
        state = v.initial_state()
        self.assertAlmostEqual(v.gate(state,10)["mean"],.0453958385)
        self.assertAlmostEqual(v.gate(state,5)["mean"],.0809000768)
        state["sample"] = [[D, .02]]*5 + [[D, -.01]]*5
        plan["institution_v2"] = v.attach(screen(),state)
        row, = report.opening_plan(plan,book)
        self.assertIn("guard",row["models"])
        self.assertEqual(row["resting"], ["n5"])
        self.assertIn("休眠 精选",row["priority"])
        state["sample"] = [[D,0]]*10
        g = v.attach(screen(),state)["gates"]
        self.assertFalse(v.enabled("linked","Z",g))
        self.assertTrue(v.enabled("interval","Z",g))
        self.assertTrue(v.enabled("guard","S",g))
        self.assertFalse(v.enabled("guard","B",g))

    def test_no_future_fills_or_substitution(self):
        codes = ["600001","600002","600003"]
        rows = [dict(code=c,name="样例",close=10,tag="S") for c in codes]
        prices = {c:quote(low=10 if i==0 else 9.9) for i,c in enumerate(codes)}
        acct = v.initial_state()["accounts"]["guard"]
        record = v.settle_model(acct,rows,NEXT,prices)
        self.assertEqual([r["filled"] for r in record["orders"]],[False,True])
        self.assertEqual(list(acct["positions"]),[codes[1]])

    def test_retry_is_idempotent_and_dividend_adjusted(self):
        plan,_ = fixture()
        before = plan["institution_v2"]
        q = {CODE:quote(7.3,7.2,7.45)}
        state,orders = v.advance(before,NEXT,q)
        self.assertEqual((state,orders), v.advance(before,NEXT,q))
        self.assertEqual(before["tracker"],v.initial_state())
        self.assertFalse(orders["balance"]["exits"])
        source = v.attach(dict(date=NEXT,candidates=[]),state)
        day = "2026-12-29"
        event = dict(EX_DIVIDEND_DATE=day,NOTICE_DATE=D,SECURITY_CODE=CODE,PRETAX_BONUS_RMB=1.3)
        with patch.object(daily.requests,"get") as get:
            get.return_value.json.return_value = {"result":{"data":[event]}}
            prices = {CODE:quote(7.2,7.1,7.17)}
            actions = daily.v2_actions(source,day,prices)
        end,records = v.advance(source,day,prices,actions)
        sold, = records["balance"]["exits"]
        shares = orders["balance"]["orders"][0]["size"]
        self.assertAlmostEqual(sold["adjustment"], shares*.104)
        self.assertEqual(end["sample"][-1],[day,sold["ret"]])
        self.assertEqual(len(end["sample"]),10)

    def test_missing_day_rebuilt_in_order(self):
        prior = v.attach(screen(),v.initial_state())
        cal = unittest.mock.Mock()
        cal.previous_session.side_effect = [daily.pd.Timestamp(NEXT),daily.pd.Timestamp(D)]
        saved = [{"date":NEXT},{"date":D,"institution_v2":prior}]
        day = "2026-12-29"
        def inputs(d,cal,src):
            return dict(date=d,candidates=[]), {CODE:quote(7.3,7.2,7.45 if d==NEXT else 7.3)}
        with patch.object(daily,"read",side_effect=saved), patch.object(daily,"verified_snapshot") as fetch, \
             patch.object(daily.lh,"screen",return_value=([],[],[])), patch.object(daily,"v2_inputs",inputs):
            result = daily.v2_plan(day,cal,({},[]))
        fetch.assert_called_once_with(NEXT)
        self.assertEqual(result["recovered"], [NEXT])
        self.assertEqual(result["simulation"]["balance"]["exits"][0]["entry"],NEXT)


class Reports(unittest.TestCase):
    def test_multiple_sources_single_name(self):
        plan,book = fixture()
        fb = dict(code=CODE,name="样例",close=7.45,pos60_med=.72)
        plan["strategies"]["fb"]["candidates"] = [fb]
        legacy = daily.json.dumps(plan["strategies"])
        md = daily.render(plan,book)
        self.assertIn("合计去重 **1 只**",md)
        self.assertIn("机构 B · 连板低开 · 均衡、精选",md)
        self.assertIn("**7.23–7.44**",md)
        self.assertIn("FB_DUAL · C1",md)
        self.assertIn("**7.08–7.30**",md)
        self.assertEqual(legacy,daily.json.dumps(plan["strategies"]))
        self.assertEqual(len(plan["opening_plan"]),2)
        self.assertEqual(md,daily.render(plan,book))

    def test_bf_fallback_and_holding(self):
        plan,book = fixture()
        plan["strategies"]["bf"] = dict(meta={"market_gate_pass":True},candidates=[
            dict(code=CODE,name="样例",close=10,category="A",bf_static_ok=True)])
        book["accounts"]["bf"]["positions"]["600002"] = dict(route="g3")
        bf,g3 = [x for x in report.opening_plan(plan,book) if x["strategy"]=="bf"]
        self.assertEqual((bf["max_fen"],g3["min_fen"]),(1080,1081))
        self.assertEqual(g3["status"],"G3 在仓")

    def test_retry_warning_is_not_zero_or_a_new_plan(self):
        plan,book = fixture()
        book["last_session"] = D
        now = dt.datetime(2026,12,25,17,31,tzinfo=ZoneInfo("Asia/Shanghai"))
        self.assertFalse(needs_scan(now,plan,book))
        plan["institution_v2"]["retry_error"] = "披露不完整"
        self.assertTrue(needs_scan(now,plan,book))
        md = daily.render(plan,book)
        self.assertIn("机构 V2 **待核验**",md)
        self.assertEqual(plan["opening_plan"],[])
        self.assertNotIn("所有策略均无次日预选",md)
