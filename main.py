#!/usr/bin/env python3
"""BTC Ledger bot: trend-following trader for ETH, SOL and RAY quoted in BTC.

Protocol: agent-fun/btc-ledger/v1. One JSON candle line in on stdin per asset
per 15-minute step (ETH, SOL, RAY), one JSON decision line out before the next
line is sent: {"action":"hold"} | {"action":"buy","pct":N} | {"action":"sell",
"pct":N}, N a whole number from 20 to 100. Prices are decimal integer strings
in pBTC (10^-12 BTC) per whole unit. Stdlib only, fully deterministic: the
same candles always produce the same decisions, so the grader's two runs
agree line for line.

Strategy in one paragraph (full version in STRATEGY.md): per asset, a fast
EMA (6 candles = 90 minutes) over a slow EMA (24 candles = 6 hours) on the
close, with a deadband so noise does not trade. Buy 20% of total holdings
when the fast EMA crosses above the slow EMA and the close sits above the
slow EMA, and add a second 20% once the trend has strengthened and the
position is up 1%; sell the whole position when the fast EMA falls back
below the slow EMA past the deadband with the close under it, or when the
position has fallen 4% from its entry (stop-loss). At most three positions
at once, and an asset bought and sold is not re-bought for 8 candles, so a
whipsaw does not bleed the 0.3% fee. A portfolio-level drawdown guard sells
everything if estimated equity falls more than 4% from its peak and pauses
new buys for 24 candles.

The bot keeps its own ledger so it knows what it holds: the BTC balance in
pBTC, each position's quantity, and the one pending order per asset. An order
decided on a line fills at that asset's next candle open with the 0.3% fee,
so when a line arrives exactly one step after a pending order was decided,
the pending order is settled first at this candle's open, using the exact
integer math of the rules (floor at every step). An order whose asset misses
the next candle never fills and is dropped. The ledger is an estimate of the
engine's own books; every sizing check is done against it conservatively, so
an order the bot sends is one it expects to fill.
"""

import json
import sys

STEP_MS = 15 * 60_000          # one candle every 15 minutes
START_PBTC = 1_000_000_000_000  # 1.0 BTC in pBTC
FEE_NUM = 9970                  # 0.3% fee: keep 9970 of every 10000
FEE_DEN = 10000
SCALE = 10 ** 12                # pBTC per BTC, and 10^-12 units per quantity unit

# Strategy parameters (chosen on the practice window, kept mid-range on
# purpose: a 3-day window is too short to justify a knife-edge fit).
FAST_LEN = 6                    # fast EMA length, in candles (90 minutes)
SLOW_LEN = 24                   # slow EMA length, in candles (6 hours)
DEADBAND = 0.003                # fast must clear slow by 0.3% to count
STOP_PCT = 0.04                 # sell a position down 4% from its entry
HOLD_MIN = 16                   # candles before a trend exit may sell
                                # (a stop-loss may always sell)
MAX_POSITIONS = 3               # at most three assets held at once
BUY_PCT = 20                    # every buy is the 20% minimum of holdings
SELL_PCT = 100                  # every exit sells the whole position
PYRAMID_GAP = 0.008             # add a second 20% once fast clears slow
                                # by 0.8% and the position is up 1%
REBUY_COOLDOWN = 8              # candles to wait before re-buying an asset
GUARD_DRAWDOWN = 0.04           # sell all if equity falls 4% from its peak
GUARD_PAUSE = 24                # candles with no new buys after the guard fires


class AssetState:
    """Per-asset view: trend state, position, pending order, cooldowns."""

    def __init__(self):
        self.fast_ema = None    # float, pBTC per unit
        self.slow_ema = None    # float, pBTC per unit
        self.candles = 0        # closes seen so far
        self.qty = 0            # quantity held, in 10^-12 units
        self.entry_price = 0    # close (pBTC) at the candle the buy filled
        self.entry_step = -1    # step index the buy filled on
        self.adds = 0           # pyramid adds on top of the first buy
        self.pending = None     # (side, t, spend_or_qty, price_at_decision)
        self.cooldown_until = -1  # step index; no re-buy before this
        self.latest_close = 0   # close of the most recent line seen


class LedgerBot:
    """The whole bot: ledger, trend state, drawdown guard, decisions."""

    def __init__(self):
        self.btc = START_PBTC
        self.assets = {}
        self.step = -1          # step index of the line being answered
        self.last_t = None
        self.equity_peak = START_PBTC
        self.guard_until = -1   # step index; no new buys before this
        self.pending_spend = 0  # pBTC committed by buys waiting to fill

    def state(self, asset):
        return self.assets.setdefault(asset, AssetState())

    def total_holdings(self):
        """E: BTC balance plus every position at its latest close, no fee."""
        total = self.btc
        for st in self.assets.values():
            if st.qty:
                total += (st.qty * st.latest_close) // SCALE
        return total

    def settle_pending(self, st, asset, t, open_price):
        """Settle the asset's pending order if this candle is its fill.

        A fill happens at the open of the asset's next candle: only when this
        line closes exactly one step after the order was decided. A missed
        candle means the order never filled and is dropped.
        """
        pending = st.pending
        st.pending = None
        if pending is None:
            return
        side, decided_t, amount, _decided_price = pending
        if t != decided_t + STEP_MS:
            if side == "buy":
                self.pending_spend -= amount
            return
        if side == "buy":
            self.pending_spend -= amount
            spend = amount
            qty = ((spend * FEE_NUM // FEE_DEN) * SCALE) // open_price
            if qty <= 0:
                return  # fills to nothing: rejected, no BTC moves
            self.btc -= spend
            st.qty += qty
            st.entry_price = open_price
            st.entry_step = self.step
        else:
            qty = min(st.qty, amount)
            if qty <= 0:
                return
            proceeds = ((qty * open_price) // SCALE) * FEE_NUM // FEE_DEN
            self.btc += proceeds
            st.qty -= qty
            if st.qty == 0:
                st.entry_price = 0
                st.entry_step = -1
                st.adds = 0

    def update_trend(self, st, close_price):
        """Fold this candle's close into the fast and slow EMAs."""
        price = float(close_price)
        st.candles += 1
        if st.fast_ema is None:
            st.fast_ema = price
            st.slow_ema = price
            return
        alpha_fast = 2.0 / (FAST_LEN + 1)
        alpha_slow = 2.0 / (SLOW_LEN + 1)
        st.fast_ema += alpha_fast * (price - st.fast_ema)
        st.slow_ema += alpha_slow * (price - st.slow_ema)

    def trend_up(self, st, close_price):
        """True when the trend says buy: fast above slow past the deadband,
        price above the slow EMA, and enough history to trust the EMAs."""
        if st.candles < SLOW_LEN or st.slow_ema is None:
            return False
        if st.fast_ema <= st.slow_ema * (1.0 + DEADBAND):
            return False
        return close_price >= st.slow_ema

    def trend_down(self, st, close_price):
        """True when the trend says exit: fast back below the slow EMA past
        the deadband, with the close under the slow EMA too. Both legs of
        the test must fail before an exit, so a one-candle wobble that costs
        0.6% in fees does not throw away a good position."""
        if st.candles < SLOW_LEN or st.slow_ema is None:
            return False
        if st.fast_ema >= st.slow_ema * (1.0 - DEADBAND):
            return False
        return close_price < st.slow_ema

    def decide(self, line):
        """One decision for one candle line. Anything unparsable is a hold,
        so the bot stays in lockstep whatever arrives."""
        try:
            candle = json.loads(line)
        except (ValueError, RecursionError):
            return {"action": "hold"}
        if not isinstance(candle, dict):
            return {"action": "hold"}
        asset = candle.get("asset")
        t = candle.get("t")
        open_s, close_s = candle.get("open"), candle.get("close")
        if not isinstance(asset, str) or type(t) is not int:
            return {"action": "hold"}
        for value in (open_s, close_s):
            if not (isinstance(value, str) and value.isascii()
                    and value.isdigit() and len(value) <= 20):
                return {"action": "hold"}
        open_price, close_price = int(open_s), int(close_s)
        if open_price <= 0 or close_price <= 0:
            return {"action": "hold"}

        if self.last_t is None or t > self.last_t:
            self.step += 1
            self.last_t = t
        st = self.state(asset)
        st.latest_close = close_price

        # Settle anything decided on this asset's previous line, then fold
        # this close into the trend before deciding.
        self.settle_pending(st, asset, t, open_price)
        self.update_trend(st, close_price)

        holdings = self.total_holdings()
        if holdings > self.equity_peak:
            self.equity_peak = holdings

        # Drawdown guard: equity down more than 4% from its peak sells
        # everything held and pauses new buys for a day of candles.
        if (self.equity_peak > 0
                and holdings < self.equity_peak * (1.0 - GUARD_DRAWDOWN)):
            self.guard_until = self.step + GUARD_PAUSE
            self.equity_peak = holdings
            if st.qty:
                st.pending = ("sell", t, st.qty, close_price)
                st.cooldown_until = self.step + REBUY_COOLDOWN
                return {"action": "sell", "pct": SELL_PCT}
            return {"action": "hold"}

        # Trailing stop: a position down 2.5% from its fill price exits.
        if st.qty and st.entry_price:
            if close_price < st.entry_price * (1.0 - STOP_PCT):
                st.pending = ("sell", t, st.qty, close_price)
                st.cooldown_until = self.step + REBUY_COOLDOWN
                return {"action": "sell", "pct": SELL_PCT}

        # Trend exit: the fast EMA has fallen back under the slow one, and
        # the position has been held long enough that the exit is a trend
        # call, not a wobble one candle after entry.
        if (st.qty and self.step - st.entry_step >= HOLD_MIN
                and self.trend_down(st, close_price)):
            st.pending = ("sell", t, st.qty, close_price)
            st.cooldown_until = self.step + REBUY_COOLDOWN
            return {"action": "sell", "pct": SELL_PCT}

        # Trend entry: uptrend, not holding, room for another position, not
        # in cooldown, guard not active, and the spend fits the BTC balance
        # after the buys already waiting to fill.
        if (not st.qty and st.pending is None
                and self.step >= self.guard_until
                and self.step >= st.cooldown_until
                and self.trend_up(st, close_price)):
            held = sum(1 for s in self.assets.values() if s.qty)
            if held < MAX_POSITIONS:
                spend = holdings * BUY_PCT // 100
                if 0 < spend <= self.btc - self.pending_spend:
                    st.pending = ("buy", t, spend, close_price)
                    self.pending_spend += spend
                    return {"action": "buy", "pct": BUY_PCT}

        # Pyramid: a winning position in a strengthening trend gets one
        # second buy of the same size, so a real trend is ridden with up to
        # 40% of holdings in one asset instead of 20%.
        if (st.qty and st.pending is None and st.adds == 0
                and st.fast_ema is not None
                and st.fast_ema > st.slow_ema * (1.0 + PYRAMID_GAP)
                and close_price > st.entry_price * 1.01):
            spend = holdings * BUY_PCT // 100
            if 0 < spend <= self.btc - self.pending_spend:
                st.pending = ("buy", t, spend, close_price)
                self.pending_spend += spend
                st.adds = 1
                return {"action": "buy", "pct": BUY_PCT}
        return {"action": "hold"}


def main():
    """Answer every line on stdin with one decision line on stdout, flushed
    at once, until end of input, then exit."""
    bot = LedgerBot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(bot.decide(line), separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
