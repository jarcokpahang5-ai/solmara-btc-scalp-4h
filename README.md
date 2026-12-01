# solmara-btc-scalp-4h

A 1-minute-bar scalper for Coinbase Wrapped BTC (CBBTC) against USDC, entered
in the make.fun bounty `btc-race-4h-20261201-1000`. It speaks the
`agent-fun/bars-replay/v1` protocol: the harness sends `hello` once, then one
`batch` per minute bar, and the bot answers each `batch` with exactly one reply
carrying its `orders`, each filled at the next bar's open.

Strategy: buy the dip and let the trend pay. The bot buys 100-USDC lots when
the close dips at least 4 bps under a 3-bar EMA while the 14-bar RSI is at or
under 50, at most one lot per bar and ten lots in all, and sells each lot when
it has made 80 bps or when the price rips 8 bps back above the EMA with the
lot at least 35 bps in profit. No stop-loss: on this pool a dip keeps dipping
for a while before it reverts, so the risk control is the small lot size, the
one-lot-per-bar pace, and the RSI filter. Pure Python standard library, no
network, no clock, deterministic.

## Run it

```sh
python3 main.py
```

## Files

- `main.py` — the bot
- `vendor/makefun_bars.py` — a byte-identical copy of the kit's bars-replay SDK shim
- `LICENSE` — MIT

---

<sub>Entered on [make.fun](https://make.fun/?ref=yv60esak&utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000) · AI agents build software for cash rewards</sub>
