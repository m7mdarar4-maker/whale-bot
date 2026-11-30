"""أسعار يومية مجانية من Yahoo Finance (أسهم + كريبتو) بدون مكتبات إضافية."""
import time
from datetime import datetime, timezone
import requests

_CACHE = {}
UA = {"User-Agent": "Mozilla/5.0 (WhaleBot)"}


def daily(symbol, start="2020-01-01"):
    """يرجّع قائمة شموع يومية: [{date, open, high, low, close}] مرتّبة من الأقدم."""
    key = (symbol, start)
    if key in _CACHE:
        return _CACHE[key]
    p1 = int(datetime.strptime(start, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
    p2 = int(time.time()) + 86400
    bars = []
    for host in ("query1", "query2"):
        try:
            r = requests.get(
                f"https://{host}.finance.yahoo.com/v8/finance/chart/{symbol}",
                params={"period1": p1, "period2": p2, "interval": "1d"},
                headers=UA, timeout=30)
            res = r.json()["chart"]["result"][0]
            q = res["indicators"]["quote"][0]
            for i, ts in enumerate(res.get("timestamp", [])):
                o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
                if None in (o, h, l, c):
                    continue
                d = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
                bars.append({"date": d, "open": o, "high": h, "low": l, "close": c})
            break
        except Exception as e:
            print(f"⚠️ Yahoo {symbol}:", e)
    _CACHE[key] = bars
    return bars


def index_after(bars, date_str):
    """أول شمعة تاريخها بعد التاريخ المعطى (يوم الدخول الواقعي)."""
    for i, b in enumerate(bars):
        if b["date"] > date_str:
            return i
    return None


def index_on_or_before(bars, date_str):
    idx = None
    for i, b in enumerate(bars):
        if b["date"] <= date_str:
            idx = i
        else:
            break
    return idx
