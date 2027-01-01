import json
import unittest
from copy import deepcopy
import d60_paper as d
import d60_engine as e
import pandas as pd


def candidate(code="000001"):
    return dict(
        code=code,
        name="样例",
        price=10.0,
        rank=1,
        eligible=True,
        band=True,
        cgg20=0.18,
        amp=5.0,
        score=0.25,
    )


class PaperTests(unittest.TestCase):
    def setUp(self):
        self.s = d.blank()
        d.close_day(self.s, "2027-01-04", {}, [candidate()])

    def test_size_exit_and_cost(self):
        s = self.s
        self.assertEqual(s["positions"]["000001"]["shares"], 1900)
        self.assertEqual(s["picks"][0]["status"], "假设收盘买入")
        self.assertEqual(s["actual_fill"], "unknown")
        d.settle(s, "2027-01-05", {"000001": dict(pc=1000, open=1020, close=1005)})
        d.close_day(s, "2027-01-05", {}, [])
        self.assertAlmostEqual(
            s["equity"], 40000 + 380 - 19000 * 0.00051 - 19380 * 0.00101
        )
        self.assertEqual(len(s["trades"]), 1)
        self.assertFalse(s["positions"])

    def test_delay_full_and_skip(self):
        s = self.s
        d.settle(s, "2027-01-05", {})
        d.close_day(s, "2027-01-05", {}, [candidate(), candidate("000002")])
        self.assertEqual(len(s["positions"]), 2)
        d.settle(s, "2027-01-06", {"000001": dict(pc=1000, open=900, close=930)})
        d.close_day(s, "2027-01-06", {}, [candidate("000003")])
        self.assertIn("跌停", s["positions"]["000001"]["hold"])
        self.assertNotIn("000003", s["positions"])
        self.assertEqual(len(s["trades"]), 0)
        self.assertGreater(s["cash"], 0)

    def test_history_and_separation(self):
        s = d.blank()
        txt = d.render(s)
        self.assertEqual(txt.count("| 回放 |"), 64)
        self.assertEqual(s["cash"], 40000)
        self.assertIn("真实成交未知", txt)
        self.assertEqual(s["trades"], [])
        self.assertEqual(len(s["amps"]), 60)
        json.dumps(s, allow_nan=False)
        self.assertIn("待补算", d.render(dict(error="测试日线缺失")))

    def test_seed_and_gate(self):
        class Stub:
            def scan(self, day, amps):
                self.prev = deepcopy(amps)
                return {}, [
                    candidate(),
                    dict(candidate("000002"), band=False, eligible=False),
                ]

        s = d.blank()
        engine = Stub()
        d.advance(s, d.ANCHOR, engine)
        self.assertEqual(s["amps"], engine.prev[1:] + [5.0])
        self.assertFalse(s["positions"])
        with self.assertRaises(ValueError):
            d.advance(s, d.ANCHOR, engine)

    def test_frozen_models(self):
        params = e.model()
        self.assertEqual(len(params["columns"]), 78)
        self.assertEqual([len(m["trees"]) for m in params["models"]], [120, 120])
        frame = pd.DataFrame(0.0, index=[0], columns=params["columns"])
        self.assertAlmostEqual(
            float(e.predict(frame)[0]), 0.15440743383759642, places=12
        )
