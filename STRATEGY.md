# Strategy: volatility-scaled 12-hour momentum with breadth confirmation

## What the bot does

The bot trades ETH, SOL and RAY against BTC on 15-minute candles, starting
from 1 BTC. It is long-only: it holds BTC when there is no trend and holds
one or more of the three assets when a multi-hour uptrend is running. It can
never short; the way it profits from a downtrend is by staying in BTC.

## The signal

For each asset, let `r` be the log return of the close over the last 48 bars
(12 hours), and let `s` be the standard deviation of the 15-minute log
returns over the last 96 bars (24 hours). The signal is the z-score

    z = r / (s * sqrt(48))

a 12-hour move measured in units of that asset's own recent noise. RAY is
about 1.5x as noisy as ETH at 15 minutes, so the same raw move is a weaker
signal for RAY; the z-score puts the three assets on one scale.

- **Enter** when `z > 1.0` **and** at least two of the three assets have
  `z > 0` (breadth). A lone asset's spike is usually its own noise; a broad
  move is usually a regime.
- **Exit** when `z < 0` for that asset (sell the whole position).
- **Size**: total holdings are split equally across the assets signalling
  long or already held, never more than 67% in one asset.

## What it deliberately does not do

- **No trailing stop, no equity guard.** Both were backtested and removed:
  they triggered on noise and cost more in whipsaw exits than they saved in
  drawdowns. The drawdown protection comes from exiting on `z < 0` and from
  trading rarely.
- **No short-horizon signals.** Single-candle momentum (the kit's baseline)
  makes 440 trades on the practice window and scores 0.62 BTC: each round
  trip costs 0.6% in fees plus the fill at the next candle's open, and
  15-minute returns are slightly negatively autocorrelated. This bot makes
  3 trades on the practice window.
- **No fitted thresholds on the whole window.** The parameters are round
  numbers chosen for their meaning (12-hour lookback, 24-hour volatility
  window, z = 1, breadth 2, cap 2/3), not tuned to the practice window's
  particular prices. Neighbouring values (lookback 42–54, z 0.9–1.1) give
  similar results; the strategy was also checked on drift-preserving twins
  of the practice window (per-asset return scaling and time shifts) and on
  time-reversed and sign-flipped versions of it.

## Practice-window result (kit grade-local, process driver)

- Final BTC: **1.037916**
- Score (final BTC × (1 − worst drawdown)): **1.018892**
- Worst drawdown: **1.83%**
- Trades: **3** (RAY buy/sell once, ETH buy once and held to the end)
- Fees paid: 0.00814 BTC
- Rejected orders: 0

For comparison on the same window: buy-and-hold 33/33/33 scores 1.054 but
loses 18% on the sign-flipped (downtrend) window; the kit's momentum
baseline scores 0.621; holding scores 1.000 with no trades (and takes no
prize). This bot's score on the sign-flipped window is 0.974 and on the
time-reversed window 0.981: it gives back little when there is no uptrend
to ride, which is the point — the final window is unseen, and a bot that
only wins when the window trends up is a coin flip.

## Implementation notes

- `main.py` is standard library only and deterministic: decisions are a pure
  function of the candle lines seen. No randomness, no clock, no network.
- It tracks its own ledger in exact integer math (BTC balance, quantities,
  pending orders), mirroring the replay's fill rules, so it always knows
  what it holds: an order fills at the open of the asset's next candle, so
  when the next line arrives exactly one step later the order filled,
  otherwise it was rejected.
- Warm-up: the z-score needs 96 bars of returns, so the bot cannot trade
  in the first 24 hours of a window. That is the price of a stable
  volatility estimate; a 12-hour estimate was tested and whipsawed.
