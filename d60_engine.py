"""D60 frozen 78-factor ensemble. Prices in fen, volume in shares, amount in yuan."""

from pathlib import Path
from functools import lru_cache
import json
import pandas as pd
import numpy as np


@lru_cache(maxsize=1)
def model():
    return json.loads(
        Path(__file__).with_name("d60_models.json").read_text(encoding="utf8")
    )


def predict(frame):
    # Numeric HistGradientBoosting trees exported as [feature, split, left, right, missing_left].
    # Walk with Python floats to preserve the double precision of the splits.
    params = model()
    scores = []
    for row in frame[params["columns"]].values.tolist():
        total = 0.0
        for m in params["models"]:
            value = m["bias"]
            for tree in m["trees"]:
                node = tree[0]
                while isinstance(node, list):
                    key, cut, left, right, missing = node
                    x = row[key]
                    node = tree[left if (missing if x != x else x <= cut) else right]
                value += node
            total += value
        scores.append(total / len(params["models"]))
    return np.array(scores)


def pct(a, b):
    return 100 * (a / b - 1)


class Engine:
    def __init__(self, d):
        d = d.sort_values(["num", "day"]).reset_index(drop=True)
        age = d.groupby("num", sort=False).cumcount()
        # The first five warm-up sessions may predate a listing. Skip them for scans.
        good = (
            (~d.st)
            & ((age >= 5) | (d.day <= np.sort(d.day.unique())[4]))
            & (d.high <= (d.pc * 11 + 5) // 10)
            & (d.low >= (d.pc * 9 + 5) // 10)
        )
        mgap = pct(d.open, d.pc).where(good).groupby(d.day).mean()
        self.mgap = d.day.map(mgap).to_numpy()
        self.d = d
        self.keys = d.num.to_numpy("int64") * 100000000 + d.day.to_numpy()
        self.days = np.unique(d.day)
        self.arr = {k: d[k].to_numpy() for k in d}
        self.start = np.maximum.accumulate(
            np.where(np.r_[True, np.diff(d.num) != 0], np.arange(len(d)), 0)
        )

    def scan(self, day, amps):
        s = self.d[self.d.day == day].reset_index(drop=True)
        th = float(np.quantile(amps, 1 / 3))
        prev = self.days[self.days < day][-1]
        d = self.arr
        ix = np.searchsorted(self.keys, s.num.to_numpy("int64") * 100000000 + day) - 1
        age = np.where(
            (ix >= 0) & (d["num"][ix] == s.num.values), ix - self.start[ix] + 1, 0
        )
        assert (d["day"][ix[age > 0]] < day).all()
        ok = (age >= 60) & (d["day"][ix] == prev)
        history = ok
        av = np.zeros(len(ix))
        av[ok] = d["volume"][ix[ok, None] - np.arange(5)].mean(1)
        a19 = np.zeros(len(ix))
        a19[ok] = d["amount"][ix[ok, None] - np.arange(19)].sum(1)
        pc, o, h, l, c, v, a = [
            s[k].to_numpy(dtype=float)
            for k in ["pc", "open", "high", "low", "close", "volume", "amount"]
        ]
        up = (pc * 11 + 5) // 10
        dn = (pc * 9 + 5) // 10
        ok = (
            (~s.st.values)
            & (age >= 5)
            & ((s.cup.values == 0) | (s.cup.values == up))
            & (h <= up)
            & (l >= dn)
            & (o > 0)
            & (v > 0)
            & (pc > 0)
            & (a > 0)
        )
        touch = ok & (h == up)
        rate = 100 - 100 * ((c == up) & ok).sum() / max(1, touch.sum())
        info = dict(
            day=int(day),
            count=len(s),
            universe=int(ok.sum()),
            broken=float(rate),
            bar60=th,
            pool=0,
        )
        if rate >= 40:
            return info, []
        e = (
            history
            & ok
            & (c < up)
            & (c > dn)
            & (h > l)
            & (a >= 1e7)
            & (c >= 200)
            & (c <= 18000)
            & (a <= 1e8)
            & (v <= av * 1.5)
            & ((a + a19) <= 1.2e9)
        )
        if not e.any():
            return info, []
        j = ix[e, None] - np.arange(60)
        d = self.arr

        def stack(k, now):
            return np.column_stack([now[e], d[k][j]])

        P, O, H, L, C, V, A = [
            stack(k, x)
            for k, x in zip(
                ["pc", "open", "high", "low", "close", "volume", "amount"],
                [pc, o, h, l, c, v, a],
            )
        ]
        U = (P * 11 + 5) // 10
        D = (P * 9 + 5) // 10
        z = (
            (~d["st"][j])
            & ((age[e, None] - 1 - np.arange(60)) >= 5)
            & ((d["cup"][j] == 0) | (d["cup"][j] == U[:, 1:]))
            & (H[:, 1:] <= U[:, 1:])
            & (L[:, 1:] >= D[:, 1:])
            & (C[:, 1:] == U[:, 1:])
        )
        R = pct(C, P)
        G = pct(O, P)
        W = pct(C * V, A * 100)
        F = (H - L) / P * 100
        T = (C - L) / np.maximum(H - L, 1)

        def cur(x):
            return x[:, 0]

        def m(x, n):
            return x[:, :n].mean(1)

        E = G - np.column_stack(
            [np.full(len(P), pct(o[ok], pc[ok]).mean()), self.mgap[j]]
        )
        X = dict(
            r=cur(R),
            gap=cur(G),
            intra=pct(cur(C), cur(O)),
            vw=cur(W),
            pos=cur(T),
            amp=cur(F),
            amt=cur(A) / 1e8,
            price=cur(C) / 100,
            failed=cur(H) == cur(U),
            fl=cur(D) == cur(L),
            opz=cur(O) == cur(U),
            yz=z[:, 0],
            yr=R[:, 1],
            yg=G[:, 1],
            yv=W[:, 1],
            yp=T[:, 1],
            yamp=F[:, 1],
            av1=A[:, 0] / A[:, 1],
            rel=cur(R) - pct(c[ok], pc[ok]).mean(),
            rvw=cur(W) - pct(c[ok] * v[ok], a[ok] * 100).mean(),
            exgap=cur(E),
        )
        adj = np.column_stack(
            [np.ones(len(C)), np.cumprod(P[:, :60] / C[:, :60], axis=1)]
        )
        HH = adj * H / C
        LL = adj * L / C
        for n in [5, 20, 60]:
            hh = HH[:, :n].max(1)
            ll = LL[:, :n].min(1)
            for k, value in dict(
                r=pct(1, adj[:, n]),
                pos=(1 - ll) / np.maximum(hh - ll, 1e-10),
                dd=pct(1, hh),
                vr=cur(V) / m(V[:, 1:], n),
                n=z[:, :n].sum(1),
                ma=pct(1, m(adj, n)),
                gap=m(G, n),
                sig=R[:, :n].std(1, ddof=1),
                a=m(A, n) / 1e8,
                cgg=m(E.clip(-1, 1), n),
                win=m(np.sign(E), n),
                freq=m(np.sign(G), n),
                cg=m(G.clip(-1, 1), n),
                cvs=m(W.clip(-1, 1), n),
                pstd=T[:, :n].std(1, ddof=1),
            ).items():
                X[k + str(n)] = value
        X.update(
            streak=z[:, :3].cumprod(1).sum(1),
            vg=m(E, 20),
            vg60=m(E, 60),
            amp20=m(F, 20),
            gpos=m(G > 0, 20),
            gneg=m(G < 0, 20),
            gstd=G[:, :20].std(1, ddof=1),
            break20=pct(1, HH[:, 1:21].max(1)),
            prev3=pct(adj[:, 1], adj[:, 4]),
            relamt=cur(A) / A[:, :20].max(1),
            posavg=m(T, 20),
            vavg=m(W, 20),
        )
        x = pd.DataFrame(X, dtype="float32")
        k = np.flatnonzero(x.n5.values == 0)
        info["pool"] = len(k)
        if not len(k):
            return info, []
        scores = predict(x.iloc[k])
        sub = np.flatnonzero(e)
        best = np.lexsort((s.num.values[sub[k]], -scores))[:2]
        picks = []
        for rank, i in enumerate(best, 1):
            r = s.iloc[sub[k[i]]]
            f = x.iloc[k[i]]
            band = 0.1 <= float(f.cgg20) <= 0.3
            picks.append(
                dict(
                    code=f"{int(r.num):06d}",
                    name=str(r["name"]),
                    rank=rank,
                    score=float(scores[i]),
                    price=int(r.close) / 100,
                    amp=float(f.amp),
                    cgg20=float(f.cgg20),
                    band=band,
                    eligible=band and float(f.amp) >= th,
                )
            )
        return info, picks
