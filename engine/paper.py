"""Paper execution: what would have happened if the transaction had been sent.

No funds move. Instead of trusting the detection quote, the executor
re-quotes both legs on-chain *sequentially* (buy on A, then sell exactly
the received amount on B), a few hundred milliseconds after detection,
exactly as the real atomic transaction would see the pools. The trade is
then settled with the same guards the on-chain contract enforces:

  * min-out guard  : out < expected × (1 − max_slippage)  → revert
  * profit guard   : out ≤ borrowed amount                 → revert
  * a revert costs the full gas (conservative)
"""

import random
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from . import market, quotes, rpc
from .registry import TOKENS, VENUES
from .strategy import gas_cost_usd


def _requote(chain, pool, token_in, token_out, amount_in, shock, side):
    vcfg = VENUES[chain][pool["venue"]]
    target, data = quotes.build_call(vcfg, pool["tier"], token_in, token_out, amount_in)
    res = rpc.batch_aggregate3(chain, [[(target, data)]])
    ch = res["chunks"][0]
    ok, rd = ch["results"][0]
    parsed = quotes.parse_result(vcfg["kind"], pool["tier"], ok, rd)
    if parsed and shock and shock["pool_id"] == pool["pool_id"]:
        f = 1 + shock["bps"] / 1e4 * shock["persist"]
        parsed["amount_out"] = int(parsed["amount_out"] / f) if side == "buy" else int(parsed["amount_out"] * f)
    return parsed, ch["block"]


def _pool(pair, pool_id):
    return next(p for p in pair["pools"] if p["pool_id"] == pool_id)


def _base_trade(route, pair, chain, simulated):
    return {
        "id": uuid.uuid4().hex[:12],
        "ts": int(time.time() * 1000),
        "chain": chain,
        "pair": pair["pair"],
        "strategy": route["strategy"],
        "route": f"{route['buy']['label']} → {route['sell']['label']}",
        "lot_usd": pair["lot_quote"] / 10 ** pair["quote_dec"] * pair["quote_usd"],
        "expected_net_usd": route["net_usd"],
        "simulated": simulated,
    }


def execute_dex_dex(route, pair, costs, settings, shock, detected_at):
    chain = pair["chain"]
    toks = TOKENS[chain]
    base_addr, quote_addr = toks[pair["base"]][0], toks[pair["quote"]][0]
    a, b = _pool(pair, route["buy"]["pool_id"]), _pool(pair, route["sell"]["pool_id"])
    trade = _base_trade(route, pair, chain, shock is not None)

    buy, blk = _requote(chain, a, quote_addr, base_addr, route["lot_quote"], shock, "buy")
    sell = None
    if buy and buy["amount_out"] > 0:
        sell, blk = _requote(chain, b, base_addr, quote_addr, buy["amount_out"], shock, "sell")
    latency_ms = round((time.perf_counter() - detected_at) * 1000)

    gas_usd = gas_cost_usd(route["gas_units"], costs)
    qd, q_usd = pair["quote_dec"], pair["quote_usd"]
    lot = route["lot_quote"]
    expected = route["expected_out"]
    realized = sell["amount_out"] if sell else 0
    min_out = int(expected * (1 - settings["max_slippage_bps"] / 1e4))
    slip_bps = (expected - realized) / expected * 1e4 if expected else 0.0

    trade.update({
        "block": blk,
        "latency_ms": latency_ms,
        "expected_out_usd": expected / 10 ** qd * q_usd,
        "realized_out_usd": realized / 10 ** qd * q_usd,
        "slippage_bps": slip_bps,
        "gas_usd": gas_usd,
        "cex_fee_usd": 0.0,
    })
    if not sell:
        trade.update(status="revert", reason="再見積もりに失敗（プール状態の変化）",
                     gross_usd=0.0, net_usd=-gas_usd)
    elif realized < min_out:
        trade.update(status="revert",
                     reason=f"最低受取額を下回った（{slip_bps:.1f}bps 不利に変動）",
                     gross_usd=0.0, net_usd=-gas_usd)
    elif realized <= lot:
        trade.update(status="revert", reason="利益ガードで取消（往復で損失になる状態）",
                     gross_usd=0.0, net_usd=-gas_usd)
    else:
        gross = (realized - lot) / 10 ** qd * q_usd
        trade.update(status="success", reason="アトミック実行で両レッグ約定",
                     gross_usd=gross, net_usd=gross - gas_usd)
    return trade


def execute_cex_dex(route, pair, costs, settings, shock, detected_at):
    """DEX leg first (on-chain, with min-out guard), CEX leg after confirmation."""
    chain = pair["chain"]
    toks = TOKENS[chain]
    base_addr, quote_addr = toks[pair["base"]][0], toks[pair["quote"]][0]
    bd, qd = pair["base_dec"], pair["quote_dec"]
    dex_pool_id = route["buy"]["pool_id"] if route["direction"] == "dex_to_cex" else route["sell"]["pool_id"]
    pool = _pool(pair, dex_pool_id)
    trade = _base_trade(route, pair, chain, shock is not None)
    taker = settings["cex_taker_fee_bps"] / 1e4

    with ThreadPoolExecutor(max_workers=2) as ex:
        if route["direction"] == "dex_to_cex":
            f_dex = ex.submit(_requote, chain, pool, quote_addr, base_addr, route["lot_quote"], shock, "buy")
        else:
            f_dex = ex.submit(_requote, chain, pool, base_addr, quote_addr, route["base_amount"], shock, "sell")
        f_book = ex.submit(market.fetch_book, pair["cex"])
        dex, blk = f_dex.result()
        try:
            book = f_book.result()
        except Exception:
            book = None
    latency_ms = round((time.perf_counter() - detected_at) * 1000)
    gas_usd = gas_cost_usd(route["gas_units"], costs)
    expected = route["expected_out"]
    realized = dex["amount_out"] if dex else 0
    min_out = int(expected * (1 - settings["max_slippage_bps"] / 1e4))
    slip_bps = (expected - realized) / expected * 1e4 if expected else 0.0
    trade.update({"block": blk, "latency_ms": latency_ms, "slippage_bps": slip_bps, "gas_usd": gas_usd})

    lot_h = pair["lot_quote"] / 10 ** qd
    rebalance = lot_h * settings["cex_rebalance_bps"] / 1e4
    if not dex or realized < min_out or not book:
        why = "CEX板の取得に失敗" if dex and realized >= min_out else f"DEXレッグが最低受取額を下回った（{slip_bps:.1f}bps）"
        trade.update(status="revert", reason=why + "：CEX注文は送信せず", gross_usd=0.0,
                     net_usd=-gas_usd, cex_fee_usd=0.0,
                     expected_out_usd=0.0, realized_out_usd=0.0)
        return trade

    if route["direction"] == "dex_to_cex":
        base_h = realized / 10 ** bd
        px = market.vwap(book["bids"], base_h) or book["bids"][0][0]
        proceeds = base_h * px
        cex_fee = proceeds * taker
        gross = proceeds - route["lot_quote"] / 10 ** qd
    else:
        base_h = route["base_amount"] / 10 ** bd
        px = market.vwap(book["asks"], base_h) or book["asks"][0][0]
        cost = base_h * px
        cex_fee = cost * taker
        gross = realized / 10 ** qd - cost
    net = gross - cex_fee - gas_usd - rebalance
    trade.update({
        "expected_out_usd": route["net_usd"] + gas_usd + route["cex_fee_usd"] + route["rebalance_usd"],
        "realized_out_usd": gross,
        "gross_usd": gross,
        "cex_fee_usd": cex_fee,
        "net_usd": net,
        "status": "success" if net >= 0 else "loss",
        "reason": "DEX約定後にCEXで反対売買" if net >= 0 else "CEX側の価格が動き損失（非アトミックのリスク）",
    })
    return trade


def make_shock(pairs, rng=random):
    """Scenario mode: displace one random pool's price, as a large swap would."""
    candidates = [(pr, p) for pr in pairs for p in pr["pools"] if len(pr["pools"]) >= 2]
    if not candidates or rng.random() > 0.6:
        return None
    pr, p = rng.choice(candidates)
    bps = rng.uniform(15, 120) * rng.choice((1, -1))
    return {"chain": pr["chain"], "pair": pr["pair"], "pool_id": p["pool_id"], "label": p["label"],
            "bps": bps, "persist": 1.0}
