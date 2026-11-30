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
            if f4["ticker"].upper().strip() != tk:
                continue  # الشركة مستثمرة بشركة تانية — مش مدير بيشتري أسهم شركته
            buys = [t for t in f4["trades"] if t["code"] == "P"]
            total = sum(t["value"] for t in buys)
            if total < s.get("min_usd", 0) or (f4["owner"], fd) in seen:
                continue
            seen.add((f4["owner"], fd))
            sh = sum(t["shares"] for t in buys)
            sigs.append({"kind": "stock", "symbol": tk, "yahoo": tk, "date": fd, "usd": total,
                         "who": f4["owner"], "role": ", ".join(f4["roles"]) or "Insider",
                         "price": total / sh if sh else None, "roles": f4["roles"],
                         "keys": [f"INSIDER:{f4['owner']}", f"STOCK:{tk}"]})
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
                         "usd": usd, "who": wl["name"], "role": "حوت كريبتو",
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
        sg["rets"] = {}
        for h, ret, alpha in forward_returns(bars, bench, sg["date"], holds):
            sg["rets"][h] = ret
            rows.append({**{k: sg[k] for k in ("kind", "symbol", "date", "usd", "who")},
                         "hold_days": h, "ret": round(ret, 4), "alpha": round(alpha, 4)})
            for k in sg["keys"] + [f"ALL:{sg['kind']}"]:
                groups[k][h].append((ret, alpha))
    track = {k: {str(h): brain.summarize(v) for h, v in hs.items()} for k, hs in groups.items()}
    return rows, track


def _pct(x):
    return f"{x:+.1%}"


def report(track, sigs, cfg):
    from datetime import datetime, timedelta, timezone
    bt = cfg["backtest"]
    hs, hc = bt["stocks_hold_days"], bt["crypto_hold_days"]
    L = ["📊 <b>نتيجة الـ Backtest</b>",
         "❓ <i>رجعنا لورا: كل مرة حوت اشترى، لو إنت اشتريت تاني يوم وبعت بعد فترة — كم كنت ربحت؟</i>"]

    # ── الأسهم ──
    stock = [g for g in sigs if g["kind"] == "stock"]
    rec = track.get("ALL:stock")
    if rec:
        best_h = max(rec, key=lambda h: rec[h]["avg_alpha"])
        b = rec[best_h]
        wins = round(b["win_rate"] * b["n"])
        L += ["", "🏦 <b>الأسهم — لما مدير بيشتري أسهم شركته</b>"]
        if b["avg_ret"] > 0 and b["win_rate"] > 0.5:
            L.append(f"✅ <b>الخلاصة: الأحسن تشتري وتمسك ~{best_h} يوم</b> — "
                     f"{wins} من {b['n']} صفقات ربحت (نصّ الصفقات: {_pct(b['median_ret'])})")
        else:
            L.append(f"❌ <b>الخلاصة: تقليد المدراء بهالأسهم ما كان مربح</b> — "
                     f"أحسن مدة ({best_h} يوم) ربحت {wins} من {b['n']} بس")
        for h in sorted(rec, key=int):
            r = rec[h]
            L.append(f"⏳ {h} يوم: ربح {r['win_rate']:.0%} | النص {_pct(r['median_ret'])} | المتوسط {_pct(r['avg_ret'])}")
        L += ["", f"📋 <b>الصفقات (البيع بعد {best_h} يوم):</b>"]
        for g in sorted(stock, key=lambda g: g["date"], reverse=True)[:15]:
            r = g["rets"].get(int(best_h))
            res = (("✅ " if r > 0 else "❌ ") + _pct(r)) if r is not None else "⏳ لسا ما خلصت المدة"
            L.append(f"• <b>{g['symbol']}</b> | {g['date']} | {g['who'].title()} ({g['role']}) "
                     f"اشترى بـ ${g['usd']/1e6:,.2f}M ⇐ {res}")
    else:
        L += ["", "🏦 الأسهم: ما في مشتريات مدراء كافية بهالأسهم بالفترة."]

    # ── شو أشتري هلأ؟ ──
    today = datetime.now(timezone.utc).date()
    fresh = [g for g in stock if datetime.strptime(g["date"], "%Y-%m-%d").date() >= today - timedelta(days=30)]
    L += ["", "🎯 <b>شو أشتري هلأ؟</b>"]
    if fresh:
        for g in sorted(fresh, key=lambda g: g["date"], reverse=True)[:5]:
            bars = prices.daily(g["yahoo"], "2023-01-01")
            a = brain.analyze({"kind": "stock", "trade_price": g.get("price"), "usd": g["usd"],
                               "roles": g.get("roles", []), "cluster": 1, "keys": g["keys"]},
                              bars, track, hs)
            if not a["stop"]:
                continue
            L.append(f"{a['verdict'].split()[0]} <b>BUY {g['symbol']}</b> — {a['score']}/100 {a['verdict'].split(' ', 1)[1]}\n"
                     f"   👤 {g['who'].title()} اشترى {g['date']} على ${g['price']:,.2f}\n"
                     f"   🎯 دخول ${a['price']:,.2f} | 🛑 SL ${a['stop']:,.2f} | ✅ TP1 ${a['tp1']:,.2f} | 🏁 TP2 ${a['tp2']:,.2f}")
    else:
        L.append("ما في مشتريات مدراء جديدة (آخر 30 يوم) بالأسهم اللي بتراقبها. "
                 "⏳ استنى — أول ما مدير يشتري بيوصلك تنبيه فيه الصفقة كاملة.")

    # ── الكريبتو ──
    crec = track.get("ALL:crypto")
    if crec:
        n = max(r["n"] for r in crec.values())
        L += ["", f"🐋 <b>محافظ الكريبتو:</b> {n} صفقات بس — قليلة كتير لنحكم. "
              "الاعتماد على 📡 <b>تنبيهات البورصات</b> (BTC/ETH) بتوصلك مباشرة."]

    # ── أحسن الحيتان (رابحين فعلاً بس) ──
    good = []
    for k, hsd in track.items():
        if not k.startswith(("WALLET:", "INSIDER:")):
            continue
        cand = [(int(h), s) for h, s in hsd.items() if s["n"] >= 2 and s["avg_ret"] > 0 and s["win_rate"] > 0.5]
        if cand:
            h, s = max(cand, key=lambda x: x[1]["avg_alpha"])
            good.append((s["avg_alpha"], k.split(":", 1)[1], h, s))
    if good:
        L += ["", "🏆 <b>حيتان سجلّهم رابح (قلّدهم):</b>"]
        for _, name, h, s in sorted(good, reverse=True)[:5]:
            L.append(f"• {name.title()}: ربح {s['win_rate']:.0%} من {s['n']} صفقات، متوسط {_pct(s['avg_ret'])} بـ{h} يوم")

    L += ["", "<i>⚠️ عدد الصفقات قليل والأداء الماضي مش ضمان — جرّب على ديمو أول.</i>"]
    return "\n".join(L)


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
    msg = report(track, sigs, cfg) + "\n\n" + " | ".join(notes)
    print(msg)
    if "--no-telegram" not in sys.argv:
        wb.send_telegram(cfg, msg)


if __name__ == "__main__":
    main()
