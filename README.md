# BTC Ledger — EMA trend bot for ETH, SOL and RAY vs BTC

[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/RealOverGrow/makefun-btc-ledger/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/RealOverGrow/makefun-btc-ledger/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

A trading bot for the [BTC Ledger](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
bounty: it starts with 1.0 BTC of paper money and trades ETH, SOL and RAY
against BTC on 15-minute candles, paying a 0.3% fee per trade. Nothing
trades for real. The score is the BTC it finishes with times
(1 − worst drawdown), so the bot is built to keep drawdowns shallow as well
as to grow the balance.

## Strategy

Trend-following on EMA crossovers, with a stop-loss and a portfolio
drawdown guard. Per asset, a 6-candle fast EMA over a 24-candle slow EMA,
with a 0.3% deadband:

- **Buy 20%** of total holdings when the fast EMA clears the slow EMA by
  more than 0.3% and the close sits above the slow EMA.
- **Pyramid** one more 20% when the trend strengthens (fast more than 0.8%
  above slow) and the position is already up 1%.
- **Sell everything** when the fast EMA falls back below the slow EMA past
  the deadband with the close under it (after a 16-candle minimum hold), or
  at once when the position is down 4% from its fill.
- **Drawdown guard:** if estimated equity falls more than 4% from its peak,
  sell everything and pause new buys for 24 candles.
- At most one position per asset, a re-buy cooldown of 8 candles after a
  sale, and every buy checked against the BTC balance, so the replay never
  rejects an order for insufficient funds.

Full detail, parameters and reasoning: [STRATEGY.md](STRATEGY.md).

## Backtest (practice window)

Replayed on the kit's practice dataset — the 288 fifteen-minute candles
closing 2026-12-01T00:15Z through 2026-12-04T00:00Z — through
`backtest.py`, which implements the engine rules exactly (fills at the next
candle's open, 0.3% fee, integer math) and drives `main.py` in lockstep the
way the grader does:

| Metric | Result |
| --- | --- |
| Final BTC | **1.050035 BTC** (1,050,034,743,217 pBTC) |
| Worst drawdown | **1.94%** |
| Score (final × (1 − DD)) | **1.029650 BTC** (1,029,649,939,917 pBTC) |
| Trades filled | 11 (8 buys, 3 sells) |
| Decisions | 864 lines, deterministic — a second run is identical |

For reference, buy-and-hold on the same window scores 1.0721 (ETH), 1.0291
(SOL) and 1.0435 (RAY) — the practice window was a steady three-day
uptrend, so holding wins there. The bot gives up some of that upside in
exchange for the stop-loss and drawdown guard: in a falling final window
those are what keep the score from collapsing. The dataset is the dev
sample the kit ships, not the final window (which is recorded after entries
close), so these numbers are a sanity check, not a promise.

## Run it

```sh
python3 main.py < candles.ndjson   # one JSON candle line in, one decision out
python3 backtest.py                # replay the kit's practice dataset
```

`main.py` is Python 3 stdlib only, reads lines from stdin until EOF and
answers each with one JSON decision line on stdout: `{"action":"hold"}`,
`{"action":"buy","pct":20}` or `{"action":"sell","pct":100}`. It holds no
state between runs and uses no randomness, so two runs on the same candles
always agree.

## Files

- `main.py` — the bot (entrypoint, `python3 -P -s main.py`)
- `backtest.py` — local replay of the practice dataset through the exact
  engine rules, driving `main.py` as a subprocess
- `STRATEGY.md` — how the bot decides, parameters and reasoning
- `LICENSE` — MIT

## License

MIT — see [LICENSE](LICENSE).
