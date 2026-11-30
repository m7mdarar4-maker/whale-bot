#!/usr/bin/env python3
"""
📊 Backtest — لو قلّدت الحيتان بالماضي، شو كان صار؟
  الدخول: سعر الافتتاح بأول يوم تداول بعد ما انكشفت الصفقة (واقعي، بدون غش)
  الخروج: الإغلاق بعد N يوم
  ألفا  : الربح ناقص ربح السوق بنفس الفترة (SPY للأسهم، BTC للكريبتو)
النتائج ⇐ track_record.json (العقل بيستعمله) + backtest_results.csv + ملخّص عتيليغرام
"""
import csv, os, sys
from collections import defaultdict

import brain, prices
import whale_bot as wb

HERE = os.path.dirname(os.path.abspath(__file__))


def forward_returns(bars, bench, signal_date, holds):
    """[(hold, ret, alpha)] لكل مدة متاحة."""
    i = prices.index_after(bars, signal_date)
    if i is None:
        return []
    entry, d0 = bars[i]["open"], bars[i]["date"]
    j0 = prices.index_on_or_before(bench, d0)
    out = []
    for h in holds:
        if i + h >= len(bars):
            continue
        ret = bars[i + h]["close"] / entry - 1
        alpha = ret
        if j0 is not None:
            j1 = prices.index_on_or_before(bench, bars[i + h]["date"])
            if j1 is not None and j1 > j0:
                alpha = ret - (bench[j1]["close"] / bench[j0]["open"] - 1)
        out.append((h, ret, alpha))
    return out


def stock_signals(cfg):
    s = cfg["stocks"]; ua = wb.env_or(s["sec_user_agent"], "SEC_USER_AGENT"); start = cfg["backtest"]["stocks_start"]
    ciks = wb.ticker_ciks(ua); sigs = []
    for tk in s["tickers"]:
        tk = tk.upper(); cik = ciks.get(tk)
        if not cik:
            continue
        print(f"🔎 {tk}: بجيب إفصاحات Form 4…")
        seen = set()
        for acc, doc, fd in wb.form4_list(cik, ua)[:400]:
            if fd < start:
                break
            try:
                f4 = wb.parse_form4(wb.sec_get(wb.form4_url(cik, acc, doc), ua).text)
            except Exception:
                continue
            total = sum(t["value"] for t in f4["trades"] if t["code"] == "P")
            if total < s.get("min_usd", 0) or (f4["owner"], fd) in seen:
                continue
            seen.add((f4["owner"], fd))
            sigs.append({"kind": "stock", "symbol": tk, "yahoo": tk, "date": fd, "usd": total,
                         "who": f4["owner"], "keys": [f"INSIDER:{f4['owner']}", f"STOCK:{tk}"]})
    return sigs


def crypto_signals(cfg):
    c = cfg["crypto"]; key = wb.env_or(c["etherscan_api_key"], "ETHERSCAN_API_KEY")
    m = wb.mt5_map(cfg); sigs = []
    for wl in c["wallets"]:
        addr = wl["address"].lower()
        if not addr.replace("0x", "").strip("0"):
            continue
        print(f"🔎 {wl['name']}: بجيب تاريخ المعاملات…")
        try:
            txs = wb.fetch_wallet_txs(addr, key, n=10000)
            initiated = wb.fetch_initiated(addr, key, n=10000)
        except Exception as e:
            print("⚠️", e); continue
        buys = wb.analyze_wallet_txs(addr, txs, set(m), initiated)
        syms = sorted({t.get("tokenSymbol", "?") for t in txs})[:25]
        print(f"   {len(txs)} تحويل توكن، {len(initiated)} معاملة من الحوت، {len(buys)} شراء لعملات MT5")
        print("   عملات شافها:", ", ".join(syms))
        seen = set()
        for b in buys:
            info = m[b["symbol"]]; d = wb.utc_date(b["time"])
            bars = prices.daily(info["yahoo"], "2020-01-01")
            usd = wb.buy_usd(b, bars)
            if (usd or 0) < c.get("min_usd", 0) or (info["mt5"], d) in seen:
                continue
            seen.add((info["mt5"], d))
            sigs.append({"kind": "crypto", "symbol": info["mt5"], "yahoo": info["yahoo"], "date": d,
                         "usd": usd, "who": wl["name"],
                         "keys": [f"WALLET:{wl['name']}", f"COIN:{info['mt5']}"]})
    return sigs


def run(cfg, signals):
    bt = cfg["backtest"]
    rows, groups = [], defaultdict(lambda: defaultdict(list))
    for sg in signals:
        stock = sg["kind"] == "stock"
        holds = bt["stocks_hold_days"] if stock else bt["crypto_hold_days"]
        bench = prices.daily(bt["benchmark_stock"] if stock else bt["benchmark_crypto"], "2020-01-01")
        bars = prices.daily(sg["yahoo"], "2020-01-01")
        for h, ret, alpha in forward_returns(bars, bench, sg["date"], holds):
            rows.append({**{k: sg[k] for k in ("kind", "symbol", "date", "usd", "who")},
                         "hold_days": h, "ret": round(ret, 4), "alpha": round(alpha, 4)})
            for k in sg["keys"] + [f"ALL:{sg['kind']}"]:
                groups[k][h].append((ret, alpha))
    track = {k: {str(h): brain.summarize(v) for h, v in hs.items()} for k, hs in groups.items()}
    return rows, track


def report(track):
    lines = ["📊 <b>نتيجة الـ Backtest — لو قلّدت الحيتان</b>"]
    for kind, title in (("stock", "🏦 الأسهم (مشتريات المدراء)"), ("crypto", "🐋 الكريبتو")):
        rec = track.get(f"ALL:{kind}")
        if not rec:
            continue
        lines.append(f"\n<b>{title}</b>")
        for h, s in sorted(rec.items(), key=lambda kv: int(kv[0])):
            lines.append(f"⏳ {h} يوم: {s['n']} صفقة | ربح {s['win_rate']:.0%} | "
                         f"متوسط {s['avg_ret']:+.1%} | ضد السوق {s['avg_alpha']:+.1%}")
    who = []
    for k, hs in track.items():
        if k.startswith(("WALLET:", "INSIDER:")):
            best = max((s for s in hs.values() if s["n"] >= 3), key=lambda s: s["avg_alpha"], default=None)
            if best:
                h = [hh for hh, s in hs.items() if s is best][0]
                who.append((best["avg_alpha"], k.split(":", 1)[1], h, best))
    if who:
        who.sort(reverse=True)
        lines.append("\n🏆 <b>أحسن حيتان تقلّدهم</b>")
        for a, name, h, s in who[:5]:
            lines.append(f"• {name}: {s['win_rate']:.0%} ربح، {s['avg_ret']:+.1%} بـ{h} يوم")
        worst = [x for x in who[5:] if x[0] < 0][-3:]
        if worst:
            lines.append("\n🚫 <b>أسوأ حيتان (لا تقلّدهم)</b>")
        for a, name, h, s in worst:
            lines.append(f"• {name}: {s['win_rate']:.0%} ربح، {s['avg_ret']:+.1%} بـ{h} يوم")
    if len(lines) == 1:
        lines.append("ما لقيت صفقات كافية — زيد محافظ أو أسهم أو رجّع تاريخ البداية لورا.")
    lines.append("\n<i>⚠️ الأداء الماضي مش ضمان للمستقبل</i>")
    return "\n".join(lines)


def main():
    cfg = wb.load_json(os.path.join(HERE, "config.json"), None) or sys.exit("❌ config.json")
    sigs, notes = [], []
    for name, fn in (("stocks", stock_signals), ("crypto", crypto_signals)):
        if not cfg[name].get("enabled"):
            continue
        try:
            got = fn(cfg)
            sigs += got
            notes.append(f"{'🏦 أسهم' if name == 'stocks' else '🐋 كريبتو'}: {len(got)} إشارة")
        except Exception as e:
            print(f"⚠️ {name} فشل:", repr(e))
            notes.append(f"⚠️ {'الأسهم' if name == 'stocks' else 'الكريبتو'} فشل: {str(e)[:80]}")
    print(f"✓ {len(sigs)} إشارة شراء تاريخية")
    rows, track = run(cfg, sigs)
    wb.save_json(os.path.join(HERE, "track_record.json"), track)
    with open(os.path.join(HERE, "backtest_results.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["kind", "symbol", "date", "usd", "who", "hold_days", "ret", "alpha"])
        w.writeheader(); w.writerows(rows)
    msg = report(track) + "\n\n" + "\n".join(notes)
    print(msg)
    if "--no-telegram" not in sys.argv:
        wb.send_telegram(cfg, msg)


if __name__ == "__main__":
    main()
