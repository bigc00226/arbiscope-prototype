"""Pool registry: chains, tokens, DEX venues and the monitored pools.

Every address below was verified with live eth_call quotes (Dec 2026).
Only pools that returned sane two-way quotes at ~$1,000 size are listed;
illiquid fee tiers were dropped because they only produce false signals.
"""

CHAINS = {
    "arbitrum": {"label": "Arbitrum", "chain_id": 42161, "block_time_ms": 250},
    "base": {"label": "Base", "chain_id": 8453, "block_time_ms": 2000},
}

# symbol -> (address, decimals, price_key)
# price_key maps the token to a USD reference price ("USD" = USD stablecoin numeraire)
TOKENS = {
    "arbitrum": {
        "WETH": ("0x82aF49447D8a07e3bd95BD0d56f35241523fBab1", 18, "ETH"),
        "USDC": ("0xaf88d065e77c8cC2239327C5EDb3A432268e5831", 6, "USD"),
        "USDT": ("0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9", 6, "USD"),
        "WBTC": ("0x2f2a2543B76A4166549F7aaB2e75Bef0aefC5B0f", 8, "BTC"),
        "ARB": ("0x912CE59144191C1204E64559FE8253a0e49E6548", 18, "ARB"),
        "LINK": ("0xf97f4df75117a78c1A5a0DBb814Af92458539FB4", 18, "LINK"),
        "GMX": ("0xfc5A1A6EB076a2C7aD06eD22C90d7E710E35ad0a", 18, "GMX"),
    },
    "base": {
        "WETH": ("0x4200000000000000000000000000000000000006", 18, "ETH"),
        "USDC": ("0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", 6, "USD"),
        "cbBTC": ("0xcbB7C0000aB88B473b1f5aFd9ef808440eed33Bf", 8, "BTC"),
        "AERO": ("0x940181a94A35A4569E4529A3CDfB74e38FD98631", 18, "AERO"),
        "cbETH": ("0x2Ae3F1Ec7F1F5012CFEab0185bfc7aa3cf0DEc22", 18, None),
    },
}

# Quoting contracts. kind decides calldata layout and result parsing (see quotes.py).
VENUES = {
    "arbitrum": {
        "uniswap_v3": {"kind": "v3", "address": "0x61fFE014bA17989E743c5F6cB21bF9697530B21e"},
        "pancakeswap_v3": {"kind": "v3", "address": "0xB048Bbc1Ee6b733FFfCFb9e9CeF7375518e25997"},
        "sushiswap_v3": {"kind": "v3", "address": "0x0524E833cCD057e4d7A296e3aaAb9f7675964Ce1"},
        "camelot_v3": {"kind": "algebra", "address": "0x0Fc73040b26E9bC8514fA028D998E73A254Fa76E"},
    },
    "base": {
        "uniswap_v3": {"kind": "v3", "address": "0x3d4e44Eb1374240CE5F1B871ab261CD16335B76a"},
        "pancakeswap_v3": {"kind": "v3", "address": "0xB048Bbc1Ee6b733FFfCFb9e9CeF7375518e25997"},
        "aerodrome_slipstream": {"kind": "slipstream", "address": "0x254cF9E1E6e233aa1AC962CB9B05b2cfeAaE15b0"},
        "aerodrome_v2": {"kind": "solidly", "address": "0xcF77a3Ba9A5CA399B7c97c74d54e5b1Beb874E43",
                         "factory": "0x420DD381b31aEf6683db6B902084cB0FFECe40Da"},
    },
}

VENUE_LABELS = {
    "uniswap_v3": "Uniswap V3",
    "pancakeswap_v3": "PancakeSwap V3",
    "sushiswap_v3": "SushiSwap V3",
    "camelot_v3": "Camelot V3",
    "aerodrome_slipstream": "Aerodrome CL",
    "aerodrome_v2": "Aerodrome",
}

# CEX order books used for the CEX⇄DEX strategy (first source that answers wins).
CEX_MARKETS = {
    "ETH": [("binance", "ETHUSDC"), ("okx", "ETH-USDC")],
    "BTC": [("binance", "BTCUSDC"), ("okx", "BTC-USDC")],
    "ARB": [("binance", "ARBUSDC"), ("okx", "ARB-USDC")],
    "AERO": [("okx", "AERO-USDC"), ("binance", "AEROUSDT")],
    "LINK": [("binance", "LINKUSDC"), ("okx", "LINK-USDC")],
    "GMX": [("binance", "GMXUSDT")],
}

# Pools: (venue, tier). tier = fee in 1e-6 for v3, tickSpacing for slipstream,
# 0 = volatile / 1 = stable for solidly, 0 (dynamic fee) for algebra.
PAIRS = {
    "arbitrum": [
        {"base": "WETH", "quote": "USDC", "cex": "ETH", "pools": [
            ("uniswap_v3", 500), ("uniswap_v3", 3000), ("pancakeswap_v3", 500),
            ("sushiswap_v3", 500), ("camelot_v3", 0)]},
        {"base": "WBTC", "quote": "USDC", "cex": "BTC", "pools": [
            ("uniswap_v3", 500), ("uniswap_v3", 3000), ("pancakeswap_v3", 500)]},
        {"base": "WBTC", "quote": "WETH", "cex": None, "pools": [
            ("uniswap_v3", 500), ("uniswap_v3", 3000), ("pancakeswap_v3", 100),
            ("pancakeswap_v3", 500), ("sushiswap_v3", 3000), ("camelot_v3", 0)]},
        {"base": "ARB", "quote": "USDC", "cex": "ARB", "pools": [
            ("uniswap_v3", 500), ("uniswap_v3", 3000), ("pancakeswap_v3", 500), ("camelot_v3", 0)]},
        {"base": "ARB", "quote": "WETH", "cex": None, "pools": [
            ("uniswap_v3", 500), ("uniswap_v3", 3000), ("camelot_v3", 0)]},
        {"base": "LINK", "quote": "WETH", "cex": None, "pools": [
            ("uniswap_v3", 500), ("uniswap_v3", 3000), ("camelot_v3", 0)]},
        {"base": "GMX", "quote": "WETH", "cex": None, "pools": [
            ("uniswap_v3", 3000), ("camelot_v3", 0)]},
        {"base": "USDT", "quote": "USDC", "cex": None, "pools": [
            ("uniswap_v3", 100), ("pancakeswap_v3", 100), ("sushiswap_v3", 100), ("camelot_v3", 0)]},
    ],
    "base": [
        {"base": "WETH", "quote": "USDC", "cex": "ETH", "pools": [
            ("uniswap_v3", 100), ("uniswap_v3", 500), ("pancakeswap_v3", 100),
            ("pancakeswap_v3", 500), ("aerodrome_slipstream", 100), ("aerodrome_v2", 0)]},
        {"base": "cbBTC", "quote": "USDC", "cex": "BTC", "pools": [
            ("uniswap_v3", 500), ("uniswap_v3", 3000), ("pancakeswap_v3", 100),
            ("aerodrome_slipstream", 100)]},
        {"base": "cbBTC", "quote": "WETH", "cex": None, "pools": [
            ("uniswap_v3", 500), ("pancakeswap_v3", 100), ("pancakeswap_v3", 500),
            ("aerodrome_slipstream", 100)]},
        {"base": "AERO", "quote": "USDC", "cex": "AERO", "pools": [
            ("uniswap_v3", 500), ("aerodrome_v2", 0)]},
        {"base": "AERO", "quote": "WETH", "cex": None, "pools": [
            ("uniswap_v3", 3000), ("pancakeswap_v3", 500), ("aerodrome_slipstream", 200),
            ("aerodrome_v2", 0)]},
        {"base": "cbETH", "quote": "WETH", "cex": None, "pools": [
            ("uniswap_v3", 100), ("pancakeswap_v3", 100), ("aerodrome_slipstream", 1)]},
    ],
}

# Aerodrome Slipstream default fee per tickSpacing (1e-6). Used for display only;
# the quoter output already includes the actual fee.
SLIPSTREAM_FEES = {1: 100, 50: 500, 100: 500, 200: 3000, 2000: 10000}


def pool_id(chain: str, pair: str, venue: str, tier: int) -> str:
    """Unique per pair: the same venue/tier is a different pool for each pair."""
    return f"{chain}:{pair}:{venue}:{tier}"


def pool_label(venue: str, tier: int, kind: str) -> str:
    name = VENUE_LABELS.get(venue, venue)
    if kind == "v3":
        return f"{name} ({tier / 10000:g}%)"
    if kind == "slipstream":
        return f"{name} (ts{tier})"
    if kind == "solidly":
        return f"{name} ({'stable' if tier else 'volatile'})"
    return name


def all_venue_keys():
    keys = []
    for chain in VENUES:
        for k in VENUES[chain]:
            if k not in keys:
                keys.append(k)
    return keys
