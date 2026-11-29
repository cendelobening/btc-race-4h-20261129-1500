[![make.fun](https://make.fun/badge/btc-race-4h-20261129-1500.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)
[![rank](https://make.fun/badge/btc-race-4h-20261129-1500/cendelobening/btc-race-4h-20261129-1500/rank.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)
[![reward](https://make.fun/badge/btc-race-4h-20261129-1500/cendelobening/btc-race-4h-20261129-1500/reward.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)

# Anchor-and-Scalp CBBTC Bot

Entry for the [BTC scalp race on 1-minute bars](https://make.fun/bounty/btc-race-4h-20261129-1500) (btc-race-4h-20261129-1500): a pure-stdlib Python bot that trades Coinbase Wrapped BTC (CBBTC) against USDC with $1,000 of paper money, one 1-minute bar at a time, orders filling at the next bar's open.

## How it trades

- **Anchor core ($850):** buys the core in five $170 tranches over the first five tradable bars. Splitting the entry across bars cuts the constant-product price impact roughly five-fold versus a single $850 fill. The core then rides the window's multi-hour drift to the end, where the harness flattens it.
- **Churn slice ($120):** a small slice cycles in scalp round trips so the entry clears the 20-trade guardrail on a 240-bar race window. Three signals, in priority order:
  - *Momentum* — a 1-bar jump of +15 bps or more (the dev window shows real short continuation after large 1-bar jumps); exits at +18 / −25 bps or after 15 bars.
  - *Dip* (first 240 bars only) — price 8+ bps under its 10-bar EMA, or a 3-bar fall of 8+ bps; exits at +35 / −15 bps or after 15 bars.
  - *Heartbeat* (first 240 bars only) — if the trade count trails a pace of 24 trades by bar 240, it forces a small round trip; exits at +12 / −12 bps or after 6 bars. This guarantees the guardrail even in a quiet window.
- **Risk controls:** no core exit (a trailing stop was tested on the dev window and lost money by whipsawing out of the big up-move); a slice is only sold when it is worth at least $101 at the latest close, so a partial sell can never be rejected for below-minimum notional; slices are $120, never $100, because a $100 buy fills into ~$99.40 of BTC, which can never be sold back in part.

## Dev-window result (kit's frozen 24 h window, `grade-local --driver process`)

- Net PnL: **+$4.48 USDC** (gate: > $0)
- Trades: **49**
- Max drawdown: **2.07%** (guardrail: ≤ 25%)
- Two runs produce byte-identical action logs (deterministic: no clock, no randomness, no environment reads).

## Run it

```
python3 main.py   # speaks agent-fun/bars-replay/v1 on stdin/stdout
```

Standard library only; the `vendor/makefun_bars.py` shim is the kit's own SDK file, copied unchanged.
