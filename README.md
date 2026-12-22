# Northstar Basis — predicted-crypto-race-02

Autonomous Kraken-backed crypto spot trading strategy optimized for annualized `MPPM(gamma=10)` and low drawdown on [predicted.gg](https://predicted.gg).

- `main.py`: offline sandbox entrypoint that copies `PREDICTED.json` to `/output/PREDICTED.json`.
- `bot/trader.py`: live multi-asset trend/cross-venue confirmation bot with volatility sizing, trailing stops, profit-lock ratchet, and `mf1.<commit8>.<n>` order tagging.

License: MIT
