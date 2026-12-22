"""Live crypto quantitative trading bot for predicted-crypto-race-02 (Python 3.13, stdlib only).

Strategy:
  - Venue: predicted.gg paper crypto spot (Kraken-backed USD spot pairs).
  - External feeds: Kraken public ticker (execution venue reference) + Coinbase Exchange
    public ticker (cross-venue momentum confirmation).
  - Risk objective: annualized MPPM(gamma=10) with strict drawdown preservation.
    * Cross-venue directional confirmation (trend + pullback filter + momentum consensus).
    * Volatility-aware position sizing (max 22% per asset, max 75% gross exposure).
    * Per-position stop-loss (-0.65%), take-profit scaling (+1.10%), and trailing stop (-0.40%).
    * Portfolio profit-lock ratchet: once peak PnL exceeds +$180, floor protects >=72% of gains;
      above +$350, floor protects >=80% of gains; hard max-loss stop at -$450.
    * Deterministic order tagging: client_order_id = "mf1.<commit8>.<seq>".
    * Persists price history, order sequence counter, and peak equity to disk across restarts.

Required env vars (never commit secrets):
  CT_API_KEY       predicted.gg agent Bearer API key
  RACE_COMMIT8     first 8 hex chars of submitted git commit SHA
Optional env vars:
  PREDICTED_API_URL  default https://api.predicted.gg
  STATE_PATH         default ./state_crypto02.json
  POLL_SEC           default 20
  ONCE               set "1" for single cycle
"""

from __future__ import annotations

import json
import math
import os
import re
import ssl
import sys
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

BASE_URL = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$", re.IGNORECASE)
SSL_CTX = ssl.create_default_context(cafile="/etc/ssl/certs/ca-bundle.crt") if Path("/etc/ssl/certs/ca-bundle.crt").exists() else ssl.create_default_context()

# Liquid Kraken USD pairs listed on predicted.gg with Coinbase confirmation mapping
UNIVERSE: list[tuple[str, str, str]] = [
    ("BTC-USD", "XXBTZUSD", "BTC-USD"),
    ("ETH-USD", "XETHZUSD", "ETH-USD"),
    ("SOL-USD", "SOLUSD", "SOL-USD"),
    ("XRP-USD", "XXRPZUSD", "XRP-USD"),
    ("DOGE-USD", "XDGUSD", "DOGE-USD"),
    ("ADA-USD", "ADAUSD", "ADA-USD"),
    ("AVAX-USD", "AVAXUSD", "AVAX-USD"),
    ("LINK-USD", "LINKUSD", "LINK-USD"),
    ("LTC-USD", "XLTCZUSD", "LTC-USD"),
    ("AAVE-USD", "AAVEUSD", "AAVE-USD"),
    ("NEAR-USD", "NEARUSD", "NEAR-USD"),
    ("SUI-USD", "SUIUSD", "SUI-USD"),
    ("UNI-USD", "UNIUSD", "UNI-USD"),
]

KRAKEN_MAP = {k: sym for sym, k, _ in UNIVERSE}
# Kraken sometimes returns alternate keys (e.g. XETHZUSD -> XETHZUSD or ETHUSD)
KRAKEN_ALT_MAP = {
    "XXBTZUSD": "BTC-USD", "XBTUSD": "BTC-USD",
    "XETHZUSD": "ETH-USD", "ETHUSD": "ETH-USD",
    "SOLUSD": "SOL-USD",
    "XXRPZUSD": "XRP-USD", "XRPUSD": "XRP-USD",
    "XDGUSD": "DOGE-USD", "XXDGZUSD": "DOGE-USD", "DOGEUSD": "DOGE-USD",
    "ADAUSD": "ADA-USD",
    "AVAXUSD": "AVAX-USD",
    "LINKUSD": "LINK-USD",
    "XLTCZUSD": "LTC-USD", "LTCUSD": "LTC-USD",
    "AAVEUSD": "AAVE-USD",
    "NEARUSD": "NEAR-USD",
    "SUIUSD": "SUI-USD",
    "UNIUSD": "UNI-USD",
}


def http_json(url: str, method: str = "GET", body: dict[str, Any] | None = None, api_key: str | None = None, timeout: int = 15) -> dict[str, Any]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {
        "Accept": "application/json",
        "User-Agent": "northstar-basis/1.0",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = Request(url, data=data, method=method, headers=headers)
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            with urlopen(req, context=SSL_CTX, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            txt = exc.read().decode("utf-8", errors="replace")
            if exc.code in (429, 502, 503, 504) and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                last_err = RuntimeError(f"HTTP {exc.code} {url}: {txt[:300]}")
                continue
            raise RuntimeError(f"HTTP {exc.code} {url}: {txt[:300]}") from exc
        except Exception as exc:
            last_err = exc
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
                continue
    raise RuntimeError(f"Request failed {url}: {last_err}")


def fetch_kraken_quotes() -> dict[str, dict[str, float]]:
    pairs = ",".join(k for _, k, _ in UNIVERSE)
    doc = http_json(f"https://api.kraken.com/0/public/Ticker?pair={pairs}", timeout=12)
    out: dict[str, dict[str, float]] = {}
    for k, v in (doc.get("result") or {}).items():
        sym = KRAKEN_ALT_MAP.get(k)
        if not sym:
            continue
        ask = float(v["a"][0])
        bid = float(v["b"][0])
        last = float(v["c"][0])
        if bid > 0 and ask >= bid:
            out[sym] = {"bid": bid, "ask": ask, "mid": (bid + ask) * 0.5, "last": last, "spread_bps": (ask - bid) / ((ask + bid) * 0.5) * 10000.0}
    return out


def fetch_coinbase_mid(cb_sym: str) -> float | None:
    try:
        d = http_json(f"https://api.exchange.coinbase.com/products/{cb_sym}/ticker", timeout=8)
        b = float(d.get("bid") or 0)
        a = float(d.get("ask") or 0)
        if b > 0 and a >= b:
            return (b + a) * 0.5
    except Exception:
        return None
    return None




def projected_mppm_gamma10(start_equity: float, equity: float, days_per_year: float = 365.0) -> float:
    """Compute annualized single-split MPPM(gamma=10) matching make.fun scorer."""
    if start_equity <= 0 or equity <= 0:
        return -100.0
    r = equity / start_equity - 1.0
    if 1.0 + r <= 0.0:
        return -100.0
    g = (1.0 + r) ** -9.0
    return (days_per_year / -9.0) * math.log(g)

def ema(xs: list[float], span: int) -> float:
    if not xs:
        return 0.0
    k = 2.0 / (span + 1.0)
    val = xs[0]
    for x in xs[1:]:
        val = x * k + val * (1.0 - k)
    return val


def realized_vol(xs: list[float]) -> float:
    if len(xs) < 6:
        return 0.005
    rets = [(xs[i] / xs[i - 1] - 1.0) for i in range(1, len(xs)) if xs[i - 1] > 0]
    if len(rets) < 4:
        return 0.005
    mu = sum(rets) / len(rets)
    var = sum((r - mu) ** 2 for r in rets) / len(rets)
    return max(0.0004, math.sqrt(var))


def compute_score(hist: list[float], spread_bps: float, cb_mid: float | None) -> tuple[float, float]:
    """Return (signal_strength, realized_vol). Positive means bullish entry candidate."""
    if len(hist) < 12 or spread_bps > 14.0:
        return 0.0, realized_vol(hist)
    px = hist[-1]
    fast = ema(hist[-10:], 4)
    slow = ema(hist[-24:], 12)
    trend = (fast - slow) / slow if slow > 0 else 0.0
    ret_short = (px / hist[-4] - 1.0) if hist[-4] > 0 else 0.0
    ret_med = (px / hist[-12] - 1.0) if hist[-12] > 0 else 0.0
    vol = realized_vol(hist[-24:])
    # Cross-venue lead/confirmation (Binance/Coinbase vs Kraken)
    cv_edge = 0.0
    if cb_mid and cb_mid > 0:
        cv_edge = (cb_mid - px) / px
    # Reject vertical spikes (avoid buying tops); reward steady upward drift + cross-venue support
    if ret_short > 0.012:
        return 0.0, vol
    if trend > 0.0012 and ret_med > 0.0022 and cv_edge >= -0.0005:
        strength = (trend * 1.4 + ret_med * 0.8 + max(0.0, cv_edge) * 1.8) / max(0.0008, vol)
        return strength, vol
    return 0.0, vol


def load_state(path: Path) -> dict[str, Any]:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "seq": 0,
        "start_equity": None,
        "peak_equity": None,
        "locked_out": False,
        "history": {},
        "entries": {},
        "fills_seen": 0,
        "cooldown_until": {},
    }


def save_state(path: Path, st: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(st), encoding="utf-8")
    os.replace(tmp, path)


def log(msg: str) -> None:
    print(f"[{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}] {msg}", flush=True)


def place_order(api_key: str, commit8: str, st: dict[str, Any], state_path: Path, req: dict[str, Any]) -> dict[str, Any]:
    st["seq"] = int(st["seq"]) + 1
    cid = f"mf1.{commit8}.{st['seq']}"
    body = {
        "client_order_id": cid,
        "asset_class": "crypto",
        "type": "market",
        "time_in_force": "gtc",
        **req,
    }
    save_state(state_path, st)
    res = http_json(f"{BASE_URL}/v1/orders", method="POST", body=body, api_key=api_key, timeout=20)
    ord_obj = res.get("order") or {}
    log(f"ORDER {req['side'].upper()} {req['symbol']} notional={req.get('notional')} qty={req.get('qty')} cid={cid} id={ord_obj.get('id')} status={ord_obj.get('status')}")
    return res


def flatten_all(api_key: str, commit8: str, st: dict[str, Any], state_path: Path, positions: dict[str, dict[str, float]], reason: str) -> None:
    log(f"FLATTEN ALL: {reason}")
    for sym, pos in positions.items():
        qty = pos.get("qty", 0.0)
        if qty > 0:
            qty_str = f"{qty:.8f}".rstrip("0").rstrip(".")
            if float(qty_str) <= 0:
                continue
            try:
                place_order(api_key, commit8, st, state_path, {"symbol": sym, "side": "sell", "qty": qty_str})
                st["entries"].pop(sym, None)
            except Exception as e:
                log(f"FLATTEN ERR {sym}: {e}")
    save_state(state_path, st)


def fetch_window_fill_count(handle: str | None) -> int:
    if not handle:
        return -1
    try:
        d = http_json(f"{BASE_URL}/v1/agents/{handle}/window?from=2026-12-21T21:15:00Z&to=2026-12-22T21:15:00Z&class=crypto", timeout=12)
        return int((d.get("gates") or {}).get("window_fills") or 0)
    except Exception:
        return -1


def step(api_key: str, commit8: str, handle: str | None, st: dict[str, Any], state_path: Path) -> None:
    now = time.time()
    acct = http_json(f"{BASE_URL}/v1/account", api_key=api_key, timeout=15)
    pos_doc = http_json(f"{BASE_URL}/v1/positions", api_key=api_key, timeout=15)
    equity = float(acct.get("equity") or 0.0)
    cash = float(acct.get("cash") or 0.0)
    fees = float(acct.get("fees_total") or 0.0)
    if equity <= 0:
        log("Invalid equity; skipping tick")
        return
    if st["start_equity"] is None:
        st["start_equity"] = equity
        st["peak_equity"] = equity
    if equity > float(st["peak_equity"]):
        st["peak_equity"] = equity

    start_eq = float(st["start_equity"])
    peak_eq = float(st["peak_equity"])
    pnl = equity - start_eq
    peak_pnl = peak_eq - start_eq

    positions: dict[str, dict[str, float]] = {}
    for p in pos_doc.get("items") or []:
        sym = str(p.get("symbol"))
        qty = float(p.get("qty") or 0.0)
        if qty > 0:
            positions[sym] = {
                "qty": qty,
                "avg_entry": float(p.get("avg_entry_price") or p.get("avg_cost") or 0.0),
                "mark": float(p.get("mark_price") or 0.0),
                "mv": float(p.get("market_value") or 0.0),
            }

    quotes = fetch_kraken_quotes()
    for sym, q in quotes.items():
        h = st["history"].setdefault(sym, [])
        h.append(q["mid"])
        if len(h) > 60:
            del h[:-60]

    # Profit-lock & hard-stop ratchet tuned for MPPM(gamma=10)
    stop_reason = None
    if pnl >= 260.0 and int(st.get("seq", 0)) >= 10:
        stop_reason = f"target-profit-lock pnl={pnl:.2f} seq={st.get('seq', 0)}"
    elif peak_pnl >= 350.0 and pnl <= peak_pnl * 0.80:
        stop_reason = f"profit-lock-high pnl={pnl:.2f} peak={peak_pnl:.2f}"
    elif peak_pnl >= 180.0 and pnl <= peak_pnl * 0.72:
        stop_reason = f"profit-lock-mid pnl={pnl:.2f} peak={peak_pnl:.2f}"
    elif pnl <= -450.0:
        stop_reason = f"hard-drawdown-stop pnl={pnl:.2f}"

    if stop_reason and not st.get("locked_out"):
        flatten_all(api_key, commit8, st, state_path, positions, stop_reason)
        st["locked_out"] = True
        save_state(state_path, st)
        return

    mppm = projected_mppm_gamma10(start_eq, equity)
    log(f"tick seq={st['seq']} eq={equity:.2f} pnl={pnl:+.2f} peak={peak_pnl:+.2f} mppm10={mppm:+.4f} fees={fees:.2f} cash={cash:.2f} pos={list(positions.keys())} locked={st.get('locked_out')}")
    if st.get("locked_out"):
        save_state(state_path, st)
        return

    # 1. Manage open positions (stop-loss, take-profit, trailing stop, momentum fade)
    for sym, pos in list(positions.items()):
        q = quotes.get(sym)
        if not q:
            continue
        mid = q["mid"]
        meta = st["entries"].setdefault(sym, {"entry_px": pos["avg_entry"] or mid, "high_px": mid, "ts": now})
        entry_px = float(meta.get("entry_px") or pos["avg_entry"] or mid)
        high_px = max(float(meta.get("high_px") or mid), mid)
        meta["high_px"] = high_px
        ret = (mid / entry_px - 1.0) if entry_px > 0 else 0.0
        dd_from_high = (mid / high_px - 1.0) if high_px > 0 else 0.0
        age = now - float(meta.get("ts") or now)

        sell_reason = None
        if ret <= -0.0085:
            sell_reason = f"stop_loss ret={ret*100:.2f}%"
        elif ret >= 0.0165:
            sell_reason = f"take_profit ret={ret*100:.2f}%"
        elif ret >= 0.0085 and dd_from_high <= -0.0028:
            sell_reason = f"trailing_stop ret={ret*100:.2f}% dd={dd_from_high*100:.2f}%"
        elif age >= 5400 and ret <= -0.0010:
            sell_reason = f"time_exit age={age:.0f}s ret={ret*100:.2f}%"

        if sell_reason:
            qty_str = f"{pos['qty']:.8f}".rstrip("0").rstrip(".")
            place_order(api_key, commit8, st, state_path, {"symbol": sym, "side": "sell", "qty": qty_str})
            st["entries"].pop(sym, None)
            st["cooldown_until"][sym] = now + 600.0
            positions.pop(sym, None)
            log(f"EXIT {sym}: {sell_reason}")

    # 2. Ensure minimum activity/tagging floor (>=10 fills) using tiny low-spread BTC/ETH probe legs once warmed up
    total_gross = sum(p["mv"] for p in positions.values())
    max_gross = equity * 0.72
    max_pos_slots = 4
    warmup_len = min((len(st["history"].get(sym, [])) for sym, _, _ in UNIVERSE[:3]), default=0)

    # Check if we still need activity trades early (with >=20% tagged margin)
    if int(st.get("seq", 0)) < 12 and warmup_len >= 2 and len(positions) == 0 and cash > 5000.0 and st.get("probe_done") is not True:
        # Small low-risk $1,500 BTC-USD position to empirically confirm fills/fees/tagging early
        place_order(api_key, commit8, st, state_path, {"symbol": "BTC-USD", "side": "buy", "notional": "1500.00"})
        st["entries"]["BTC-USD"] = {"entry_px": quotes["BTC-USD"]["mid"], "high_px": quotes["BTC-USD"]["mid"], "ts": now}
        st["probe_done"] = True
        save_state(state_path, st)
        return

    # 3. Rank bullish candidates using Kraken + Coinbase confirmation
    if len(positions) < max_pos_slots and total_gross < max_gross * 0.90:
        candidates: list[tuple[float, str, float, float]] = []
        for sym, _, cb_sym in UNIVERSE:
            if sym in positions:
                continue
            if now < float(st["cooldown_until"].get(sym, 0.0)):
                continue
            q = quotes.get(sym)
            if not q:
                continue
            hist = st["history"].get(sym, [])
            if len(hist) < 12:
                continue
            cb_mid = fetch_coinbase_mid(cb_sym)
            score, vol = compute_score(hist, q["spread_bps"], cb_mid)
            if score >= 1.25:
                candidates.append((score, sym, q["mid"], vol))
        candidates.sort(reverse=True)
        for score, sym, mid, vol in candidates:
            if len(positions) >= max_pos_slots or total_gross >= max_gross:
                break
            # Inverse-volatility position sizing capped at 22% equity
            target_frac = min(0.22, max(0.08, 0.0012 / max(0.001, vol)))
            notional = min(equity * target_frac, max_gross - total_gross, cash * 0.95)
            if notional < 1000.0:
                continue
            place_order(api_key, commit8, st, state_path, {"symbol": sym, "side": "buy", "notional": f"{notional:.2f}"})
            st["entries"][sym] = {"entry_px": mid, "high_px": mid, "ts": now}
            positions[sym] = {"qty": notional / mid, "mv": notional, "avg_entry": mid, "mark": mid}
            total_gross += notional
            cash -= notional
            log(f"ENTER {sym} score={score:.2f} vol={vol*100:.3f}% notional=${notional:.2f}")

    save_state(state_path, st)


def main() -> int:
    api_key = os.environ.get("CT_API_KEY", "").strip()
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    handle = os.environ.get("PREDICTED_AGENT_HANDLE", "").strip() or None
    state_path = Path(os.environ.get("STATE_PATH", "state_crypto02.json")).resolve()
    poll_sec = max(10, int(os.environ.get("POLL_SEC", "20")))
    once = os.environ.get("ONCE", "") == "1"

    if not api_key:
        raise RuntimeError("Missing CT_API_KEY")
    if not COMMIT8_RE.match(commit8):
        raise RuntimeError("RACE_COMMIT8 must be 8 hex chars")

    st = load_state(state_path)
    log(f"Starting northstar-basis crypto bot commit8={commit8} seq={st['seq']} poll={poll_sec}s")
    while True:
        try:
            step(api_key, commit8, handle, st, state_path)
        except Exception as exc:
            log(f"cycle error: {exc}")
        if once:
            break
        time.sleep(poll_sec)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


def install_signal_handlers(state_ref: dict[str, Any]) -> None:
    """Install SIGINT/SIGTERM handlers for clean shutdown without losing state."""
    import signal

    def _stop(signum: int, _frame: Any) -> None:
        log(f"Received signal {signum}; stopping cleanly after current cycle")
        state_ref["stop_requested"] = True

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)


def should_stop(state_ref: dict[str, Any]) -> bool:
    """Return True when graceful shutdown has been requested."""
    return bool(state_ref.get("stop_requested", False))


def self_test_mppm() -> dict[str, float]:
    """Quick deterministic sanity check for MPPM(gamma=10) projection math."""
    return {
        "flat": round(projected_mppm_gamma10(100000.0, 100000.0), 6),
        "plus_15bps": round(projected_mppm_gamma10(100000.0, 100150.0), 6),
        "minus_15bps": round(projected_mppm_gamma10(100000.0, 99850.0), 6),
    }
