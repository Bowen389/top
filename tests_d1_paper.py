import unittest
import json
from copy import deepcopy
import d1_paper as d


class D1Test(unittest.TestCase):
    def setUp(self):
        self.s = d.blank('2026-12-28')
        self.prior = dict(date=self.s['date'], candidates=[dict(code='000001', name='测试',
            close=10, tag='S', active=[], models=['interval'], rank_amount=30000000)])
        self.q = dict(name='测试', open=9.7, prev_close=10, high=10, close=9.8, low=9.6, volume=10000)
        self.go('2026-12-29')
        self.q.update(prev_close=9.8, open=9.81, low=9.79)

    def go(self, day):
        now = dict(date=day, candidates=[], simulation={m:dict(exits=[]) for m in d.inst.MODELS},
                   tracker=d.inst.initial_state())
        self.s=d.advance(self.s,self.prior,now,{'000001':self.q})
        self.prior=now

    def test_retry(self):
        snap=deepcopy((self.s,self.prior))
        self.go('2026-12-30')
        first=self.s
        self.s,self.prior=snap
        self.go('2026-12-30')
        self.assertEqual(first,self.s)
        self.assertEqual(self.s['orders'][0]['source'],'D1-1·S')
        self.q.update(low=9.8,open=9.8,close=10)
        self.go('2026-12-31')
        self.assertEqual(len(self.s['trades']),1)
        self.assertAlmostEqual(self.s['cash'],200000+self.s['trades'][0]['pnl'])
        json.dumps(self.s,allow_nan=False)

    def test_flat_and_no_fill(self):
        self.q.update(open=9.8,low=9.8)
        self.go('2026-12-30')
        self.assertFalse(self.s['orders'])
        self.q.update(open=9.81,low=9.81)
        self.go('2026-12-31')
        self.assertFalse(self.s['orders'])
        self.assertEqual(self.s['watch'][0]['age'],3)
        self.go('2027-01-04')
        self.assertEqual(self.s['orders'][0]['tag'],'D1-3')
        self.assertFalse(self.s['orders'][0]['filled'])
        self.assertFalse(self.s['watch'])
        self.assertEqual(self.s['cash'],200000)

    def test_primary(self):
        self.prior['candidates']=[dict(code='000001',name='测试',close=9.8,tag='S',active=['n5'],models=['interval'])]
        self.go('2026-12-30')
        self.assertEqual([o['source'] for o in self.s['orders']],['精选S'])
        self.assertFalse(self.s['watch'])

    def test_day_two_even_if_tradable(self):
        self.q.update(open=9.8,low=9.7)
        self.go('2026-12-30')
        self.assertFalse(d.plans(self.s,self.prior)[1])
        self.q.update(open=9.85,low=9.72)
        self.go('2026-12-31')
        self.assertFalse(self.s['orders'])
        self.go('2027-01-04')
        self.assertEqual(self.s['orders'][0]['tag'],'D1-3')
        self.assertTrue(self.s['orders'][0]['filled'])
