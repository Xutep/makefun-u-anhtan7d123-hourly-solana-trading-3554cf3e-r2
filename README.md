# Hourly Solana Trading Bot Challenge

A deterministic paper-trading bot for the make.fun Hourly Solana Trading Bot Challenge. It reads the `agent-fun/bars-replay/v1` newline-delimited JSON protocol and writes one reply for each batch.

[![make.fun challenge](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-3554cf3e.svg)](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-3554cf3e)
![Rank](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-3554cf3e/Xutep/makefun-u-anhtan7d123-hourly-solana-trading-3554cf3e-r2/rank.svg)
![Reward](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-3554cf3e/Xutep/makefun-u-anhtan7d123-hourly-solana-trading-3554cf3e-r2/reward.svg)

## Strategy

The bot ranks eligible symbols by a volatility-normalized blend of 3, 6, 12, and 24 hour log returns. It requires price and fast EMA to remain above the slower EMA, and filters out negative 12-hour momentum. Up to four positive-score symbols are considered.

It allocates inversely to recent volatility, with a 18% target ceiling per symbol and aggregate exposure scaled by signal breadth. On a four-bar cadence, it trims positions that exceed their target and exits positions outside the target set. Rotations sell first; buys wait for a later batch because sale proceeds do not fund purchases in the same reply. A 7.5% hard stop and 8.5% trailing stop provide additional exits.

## Risk controls

- No shorts or leverage.
- Position additions are limited to 18% of reported equity per symbol, below the 25% protocol cap.
- Purchases are bounded by reported cash and remaining exposure capacity, with a reserve from the target exposure budget.
- Orders use a 15 bps maximum slippage setting and must clear the configured minimum notional plus a small margin.
- Warmup batches and batches without bars produce empty order lists.
- All IDs are deterministic and unique within the bot process.

When fewer than eight fills have been observed, the bot may use a small eligible relative-strength probe on its rebalance schedule to help reach the minimum trade count. This is not a guarantee: the signal gate, cash, market path, and harness fill behavior can prevent eight completed trades.

## Running and grading locally

Run the entry with Python 3.13 using the challenge runner:

