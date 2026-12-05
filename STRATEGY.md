# Strategy: EMA trend-following with a drawdown guard

## What the bot trades

ETH, SOL and RAY quoted in BTC, on 15-minute candles, starting from 1.0 BTC
of paper money. The brief mentions 14 assets, but the setup records only
three (BTC itself is the quote currency and is never sent as a line), so the
bot trades the three it is actually given. Every trade pays a 0.3% fee and
must be at least 20% of total holdings. The final window is a different
three days from the practice window, so the strategy is built to survive a
down market as well as ride an up one: the score is final BTC times
(1 − worst drawdown), so a deep drawdown is punished exactly as hard as a
small final balance.

## The idea

Crypto trends on 15-minute candles are short-lived but real: a 6-candle
(90-minute) EMA crossing a 24-candle (6-hour) EMA is the trend signal. The
bot buys the trend and gets out when it breaks, and it never chases a
one-candle move, because each round trip costs 0.6% in fees.

## Entry

On each asset's line, with at least 24 closes of history:

- **First buy:** fast EMA above slow EMA by more than 0.3%, and the close
  above the slow EMA. Size is 20% of total holdings, the minimum the rules
  allow, so no single asset can sink the book.
- **Pyramid:** one second buy of 20% when the fast EMA has pulled more than
  0.8% above the slow EMA and the position is already up 1% from its fill.
  A real trend is then ridden with up to 40% of holdings in one asset.
- At most three positions at once. A buy is only sent when the spend fits
  the BTC balance after the buys already waiting to fill, so the replay
  never rejects it for insufficient funds.

## Exit

- **Trend break:** fast EMA back below the slow EMA by more than 0.3%,
  with the close under the slow EMA too, and only after the position has
  been held at least 16 candles (4 hours). Both legs must fail, so a
  one-candle wobble does not throw away a good position and pay 0.6% for
  the privilege.
- **Stop-loss:** the close 4% below the position's fill price sells at once,
  however recently the position was opened.
- Every exit sells 100%, the whole position. An asset that was sold is not
  re-bought for 8 candles, so a whipsaw cannot churn the fee repeatedly.

## Drawdown guard

The bot tracks its own estimate of total holdings (BTC balance plus every
position at its latest close) and its peak. If equity falls more than 4%
from the peak, the guard sells every position it is answering for on that
line and pauses all new buys for 24 candles (6 hours). The point is the
score: a 4% drawdown costs 4% of the score no matter how the final balance
recovers, so cutting exposure early is worth more than hoping a losing
position turns.

## Ledger

The bot keeps its own books, because the replay never tells it a balance:

- BTC balance in pBTC, each position's quantity, and the one pending order
  per asset.
- An order decided on a line fills at that asset's next candle open, so
  when a line arrives exactly one step after a pending order was decided,
  the order is settled first at this candle's open, with the fee and the
  exact integer math of the rules (floor at every step). An order whose
  asset misses the next candle never fills and is dropped.
- Total holdings for sizing are the BTC balance plus positions at their
  latest closes, the same definition the rules use.

## What it does not do

- No leverage, no shorting, no martingale: position size is fixed at 20%
  per buy and never grows after a loss.
- No volume signal: the feed's volume is always "0", so nothing is read
  from it.
- No randomness and no wall-clock time: the same candles always produce
  the same decisions, so the grader's two runs agree line for line.
- No network, no files, no state between runs: stdin in, stdout out.

## Parameters

| Parameter | Value | Why |
| --- | --- | --- |
| Fast EMA | 6 candles (90 min) | reacts to a new trend within hours |
| Slow EMA | 24 candles (6 h) | the trend reference |
| Deadband | 0.3% | noise does not trade |
| Pyramid gap | 0.8% + position up 1% | only a proven trend gets more size |
| Stop-loss | 4% from fill | a bad entry exits before it festers |
| Minimum hold | 16 candles (4 h) | trend exits are trend calls, not wobbles |
| Re-buy cooldown | 8 candles | a whipsaw cannot churn the fee |
| Max positions | 3 | one per asset, 20% each at first |
| Buy size | 20% of holdings | the rules' minimum, per buy |
| Drawdown guard | 4% from equity peak | protects the (1 − drawdown) factor |

The parameters were picked on the practice window with a small grid sweep
and then kept mid-range on purpose: the top of the grid clustered around
fast EMAs of 6–8 candles and a 0.3% deadband, and the chosen values sit
inside that cluster rather than at a knife-edge optimum, because a 3-day
window is too short to justify a precise fit.
