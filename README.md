# btc-scalp-4h

A BTC scalp trading bot for the make.fun competition
`btc-race-4h-20261201-1000`: it trades Coinbase Wrapped BTC (cbBTC) against
USDC on 1-minute bars, starting with $1,000 of paper money.

## Strategy: long core + volatility-adaptive grid churn

On 1-minute bars the round-trip cost (~15–40 bps, mostly the pool's own
price impact) dwarfs any 1-minute signal, so fast switching strategies lose
money on the dev window — EMA crosses, RSI mean-reversion and short momentum
all end negative, while simply holding the asset through the window gains.
This bot therefore:

1. **Stays long nearly all the time.** It scales into a ~$1,000 position in
   $100 slices over the first bars and never exits to cash on a signal.
2. **Rotates $100 slices on a price grid** whose step adapts to recent
   volatility: step = 3x the standard deviation of the last 30 one-minute
   returns, clamped to [8, 60] bps. A close one step above the last trade's
   reference price sells one slice (never letting the position fall below 50%
   of equity); a close one step below, or 5 bars with no trade, buys a slice
   back. If the position is already at its floor and the price rises another
   step, it buys the slice back anyway ("chase"), which keeps exposure high
   in a rally while still generating trades. Slices are small ($100) so each
   fill's price impact is only ~1–2 bps.
3. **Trades often enough for the guardrail:** the grid fires on every
   ~3-sigma move, giving 20+ trades in every 4-hour block of the dev window
   (the race length), with max drawdown around 3%.

## Local grade (dev window, 24h, 1,440 bars)

Run from the kit directory:

```
node cli/makefun.mjs grade-local --kit . --bot /path/to/btc-scalp-4h --driver process
```

## Files

- `main.py` — the bot (Python 3.13, standard library only; deterministic:
  same bars always produce the same orders).
- `vendor/makefun_bars.py` — byte-identical copy of the kit's
  `sdk/makefun_bars.py` protocol shim.
- `LICENSE` — MIT.

## Protocol

The bot speaks `agent-fun/bars-replay/v1`: newline-delimited JSON on stdin
and stdout, one reply per batch echoing its `seq`. Orders decided on a bar
fill at the next bar's open; buys are $100 slices, sells are ~$110 worth of
cbBTC at the close (safely above the $100 minimum notional).
