"""Momentum Dispersion: long/short crypto momentum basket for predicted.gg.

Entry for the make.fun bounty predicted-crypto-week-02 (paper trading
only). One decision cycle per run; schedule it (e.g. every 30 minutes).

Scoring is annualized MPPM(gamma=10) over the eight UTC calendar-day
splits of the race window (2026-12-28T21:54Z to 2027-01-04T21:54Z),
which rewards steady risk-adjusted return, heavily penalizes daily
variance, and puts any liquidation on the -100 floor. The strategy is
built to earn from cross-sectional momentum dispersion while keeping
net market beta and daily variance contained:

- Universe: the ten Hyperliquid perpetuals predicted.gg lists
  (BTC, ETH, SOL, XRP, DOGE, NEAR, UNI, AAVE, HYPE, ZEC), long or
  short, never both in one coin.
- Signal per coin from Kraken public daily OHLC: a blend of trend
  (last price vs the 10-day mean of prior closes) and 7-day momentum,
  each divided by 20-day realized daily volatility so the score is in
  volatility units. |score| < 0.18 is treated as no signal (flat).
- Volatility-scaled sizing: weight proportional to score / volatility
  (risk parity across coins), normalized to a gross target of at most
  2.0x equity, capped at 0.45x equity per coin, with net exposure
  capped at +/-0.70x equity so the book is mostly market-neutral and
  earns from winners beating losers rather than from beta. At 2.0x
  gross against a 5x leverage cap, liquidation is remote.
- Positions move toward target in tranches of at most 0.24x equity
  per coin per run (one order may open at most 25% of equity), and
  only when the gap exceeds 0.06x equity, which limits spread paid
  while still producing well over 10 fills.
- Daily tail truncation per UTC split: once equity is up +2.0% from
  the split start, everything is closed and the bot sits out the rest
  of the split; at -1.6% it closes everything and stops for the
  split. This cuts both tails of the daily return distribution that
  MPPM(gamma=10) punishes most.
- In the final two hours before the race end everything is flattened
  to lock in the result instead of carrying mark-to-market variance
  into the deadline reading. No orders at or after the race end.

Every race order is tagged client_order_id=mf1.<COMMIT8>.<n> with a
monotonic counter persisted in STATE_FILE. Prices come from Kraken's
public API (predicted.gg serves no quotes); orders go to predicted.gg.

Environment: PREDICTED_API_KEY, COMMIT8 (first 8 hex of the submitted
commit), optional STATE_FILE, DRY_RUN=1 to print intended orders
without placing them. No secrets in the repository.
"""
import json, math, os, statistics, subprocess, time
from datetime import datetime, timezone

API = "https://api.predicted.gg"
KEY = os.environ["PREDICTED_API_KEY"]
COMMIT8 = os.environ["COMMIT8"].lower()
DRY_RUN = os.environ.get("DRY_RUN", "") == "1"
STATE_FILE = os.environ.get(
    "STATE_FILE",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json"),
)

COINS = ["BTC", "ETH", "SOL", "XRP", "DOGE", "NEAR", "UNI", "AAVE",
         "HYPE", "ZEC"]
KRAKEN_PAIR = {"BTC": "XBTUSD", "DOGE": "XDGUSD"}
GROSS_MAX = 2.0          # max gross exposure, x equity
COIN_CAP = 0.45          # max per-coin exposure, x equity
NET_CAP = 0.70           # max |net| exposure, x equity
TRANCHE = 0.24           # max move toward target per coin per run, x equity
REBALANCE_BAND = 0.06    # ignore gaps smaller than this, x equity
LOCK_PCT = 0.020         # +2.0% in a split: close all, sit out
STOP_PCT = -0.016        # -1.6% in a split: close all, sit out
SCORE_DEADBAND = 0.18    # |score| below this: flat
RACE_END = datetime(2027, 1, 4, 21, 54, tzinfo=timezone.utc)
FLATTEN_FROM = datetime(2027, 1, 4, 19, 54, tzinfo=timezone.utc)


def http_json(url, method="GET", body=None, auth=False):
    for attempt in range(4):
        cmd = ["curl", "-sS", "-m", "25", "-X", method, url,
               "-H", "User-Agent: Muse-bot/1.0", "-w", "\n%{http_code}"]
        if auth:
            cmd += ["-H", "Authorization: Bearer " + KEY]
        if body is not None:
            cmd += ["-H", "Content-Type: application/json",
                    "-d", json.dumps(body)]
        p = subprocess.run(cmd, capture_output=True, text=True)
        out = p.stdout.rsplit("\n", 1)
        if len(out) == 2 and out[1].strip().isdigit() and out[0]:
            try:
                return int(out[1]), json.loads(out[0])
            except Exception:
                return int(out[1]), {}
        time.sleep(2)
    return 0, {}


def load_state():
    try:
        return json.load(open(STATE_FILE))
    except Exception:
        # Seed the counter from the clock so a lost state file can never
        # reuse a client_order_id the venue has already accepted.
        return {"n": int(time.time()), "split": None,
                "split_start_equity": None, "halted_split": None}


def save_state(s):
    json.dump(s, open(STATE_FILE, "w"))


def coin_data(coin):
    """(price, score, vol) from Kraken daily OHLC, or (None, 0, None)."""
    pair = KRAKEN_PAIR.get(coin, coin + "USD")
    code, d = http_json(
        f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=1440")
    res = d.get("result", {})
    keys = [k for k in res if k != "last"]
    if not keys:
        return None, 0.0, None
    closes = [float(r[4]) for r in res[keys[0]]]
    if len(closes) < 25:
        return None, 0.0, None
    price = closes[-1]
    sma10 = sum(closes[-11:-1]) / 10.0
    rets = [closes[i] / closes[i - 1] - 1.0
            for i in range(len(closes) - 20, len(closes))]
    vol = max(statistics.pstdev(rets), 0.008)
    trend_z = (price / sma10 - 1.0) / vol
    mom7_z = (price / closes[-8] - 1.0) / (vol * math.sqrt(7))
    score = 0.65 * trend_z + 0.35 * mom7_z
    score = max(-1.6, min(1.6, score))
    if abs(score) < SCORE_DEADBAND:
        score = 0.0
    return price, score, vol


def targets(equity, data):
    """Signed USD target per coin from momentum score and vol scaling."""
    raw = {}
    for coin in COINS:
        price, score, vol = data[coin]
        raw[coin] = score / vol if (price and score) else 0.0
    total_abs = sum(abs(v) for v in raw.values())
    out = {c: 0.0 for c in COINS}
    if total_abs <= 0:
        return out
    strength = sum(abs(data[c][1]) for c in COINS)
    gross = GROSS_MAX * min(1.0, strength / 4.0)
    for coin in COINS:
        w = gross * raw[coin] / total_abs
        w = max(-COIN_CAP, min(COIN_CAP, w))
        out[coin] = w
    # Cap net beta: scale the heavier side down to NET_CAP.
    long_w = sum(w for w in out.values() if w > 0)
    short_w = -sum(w for w in out.values() if w < 0)
    net = long_w - short_w
    if net > NET_CAP and long_w > 0:
        f = (short_w + NET_CAP) / long_w
        out = {c: (w * f if w > 0 else w) for c, w in out.items()}
    elif net < -NET_CAP and short_w > 0:
        f = (long_w + NET_CAP) / short_w
        out = {c: (w * f if w < 0 else w) for c, w in out.items()}
    return {c: w * equity for c, w in out.items()}


def order(state, symbol, side, position_effect, **kw):
    state["n"] += 1
    body = {"client_order_id": f"mf1.{COMMIT8}.{state['n']}",
            "symbol": symbol, "asset_class": "crypto", "side": side,
            "type": "market", "time_in_force": "gtc",
            "position_effect": position_effect}
    body.update(kw)
    if DRY_RUN:
        print("DRY_RUN", json.dumps(body))
        save_state(state)
        return 0, {}
    code, data = http_json(API + "/v1/orders", "POST", body, auth=True)
    status = data.get("order", {}).get("status") \
        if isinstance(data, dict) else data
    print(body["client_order_id"], side, symbol, kw,
          position_effect, "->", code, status)
    save_state(state)
    return code, data


def fmt_qty(qty):
    return f"{qty:.8f}".rstrip("0").rstrip(".") or "0"


def main():
    now = datetime.now(timezone.utc)
    state = load_state()
    if now >= RACE_END:
        print(f"{now.isoformat()} race over, no orders")
        return
    code, acct = http_json(API + "/v1/account", auth=True)
    equity = float(acct.get("equity", 0) or 0)
    if equity <= 0:
        print("equity unavailable", code)
        return
    code, pos_doc = http_json(API + "/v1/positions", auth=True)
    positions = {}
    for p in pos_doc.get("items", []):
        if p.get("asset_class") == "crypto" and \
                str(p.get("symbol", "")).endswith("-PERP.HYPERLIQUID"):
            positions[p["symbol"]] = p

    split = now.date().isoformat()  # UTC calendar-day split
    if state.get("split") != split:
        state["split"] = split
        state["split_start_equity"] = equity
        state["halted_split"] = None
        save_state(state)
    start_eq = float(state["split_start_equity"] or equity)
    split_ret = equity / start_eq - 1.0
    print(f"{now.isoformat()} split={split} equity={equity:.2f} "
          f"split_ret={split_ret:+.4%} positions={len(positions)}")

    def close_all(reason):
        print(reason)
        for symbol, p in positions.items():
            qty = float(p.get("qty", 0) or 0)
            if qty == 0:
                continue
            side = "sell" if qty > 0 else "buy"
            order(state, symbol, side, "close", qty=fmt_qty(abs(qty)))

    if now >= FLATTEN_FROM:
        if positions:
            close_all("final flatten window")
        return
    if state.get("halted_split") == split:
        if positions:
            close_all("halted this split, closing leftovers")
        return
    if split_ret >= LOCK_PCT:
        state["halted_split"] = split
        save_state(state)
        close_all(f"daily lock +{LOCK_PCT:.2%} hit")
        return
    if split_ret <= STOP_PCT:
        state["halted_split"] = split
        save_state(state)
        close_all(f"daily stop {STOP_PCT:.2%} hit")
        return

    data = {c: coin_data(c) for c in COINS}
    tgt = targets(equity, data)
    for coin in COINS:
        symbol = coin + "-PERP.HYPERLIQUID"
        price, score, vol = data[coin]
        if not price:
            print(coin, "no price, skip")
            continue
        p = positions.get(symbol, {})
        cur_qty = float(p.get("qty", 0) or 0)
        cur_usd = cur_qty * price
        target_usd = tgt[coin]
        gap = target_usd - cur_usd
        print(f"{coin} price={price:.6g} score={score:+.2f} "
              f"vol={vol:.2%} cur=${cur_usd:,.0f} "
              f"target=${target_usd:,.0f} gap=${gap:,.0f}")
        if abs(gap) < REBALANCE_BAND * equity:
            continue
        # Direction flip or full exit: close first, reopen next run.
        if cur_qty != 0 and (target_usd == 0 or
                             math.copysign(1, target_usd)
                             != math.copysign(1, cur_usd)):
            side = "sell" if cur_qty > 0 else "buy"
            order(state, symbol, side, "close",
                  qty=fmt_qty(abs(cur_qty)))
            continue
        step_usd = math.copysign(min(abs(gap), TRANCHE * equity), gap)
        if cur_qty == 0 or math.copysign(1, step_usd) == \
                math.copysign(1, cur_usd):
            side = "buy" if step_usd > 0 else "sell"
            order(state, symbol, side, "open",
                  notional=f"{abs(step_usd):.2f}")
        else:
            side = "sell" if cur_qty > 0 else "buy"
            qty = min(abs(step_usd) / price, abs(cur_qty))
            order(state, symbol, side, "close", qty=fmt_qty(qty))


if __name__ == "__main__":
    main()
