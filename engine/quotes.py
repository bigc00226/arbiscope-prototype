"""Calldata builders and result parsers for each DEX quoting contract.

All quotes are exact-input, include the pool's LP fee and the price impact
of the given size, and are computed on-chain by the DEX's own quoter, so
the numbers match what a real swap of that size would return.
"""

from . import abi
from .registry import SLIPSTREAM_FEES

SIG_V3 = "quoteExactInputSingle((address,address,uint256,uint24,uint160))"
SIG_SLIP = "quoteExactInputSingle((address,address,uint256,int24,uint160))"
SIG_ALG = "quoteExactInputSingle(address,address,uint256,uint160)"
SIG_SOLIDLY = "getAmountsOut(uint256,(address,address,bool,address)[])"

# Swap gas when the quoter does not report it (measured averages).
FALLBACK_SWAP_GAS = {"v3": 130_000, "slipstream": 150_000, "algebra": 150_000, "solidly": 140_000}
SOLIDLY_FEES = {0: 3000, 1: 500}


def build_call(venue_cfg: dict, tier: int, token_in: str, token_out: str, amount_in: int):
    kind, addr = venue_cfg["kind"], venue_cfg["address"]
    if kind == "v3":
        return addr, abi.encode_call(SIG_V3, (token_in, token_out, amount_in, tier, 0))
    if kind == "slipstream":
        return addr, abi.encode_call(SIG_SLIP, (token_in, token_out, amount_in, tier, 0))
    if kind == "algebra":
        return addr, abi.encode_call(SIG_ALG, token_in, token_out, amount_in, 0)
    if kind == "solidly":
        route = [(token_in, token_out, bool(tier), venue_cfg["factory"])]
        return addr, abi.encode_call(SIG_SOLIDLY, amount_in, route)
    raise ValueError(f"unknown venue kind {kind}")


def parse_result(kind: str, tier: int, ok: bool, data: bytes):
    """Return {"amount_out": int, "gas": int, "fee_ppm": int} or None."""
    if not ok or not data or len(data) < 32:
        return None
    try:
        if kind in ("v3", "slipstream"):
            out, _sqrt, _ticks, gas = abi.decode(["uint256", "uint160", "uint32", "uint256"], data)
            fee = tier if kind == "v3" else SLIPSTREAM_FEES.get(tier, 500)
            return {"amount_out": out, "gas": int(gas) or FALLBACK_SWAP_GAS[kind], "fee_ppm": fee}
        if kind == "algebra":
            out, fee = abi.decode(["uint256", "uint16"], data)
            return {"amount_out": out, "gas": FALLBACK_SWAP_GAS[kind], "fee_ppm": int(fee)}
        if kind == "solidly":
            amounts = abi.decode(["uint256[]"], data)[0]
            return {"amount_out": amounts[-1], "gas": FALLBACK_SWAP_GAS[kind],
                    "fee_ppm": SOLIDLY_FEES.get(tier, 3000)}
    except Exception:
        return None
    return None
