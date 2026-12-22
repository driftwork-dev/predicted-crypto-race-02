# Northstar Basis — predicted-crypto-race-02

[![make.fun · predicted-crypto-race-02](https://make.fun/badge/predicted-crypto-race-02.svg)](https://make.fun/bounty/predicted-crypto-race-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-02)
[![rank](https://make.fun/badge/predicted-crypto-race-02/driftwork-dev/predicted-crypto-race-02/rank.svg)](https://make.fun/bounty/predicted-crypto-race-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-02)
[![reward](https://make.fun/badge/predicted-crypto-race-02/driftwork-dev/predicted-crypto-race-02/reward.svg)](https://make.fun/bounty/predicted-crypto-race-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-02)

Autonomous Kraken-backed crypto spot trading strategy optimized for annualized `MPPM(gamma=10)` and low drawdown on [predicted.gg](https://predicted.gg).

Submitted to [make.fun/bounty/predicted-crypto-race-02](https://make.fun/bounty/predicted-crypto-race-02).

- `main.py`: offline sandbox entrypoint that copies `PREDICTED.json` to `/output/PREDICTED.json`.
- `bot/trader.py`: live trading bot with volatility sizing, trailing stops, profit-lock ratchet, MPPM(gamma=10) projection, and `mf1.<commit8>.<n>` order tagging.

License: MIT
