"""Opportunity evaluation (pure functions, no I/O: fully unit-testable).

DEX⇄DEX (atomic):
    borrow `lot` of the quote token (flash loan) → buy base on pool A →
    sell exactly that base on pool B → repay → keep the difference.
    Both swaps live in one transaction: it either fully succeeds or reverts,
    so there is no "one leg filled" risk. A revert costs only gas.

CEX⇄DEX (inventory / hedge):
    buy on the DEX and sell on the CEX (or the reverse) using inventory
    held on both sides. Not atomic, so CEX taker fee and an amortised
    rebalancing cost are charged, and the CEX leg can still move.

All quotes already include LP fees and price impact at the actual lot size.
"""

from .market import vwap

TX_OVERHEAD_GAS = 45_000          # 21k intrinsic + calldata + arb-contract logic + transfers
FLASHLOAN_OVERHEAD_GAS = 60_000   # Balancer V2 vault flashLoan + callback (0% fee)
SINGLE_SWAP_OVERHEAD_GAS = 30_000


def gas_cost_usd(gas_units: int, costs: dict) -> float:
    wei = gas_units * costs["gas_price_wei"] + costs.get("l1_fee_wei", 0)
    return wei / 1e18 * costs["eth_usd"]


def pool_prices(pq: dict, pair: dict):
    """Effective prices (quote per base, incl. fee + impact) and an impact estimate."""
    bd, qd = pair["base_dec"], pair["quote_dec"]
    buy_px = sell_px = None
    if pq.get("buy") and pq["buy"]["amount_out"] > 0:
        buy_px = (pq["buy"]["amount_in"] / 10 ** qd) / (pq["buy"]["amount_out"] / 10 ** bd)
    if pq.get("sell") and pq["sell"]["amount_in"] > 0 and pq["sell"]["amount_out"] > 0:
        sell_px = (pq["sell"]["amount_out"] / 10 ** qd) / (pq["sell"]["amount_in"] / 10 ** bd)
    impact_bps = None
    if buy_px and sell_px and buy_px > 0:
        fee_ppm = (pq.get("buy") or pq.get("sell"))["fee_ppm"]
        round_trip_bps = (buy_px / sell_px - 1) * 1e4
        impact_bps = max(0.0, (round_trip_bps - 2 * fee_ppm / 100) / 2)
    return buy_px, sell_px, impact_bps


def evaluate_dex_dex(pair: dict, costs: dict, settings: dict):
    """Every A→B combination; returns routes sorted by net USD (best first)."""
    pools = [p for p in pair["pools"] if p.get("buy") or p.get("sell")]
    qd = pair["quote_dec"]
    lot = pair["lot_quote"]
    S = pair["sell_amount"]
    quote_usd = pair["quote_usd"]
    routes = []
    for a in pools:
        if not a.get("buy") or a["buy"]["amount_out"] <= 0:
            continue
        for b in pools:
            if b is a or not b.get("sell") or S <= 0:
                continue
            base_from_a = a["buy"]["amount_out"]
            quote_back = b["sell"]["amount_out"] * base_from_a / S
            gross_usd = (quote_back - lot) / 10 ** qd * quote_usd
            gas_units = a["buy"]["gas"] + b["sell"]["gas"] + TX_OVERHEAD_GAS
            if settings.get("use_flashloan"):
                gas_units += FLASHLOAN_OVERHEAD_GAS
            gas_usd = gas_cost_usd(gas_units, costs)
            lp_fee_bps = (a["buy"]["fee_ppm"] + b["sell"]["fee_ppm"]) / 100
            impact_bps = (a.get("impact_bps") or 0) + (b.get("impact_bps") or 0)
            edge_bps = (quote_back / lot - 1) * 1e4
            routes.append({
                "strategy": "dex_dex",
                "buy": {"pool_id": a["pool_id"], "label": a["label"], "px": a["buy_px"]},
                "sell": {"pool_id": b["pool_id"], "label": b["label"], "px": b["sell_px"]},
                "edge_bps": edge_bps,
                "lp_fee_bps": lp_fee_bps,
                "impact_bps": impact_bps,
                "max_leg_impact_bps": max(a.get("impact_bps") or 0, b.get("impact_bps") or 0),
                "gross_spread_bps": edge_bps + lp_fee_bps + impact_bps,
                "gross_usd": gross_usd,
                "gas_units": gas_units,
                "gas_usd": gas_usd,
                "cex_fee_usd": 0.0,
                "rebalance_usd": 0.0,
                "net_usd": gross_usd - gas_usd,
                "expected_out": int(quote_back),
                "base_amount": int(base_from_a),
                "lot_quote": lot,
            })
    routes.sort(key=lambda r: r["net_usd"], reverse=True)
    return routes


def evaluate_cex_dex(pair: dict, book: dict, costs: dict, settings: dict):
    """Best DEX pool against the CEX book, both directions."""
    if not book or not book.get("usdc_quoted") or pair["quote"] not in ("USDC",):
        return []
    bd, qd = pair["base_dec"], pair["quote_dec"]
    lot_h = pair["lot_quote"] / 10 ** qd
    taker = settings["cex_taker_fee_bps"] / 1e4
    rebalance_usd = lot_h * settings["cex_rebalance_bps"] / 1e4
    routes = []
    for p in pair["pools"]:
        # 1) buy on DEX, sell on CEX
        if p.get("buy") and p["buy"]["amount_out"] > 0:
            base_h = p["buy"]["amount_out"] / 10 ** bd
            bid = vwap(book["bids"], base_h)
            if bid:
                proceeds = base_h * bid
                cex_fee = proceeds * taker
                gross = proceeds - lot_h
                gas_usd = gas_cost_usd(p["buy"]["gas"] + SINGLE_SWAP_OVERHEAD_GAS, costs)
                routes.append(_cex_route(p, "dex_to_cex", book, bid, gross, cex_fee, gas_usd,
                                         rebalance_usd, lot_h, p["buy"]["fee_ppm"],
                                         p["buy"]["gas"] + SINGLE_SWAP_OVERHEAD_GAS,
                                         base_amount=p["buy"]["amount_out"], expected_out=p["buy"]["amount_out"],
                                         lot_quote=pair["lot_quote"]))
        # 2) buy on CEX, sell on DEX
        if p.get("sell") and p["sell"]["amount_out"] > 0:
            base_h = p["sell"]["amount_in"] / 10 ** bd
            ask = vwap(book["asks"], base_h)
            if ask:
                cost = base_h * ask
                cex_fee = cost * taker
                proceeds = p["sell"]["amount_out"] / 10 ** qd
                gross = proceeds - cost
                gas_usd = gas_cost_usd(p["sell"]["gas"] + SINGLE_SWAP_OVERHEAD_GAS, costs)
                routes.append(_cex_route(p, "cex_to_dex", book, ask, gross, cex_fee, gas_usd,
                                         rebalance_usd, cost, p["sell"]["fee_ppm"],
                                         p["sell"]["gas"] + SINGLE_SWAP_OVERHEAD_GAS,
                                         base_amount=p["sell"]["amount_in"], expected_out=p["sell"]["amount_out"],
                                         lot_quote=int(cost * 10 ** qd)))
    routes.sort(key=lambda r: r["net_usd"], reverse=True)
    return routes


def _cex_route(p, direction, book, cex_px, gross, cex_fee, gas_usd, rebalance_usd, notional,
               fee_ppm, gas_units, base_amount, expected_out, lot_quote):
    cex_label = f"{book['exchange'].upper()} {book['symbol']}"
    dex = {"pool_id": p["pool_id"], "label": p["label"],
           "px": p["buy_px"] if direction == "dex_to_cex" else p["sell_px"]}
    cex = {"pool_id": f"cex:{book['exchange']}:{book['symbol']}", "label": cex_label, "px": cex_px}
    edge_bps = gross / notional * 1e4 if notional else 0.0
    impact = p.get("impact_bps") or 0
    return {
        "strategy": "cex_dex",
        "direction": direction,
        "buy": dex if direction == "dex_to_cex" else cex,
        "sell": cex if direction == "dex_to_cex" else dex,
        "edge_bps": edge_bps,
        "lp_fee_bps": fee_ppm / 100,
        "impact_bps": impact,
        "max_leg_impact_bps": impact,
        "gross_spread_bps": edge_bps + fee_ppm / 100 + impact,
        "gross_usd": gross,
        "gas_units": gas_units,
        "gas_usd": gas_usd,
        "cex_fee_usd": cex_fee,
        "rebalance_usd": rebalance_usd,
        "net_usd": gross - cex_fee - gas_usd - rebalance_usd,
        "expected_out": int(expected_out),
        "base_amount": int(base_amount),
        "lot_quote": lot_quote,
        "cex_px": cex_px,
    }


def classify(route: dict, settings: dict, fx_rate: float):
    """Return (decision, reason). decision: candidate / watch / skip."""
    min_net_usd = settings["min_net_profit_jpy"] / fx_rate
    if route["max_leg_impact_bps"] > settings["max_price_impact_bps"]:
        return "skip", f"流動性不足（価格インパクト {route['max_leg_impact_bps']:.0f}bps）"
    if route["gross_usd"] <= 0:
        if route["strategy"] == "cex_dex":
            return "skip", "価格差が手数料以下"
        return "skip", "価格差がDEX手数料以下"
    after = route["gross_usd"] - route["cex_fee_usd"] - route["rebalance_usd"]
    if route["strategy"] == "cex_dex" and after <= 0:
        return "skip", "CEX手数料・在庫コストを引くとマイナス"
    if route["net_usd"] <= 0:
        return "skip", "ガス代を引くとマイナス"
    if route["net_usd"] < min_net_usd:
        short = (min_net_usd - route["net_usd"]) * fx_rate
        return "watch", f"純利益が閾値未満（あと¥{short:,.0f}）"
    return "candidate", "実行条件を満たす"
