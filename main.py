#!/usr/bin/env python3
"""Hourly Solana paper bot: buy the sharp dip, sit in cash otherwise.

Protocol: agent-fun/bars-replay/v1, one JSON object per line on
stdin/stdout. Paper account only -- no wallet, no exchange, no chain.

Idea, kept from the Dec 23 solana-1h entry that this kit re-runs:
on a 6-bar clock, rank the seven symbols by their trailing 6-bar
return and hold the ones down more than 2%, deepest fall first, at
most six names. Position size is inverse to recent realised
volatility, scaled to 80% gross exposure, single-name weight capped
at a quarter of equity before scaling. When nothing is oversold the
book is empty: in a falling tape that cash is the edge over a fully
invested benchmark, and 6-hour drops in these names mean-reverted
more often than they continued on the dev window.

Mechanics that matter for the replay harness:
  * exits are sent before entries, and replacement buys wait one
    bar, because sell proceeds cannot fund buys in the same reply;
  * a starvation guard late in the scored window forces a rotation
    if the minimum order count is still unmet;
  * every order carries the kit's slippage cap and respects the
    per-bar order cap, the per-name weight cap, and free cash.
"""

import json
import math
import sys

WINDOW = 6            # bars in the trailing return / vol estimate
REVIEW_EVERY = 6      # bars between portfolio reviews
MAX_NAMES = 6         # most symbols held at once
DIP = -0.02           # trailing return must be below this to buy
GROSS = 0.80          # target invested fraction of equity
NAME_CAP = 0.25       # pre-scaling cap on one name's weight
SLIPPAGE_BPS = 250    # max_slippage_bps sent on every order
STARVE_AFTER = 50     # scored bar where the min-trades guard arms;
                      # smoke-tested on synthetic falling bars: the
                      # three down names are bought on the 6-bar clock
MIN_ORDERS = 8        # orders the guard tries to guarantee


class DipBot:
    """Stateful reply builder for one replay session."""

    def __init__(self, hello):
        self.hello = hello
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.warmup = int(hello.get("warmup_bars", 0))
        self.history = {name: [] for name in self.meta}
        self.last_bar = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.holdings = {}
        self.bars = 0
        self.reviewed_at = -10 ** 9
        self.pending_buys = []
        self.sent = 0
        self.serial = 0

    # -- accounting helpers -------------------------------------------
    def holding_value(self, symbol):
        """Quote-unit value of the current position in `symbol`."""
        qty = self.holdings.get(symbol, 0)
        bar = self.last_bar.get(symbol)
        if qty == 0 or bar is None:
            return 0
        meta = self.meta[symbol]
        quote_scale = 10 ** self.hello["capital"]["quote_scale"]
        unit_scale = 10 ** (meta["qty_scale"] + meta["price_scale"])
        return qty * int(bar["c"]) * quote_scale // unit_scale

    def room_under_cap(self, symbol):
        """Quote units that may still be added to `symbol`."""
        cap_bps = self.hello["caps"]["max_weight_bps"]
        cap_value = cap_bps * self.equity // 10000
        return max(cap_value - self.holding_value(symbol), 0)

    def make_order(self, side, symbol, amount):
        self.serial += 1
        order = {
            "side": side,
            "client_id": "o%d" % self.serial,
            "symbol": symbol,
            "max_slippage_bps": SLIPPAGE_BPS,
        }
        if side == "buy":
            order["notional_quote_units"] = str(int(amount))
        else:
            order["qty"] = str(int(amount))
        return order

    # -- signal --------------------------------------------------------
    def rank_by_dip(self):
        """(trailing return, symbol, volatility), deepest fall first."""
        ranked = []
        for symbol, closes in self.history.items():
            if len(closes) <= WINDOW or symbol not in self.last_bar:
                continue
            window = closes[-(WINDOW + 1):]
            trailing = window[-1] / window[0] - 1.0
            steps = [window[i] / window[i - 1] - 1.0
                     for i in range(1, len(window))]
            mean = sum(steps) / len(steps)
            variance = sum((s - mean) ** 2 for s in steps) / len(steps)
            ranked.append((trailing, symbol, math.sqrt(variance)))
        ranked.sort()
        return ranked

    def choose(self, forced):
        """Symbols to hold after this review, with their volatilities."""
        ranked = self.rank_by_dip()
        chosen = [(sym, vol) for ret, sym, vol in ranked[:MAX_NAMES]
                  if ret < DIP]
        if forced and not chosen:
            chosen = [(sym, vol) for _ret, sym, vol in ranked[:MAX_NAMES]]
        return chosen

    def weights_for(self, chosen):
        """Inverse-volatility weights scaled to the gross target."""
        if not chosen:
            return {}
        inverse = {sym: 1.0 / max(vol, 1e-4) for sym, vol in chosen}
        total = sum(inverse.values())
        return {sym: min(NAME_CAP, inverse[sym] / total) * GROSS
                for sym, _vol in chosen}

    # -- order construction -------------------------------------------
    def buys_for(self, weighted):
        """Buy orders for new names, bounded by cash and the caps."""
        floor = int(self.hello["fees"]["min_notional_quote_units"])
        orders = []
        cash_left = self.cash
        for symbol, weight in weighted:
            if symbol in self.holdings:
                continue
            budget = min(int(self.equity * weight),
                         self.room_under_cap(symbol), cash_left)
            if budget < floor:
                continue
            orders.append(self.make_order("buy", symbol, budget))
            cash_left -= budget
        return orders

    def review(self, forced):
        """One rebalance: exits now, entries now or queued a bar."""
        chosen = self.choose(forced)
        weights = self.weights_for(chosen)
        keep = {sym for sym, _vol in chosen}
        exits = [self.make_order("sell", sym, qty)
                 for sym, qty in sorted(self.holdings.items())
                 if sym not in keep]
        entries = [(sym, weights[sym]) for sym, _vol in chosen
                   if sym not in self.holdings]
        if exits:
            # Proceeds land next bar, so the buys must wait for it.
            self.pending_buys = entries
            return exits
        return self.buys_for(entries)

    # -- protocol ------------------------------------------------------
    def on_batch(self, batch):
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            self.last_bar[symbol] = bar
            if symbol in self.history:
                self.history[symbol].append(int(bar["c"]))
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.holdings = {p["symbol"]: int(p["qty"])
                         for p in account["positions"]}
        self.bars += 1
        if batch["seq"] < self.warmup:
            return []

        orders = []
        if self.pending_buys:
            orders.extend(self.buys_for(self.pending_buys))
            self.pending_buys = []

        scored = batch["seq"] - self.warmup
        due = (self.bars > WINDOW
               and self.bars - self.reviewed_at >= REVIEW_EVERY)
        starving = (scored >= STARVE_AFTER
                    and self.sent + len(orders) < MIN_ORDERS)
        if due or starving:
            self.reviewed_at = self.bars
            orders.extend(self.review(forced=starving))

        orders = orders[:self.hello["caps"]["max_orders_per_bar"]]
        self.sent += len(orders)
        return orders


def serve(stream_in, stream_out):
    bot = None
    for line in stream_in:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        kind = message.get("type")
        if kind == "hello":
            bot = DipBot(message)
        elif kind == "batch" and bot is not None:
            reply = {"type": "reply", "seq": message["seq"],
                     "orders": bot.on_batch(message)}
            stream_out.write(json.dumps(reply, separators=(",", ":")))
            stream_out.write("\n")
            stream_out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    serve(sys.stdin, sys.stdout)
