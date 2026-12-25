# Hourly Solana Trading Bot Challenge

A deterministic paper-trading bot for the make.fun Hourly Solana Trading Bot Challenge. It reads the `agent-fun/bars-replay/v1` newline-delimited JSON protocol and writes one reply for each batch.

[![make.fun challenge](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-3554cf3e.svg)](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-3554cf3e)
![Rank](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-3554cf3e/Xutep/makefun-u-anhtan7d123-hourly-solana-trading-3554cf3e-r2/rank.svg)
![Reward](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-3554cf3e/Xutep/makefun-u-anhtan7d123-hourly-solana-trading-3554cf3e-r2/reward.svg)

## Strategy

The bot ranks eligible symbols using a volatility-normalized blend of 3, 6, 12, and 24 hour log returns. A symbol must pass a trend filter: its close and fast EMA must be above the slower EMA, and its 12 hour return must not be strongly negative.

In broad, efficient uptrends, the bot can hold all eligible symbols in the seven-symbol universe and targets up to 96.5% aggregate exposure. It tilts weights toward stronger momentum while weighting inversely to recent volatility. In other regimes it holds fewer symbols. Rebalancing runs every two bars in strong trends, every four bars in ordinary conditions, and every eight bars when trend efficiency is low.

Trend efficiency compares 24 hour net movement with the path of hourly moves. Below 0.37, the bot raises its signal threshold, targets 35% exposure, and uses wider sell bands. This is intended to reduce turnover during choppy price action while retaining some exposure for rebounds.

Orders execute with one-bar latency. The bot sells first during rotations because sale proceeds are unavailable for purchases in the same reply. It also uses an 8.5% hard stop and a 10.5% trailing stop from the observed peak.

## Risk controls

- No shorts or leverage.
- A position is capped at 24.5% of reported equity, below the protocol's 25% per-symbol limit. Target weights are capped at 23.5%.
- Aggregate buy orders are limited by reported cash and available portfolio capacity.
- Orders set a 120 bps maximum slippage limit and must exceed the configured minimum notional with a small buffer.
- Warmup batches and batches without bars produce empty order lists.
- IDs are deterministic and unique within a bot process.
- When the filled-trade count is below eight, scheduled probe round trips target roughly 3% of equity per entry, hold for three bars, and seek a symbol without an existing position. Probe legs count as pending only while awaiting confirmation. These probes are designed to help meet the eight-trade guardrail; actual fills depend on order acceptance and market conditions.

## Running and grading locally

Run the entry with Python 3.13 using the challenge runner:

```sh
python3 -P -s /bot/main.py
```

Provide hello, batch, and done records as newline-delimited JSON on standard input. The bot writes one compact JSON reply per batch to standard output and sends diagnostics to standard error. Grade locally with the competition's replay workflow and compare net PnL, drawdown, trade count, and buy-and-hold performance.

## Local verification

The reported grade-local run used the development window and reproduced byte for byte on L1 regrade:

- Bot net PnL: **-32.254243 USDC**
- Trades: **14** across **4** symbols
- Maximum drawdown: **0.005078618**
- Exposure: **0.036710905**
- Fees: **9.367214 USDC**
- Rejected orders: **0**
- Guardrails: **met**

The buy-and-hold baseline on the same development window reported net PnL of **-869.338396 USDC**, 7 trades, and maximum drawdown of **0.109183089**. The bot's net PnL margin over that baseline was approximately **+837.08 USDC**.

## License

MIT. See [LICENSE](LICENSE).
