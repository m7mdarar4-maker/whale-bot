"""
📡 تدفقات البورصات — أقوى إشارة حيتان على BTC/ETH:
   🔼 ETH ضخم طالع من البورصات   ⇐ الحيتان عم تسحب وتخزّن  ⇐ BUY ETHUSD
   🔽 ETH ضخم داخل عالبورصات     ⇐ الحيتان ناوية تبيع       ⇐ SELL ETHUSD
   💵 USDT/USDC ضخم داخل البورصات ⇐ سيولة جاهزة للشراء       ⇐ BUY BTCUSD
"""
import time
import requests

import brain, prices

API = "https://api.etherscan.io/v2/api"
STABLES = {
    "0xdac17f958d2ee523a2206206994597c13d831ec7": "USDT",
    "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48": "USDC",
}


def _get(params, key):
    params = {"chainid": 1, "page": 1, "sort": "desc", "apikey": key, **params}
    r = requests.get(API, params=params, timeout=60)
    res = r.json().get("result")
    return res if isinstance(res, list) else []


def check_flows(cfg, state, track, env_or, fmt_usd):
    f = cfg["flows"]
    key = env_or(cfg["crypto"]["etherscan_api_key"], "ETHERSCAN_API_KEY")
    exch = {e["address"].lower(): e["name"] for e in f["exchanges"]}
    last = state.setdefault("flow_last_block", {})
    eth_in = eth_out = stable_in = 0.0
    big = []   # أكبر الحركات للعرض
    first_run = False

    for addr, name in exch.items():
        try:
            txs = _get({"module": "account", "action": "txlist", "address": addr, "offset": 1000}, key)
            time.sleep(0.25)
            toks = _get({"module": "account", "action": "tokentx", "address": addr, "offset": 1000}, key)
            time.sleep(0.25)
        except Exception as e:
            print("⚠️ flows:", name, e); continue
        top = max([int(t["blockNumber"]) for t in txs + toks] or [0])
        prev = last.get(addr)
        last[addr] = max(top, prev or 0)
        if prev is None:
            first_run = True
            continue

        for t in txs:
            if int(t["blockNumber"]) <= prev or t.get("isError") != "0":
                continue
            v = int(t["value"]) / 1e18
            frm, to = t["from"].lower(), (t["to"] or "").lower()
            if v < f["min_eth_tx"] or (frm in exch and to in exch):
                continue  # صغيرة أو تحويل داخلي بين البورصات
            if to == addr:
                eth_in += v; big.append(("🔽", f"{v:,.0f} ETH دخلت {name}"))
            elif frm == addr:
                eth_out += v; big.append(("🔼", f"{v:,.0f} ETH طلعت من {name}"))

        for t in toks:
            sym = STABLES.get(t["contractAddress"].lower())
            if not sym or int(t["blockNumber"]) <= prev:
                continue
            v = int(t["value"]) / 10 ** int(t["tokenDecimal"])
            frm, to = t["from"].lower(), t["to"].lower()
            if v < f["min_stable_tx"] or (frm in exch and to in exch):
                continue
            if to == addr:
                stable_in += v; big.append(("💵", f"{fmt_usd(v)} {sym} دخلت {name}"))

    if first_run:
        print("✓ أول تشغيل للبورصات — حفظت نقطة البداية")
    alerts = []
    net = eth_out - eth_in
    hold = cfg["backtest"]["crypto_hold_days"]
    sigs = []
    if net >= f["net_eth_alert"]:
        sigs.append(("BUY", "ETH-USD", "ETHUSD",
                     f"🔼 الحيتان سحبت صافي <b>{net:,.0f} ETH</b> من البورصات بآخر فحص — تجميع"))
    elif -net >= f["net_eth_alert"]:
        sigs.append(("SELL", "ETH-USD", "ETHUSD",
                     f"🔽 الحيتان دخّلت صافي <b>{-net:,.0f} ETH</b> عالبورصات بآخر فحص — ضغط بيع"))
    if stable_in >= f["stable_in_alert"]:
        sigs.append(("BUY", "BTC-USD", "BTCUSD",
                     f"💵 دخل <b>{fmt_usd(stable_in)}</b> دولار رقمي عالبورصات — سيولة جاهزة للشراء"))

    for side, ysym, mt5, why in sigs:
        bars = prices.daily(ysym, "2023-01-01")
        px = bars[-1]["close"] if bars else 0
        usd = stable_in if mt5 == "BTCUSD" else abs(net) * px
        a = brain.analyze({"kind": "crypto", "side": side, "usd": usd, "confirmed_swap": True,
                           "keys": [f"FLOW:{mt5}:{side}"]}, bars, track, hold)
        lines = "\n".join(f"{i} {s}" for i, s in big[:6])
        alerts.append(f"📡 <b>حركة حيتان عالبورصات!</b>\n{why}\n{lines}" + brain.format_analysis(a, mt5))
    return alerts
