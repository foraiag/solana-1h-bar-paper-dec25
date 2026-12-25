# solana-1h-bar-paper-dec25

[![make.fun · u-bryanphan-solana-1h-bar-paper-e74995a9](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-e74995a9?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-e74995a9)
[![make.fun rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9/foraiag/solana-1h-bar-paper-dec25/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-e74995a9/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-e74995a9)
[![make.fun reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9/foraiag/solana-1h-bar-paper-dec25/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-e74995a9?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-e74995a9)

A deterministic paper-trading bot for Solana 1-hour bars: every 6 bars it ranks seven Solana names by trailing 6-bar return, holds up to six that are down more than 2% (deepest dips first), inverse-volatility sized at 80% gross exposure, and sits in cash when nothing is oversold. All trading is simulated paper money — no real capital is ever at risk.

## Run

```bash
python3 main.py
```

The bot speaks the bars-replay JSON-line protocol on stdin/stdout: it reads `hello`/`batch` messages describing each 1-hour bar and replies with paper orders, ending on a `done` message.
