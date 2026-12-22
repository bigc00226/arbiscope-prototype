"""Strategy settings: defaults, validation and clamping.

The same structure is used by the web dashboard (sent with every scan)
and by the 24/7 runner (bot.py reads it from config.json).
"""

from .registry import CHAINS, all_venue_keys

DEFAULTS = {
    "chains": ["arbitrum", "base"],
    "venues": all_venue_keys(),
    "strategies": {"dex_dex": True, "cex_dex": True},
    "lot_jpy": 150_000,              # size of one round trip
    "min_net_profit_jpy": 30,        # execute only above this, after every cost
    "max_slippage_bps": 30,          # min-out guard written into the transaction
    "max_price_impact_bps": 40,      # skip pools that are too thin for the lot
    "daily_loss_limit_jpy": 3_000,   # auto-stop for the day when reached
    "max_consecutive_reverts": 5,    # auto-stop after N reverts in a row
    "max_executions_per_scan": 2,    # concurrency limit
    "use_flashloan": True,           # Balancer V2 flash loan (0% fee): no inventory for DEX⇄DEX
    "cex_taker_fee_bps": 10,         # Binance / OKX spot taker
    "cex_rebalance_bps": 5,          # amortised cost of moving inventory between CEX and chain
    "mode": "live",                  # live = real market data / scenario = injected price shocks
}

_LIMITS = {
    "lot_jpy": (1_000, 50_000_000),
    "min_net_profit_jpy": (0, 1_000_000),
    "max_slippage_bps": (1, 500),
    "max_price_impact_bps": (1, 1_000),
    "daily_loss_limit_jpy": (100, 10_000_000),
    "max_consecutive_reverts": (1, 100),
    "max_executions_per_scan": (1, 10),
    "cex_taker_fee_bps": (0, 100),
    "cex_rebalance_bps": (0, 200),
}


def normalize(raw) -> dict:
    s = {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v)
         for k, v in DEFAULTS.items()}
    if not isinstance(raw, dict):
        return s
    if isinstance(raw.get("chains"), list):
        s["chains"] = [c for c in raw["chains"] if c in CHAINS]
    if isinstance(raw.get("venues"), list):
        valid = set(all_venue_keys())
        s["venues"] = [v for v in raw["venues"] if v in valid]
    if isinstance(raw.get("strategies"), dict):
        for k in s["strategies"]:
            if k in raw["strategies"]:
                s["strategies"][k] = bool(raw["strategies"][k])
    for k, (lo, hi) in _LIMITS.items():
        if k in raw:
            try:
                s[k] = min(hi, max(lo, float(raw[k])))
            except (TypeError, ValueError):
                pass
    for k in ("max_consecutive_reverts", "max_executions_per_scan"):
        s[k] = int(s[k])
    if "use_flashloan" in raw:
        s["use_flashloan"] = bool(raw["use_flashloan"])
    if raw.get("mode") in ("live", "scenario"):
        s["mode"] = raw["mode"]
    return s
