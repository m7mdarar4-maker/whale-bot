"""
🧠 عقل البوت — بيقيّم كل صفقة حوت:
   هل بيستاهل تقلّد؟  ولأي مدى (قريب / بعيد)؟  ووين وقف الخسارة والهدف؟
بدون ذكاء اصطناعي مدفوع: قواعد واضحة + سجل الحوت الحقيقي من الـ backtest.
"""
import json, os, statistics

HERE = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(HERE, "track_record.json")


# ───────── مؤشرات فنية ─────────
def sma(vals, n):
    return sum(vals[-n:]) / n if len(vals) >= n else None


def rsi(closes, n=14):
    if len(closes) <= n:
        return None
    gains, losses = [], []
    for a, b in zip(closes[-n - 1:-1], closes[-n:]):
        d = b - a
        gains.append(max(d, 0)); losses.append(max(-d, 0))
    ag, al = sum(gains) / n, sum(losses) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def atr_pct(bars, n=14):
    if len(bars) <= n:
        return None
    trs = []
    for prev, b in zip(bars[-n - 1:-1], bars[-n:]):
        trs.append(max(b["high"] - b["low"], abs(b["high"] - prev["close"]), abs(b["low"] - prev["close"])))
    return (sum(trs) / n) / bars[-1]["close"]


def indicators(bars):
    closes = [b["close"] for b in bars]
    return {
        "price": closes[-1] if closes else None,
        "ma50": sma(closes, 50), "ma200": sma(closes, 200),
        "rsi": rsi(closes), "atr_pct": atr_pct(bars),
    }


# ───────── سجل الحيتان (من backtest.py) ─────────
def load_track():
    try:
        with open(TRACK_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def best_record(track, keys, min_n=3):
    """أقوى سجل متاح من المفاتيح (الحوت نفسه أولاً، بعدين السهم/العملة)."""
    for k in keys:
        rec = track.get(k)
        if not rec:
            continue
        good = {h: s for h, s in rec.items() if s["n"] >= min_n}
        if good:
            h, s = max(good.items(), key=lambda kv: kv[1]["avg_alpha"])
            return k, int(h), s
    return None, None, None


# ───────── التقييم ─────────
def analyze(sig, bars, track, hold_days):
    """
    sig = {kind: 'stock'|'crypto', trade_price, usd, roles, cluster, confirmed_swap, keys:[...]}
    يرجّع: score, verdict, horizon, reasons, stop, target
    """
    score, reasons = 50, []
    ind = indicators(bars) if bars else {}
    price = ind.get("price")
    is_crypto = sig["kind"] == "crypto"
    side = sig.get("side", "BUY")
    sell = side == "SELL"

    # 1) سجل الحوت — أهم عامل
    key, h, rec = best_record(track, sig["keys"])
    if rec:
        wr, avg = rec["win_rate"], rec["avg_ret"]
        who = "هالحوت" if key.startswith(("WALLET:", "INSIDER:")) else "مشتريات الحيتان بهالسهم"
        reasons.append(f"📜 سجل {who}: ربح {wr:.0%} من {rec['n']} مرات، متوسط {avg:+.1%} خلال {h} يوم")
        score += max(-25, min(25, (wr - 0.5) * 60 + rec["avg_alpha"] * 100))
    else:
        if any(k.startswith("FLOW:") for k in sig["keys"]):
            reasons.append("📡 إشارة تدفقات بورصات — بتعتمد على الترند والزخم")
        else:
            reasons.append("📜 ما في سجل كافي لهالحوت بعد")
        h = None

    # 2) فاتك القطار؟
    tp = sig.get("trade_price")
    if price and tp and not sell:
        chase = price / tp - 1
        limit = 0.15 if is_crypto else 0.08
        if chase > limit:
            score -= 20; reasons.append(f"🚂 السعر طلع {chase:+.1%} من وقت ما اشترى — متأخر، خطر تشتري بالقمة")
        elif chase > limit / 2:
            score -= 8; reasons.append(f"⏱ السعر طلع {chase:+.1%} من شرائه — لسا ممكن بس بحذر")
        elif chase < -limit / 2:
            score += 5; reasons.append(f"🏷 السعر أرخص من سعر الحوت بـ{abs(chase):.1%}")
        else:
            score += 5; reasons.append(f"✅ قريب من سعر الحوت ({chase:+.1%}) — لسا بوقت")

    # 3) الترند
    ma50, ma200 = ind.get("ma50"), ind.get("ma200")
    if price and ma200:
        up = price > ma200 and (ma50 or 0) > ma200
        if up:
            score += -10 if sell else 10
            reasons.append("📈 ترند صاعد (فوق متوسط 50 و200 يوم)" + (" — عكس صفقة البيع ⚠️" if sell else ""))
        elif price < ma200:
            score += 10 if sell else -5
            reasons.append("📉 تحت متوسط 200 يوم" + (" — مع صفقة البيع ✅" if sell else " — الحوت ممكن عم يجمّع لمدى بعيد"))

    # 4) الزخم RSI
    r = ind.get("rsi")
    if r is not None:
        if r > 72:
            score += 8 if sell else -10
            reasons.append(f"🔥 RSI {r:.0f} — تشبّع شراء" + (", مناسب للبيع" if sell else ", ممكن تصحيح قريب"))
        elif r < 30:
            score += -10 if sell else 6
            reasons.append(f"🧊 RSI {r:.0f} — تشبّع بيع" + (", خطر ترتد لفوق" if sell else ", دخول أرخص"))
        else:
            reasons.append(f"⚖️ RSI {r:.0f} — طبيعي")

    # 5) قوة الإشارة
    usd = sig.get("usd") or 0
    if is_crypto:
        if sig.get("confirmed_swap"):
            score += 5
        if usd >= 1_000_000:
            score += 7; reasons.append(f"💪 حجم ضخم ({usd/1e6:.1f}M$) — ثقة عالية")
    else:
        roles = " ".join(sig.get("roles", [])).upper()
        if any(t in roles for t in ("CEO", "CHIEF EXECUTIVE", "CFO", "PRESIDENT")):
            score += 8; reasons.append("👔 المشتري من الإدارة العليا (CEO/CFO) — إشارة قوية")
        if sig.get("cluster", 1) >= 2:
            score += 10; reasons.append(f"👥 {sig['cluster']} مطّلعين اشتروا خلال أسبوعين — إشارة قوية جداً")
        if usd >= 1_000_000:
            score += 5; reasons.append(f"💪 شراء بـ{usd/1e6:.1f}M$ من جيبه")

    # 6) التذبذب ⇐ وقف خسارة وهدف
    ap = ind.get("atr_pct")
    stop = tp1 = tp2 = None
    if price and ap:
        if ap > (0.06 if is_crypto else 0.04):
            score -= 7; reasons.append(f"🌪 تذبذب عالي ({ap:.1%} يومياً) — قلّل حجم الصفقة")
        risk = 1.5 * ap                         # وقف الخسارة = 1.5 × ATR
        exp = abs(rec["avg_ret"]) if rec else 0
        r2 = max(3 * ap, min(exp, 8 * ap))       # الهدف التاني ≥ 2R
        d = -1 if sell else 1
        stop = price * (1 - d * risk)
        tp1 = price * (1 + d * risk)             # 1R — سكّر نص الصفقة وحرّك الستوب للدخول
        tp2 = price * (1 + d * r2)

    # المدى: من أحسن مدة بسجل الحوت، وإلا حسب نوع الصفقة
    if h is None:
        if not is_crypto:
            h = hold_days[-1]          # مشتريات المطلعين تاريخياً أقوى على المدى البعيد
        elif price and ma200 and price < ma200:
            h = hold_days[-1]          # تجميع تحت الترند ⇐ صبر
        else:
            h = hold_days[1] if len(hold_days) > 1 else hold_days[0]
    horizon = (f"⚡️ مدى قريب (~{h} يوم)" if h <= hold_days[0]
               else f"🌳 مدى بعيد (~{h} يوم)" if h >= hold_days[-1]
               else f"📆 مدى متوسط (~{h} يوم)")

    score = int(max(0, min(100, round(score))))
    verdict = ("✅ يستاهل تقلّده" if score >= 65 else
               "🟡 ممكن بس بحذر وحجم صغير" if score >= 45 else
               "🔴 مخاطرة — الأفضل تتفرّج")
    return {"score": score, "verdict": verdict, "horizon": horizon, "side": side,
            "reasons": reasons, "stop": stop, "tp1": tp1, "tp2": tp2, "price": price}


def _px(x):
    return f"{x:,.2f}" if x >= 100 else f"{x:,.4f}" if x >= 1 else f"{x:.8f}".rstrip("0")


def format_analysis(a, symbol=""):
    bar = "🟩" * (a["score"] // 20) + "⬜️" * (5 - a["score"] // 20)
    lines = [f"\n🧠 <b>تحليل البوت: {a['score']}/100</b> {bar}",
             f"<b>{a['verdict']}</b>", f"⏳ {a['horizon']}"]
    lines += [f"• {r}" for r in a["reasons"]]
    p = a["price"]
    if a["stop"] and p:
        sell = a["side"] == "SELL"
        icon = "🔴 SELL" if sell else "🟢 BUY"
        rr = abs(a["tp2"] - p) / abs(p - a["stop"])
        lines += [
            "",
            "📌 <b>خطة الصفقة</b>" + ("" if a["score"] >= 45 else " <i>(مش منصوح فيها)</i>"),
            f"<b>{icon} {symbol}</b>",
            f"🎯 دخول: <code>{_px(p)}</code> (سعر السوق)",
            f"🛑 Stop Loss: <code>{_px(a['stop'])}</code> ({a['stop']/p-1:+.1%})",
            f"✅ TP1: <code>{_px(a['tp1'])}</code> ({a['tp1']/p-1:+.1%}) ← سكّر نص الصفقة وحرّك الستوب للدخول",
            f"🏁 TP2: <code>{_px(a['tp2'])}</code> ({a['tp2']/p-1:+.1%})",
            f"⚖️ مخاطرة:عائد = 1:{rr:.1f} | خاطر بـ 1% من حسابك بس",
        ]
    lines.append("<i>⚠️ تحليل آلي، مش نصيحة مالية</i>")
    return "\n".join(lines)


def summarize(rets):
    """إحصائيات مجموعة صفقات: [(ret, alpha), ...]"""
    if not rets:
        return None
    r = [x[0] for x in rets]; a = [x[1] for x in rets]
    return {"n": len(r), "win_rate": sum(1 for x in r if x > 0) / len(r),
            "avg_ret": statistics.mean(r), "median_ret": statistics.median(r),
            "avg_alpha": statistics.mean(a)}
