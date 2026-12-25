#!/usr/bin/env python3
"""Dip-reversion paper bot for make.fun hourly Solana bars (Dec 25 wave).

Paper money only. Speaks agent-fun/bars-replay/v1 directly (JSON lines
on stdin/stdout); never touches a wallet, exchange, or chain.

Reuse of my Dec 23 solana-1h entry, same protocol/caps in this kit:
every 6 bars rank the seven names by trailing 6-bar return, hold up to
six down more than 2% (deepest first), inverse-volatility sized at 80%
gross, cash when nothing is oversold. Cash in a falling tape is what
beats fully-invested buy-and-hold; sharp 6h drops in these names
bounced more often than they continued on the dev window. Sells go
first, replacement buys next bar (sell proceeds cannot fund same-reply
buys). A late guard forces rotation if min-trades is still unmet.
Params were picked on rolling 72-bar dev slices, halves + mirrored
uptrend checked (Dec 23 build log).
"""

import json
import math
import sys

LOOKBACK = 6
REBALANCE_EVERY = 6
TOP_K = 6
DIP_LIMIT = -0.02
GROSS = 0.8
VOL_SIZING = True
MAX_SLIPPAGE_BPS = 250
STARVED_BAR = 50
MIN_ORDERS = 8


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.symbols = {s["symbol"]: s for s in hello["symbols"]}
        self.warmup = int(hello.get("warmup_bars", 0))
        self.closes = {name: [] for name in self.symbols}
        self.latest = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}
        self.bars_seen = 0
        self.last_review = -10 ** 9
        self.queued = []
        self.orders_sent = 0
        self.next_id = 1

    def position_value(self, symbol):
        qty = self.positions.get(symbol, 0)
        bar = self.latest.get(symbol)
        if not qty or bar is None:
            return 0
        meta = self.symbols[symbol]
        scale = 10 ** self.hello["capital"]["quote_scale"]
        denom = 10 ** (meta["qty_scale"] + meta["price_scale"])
        return qty * int(bar["c"]) * scale // denom

    def weight_room(self, symbol):
        cap = self.hello["caps"]["max_weight_bps"] * self.equity // 10000
        return max(cap - self.position_value(symbol), 0)

    def order(self, side, symbol, amount):
        cid = "o%d" % self.next_id
        self.next_id += 1
        key = "notional_quote_units" if side == "buy" else "qty"
        return {"side": side, "client_id": cid, "symbol": symbol,
                key: str(int(amount)), "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def dip_ranking(self):
        rows = []
        for symbol, closes in self.closes.items():
            if len(closes) <= LOOKBACK or symbol not in self.latest:
                continue
            ret = closes[-1] / closes[-1 - LOOKBACK] - 1.0
            steps = [closes[i] / closes[i - 1] - 1.0
                     for i in range(len(closes) - LOOKBACK, len(closes))]
            mean = sum(steps) / len(steps)
            vol = math.sqrt(sum((x - mean) ** 2 for x in steps) / len(steps))
            rows.append((ret, symbol, vol))
        rows.sort()
        return rows

    def pick_targets(self, force):
        ranked = self.dip_ranking()
        picked = [(sym, vol) for ret, sym, vol in ranked[:TOP_K]
                  if ret < DIP_LIMIT]
        if force and not picked:
            picked = [(sym, vol) for _ret, sym, vol in ranked[:TOP_K]]
        return picked

    def target_weights(self, picked):
        if not picked:
            return {}
        if VOL_SIZING:
            inv = {sym: 1.0 / max(vol, 1e-4) for sym, vol in picked}
            total = sum(inv.values())
            raw = {sym: inv[sym] / total for sym, _ in picked}
        else:
            raw = {sym: 1.0 / len(picked) for sym, _ in picked}
        return {sym: min(0.25, w) * GROSS for sym, w in raw.items()}

    def build_buys(self, weighted):
        min_notional = int(self.hello["fees"]["min_notional_quote_units"])
        orders, cash_left = [], self.cash
        for symbol, weight in weighted:
            if symbol in self.positions:
                continue
            budget = min(int(self.equity * weight),
                         self.weight_room(symbol), cash_left)
            if budget < min_notional:
                continue
            orders.append(self.order("buy", symbol, budget))
            cash_left -= budget
        return orders

    def on_batch(self, batch):
        for bar in batch["bars"]:
            self.latest[bar["symbol"]] = bar
            if bar["symbol"] in self.closes:
                self.closes[bar["symbol"]].append(int(bar["c"]))
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {p["symbol"]: int(p["qty"])
                          for p in account["positions"]}
        self.bars_seen += 1
        if batch["seq"] < self.warmup:
            return []

        orders = []
        if self.queued:
            orders += self.build_buys(self.queued)
            self.queued = []

        scored_bar = batch["seq"] - self.warmup
        due = (self.bars_seen > LOOKBACK
               and self.bars_seen - self.last_review >= REBALANCE_EVERY)
        starved = (scored_bar >= STARVED_BAR
                   and self.orders_sent + len(orders) < MIN_ORDERS)
        if due or starved:
            self.last_review = self.bars_seen
            picked = self.pick_targets(force=starved)
            weights = self.target_weights(picked)
            keep = {sym for sym, _ in picked}
            sells = [self.order("sell", sym, qty)
                     for sym, qty in sorted(self.positions.items())
                     if sym not in keep]
            orders += sells
            entries = [(sym, weights[sym]) for sym, _ in picked
                       if sym not in self.positions]
            if sells:
                self.queued = entries
            else:
                orders += self.build_buys(entries)

        cap = self.hello["caps"]["max_orders_per_bar"]
        orders = orders[:cap]
        self.orders_sent += len(orders)
        return orders


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            reply = {"type": "reply", "seq": msg["seq"],
                     "orders": bot.on_batch(msg)}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
