"""Convert each strategy's opening predicate to an inclusive range of legal ticks."""
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP

def dec(x):
    return Decimal(str(x))

def cents(price, mode=ROUND_HALF_UP):
    return int((dec(price) * 100).to_integral_value(rounding=mode))

def board_limits(code, ref):
    width = 20 if code.startswith(("688", "689")) else 10
    return (cents(dec(ref)*(100-width)/100), cents(dec(ref)*(100+width)/100))

def price_band(route, row, ref=None):
    """Return (low, high) as integer cents; ref may change on an ex-right date."""
    close = dec(row.get("signal_close_raw", row.get("close")))
    ref = close if ref is None else dec(ref)
    if not ref.is_finite() or ref <= 0 or not close.is_finite() or close <= 0:
        raise ValueError("无有效收盘价")
    down, up = board_limits(row["code"], ref)
    lo, hi = down + 1, up - 1
    if route in ("D1-1", "D1-2", "D1-3"):
        lo = max(lo, cents(ref, ROUND_FLOOR)+1)
        return (lo, hi) if lo <= hi else None
    if route in ("S", "Z"):
        lo = max(lo, cents(ref, ROUND_CEILING))
    elif route in ("B", "W"):
        lo = max(lo, cents(ref * dec(".97"), ROUND_CEILING))
        hi = min(hi, cents(ref, ROUND_CEILING)-1)
        if route == "B":
            # Never round the VWAP to 2 places before testing the lower bound.
            lo = max(lo, cents(ref * dec(row["amount"]) / (close * dec(row["volume"])), ROUND_CEILING))
    elif route in ("v3", "C1", "C2"):
        lower, upper = {"v3": (".95", "1.06"), "C1": (".95", ".98"), "C2": (".975", "1.05")}[route]
        lo = max(lo, cents(ref * dec(lower), ROUND_CEILING))
        hi = min(hi, cents(ref * dec(upper), ROUND_FLOOR))
    elif route == "s2":
        # S2 uses the signal day's raw close and a strictly exclusive ceiling.
        hi = min(hi, cents(close * dec("1.0985"), ROUND_CEILING)-1)
    elif route == "bf":
        hi = min(hi, cents(ref * dec("1.08"), ROUND_FLOOR))
    elif route == "g3_after_bf":
        lo = max(lo, cents(ref * dec("1.08"), ROUND_FLOOR)+1)
    elif route not in ("g3", "lh"):
        raise ValueError("unknown route "+route)
    return (lo, hi) if lo <= hi else None
