"""Solmara BTC Scalp 4H: a 1-minute-bar scalper for CBBTC/USDC (agent-fun/bars-replay/v1).

The harness sends hello once, then one batch per minute bar, then done; the bot
answers every batch with exactly one reply (orders echoing the batch seq), and
every order decided on a bar fills at the next bar's open.

Idea: buy the dip and let the trend pay. The pool's 1-minute closes wiggle a few
basis points around a fast 3-bar EMA, and the 24-hour dev window trends up, so
the bot buys small 100-USDC lots when the close dips at least 4 bps under that
EMA while the 14-bar RSI is at or under 50 (not chasing a hot market), at most
one lot per bar and ten lots in all, and sells each lot when it has made 80 bps
or when the price rips 8 bps back above the EMA with the lot at least 35 bps in
profit. No stop-loss: on this pool a dip keeps dipping for a while before it
reverts, and cutting it only banks the dip's continuation; the risk control is
the small lot size, the one-lot-per-bar pace (the book builds slowly, so later
lots buy lower), and the RSI filter, which keeps the bot out of the steepest
falls. Sells respect the 100-USDC minimum notional: a lot worth that much gets
its own sell order, and lots worth less are bundled into one order worth at
least 100 USDC (or the whole position, which the rule exempts).

Lot bookkeeping is reconciled from the fills each batch carries, so a rejected
order never corrupts it. Pure Python standard library, deterministic: the only
state is the EMA, the RSI and the lot list, all computed from the bars and
fills the hello/batch messages carry; no clock, no environment, no randomness.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
LOT_USDC = 100
MAX_LOTS = 10
EMA_SPAN = 3
DIP_BPS = 4
RSI_BARS = 14
RSI_MAX = 50
TAKE_PROFIT_BPS = 80
RIP_BPS = 8
RIP_MIN_PROFIT_BPS = 35
MAX_SLIPPAGE_BPS = 100

USDC = 1_000_000  # micro-USDC per USDC
MIN_NOTIONAL = 100 * USDC


class Lot:
    """One 100-USDC buy: its filled quantity and fill price (raw price units)."""

    __slots__ = ("qty", "price")

    def __init__(self, qty, price):
        self.qty = qty
        self.price = price

    def ret_bps(self, close):
        return (close - self.price) / self.price * 10000.0


class Bot:
    def __init__(self):
        self.ema = None
        self.prev_close = None
        self.rsi_changes = []
        self.rsi_gain = None
        self.rsi_loss = None
        self.lots = []
        self.pending_sells = {}  # client_id -> list of (lot, qty)
        self.n = 0

    def on_hello(self, state):
        pass

    def rsi(self):
        if self.rsi_gain is None:
            return None
        total = self.rsi_gain + self.rsi_loss
        return 50.0 if total == 0 else 100.0 * self.rsi_gain / total

    def _push_bar(self, close):
        """Fold a close into the EMA and the RSI (Wilder's)."""
        if self.ema is None:
            self.ema = float(close)
        else:
            self.ema += (2.0 / (EMA_SPAN + 1)) * (close - self.ema)
        if self.prev_close is not None:
            change = close - self.prev_close
            if self.rsi_gain is None:
                self.rsi_changes.append(change)
                if len(self.rsi_changes) == RSI_BARS:
                    self.rsi_gain = sum(c for c in self.rsi_changes if c > 0) / RSI_BARS
                    self.rsi_loss = sum(-c for c in self.rsi_changes if c < 0) / RSI_BARS
            else:
                self.rsi_gain = (self.rsi_gain * (RSI_BARS - 1) + max(change, 0)) / RSI_BARS
                self.rsi_loss = (self.rsi_loss * (RSI_BARS - 1) + max(-change, 0)) / RSI_BARS
        self.prev_close = close

    def _reconcile_fills(self, batch):
        """Fold this batch's fills into the lot list."""
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                self.pending_sells.pop(fill.get("client_id", ""), None)
                continue
            cid = fill.get("client_id", "")
            if cid.startswith("b"):
                self.lots.append(Lot(int(fill["qty"]), int(fill["price"])))
            elif cid.startswith("s"):
                for lot, qty in self.pending_sells.pop(cid, []):
                    lot.qty -= qty
                self.lots = [lot for lot in self.lots if lot.qty > 0]

    def _sell_orders(self, state, close, exiting):
        """Sell orders for the exiting lots: a lot worth the minimum notional
        gets its own order; the rest are bundled into orders worth at least
        that much, or the whole position, which the rule exempts."""
        orders = []
        leftovers = []
        sold_qty = 0
        for lot in exiting:
            if state.value(SYMBOL, lot.qty, close) >= MIN_NOTIONAL:
                self.n += 1
                cid = "s%d" % self.n
                self.pending_sells[cid] = [(lot, lot.qty)]
                sold_qty += lot.qty
                orders.append({"side": "sell", "symbol": SYMBOL, "qty": lot.qty,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS, "client_id": cid})
            else:
                leftovers.append(lot)
        if leftovers:
            leftovers.sort(key=lambda lot: lot.ret_bps(close))
            bundle = []
            bundle_qty = 0
            for lot in leftovers:
                bundle.append(lot)
                bundle_qty += lot.qty
                if state.value(SYMBOL, bundle_qty, close) >= MIN_NOTIONAL:
                    self.n += 1
                    cid = "s%d" % self.n
                    self.pending_sells[cid] = [(lot, lot.qty) for lot in bundle]
                    sold_qty += bundle_qty
                    orders.append({"side": "sell", "symbol": SYMBOL, "qty": bundle_qty,
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS, "client_id": cid})
                    bundle = []
                    bundle_qty = 0
            if bundle:
                # A leftover under the minimum may only go out when this
                # reply's sells together empty the whole position.
                held_qty = sum(lot.qty for lot in self.lots if lot.qty > 0)
                if bundle_qty + sold_qty >= held_qty:
                    self.n += 1
                    cid = "s%d" % self.n
                    self.pending_sells[cid] = [(lot, lot.qty) for lot in bundle]
                    orders.append({"side": "sell", "symbol": SYMBOL, "qty": bundle_qty,
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS, "client_id": cid})
        return orders

    def on_batch(self, state, batch):
        self._reconcile_fills(batch)
        bars = [b for b in batch["bars"] if b["symbol"] == SYMBOL]
        if not bars:
            return []
        bar = bars[-1]
        close = int(bar["c"])
        # Indicators read every batch, warm-up included; orders wait until after.
        self._push_bar(close)
        if state.warming_up:
            return []
        rsi = self.rsi()
        if rsi is None:
            return []

        # --- Exits: take profit, or sell the rip back above the fast EMA. ---
        exiting = []
        for lot in self.lots:
            if lot.qty <= 0:
                continue
            ret = lot.ret_bps(close)
            if ret >= TAKE_PROFIT_BPS:
                exiting.append(lot)
            elif ret >= RIP_MIN_PROFIT_BPS and close >= self.ema * (1 + RIP_BPS / 10000.0):
                exiting.append(lot)
        orders = self._sell_orders(state, close, exiting)

        # --- Entry: one 100-USDC lot on a dip the RSI has not overheated. ---
        live = [lot for lot in self.lots if lot.qty > 0]
        gap_bps = (close - self.ema) / self.ema * 10000.0
        if (gap_bps <= -DIP_BPS and rsi <= RSI_MAX and len(live) < MAX_LOTS
                and state.cash >= LOT_USDC * USDC
                and state.weight_room(SYMBOL) >= LOT_USDC * USDC):
            self.n += 1
            orders.append({"side": "buy", "symbol": SYMBOL,
                           "notional_quote_units": LOT_USDC * USDC,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS,
                           "client_id": "b%d" % self.n})
        return orders


if __name__ == "__main__":
    bot = Bot()
    makefun_bars.run(bot.on_batch, on_hello=bot.on_hello)
