#!/usr/bin/env python3
"""
🐋 Whale Bot — تنبيهات الحيتان + عقل بيحلّل كل صفقة
  • كريبتو : محافظ إيثيريوم (Etherscan V2) — بس العملات الموجودة على MT5
  • أسهم   : مشتريات المدراء والمطلعين (SEC Form 4) — بس الأسهم بقائمتك

python whale_bot.py          تشغيل مستمر
python whale_bot.py --once   فحص مرة (GitHub Actions)
python whale_bot.py --test   رسالة تجربة لتيليغرام
"""
import json, os, re, sys, time
from datetime import datetime, timezone, timedelta
import xml.etree.ElementTree as ET
import requests

import brain, prices, flows

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")
STATE_PATH = os.path.join(HERE, "state.json")
STABLES = {"USDT", "USDC", "DAI", "BUSD", "FDUSD", "PYUSD", "USDE", "TUSD", "USD1"}


# ───────────────────────── أدوات ─────────────────────────
def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def env_or(val, name):
    return os.environ.get(name) or val


def fmt_usd(x):
    if x is None:
        return "غير معروفة"
    return f"${x/1e6:,.2f}M" if x >= 1e6 else f"${x/1e3:,.1f}K" if x >= 1e3 else f"${x:,.0f}"


def send_telegram(cfg, text):
    token = env_or(cfg["telegram_bot_token"], "TELEGRAM_BOT_TOKEN")
    chat = env_or(cfg["telegram_chat_id"], "TELEGRAM_CHAT_ID")
    for chunk in [text[i:i + 4000] for i in range(0, len(text), 4000)]:
        try:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                              json={"chat_id": chat, "text": chunk, "parse_mode": "HTML",
                                    "disable_web_page_preview": True}, timeout=20)
            if not r.ok:
                print("⚠️ تيليغرام:", r.text[:200])
        except requests.RequestException as e:
            print("⚠️ تيليغرام:", e)


def mt5_map(cfg):
    return {k.upper(): v for k, v in cfg["crypto"].get("mt5_symbols", {}).items()}


def utc_date(ts):
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d")


# ───────────────────────── كريبتو ─────────────────────────
def fetch_wallet_txs(addr, key, n=100):
    r = requests.get("https://api.etherscan.io/v2/api", params={
        "chainid": 1, "module": "account", "action": "tokentx", "address": addr,
        "page": 1, "offset": n, "sort": "desc", "apikey": key}, timeout=60)
    res = r.json().get("result")
    return res if isinstance(res, list) else []


def fetch_initiated(addr, key, n=100):
    """المعاملات اللي الحوت بعتها بنفسه {hash: ETH المدفوع} — لكشف الشراء بـ ETH."""
    try:
        r = requests.get("https://api.etherscan.io/v2/api", params={
            "chainid": 1, "module": "account", "action": "txlist", "address": addr,
            "page": 1, "offset": n, "sort": "desc", "apikey": key}, timeout=60)
        res = r.json().get("result")
        if not isinstance(res, list):
            return {}
        return {t["hash"]: int(t["value"]) / 1e18 for t in res
                if t["from"].lower() == addr.lower() and t.get("isError") == "0"}
    except Exception as e:
        print("⚠️ txlist:", e)
        return {}


def analyze_wallet_txs(wallet, txs, allowed, initiated=None):
    """
    مشتريات مؤكدة: بنفس المعاملة الحوت دفع (دولار مستقر أو WETH) واستلم عملة من قائمة MT5.
    """
    w = wallet.lower()
    by_hash = {}
    for t in txs:
        by_hash.setdefault(t["hash"], []).append(t)
    buys = []
    for h, group in by_hash.items():
        paid = [t for t in group if t["from"].lower() == w]
        for t in group:
            sym = t.get("tokenSymbol", "?").upper()
            if t["to"].lower() != w or sym not in allowed:
                continue
            dec = int(t.get("tokenDecimal") or 0)
            amount = int(t["value"]) / (10 ** dec)
            pay_ok = STABLES if sym == "WETH" else STABLES | {"WETH"}
            paid_with = None
            for p in paid:
                ps = p.get("tokenSymbol", "").upper()
                if ps in pay_ok and ps != sym:
                    paid_with = (ps, int(p["value"]) / (10 ** int(p.get("tokenDecimal") or 0)))
            if not paid_with and initiated is not None and h in initiated:
                # الحوت هو اللي عمل المعاملة واستلم العملة ⇐ Swap مدفوع بـ ETH أو توكن تاني
                eth = initiated[h]
                paid_with = ("ETH", eth) if eth > 0 else ("SWAP", 0)
            if not paid_with:
                continue  # مجرد تحويل، مش شراء
            buys.append({"hash": h, "symbol": sym, "contract": t["contractAddress"].lower(),
                         "amount": amount, "time": int(t["timeStamp"]), "paid_with": paid_with})
    return buys


def buy_usd(b, bars):
    ps, pamt = b["paid_with"]
    if ps in STABLES:
        return pamt
    i = prices.index_on_or_before(bars, utc_date(b["time"]))
    if ps in ("WETH", "ETH"):
        eth = prices.daily("ETH-USD", "2020-01-01")
        j = prices.index_on_or_before(eth, utc_date(b["time"]))
        return pamt * eth[j]["close"] if j is not None else None
    return b["amount"] * bars[i]["close"] if i is not None else None


def check_crypto(cfg, state, track):
    c = cfg["crypto"]
    key = env_or(c["etherscan_api_key"], "ETHERSCAN_API_KEY")
    m = mt5_map(cfg)
    seen = state.setdefault("crypto_seen", {})
    hold = cfg["backtest"]["crypto_hold_days"]
    alerts = []
    for wl in c["wallets"]:
        addr = wl["address"].lower()
        if not addr.replace("0x", "").strip("0"):
            continue
        try:
            txs = fetch_wallet_txs(addr, key)
            initiated = fetch_initiated(addr, key)
        except Exception as e:
            print("⚠️ Etherscan:", e); continue
        first = addr not in seen
        known = set(seen.get(addr, []))
        new = [t for t in txs if t["hash"] not in known]
        seen[addr] = list(known | {t["hash"] for t in txs})[-500:]
        if first:
            print(f"✓ أول تشغيل لـ {wl['name']} — حفظت السجل"); continue

        for b in analyze_wallet_txs(addr, new, set(m), initiated):
            info = m[b["symbol"]]
            bars = prices.daily(info["yahoo"], "2023-01-01")
            usd = buy_usd(b, bars)
            if usd is not None and usd < c.get("min_usd", 0):
                continue
            trade_price = usd / b["amount"] if usd and b["amount"] else None
            a = brain.analyze({"kind": "crypto", "trade_price": trade_price, "usd": usd,
                               "confirmed_swap": True,
                               "keys": [f"WALLET:{wl['name']}", f"COIN:{info['mt5']}"]},
                              bars, track, hold)
            alerts.append(
                f"🐋 <b>حوت كريبتو اشترى!</b>\n👤 {wl['name']}\n"
                f"🪙 <b>{b['symbol']}</b> ⇐ على MT5: <code>{info['mt5']}</code>\n"
                f"📦 {b['amount']:,.2f} | 💰 {fmt_usd(usd)}\n"
                + (f"💸 دفع: {b['paid_with'][1]:,.4g} {b['paid_with'][0]}\n" if b['paid_with'][1] else "")+
                f"🔗 https://etherscan.io/tx/{b['hash']}"
                + brain.format_analysis(a, info["mt5"]))
        time.sleep(0.4)
    return alerts


# ───────────────────────── أسهم (SEC Form 4) ─────────────────────────
_CIK = None


def sec_get(url, ua, tries=3):
    """SEC بتطلب User-Agent فيه اسم + إيميل، وحد 10 طلبات/ثانية."""
    host = url.split("/")[2]
    for i in range(tries):
        time.sleep(0.15 + i)
        r = requests.get(url, headers={"User-Agent": ua, "Accept-Encoding": "gzip, deflate",
                                       "Host": host}, timeout=30)
        if r.status_code == 200:
            return r
        print(f"⚠️ SEC {r.status_code} ← {url[:70]}")
    r.raise_for_status()
    return r


def ticker_ciks(ua):
    global _CIK
    if _CIK is None:
        try:
            d = sec_get("https://www.sec.gov/files/company_tickers.json", ua).json()
            _CIK = {v["ticker"].upper(): str(v["cik_str"]).zfill(10) for v in d.values()}
        except Exception as e:
            print("⚠️ company_tickers.json فشل، بجرّب المصدر الاحتياطي:", e)
            txt = sec_get("https://www.sec.gov/include/ticker.txt", ua).text
            _CIK = {}
            for line in txt.splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[1].isdigit():
                    _CIK[parts[0].upper()] = parts[1].zfill(10)
    return _CIK


def form4_list(cik, ua):
    """[(accession, primaryDoc, filingDate)] من الأحدث للأقدم."""
    rec = sec_get(f"https://data.sec.gov/submissions/CIK{cik}.json", ua).json()["filings"]["recent"]
    return [(a, d, fd) for f, a, d, fd in zip(rec["form"], rec["accessionNumber"],
                                              rec["primaryDocument"], rec["filingDate"]) if f == "4"]


def form4_url(cik, acc, doc):
    raw = re.sub(r"^xslF345X\d+/", "", doc)
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{raw}"


def strip_ns(root):
    for el in root.iter():
        if "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def _t(el, path):
    x = el.find(path)
    return x.text.strip() if x is not None and x.text else ""


def parse_form4(xml_text):
    root = strip_ns(ET.fromstring(xml_text))
    rel = root.find("reportingOwner/reportingOwnerRelationship")
    roles = []
    if rel is not None:
        if _t(rel, "isDirector") in ("1", "true"): roles.append("Director")
        if _t(rel, "isOfficer") in ("1", "true"): roles.append(_t(rel, "officerTitle") or "Officer")
        if _t(rel, "isTenPercentOwner") in ("1", "true"): roles.append("10% Owner")
    trades = []
    for tr in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        sh = float(_t(tr, "transactionAmounts/transactionShares/value") or 0)
        px = float(_t(tr, "transactionAmounts/transactionPricePerShare/value") or 0)
        trades.append({"code": _t(tr, "transactionCoding/transactionCode"), "shares": sh,
                       "price": px, "value": sh * px, "date": _t(tr, "transactionDate/value")})
    return {"owner": _t(root, "reportingOwner/reportingOwnerId/rptOwnerName"), "roles": roles,
            "ticker": _t(root, "issuer/issuerTradingSymbol"),
            "company": _t(root, "issuer/issuerName"), "trades": trades}


def check_stocks(cfg, state, track):
    s = cfg["stocks"]; ua = env_or(s["sec_user_agent"], "SEC_USER_AGENT")
    seen = state.setdefault("sec_seen", {})
    recent = state.setdefault("recent_buys", {})   # لكشف شراء جماعي
    hold = cfg["backtest"]["stocks_hold_days"]
    alerts = []
    try:
        ciks = ticker_ciks(ua)
    except Exception as e:
        print("⚠️ SEC:", e); return alerts
    today = datetime.now(timezone.utc).date()
    for tk in s["tickers"]:
        tk = tk.upper(); cik = ciks.get(tk)
        if not cik:
            print("⚠️ رمز مش موجود:", tk); continue
        try:
            filings = form4_list(cik, ua)
        except Exception as e:
            print("⚠️ SEC:", e); continue
        first = tk not in seen
        known = set(seen.get(tk, []))
        new = []
        for acc, doc, fd in filings:
            if acc in known or len(new) >= 15:
                break
            new.append((acc, doc, fd))
        seen[tk] = (list(known) + [a for a, _, _ in new])[-300:]
        if first:
            print(f"✓ أول تشغيل لـ {tk} — حفظت السجل"); continue

        for acc, doc, fd in new:
            try:
                f4 = parse_form4(sec_get(form4_url(cik, acc, doc), ua).text)
            except Exception as e:
                print("⚠️ Form 4:", e); continue
            if f4["ticker"].upper().strip() != tk:
                continue  # الشركة هي المستثمرة بشركة تانية، مش مدير بيشتري أسهم شركته
            buys = [t for t in f4["trades"] if t["code"] == "P"]
            total = sum(t["value"] for t in buys)
            if not buys or total < s.get("min_usd", 0):
                continue
            shares = sum(t["shares"] for t in buys)
            avg_px = total / shares if shares else None
            # شراء جماعي: كم مطّلع مختلف اشترى بآخر 14 يوم
            lst = [x for x in recent.get(tk, [])
                   if datetime.strptime(x[1], "%Y-%m-%d").date() > today - timedelta(days=14)]
            lst.append([f4["owner"], fd]); recent[tk] = lst
            cluster = len({x[0] for x in lst})

            bars = prices.daily(tk, "2023-01-01")
            a = brain.analyze({"kind": "stock", "trade_price": avg_px, "usd": total,
                               "roles": f4["roles"], "cluster": cluster,
                               "keys": [f"INSIDER:{f4['owner']}", f"STOCK:{tk}"]},
                              bars, track, hold)
            alerts.append(
                f"🏦 <b>مدير اشترى أسهم شركته!</b>\n"
                f"📊 <b>{tk}</b> — {f4['company']} ⇐ MT5: <code>{tk}</code>\n"
                f"👤 {f4['owner']} ({', '.join(f4['roles']) or 'Insider'})\n"
                f"📦 {shares:,.0f} سهم × ${avg_px:,.2f} | 💰 {fmt_usd(total)}\n"
                f"📅 الصفقة: {buys[0]['date']} | الإفصاح: {fd}\n"
                f"🔗 {form4_url(cik, acc, doc)}"
                + brain.format_analysis(a, tk))
    return alerts


# ───────────────────────── التشغيل ─────────────────────────
def run_once(cfg):
    state = load_json(STATE_PATH, {})
    track = brain.load_track()
    alerts = []
    def check_flows(cfg, state, track):
        return flows.check_flows(cfg, state, track, env_or, fmt_usd)

    for name, fn in (("flows", check_flows), ("crypto", check_crypto), ("stocks", check_stocks)):
        if cfg.get(name, {}).get("enabled"):
            try:
                alerts += fn(cfg, state, track)
            except Exception as e:
                print(f"⚠️ خطأ في {name}:", e)
    state["last_run_day"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")  # يبقي GitHub فعّال
    save_json(STATE_PATH, state)
    for a in alerts:
        send_telegram(cfg, a); time.sleep(1)
    print(time.strftime("%H:%M:%S"), f"— {len(alerts)} تنبيه")


def main():
    cfg = load_json(CONFIG_PATH, None) or sys.exit("❌ ما لقيت config.json")
    if "--test" in sys.argv:
        send_telegram(cfg, "✅ <b>Whale Bot شغّال!</b> 🐋🧠"); return
    if "--demo" in sys.argv:   # رسالة تجريبية بشكل التنبيه الحقيقي
        bars = prices.daily("ETH-USD", "2023-01-01")
        a = brain.analyze({"kind": "crypto", "side": "BUY", "usd": None, "keys": []},
                          bars, brain.load_track(), cfg["backtest"]["crypto_hold_days"])
        send_telegram(cfg, "🧪 <b>تجربة — هيك رح يوصلك التنبيه</b>\n📡 <b>حركة حيتان عالبورصات!</b>\n"
                      "🔼 الحيتان سحبت صافي <b>5,000 ETH</b> من البورصات (مثال)" + brain.format_analysis(a, "ETHUSD"))
        return
    if "--once" in sys.argv:
        run_once(cfg); return
    print("🐋 البوت شغّال… (Ctrl+C للإيقاف)")
    while True:
        run_once(cfg); time.sleep(cfg.get("check_every_seconds", 300))


if __name__ == "__main__":
    main()
