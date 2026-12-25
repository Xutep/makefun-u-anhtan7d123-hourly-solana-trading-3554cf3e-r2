#!/usr/bin/env python3
"""Deterministic bars-replay paper trading bot. Python 3.13 stdlib only."""
import json
import math
import re
import sys
from collections import defaultdict, deque


HORIZONS = (3, 6, 12, 24)
MAX_SLIPPAGE_BPS = 120
MAX_ORDERS_PER_BAR = 16
POSITION_CAP_BPS = 2450
MIN_ORDER_BUFFER_BPS = 150
HARD_STOP = 0.085
TRAIL_STOP = 0.105
PROBE_TARGET_TRADES = 8
PROBE_SIZE_BPS = 300
PROBE_HOLD_BARS = 3
PROBE_FIRST_BAR = 6
PROBE_LAST_BAR = 60
PROBE_SPACING = 6
LATE_PROBE_BAR = 48
LATE_PROBE_SPACING = 4
LOW_EFFICIENCY = 0.37


def integer(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def safe_id_part(value):
    return re.sub(r"[^A-Za-z0-9_-]", "-", str(value))[:24] or "x"


class Bot:
    def __init__(self):
        self.hello = {}
        self.symbols = {}
        self.history = defaultdict(lambda: deque(maxlen=96))
        self.seq = -1
        self.order_number = 0
        self.filled_trade_count = 0
        self.last_rebalance = -1000
        self.position_peaks = {}
        self.last_known_positions = set()

        self.probe_symbol = None
        self.probe_phase = "idle"       # idle, buy_pending, holding, sell_pending
        self.probe_entry_seq = -1
        self.probe_order_seq = -1
        self.probe_last_start = -1000
        self.probe_pending_legs = 0
        self.probe_client_ids = set()
        self.probe_current_client_id = None

    def on_hello(self, message):
        self.hello = message
        self.symbols = {
            item.get("symbol"): item
            for item in message.get("symbols", [])
            if isinstance(item, dict) and item.get("symbol")
        }

    def pscale(self, symbol):
        return max(0, integer(self.symbols.get(symbol, {}).get("price_scale"), 9))

    def qscale(self, symbol):
        return max(0, integer(self.symbols.get(symbol, {}).get("qty_scale"), 9))

    def quote_scale(self):
        return max(0, integer(self.hello.get("capital", {}).get("quote_scale"), 6))

    def human_price(self, symbol, raw):
        return integer(raw) / (10 ** self.pscale(symbol))

    def human_qty(self, symbol, raw):
        return integer(raw) / (10 ** self.qscale(symbol))

    def min_notional(self):
        fees = self.hello.get("fees", {})
        return max(1, integer(fees.get("min_notional_quote_units"), 1_000_000))

    def value_units(self, symbol, qty_raw, price_raw):
        product = integer(qty_raw) * integer(price_raw)
        exponent = self.quote_scale() - self.qscale(symbol) - self.pscale(symbol)
        if exponent >= 0:
            return product * (10 ** exponent)
        return product // (10 ** (-exponent))

    def append_bars(self, bars):
        for bar in bars:
            if not isinstance(bar, dict):
                continue
            symbol = bar.get("symbol")
            if symbol not in self.symbols:
                continue
            close = self.human_price(symbol, bar.get("c"))
            if close > 0:
                self.history[symbol].append(close)

    @staticmethod
    def ema(values, period):
        if not values:
            return 0.0
        alpha = 2.0 / (period + 1.0)
        result = values[0]
        for value in values[1:]:
            result += alpha * (value - result)
        return result

    def momentum(self, symbol):
        values = list(self.history[symbol])
        if len(values) < 25 or values[-1] <= 0:
            return None
        returns = []
        for horizon in HORIZONS:
            if len(values) <= horizon or values[-1 - horizon] <= 0:
                return None
            returns.append(math.log(values[-1] / values[-1 - horizon]))

        hourly = [
            math.log(values[i] / values[i - 1])
            for i in range(max(1, len(values) - 24), len(values))
            if values[i] > 0 and values[i - 1] > 0
        ]
        if len(hourly) < 12:
            return None
        mean = sum(hourly) / len(hourly)
        variance = sum((x - mean) ** 2 for x in hourly) / len(hourly)
        vol = max(math.sqrt(variance), 0.0025)
        blended = (
            0.35 * returns[0]
            + 0.30 * returns[1]
            + 0.22 * returns[2]
            + 0.13 * returns[3]
        )
        score = blended / (vol * math.sqrt(12.0))
        path = sum(abs(x) for x in hourly)
        efficiency = abs(returns[3]) / max(path, 1e-9)
        return {
            "score": score,
            "vol": vol,
            "close": values[-1],
            "r6": returns[1],
            "r12": returns[2],
            "r24": returns[3],
            "efficiency": min(1.0, efficiency),
            "values": values,
        }

    def trend_signal(self, symbol):
        data = self.momentum(symbol)
        if data is None:
            return None
        values = data["values"]
        fast = self.ema(values[-24:], 8)
        slow = self.ema(values[-48:], 24)
        if data["close"] <= slow or fast <= slow or data["r12"] <= -0.01:
            return None
        return data

    def market_regime(self):
        available = [
            (symbol, self.momentum(symbol))
            for symbol in sorted(self.symbols)
        ]
        available = [(symbol, data) for symbol, data in available if data is not None]
        if not available:
            return {"efficiency": 0.0, "breadth": 0, "strong": False}
        positive = sum(
            1 for _, data in available
            if data["r12"] > 0 and data["score"] > 0.12
        )
        efficiency = sum(data["efficiency"] for _, data in available) / len(available)
        strong = positive >= min(4, len(self.symbols)) and efficiency >= 0.34
        return {"efficiency": efficiency, "breadth": positive, "strong": strong}

    def reconcile_positions(self, account):
        result = {}
        raw_positions = account.get("positions", [])
        if not isinstance(raw_positions, list):
            raw_positions = []
        for position in raw_positions:
            if not isinstance(position, dict):
                continue
            symbol = position.get("symbol")
            if symbol not in self.symbols:
                continue
            qty_raw = integer(position.get("qty"))
            if qty_raw <= 0:
                continue
            result[symbol] = {
                "qty_raw": qty_raw,
                "qty": self.human_qty(symbol, qty_raw),
                "cost": max(0, integer(position.get("cost_quote_units"))),
            }
        current = set(result)
        for symbol in self.last_known_positions - current:
            self.position_peaks.pop(symbol, None)
        self.last_known_positions = current
        return result

    @staticmethod
    def cash_equity(account):
        return (
            max(0, integer(account.get("cash_quote_units"))),
            max(0, integer(account.get("equity_quote_units"))),
        )

    def clear_probe_pending(self, client_id):
        if client_id and client_id in self.probe_client_ids:
            self.probe_client_ids.discard(client_id)
            self.probe_pending_legs = max(0, self.probe_pending_legs - 1)
        if client_id == self.probe_current_client_id:
            self.probe_current_client_id = None

    def update_fills(self, fills):
        if not isinstance(fills, list):
            return
        for fill in fills:
            if not isinstance(fill, dict):
                continue
            client_id = str(fill.get("client_id", ""))
            status = fill.get("status")
            if status is None or str(status).lower() == "filled":
                self.filled_trade_count += 1
                self.clear_probe_pending(client_id)
            elif str(status).lower() in ("rejected", "cancelled", "canceled", "expired"):
                self.clear_probe_pending(client_id)
                if client_id and client_id.startswith("p"):
                    if self.probe_phase == "sell_pending":
                        self.probe_phase = "holding"
                    elif self.probe_phase == "buy_pending":
                        self.probe_phase = "idle"
                        self.probe_symbol = None
                        self.probe_entry_seq = -1

    def order(self, symbol, side, probe=False, **fields):
        self.order_number += 1
        prefix = "p" if probe else "b"
        client_id = "{}{}-{}-{}".format(
            prefix, max(0, self.seq), safe_id_part(symbol), self.order_number
        )
        result = {
            "side": side,
            "client_id": client_id,
            "symbol": symbol,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }
        result.update(fields)
        if probe:
            self.probe_client_ids.add(client_id)
            self.probe_current_client_id = client_id
            self.probe_pending_legs = 1
        return result

    @staticmethod
    def bar_prices(bars):
        prices, highs = {}, {}
        for bar in bars:
            if not isinstance(bar, dict):
                continue
            symbol = bar.get("symbol")
            close = integer(bar.get("c"))
            high = integer(bar.get("h", close))
            if close > 0:
                prices[symbol] = close
                highs[symbol] = max(close, high)
        return prices, highs

    def is_stopped(self, symbol, position, close_raw, high_raw):
        if position["qty"] <= 0 or close_raw <= 0:
            return False
        entry = position["cost"] / (position["qty"] * (10 ** self.quote_scale()))
        if entry <= 0:
            return False
        close = self.human_price(symbol, close_raw)
        high = self.human_price(symbol, high_raw)
        peak = max(self.position_peaks.get(symbol, entry), close, high)
        self.position_peaks[symbol] = peak
        return close <= entry * (1.0 - HARD_STOP) or (
            peak > entry and close <= peak * (1.0 - TRAIL_STOP)
        )

    def choose_targets(self, regime):
        ranked = []
        for symbol in sorted(self.symbols):
            data = self.trend_signal(symbol)
            if data is None:
                continue
            threshold = 0.45 if regime["efficiency"] < LOW_EFFICIENCY else 0.12
            if data["score"] > threshold:
                ranked.append((symbol, data))
        ranked.sort(key=lambda item: (-item[1]["score"], item[0]))
        if regime["strong"] and regime["efficiency"] >= 0.34:
            limit = len(ranked)
        elif regime["efficiency"] < LOW_EFFICIENCY:
            limit = 3
        else:
            limit = 4
        return ranked[:min(limit, 7)]

    def weights(self, candidates, regime):
        if not candidates:
            return {}
        if regime["efficiency"] < LOW_EFFICIENCY:
            exposure = 0.35
        elif regime["strong"]:
            exposure = 0.965
        else:
            exposure = 0.50 + 0.38 * min(1.0, regime["breadth"] / 4.0)

        tilted = []
        for _, data in candidates:
            strength = min(0.35, max(0.0, data["score"]) * 0.035)
            tilted.append(
                (1.0 / max(data["vol"], 0.003)) * (1.0 + strength)
            )
        total = sum(tilted)
        return {
            symbol: min(POSITION_CAP_BPS / 10_000, exposure * weight / total)
            for (symbol, _), weight in zip(candidates, tilted)
        }

    def probe_candidate(self, positions):
        ranked = []
        for symbol in sorted(self.symbols):
            if symbol in positions:
                continue
            data = self.momentum(symbol)
            if data is None:
                continue
            rank = data["score"] + 0.12 * data["r6"] / max(data["vol"], 0.003)
            ranked.append((symbol, data, rank))
        ranked.sort(key=lambda item: (-item[2], item[0]))
        return ranked[0] if ranked else None

    def probe_effective_count(self):
        return self.filled_trade_count + max(0, self.probe_pending_legs)

    def settle_probe_state(self, positions):
        if self.probe_phase == "buy_pending" and self.probe_symbol in positions:
            # Account reconciliation confirms the buy; only update_fills
            # changes the filled count.
            self.clear_probe_pending(self.probe_current_client_id)
            self.probe_phase = "holding"
            self.probe_entry_seq = self.seq
        elif self.probe_phase == "sell_pending" and self.probe_symbol not in positions:
            self.clear_probe_pending(self.probe_current_client_id)
            self.probe_phase = "idle"
            self.probe_symbol = None
            self.probe_entry_seq = -1
        elif self.probe_phase == "holding" and self.probe_symbol not in positions:
            # A stop or other account-side close completed the round trip.
            self.probe_phase = "idle"
            self.probe_symbol = None
            self.probe_entry_seq = -1
            self.probe_pending_legs = 0
            self.probe_current_client_id = None
        elif self.probe_phase in ("buy_pending", "sell_pending"):
            if self.seq - self.probe_order_seq > 2:
                self.clear_probe_pending(self.probe_current_client_id)
                if self.probe_phase == "sell_pending" and self.probe_symbol in positions:
                    self.probe_phase = "holding"
                    self.probe_entry_seq = self.seq
                else:
                    self.probe_phase = "idle"
                    self.probe_symbol = None
                    self.probe_entry_seq = -1

    def make_reply(self, batch):
        self.seq = integer(batch.get("seq"), self.seq + 1)
        bars = batch.get("bars", [])
        if not isinstance(bars, list):
            bars = []
        self.append_bars(bars)
        self.update_fills(batch.get("fills", []))
        account = batch.get("account", {})
        if not isinstance(account, dict):
            account = {}
        positions = self.reconcile_positions(account)
        cash, equity = self.cash_equity(account)
        prices, highs = self.bar_prices(bars)

        warmup = max(0, integer(self.hello.get("warmup_bars")))
        if self.seq < warmup or not bars or equity <= 0:
            return {"type": "reply", "seq": self.seq, "orders": []}
        if batch.get("last") is True:
            return {"type": "reply", "seq": self.seq, "orders": []}

        self.settle_probe_state(positions)

        probe_sell_order = None
        probe_exit_symbol = None
        if (
            self.probe_phase == "holding"
            and self.probe_symbol in positions
            and self.seq - self.probe_entry_seq >= PROBE_HOLD_BARS
            and self.probe_symbol in prices
        ):
            probe_exit_symbol = self.probe_symbol
            probe_sell_order = self.order(
                probe_exit_symbol,
                "sell",
                probe=True,
                qty=str(positions[probe_exit_symbol]["qty_raw"]),
            )
            self.probe_phase = "sell_pending"
            self.probe_order_seq = self.seq

        stops = set()
        for symbol, position in positions.items():
            if symbol in prices and self.is_stopped(
                symbol, position, prices[symbol], highs.get(symbol, prices[symbol])
            ):
                stops.add(symbol)

        regime = self.market_regime()
        candidates = self.choose_targets(regime)
        target_weights = self.weights(candidates, regime)
        target_set = set(target_weights)
        tradable_bar = max(0, self.seq - warmup)
        cadence = 8 if regime["efficiency"] < LOW_EFFICIENCY else (
            2 if regime["strong"] else 4
        )
        due = self.seq - self.last_rebalance >= cadence
        fast_deploy = regime["strong"] and regime["efficiency"] >= 0.34

        sells = []
        if probe_sell_order is not None:
            sells.append(probe_sell_order)

        for symbol in sorted(positions):
            if len(sells) >= MAX_ORDERS_PER_BAR:
                break
            if symbol not in prices or symbol == probe_exit_symbol:
                continue
            position = positions[symbol]
            value = self.value_units(symbol, position["qty_raw"], prices[symbol])
            current_weight = value / equity
            if symbol in stops:
                sells.append(self.order(symbol, "sell", qty=str(position["qty_raw"])))
                continue

            # Keep an active probe until its scheduled exit, unless a hard or
            # trailing stop has fired. This prevents rotation from stranding it.
            protected_probe = (
                self.probe_phase == "holding"
                and symbol == self.probe_symbol
                and self.seq - self.probe_entry_seq < PROBE_HOLD_BARS
            )
            if protected_probe:
                continue
            if not due:
                continue
            if symbol not in target_set:
                held = self.trend_signal(symbol)
                if held is None or held["score"] < -0.10:
                    sells.append(self.order(symbol, "sell", qty=str(position["qty_raw"])))
                    continue
                best = candidates[0][1]["score"] if candidates else -99
                if best > held["score"] + 0.75:
                    sells.append(self.order(symbol, "sell", qty=str(position["qty_raw"])))
                continue
            sell_band = 0.15 if regime["efficiency"] < LOW_EFFICIENCY else 0.09
            if current_weight > target_weights[symbol] + sell_band:
                fraction = min(
                    1.0,
                    (current_weight - target_weights[symbol]) / max(current_weight, 1e-9),
                )
                sell_raw = int(position["qty_raw"] * fraction)
                if sell_raw > 0:
                    sells.append(self.order(symbol, "sell", qty=str(sell_raw)))

        if sells:
            self.last_rebalance = self.seq
            return {
                "type": "reply",
                "seq": self.seq,
                "orders": sells[:MAX_ORDERS_PER_BAR],
            }

        effective = self.probe_effective_count()
        spacing = (
            LATE_PROBE_SPACING
            if tradable_bar >= LATE_PROBE_BAR and effective < PROBE_TARGET_TRADES
            else PROBE_SPACING
        )
        probe_due = (
            effective < PROBE_TARGET_TRADES
            and PROBE_FIRST_BAR <= tradable_bar <= PROBE_LAST_BAR
            and tradable_bar - self.probe_last_start >= spacing
            and self.probe_phase == "idle"
        )
        if not due and not fast_deploy and not probe_due:
            return {"type": "reply", "seq": self.seq, "orders": []}
        if due or fast_deploy:
            self.last_rebalance = self.seq

        held_values = {
            symbol: self.value_units(symbol, pos["qty_raw"], prices[symbol])
            for symbol, pos in positions.items()
            if symbol in prices
        }
        occupied = sum(held_values.values())
        portfolio_room = max(0, int(equity * 0.97) - occupied)
        buy_budget = min(cash, portfolio_room)
        selected = candidates
        if probe_due:
            fallback = self.probe_candidate(positions)
            if fallback is None:
                return {"type": "reply", "seq": self.seq, "orders": []}
            selected = [(fallback[0], fallback[1])]

        orders = []
        for symbol, _data in selected:
            if len(orders) >= MAX_ORDERS_PER_BAR or symbol not in prices:
                break
            current = held_values.get(symbol, 0)
            cap = int(equity * POSITION_CAP_BPS / 10_000)
            room = max(0, cap - current)
            if probe_due:
                desired = int(equity * PROBE_SIZE_BPS / 10_000)
            else:
                desired = int(equity * target_weights.get(symbol, 0.0))
            add = min(max(0, desired - current), room, buy_budget)
            if not probe_due:
                buy_band = 0.025 if regime["efficiency"] < LOW_EFFICIENCY else 0.012
                if add < int(equity * buy_band):
                    continue
            minimum = self.min_notional() * (10_000 + MIN_ORDER_BUFFER_BPS) // 10_000
            if add < minimum:
                continue
            order = self.order(
                symbol, "buy", probe=probe_due, notional_quote_units=str(add)
            )
            orders.append(order)
            buy_budget -= add
            if probe_due:
                self.probe_symbol = symbol
                self.probe_phase = "buy_pending"
                self.probe_order_seq = self.seq
                self.probe_last_start = tradable_bar
                break

        return {
            "type": "reply",
            "seq": self.seq,
            "orders": orders[:MAX_ORDERS_PER_BAR],
        }


def main():
    bot = Bot()
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            print("ignoring malformed input line", file=sys.stderr)
            continue
        if not isinstance(message, dict):
            continue
        kind = message.get("type")
        if kind == "hello":
            bot.on_hello(message)
        elif kind == "batch":
            reply = bot.make_reply(message)
            sys.stdout.write(
                json.dumps(reply, separators=(",", ":"), sort_keys=True) + "\n"
            )
            sys.stdout.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
