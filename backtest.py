#!/usr/bin/env python3
"""Local backtest: replay the kit's practice dataset through the exact
engine rules of the btc-ledger competition and drive main.py as a subprocess
in lockstep, one decision per line, the way the grader does.

The dataset's candles are USD (USDC) prices at usd_scale 12; the replay
quotes each asset in BTC exactly as the harness does (sim/btc-ledger):
BTC-quoted open/close = asset USD open/close divided by BTC USD open/close
of the same 15 minutes, as integer pBTC strings. High/low are widened the
same way but the bot only ever uses open and close.

Engine rules implemented here, from RULES.txt:
  - start 1,000,000,000,000 pBTC; fee 0.3% (keep 9970/10000) on every fill
  - buy N spends floor(E * N / 100); fills at the asset's next candle open;
    quantity = floor(floor(spend * 9970 / 10000) * 10^12 / open)
  - sell N sells floor(floor(E * N / 100) * 10^12 / latest close) worth, or
    the whole position when that is as much or more; proceeds =
    floor(value(qty, open) * 9970 / 10000) at the next candle's open
  - an order decided on the last step, or whose asset has no candle at the
    next step, never fills; fills happen before the next step's first line
  - at the end every position is sold at its latest close with the fee
  - equity curve: 1 BTC, then total holdings at each step's closes, then F
  - worst drawdown D = largest (peak - e) / peak; score = F * (1 - D)

Run: python3 backtest.py [path/to/kit]  (defaults to the downloaded kit)
Prints the trade log, final BTC, worst drawdown and score. A second run
with --selfcheck feeds the same candles twice and asserts identical
decisions, the way the grader's double run must match.
"""

import gzip
import json
import subprocess
import sys

STEP_MS = 15 * 60_000
START_PBTC = 1_000_000_000_000
SCALE = 10 ** 12
FEE_NUM, FEE_DEN = 9970, 10000
ORDER = ["ETH", "SOL", "RAY"]


def load_series(kit, asset):
    """One asset's candles from the kit, as (t, o, h, l, c) USD ints."""
    rows = []
    with gzip.open(f"{kit}/dataset/candles/{asset}.ndjson.gz", "rt") as fh:
        for line in fh:
            r = json.loads(line)
            rows.append((r["t"], int(r["o"]), int(r["h"]), int(r["l"]),
                         int(r["c"])))
    return rows


def btc_quoted(asset_row, btc_row):
    """Quote one asset candle in BTC: USD open/close over BTC USD
    open/close of the same 15 minutes; high/low widened the same way."""
    _t, ao, ah, al, ac = asset_row
    _bt, bo, bh, bl, bc = btc_row
    # pBTC per whole unit: (asset USD * 10^12) // BTC USD, floored.
    open_p = (ao * SCALE) // bo
    close_p = (ac * SCALE) // bc
    high_p = max((ah * SCALE) // bl, open_p, close_p)
    low_p = min((al * SCALE) // bh, open_p, close_p)
    return {"open": str(open_p), "high": str(high_p), "low": str(low_p),
            "close": str(close_p)}

class Engine:
    """The ledger side of the rules: balances, positions, pending fills."""

    def __init__(self):
        self.btc = START_PBTC
        self.pos = {a: 0 for a in ORDER}
        self.latest_close = {a: 0 for a in ORDER}
        self.pending = []  # (asset, side, spend_or_qty, decided_step)
        self.trades = 0
        self.log = []

    def holdings(self):
        total = self.btc
        for a in ORDER:
            if self.pos[a]:
                total += (self.pos[a] * self.latest_close[a]) // SCALE
        return total

    def fill_pending(self, step, opens):
        """Fill this step's pending orders at the step's opens, in the order
        they were decided. An order whose asset has no candle this step is
        dropped unfilled."""
        still = []
        for asset, side, amount, _decided in self.pending:
            if asset not in opens:
                self.log.append(f"  step {step}: {asset} {side} dropped "
                                f"(no candle)")
                continue
            open_p = opens[asset]
            if side == "buy":
                spend = amount
                if spend > self.btc:
                    self.log.append(f"  step {step}: {asset} buy rejected "
                                    f"(insufficient BTC)")
                    continue
                qty = ((spend * FEE_NUM // FEE_DEN) * SCALE) // open_p
                if qty <= 0:
                    self.log.append(f"  step {step}: {asset} buy rejected "
                                    f"(zero qty)")
                    continue
                self.btc -= spend
                self.pos[asset] += qty
                self.trades += 1
                self.log.append(f"  step {step}: {asset} BUY {qty} @ "
                                f"{open_p} pBTC (spend {spend})")
            else:
                qty = min(self.pos[asset], amount)
                if qty <= 0:
                    self.log.append(f"  step {step}: {asset} sell rejected "
                                    f"(no position)")
                    continue
                proceeds = ((qty * open_p) // SCALE) * FEE_NUM // FEE_DEN
                self.btc += proceeds
                self.pos[asset] -= qty
                self.trades += 1
                self.log.append(f"  step {step}: {asset} SELL {qty} @ "
                                f"{open_p} pBTC (proceeds {proceeds})")
        self.pending = still

    def decide(self, asset, action, step):
        """Record one of the bot's decisions for this asset's line."""
        if action.get("action") == "buy":
            pct = action["pct"]
            spend = self.holdings() * pct // 100
            self.pending.append((asset, "buy", spend, step))
        elif action.get("action") == "sell":
            pct = action["pct"]
            amount = (self.holdings() * pct // 100) * SCALE \
                // self.latest_close[asset]
            amount = min(amount, self.pos[asset])
            self.pending.append((asset, "sell", amount, step))


def run(kit, bot_cmd, selfcheck=False):
    """Replay the whole practice window; return (final, drawdown, score,
    trades, log, decisions)."""
    btc = load_series(kit, "BTC")
    series = {a: load_series(kit, a) for a in ORDER}
    by_t = {}
    for i, row in enumerate(btc):
        by_t[row[0]] = i
    steps = sorted(by_t)
    proc = subprocess.Popen(bot_cmd, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True, bufsize=1)
    engine = Engine()
    equity = [START_PBTC]
    decisions = []
    for step, t in enumerate(steps):
        btc_row = btc[by_t[t]]
        opens = {}
        lines = []
        for a in ORDER:
            rows = series[a]
            idx = by_t[t]
            if idx < len(rows) and rows[idx][0] == t:
                quoted = btc_quoted(rows[idx], btc_row)
                opens[a] = int(quoted["open"])
                engine.latest_close[a] = int(quoted["close"])
                lines.append((a, {"asset": a, "t": t,
                                  "open": quoted["open"],
                                  "high": quoted["high"],
                                  "low": quoted["low"],
                                  "close": quoted["close"],
                                  "volume": "0"}))
        engine.fill_pending(step, opens)
        for asset, msg in lines:
            proc.stdin.write(json.dumps(msg, separators=(",", ":")) + "\n")
            proc.stdin.flush()
            answer = proc.stdout.readline()
            decisions.append(answer.strip())
            try:
                action = json.loads(answer)
            except ValueError:
                action = {"action": "hold"}
            if not isinstance(action, dict):
                action = {"action": "hold"}
            engine.decide(asset, action, step)
        equity.append(engine.holdings())
    proc.stdin.close()
    proc.wait(timeout=10)
    # Closing sale: every position at its latest close, fee applied.
    final = engine.btc
    for a in ORDER:
        if engine.pos[a]:
            final += ((engine.pos[a] * engine.latest_close[a]) // SCALE) \
                * FEE_NUM // FEE_DEN
    equity.append(final)
    peak = equity[0]
    worst = 0.0
    for e in equity:
        peak = max(peak, e)
        worst = max(worst, (peak - e) / peak)
    score = int(final * (1.0 - worst))
    return final, worst, score, engine.trades, engine.log, decisions


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    kit = args[0] if args else (
        "/home/hatch/workspace/makefun/kit/batch12/"
        "u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4-kit")
    bot_cmd = ["python3", "-P", "-s", "main.py"]
    final, worst, score, trades, log, decisions = run(kit, bot_cmd)
    for entry in log:
        print(entry)
    print(f"trades filled: {trades}")
    print(f"final BTC: {final / 1e12:.6f} ({final} pBTC)")
    print(f"worst drawdown: {worst * 100:.4f}%")
    print(f"score (final x (1-DD)): {score / 1e12:.6f} BTC "
          f"({score} pBTC)")
    print(f"decisions: {len(decisions)} lines, "
          f"{sum(1 for d in decisions if 'buy' in d)} buys, "
          f"{sum(1 for d in decisions if 'sell' in d)} sells")
    if "--selfcheck" in sys.argv:
        _f2, _w2, _s2, _t2, _l2, d2 = run(kit, bot_cmd)
        assert d2 == decisions, "second run decisions differ!"
        print("selfcheck: second run identical, deterministic OK")
