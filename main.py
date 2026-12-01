"""BTC scalp bot for the make.fun btc-race-4h-20261201-1000 race (agent-fun/bars-replay/v1).

Strategy: "long core + volatility-adaptive grid churn" (my own design).

  * Core: the bot is long cbBTC nearly all the time. It scales into a ~$1,000
    position in $100 slices over the first bars, because on 1-minute bars the
    round-trip cost (~15-40 bps, mostly the pool's own price impact) dwarfs
    any 1-minute signal: fast switching strategies (EMA crosses, RSI
    mean-reversion, short momentum) all lose money on the dev window, while
    simply holding the asset through the window gains. So the core rides the
    drift and never exits to cash on a signal.
  * Churn: while long, the bot rotates $100 slices on a price grid whose step
    adapts to recent volatility: step = 3x the standard deviation of the last
    30 one-minute returns, clamped to [8, 60] bps. When the close rises one
    step above the last trade's reference price it sells one slice (never
    letting the position fall below 50% of equity); when the close falls one
    step below the reference, or 5 bars pass with no trade, it buys a slice
    back. If the position is already at its floor and the price rises another
    step, it buys the slice back anyway ("chase"): in a rally this keeps
    exposure high while still generating trades, in a range it sells rips and
    buys dips. Slices are small ($100) so each fill's price impact is ~1-2 bps
    and a round trip costs ~15 bps.
  * Trade count: the grid fires on every ~3-sigma 30-bar move, which on the
    dev window yields 20+ trades in every 4-hour block (the race length),
    while the core's drift carries the PnL. Max drawdown stays small because
    the position is at most 100% of equity, long only, and slices are small.

Determinism: only the closes seen so far are used, all arithmetic is integer
except a 30-sample standard deviation in float64; no clock, no network, no
randomness, no files. The same bars always produce the same orders.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
# One slice: $100 = 100_000_000 micro-USDC (the minimum buy notional).
SLICE = 100_000_000
# Scale-in stops once the position is worth at least this much (micro-USDC),
# or after this many bars if fills were rejected along the way.
SCALE_TARGET = 900_000_000
SCALE_DEADLINE_BARS = 30
# Grid step = STEP_MULT x sigma30, clamped to [STEP_FLOOR_BPS, STEP_CAP_BPS].
STEP_MULT = 3.0
STEP_FLOOR_BPS = 8
STEP_CAP_BPS = 60
SIGMA_BARS = 30
# Rebuy a slice if this many bars pass with no trade.
TIMEOUT_BARS = 5
# Never let churn sells take the position below this share of equity (percent).
MIN_POS_PCT = 50
# Slippage caps: 1% on buys, 2% on sells (a 1-minute move past either is rare).
MAX_SLIP_BUY_BPS = 100
MAX_SLIP_SELL_BPS = 200

closes = []
ref = None          # close at the last churn trade (or the first close seen)
since = 0           # bars since ref was last set
scaled_in = False


def sigma30_bps():
    """Std dev of the last SIGMA_BARS one-minute returns, in bps, or None."""
    if len(closes) < SIGMA_BARS + 1:
        return None
    rets = []
    for i in range(len(closes) - SIGMA_BARS, len(closes)):
        rets.append((closes[i] - closes[i - 1]) * 10000.0 / closes[i - 1])
    mean = sum(rets) / len(rets)
    var = sum((r - mean) * (r - mean) for r in rets) / len(rets)
    return math.sqrt(var)


def grid_step_bps():
    sig = sigma30_bps()
    if sig is None:
        return STEP_FLOOR_BPS
    step = int(STEP_MULT * sig)
    if step < STEP_FLOOR_BPS:
        step = STEP_FLOOR_BPS
    if step > STEP_CAP_BPS:
        step = STEP_CAP_BPS
    return step


def on_batch(state, batch):
    global ref, since, scaled_in
    if state.warming_up:
        return []
    fresh = False
    for bar in batch["bars"]:
        if bar["symbol"] == SYMBOL:
            closes.append(int(bar["c"]))
            fresh = True
    if not fresh:
        return []  # no new bar for our symbol this minute: nothing to decide
    close = closes[-1]
    held = state.positions.get(SYMBOL)
    qty = held.qty if held is not None else 0
    pos_val = state.value(SYMBOL, qty) if qty else 0
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])

    # Phase 1: scale into the core position, $100 a bar.
    if not scaled_in:
        if pos_val >= SCALE_TARGET or state.seq >= SCALE_DEADLINE_BARS:
            scaled_in = True
        elif state.cash >= SLICE:
            if ref is None:
                ref = close
            return [{"side": "buy", "symbol": SYMBOL,
                     "notional_quote_units": SLICE,
                     "max_slippage_bps": MAX_SLIP_BUY_BPS}]
        else:
            scaled_in = True
    if ref is None:
        ref = close

    step = grid_step_bps()

    # Price rose one grid step above the reference: sell a slice (or chase-buy
    # if the position is already at its floor).
    if close * 10000 >= ref * (10000 + step):
        ref = close
        since = 0
        if pos_val * 100 >= state.equity * MIN_POS_PCT and pos_val >= SLICE:
            # Sell a slice worth ~$110 at the close, so its value stays safely
            # above the $100 minimum notional even after truncation.
            sell_qty = SLICE * 11 // 10 * 10**7 // close
            if sell_qty > qty:
                sell_qty = qty
            if sell_qty > 0 and state.value(SYMBOL, sell_qty) >= min_notional:
                return [{"side": "sell", "symbol": SYMBOL, "qty": sell_qty,
                         "max_slippage_bps": MAX_SLIP_SELL_BPS}]
            return []
        if state.cash >= SLICE and pos_val + SLICE <= state.equity:
            return [{"side": "buy", "symbol": SYMBOL,
                     "notional_quote_units": SLICE,
                     "max_slippage_bps": MAX_SLIP_BUY_BPS}]
        return []

    # Price fell one grid step below the reference, or the timeout passed:
    # buy a slice back (if cash and the weight cap allow).
    if close * 10000 <= ref * (10000 - step) or since >= TIMEOUT_BARS:
        ref = close
        since = 0
        room = state.weight_room(SYMBOL)
        spend = SLICE
        if spend > state.cash:
            spend = state.cash
        if spend > room:
            spend = room
        if spend >= min_notional:
            return [{"side": "buy", "symbol": SYMBOL,
                     "notional_quote_units": spend,
                     "max_slippage_bps": MAX_SLIP_BUY_BPS}]
        return []

    since += 1
    return []


makefun_bars.run(on_batch)
