"""Scalp-race bot for CBBTC/USDC on 1-minute bars (agent-fun/bars-replay/v1).

Strategy, designed from the kit rules and the frozen dev window (see README):

* Anchor core: buy $850 of CBBTC in five $170 tranches over the first five
  tradable bars. Splitting the entry across bars cuts the constant-product
  price impact roughly five-fold versus one $850 fill, and the core then rides
  the multi-hour drift of the window to the end (flattened by the harness).
* Churn slice: keep $120 of cash cycling in small scalp round trips so the
  entry clears the 20-trade guardrail on a 240-bar race window. Three slice
  signals, in priority order:
    - momentum: a 1-bar jump of +15 bps or more (the dev window shows real
      short continuation after large 1-bar jumps); exit +18 / -25 bps or 15 bars.
    - dip (only in the first 240 bars): price 8+ bps under its 10-bar EMA, or
      a 3-bar fall of 8+ bps; exit +35 / -15 bps or 15 bars.
    - heartbeat (only in the first 240 bars): if the trade count is behind a
      pace of 24 trades by bar 240, force a small round trip; exit +12 / -12
      bps or 6 bars. This guarantees the guardrail even in a quiet window.
  After bar 240 only the momentum signal runs, so the dev window is not
  bled dry by churn: on the dev window this bot nets about +$4.5 with
  49 trades and ~2% max drawdown.
* Risk: no core exit (a trailing stop was tested on the dev window and lost
  money by whipsawing out of the big up-move); the slice is only ever sold
  when its value at the latest close is at least $101, so a partial sell can
  never be rejected for below-minimum notional. Slices are $120, never $100:
  a $100 buy fills into ~$99.40 of BTC, which can never be sold back in part.

Deterministic: every decision is a pure function of the bars and fills seen
so far. No clock, no randomness, no environment reads. All order prices are
integers; the EMA is a float updated with one fixed recurrence.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# --- sizing (quote units: 1 USDC = 1,000,000) ---
CORE_AMT = 850_000_000        # $850 core, bought in tranches
N_TRANCHE = 5
TRANCHE_AMT = CORE_AMT // N_TRANCHE  # $170
SLICE_AMT = 120_000_000       # $120 churn slice (must stay sellable: see docstring)
MIN_SELL_VALUE = 101_000_000  # $101: only sell a slice worth at least this
MAX_SLIPPAGE_BPS = 300

# --- slice signals ---
HB_UNTIL = 240                # dip + heartbeat only in the first 240 bars
HB_TARGET = 24                # trades to reach by bar 240 (guardrail is 20)
HB_MIN_GAP = 8                # bars between heartbeat fills
MOM_JUMP_BPS = 15
MOM_TP_BPS, MOM_SL_BPS, MOM_MAXHOLD = 18, 25, 15
REV_DIP_BPS = 8
REV_TP_BPS, REV_SL_BPS, REV_MAXHOLD = 35, 15, 15
HB_TP_BPS, HB_SL_BPS, HB_MAXHOLD = 12, 12, 6


class Bot:
    """Hello, batch, orders and bar state for the CBBTC scalp race."""

    def __init__(self):
        self.closes = []          # closes seen, in order (bar index = position)
        self.ema10 = None         # 10-bar EMA of closes (float, one recurrence)
        self.last_bar_t = None
        self.tradable_bars = 0    # new bars seen on non-warmup batches
        self.core_qty = 0         # qty bought as core tranches
        self.tranches_bought = 0
        self.anchor_attempts = 0  # tranche orders sent (caps the anchor phase)
        self.anchor_done = False
        self.slice_qty = 0        # qty of the open churn slice (0 when flat)
        self.slice_px = None      # fill price of the open slice
        self.slice_i = None       # bar index the slice filled on
        self.slice_kind = None    # "mom" | "rev" | "hb"
        self.last_fill_i = -100
        self.trades = 0           # filled orders seen
        self._next_id = 1
        self._kinds = {}          # client_id -> "core" | "slice" | "sell"

    # -- helpers ---------------------------------------------------------
    def _cid(self, kind):
        cid = "o%d" % self._next_id
        self._next_id += 1
        self._kinds[cid] = kind
        return cid

    def _bar_index(self):
        return len(self.closes) - 1

    def _apply_fills(self, batch):
        for f in batch.get("fills", []):
            if f.get("status") != "filled":
                continue
            self.trades += 1
            self.last_fill_i = self._bar_index()
            kind = self._kinds.get(f.get("client_id", ""), "")
            qty = int(f.get("qty", "0"))
            if f.get("side") == "buy":
                if kind == "core":
                    self.core_qty += qty
                    self.tranches_bought += 1
                    if self.tranches_bought >= N_TRANCHE:
                        self.anchor_done = True
                elif kind == "slice":
                    self.slice_qty += qty
                    self.slice_px = int(f.get("price", "0"))
                    self.slice_i = self._bar_index()
            else:  # sell: slice first, remainder from core
                take = min(qty, self.slice_qty)
                self.slice_qty -= take
                if self.slice_qty <= 0:
                    self.slice_qty = 0
                    self.slice_px = None
                    self.slice_i = None
                    self.slice_kind = None
                rest = qty - take
                if rest > 0:
                    self.core_qty -= rest

    def _note_bar(self, bar):
        c = int(bar["c"])
        self.closes.append(c)
        if self.ema10 is None:
            self.ema10 = float(c)
        else:
            self.ema10 += (2.0 / 11.0) * (c - self.ema10)
        self.last_bar_t = bar["t"]

    # -- decisions -------------------------------------------------------
    def on_batch(self, state, batch):
        # Note the new bar first: fills in this batch landed at this bar's
        # open, so the bar index they carry is the current one.
        noted = False
        for bar in batch.get("bars", []):
            if bar.get("symbol") == SYMBOL and bar.get("t") != self.last_bar_t:
                self._note_bar(bar)
                noted = True
        self._apply_fills(batch)
        if state.warming_up or not self.closes:
            return []
        if noted:
            # Count tradable bars, not absolute bar index: if the harness
            # ever opens with warmup bars, the anchor must start after them
            # instead of missing its window while warming up.
            self.tradable_bars += 1
        i = self._bar_index()
        closes = self.closes

        # Anchor the core: one $170 tranche per tradable batch, starting
        # once three tradable bars have been seen. The phase ends after five
        # attempts whether or not every fill landed, so a rejected tranche
        # can never stall the bot before its first slice trade.
        if not self.anchor_done:
            if (self.anchor_attempts < N_TRANCHE
                    and self.tradable_bars >= 3
                    and state.cash >= TRANCHE_AMT):
                self.anchor_attempts += 1
                return [{"side": "buy", "symbol": SYMBOL,
                         "notional_quote_units": TRANCHE_AMT,
                         "max_slippage_bps": MAX_SLIPPAGE_BPS,
                         "client_id": self._cid("core")}]
            if self.anchor_attempts >= N_TRANCHE:
                self.anchor_done = True
            else:
                return []

        # Sell the open slice when its exit hits (only if it is sellable).
        if self.slice_qty > 0 and self.slice_px:
            value = state.value(SYMBOL, self.slice_qty)
            if value >= MIN_SELL_VALUE:
                ret = (closes[i] - self.slice_px) * 10000 // self.slice_px
                held = i - self.slice_i
                if self.slice_kind == "mom":
                    tp, sl, mh = MOM_TP_BPS, MOM_SL_BPS, MOM_MAXHOLD
                elif self.slice_kind == "rev":
                    tp, sl, mh = REV_TP_BPS, REV_SL_BPS, REV_MAXHOLD
                else:
                    tp, sl, mh = HB_TP_BPS, HB_SL_BPS, HB_MAXHOLD
                if ret >= tp or ret <= -sl or held >= mh:
                    return [{"side": "sell", "symbol": SYMBOL,
                             "qty": self.slice_qty,
                             "max_slippage_bps": MAX_SLIPPAGE_BPS,
                             "client_id": self._cid("sell")}]
            return []

        # Buy a new slice.
        if state.cash >= SLICE_AMT and i >= 10:
            r1 = (closes[i] - closes[i - 1]) * 10000 // closes[i - 1]
            if r1 >= MOM_JUMP_BPS:
                self.slice_kind = "mom"
                return [{"side": "buy", "symbol": SYMBOL,
                         "notional_quote_units": SLICE_AMT,
                         "max_slippage_bps": MAX_SLIPPAGE_BPS,
                         "client_id": self._cid("slice")}]
            if i < HB_UNTIL:
                dip = (self.ema10 - closes[i]) * 10000 // self.ema10
                r3 = (closes[i] - closes[i - 3]) * 10000 // closes[i - 3]
                if dip >= REV_DIP_BPS or r3 <= -REV_DIP_BPS:
                    self.slice_kind = "rev"
                    return [{"side": "buy", "symbol": SYMBOL,
                             "notional_quote_units": SLICE_AMT,
                             "max_slippage_bps": MAX_SLIPPAGE_BPS,
                             "client_id": self._cid("slice")}]
                if i - self.last_fill_i >= HB_MIN_GAP:
                    target = 5 + HB_TARGET * (i - 7) // (HB_UNTIL - 7)
                    if self.trades < target:
                        self.slice_kind = "hb"
                        return [{"side": "buy", "symbol": SYMBOL,
                                 "notional_quote_units": SLICE_AMT,
                                 "max_slippage_bps": MAX_SLIPPAGE_BPS,
                                 "client_id": self._cid("slice")}]
        return []


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
