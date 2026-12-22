"""One scan cycle: market data → quotes → evaluation → risk → paper execution.

    phase 0  CEX books + USD/JPY                       (parallel HTTP)
    phase A  buy quotes on every pool  + gas / L1 fee   (1 RPC batch per chain)
    phase B  sell quotes on every pool                  (1 RPC batch per chain)
    eval     every A→B route per pair, CEX⇄DEX, costs, decision
    exec     paper execution of the best candidates (sequential re-quote)

The web demo calls this once per request (Vercel serverless function);
bot.py calls it in a loop for 24/7 operation. Same code path for both.
"""

import random
import statistics
import time
from concurrent.futures import ThreadPoolExecutor

from . import abi, market, paper, quotes, risk, rpc, strategy
from . import settings as settings_mod
from .registry import CHAINS, PAIRS, TOKENS, VENUES, pool_id, pool_label

ARB_GAS_INFO = "0x000000000000000000000000000000000000006C"
OP_GAS_ORACLE = "0x420000000000000000000000000000000000000F"
TYPICAL_TX_BYTES = 400
CEX_ASSETS = ["ETH", "BTC", "ARB", "AERO", "LINK", "GMX"]


# ------------------------------------------------------------------ helpers

def _gas_chunk(chain):
    if chain == "arbitrum":
        return [(ARB_GAS_INFO, abi.encode_call("getPricesInWei()"))]
    return [(OP_GAS_ORACLE, abi.encode_call("getL1FeeUpperBound(uint256)", TYPICAL_TX_BYTES))]


def _parse_l1_fee(chain, chunk):
    if not chunk["ok"]:
        return 0
    ok, rd = chunk["results"][0]
    if not ok or not rd:
        return 0
    if chain == "arbitrum":
        p = abi.decode(["uint256"] * 6, rd)
        return p[0] + p[1] * TYPICAL_TX_BYTES
    return abi.decode(["uint256"], rd)[0]


def _dex_eth_price(chain):
    """Fallback ETH/USD from the chain itself if every CEX is unreachable."""
    toks = TOKENS[chain]
    v = VENUES[chain]["uniswap_v3"]
    target, data = quotes.build_call(v, 500, toks["WETH"][0], toks["USDC"][0], 10 ** 18)
    res = rpc.batch_aggregate3(chain, [[(target, data)]])
    ok, rd = res["chunks"][0]["results"][0]
    parsed = quotes.parse_result("v3", 500, ok, rd)
    return parsed["amount_out"] / 1e6 if parsed else None


def _build_pairs(settings, prices, fx_rate):
    lot_usd = settings["lot_jpy"] / fx_rate
    pairs = []
    for chain in settings["chains"]:
        toks = TOKENS[chain]
        for spec in PAIRS[chain]:
            pools = [(v, t) for v, t in spec["pools"] if v in settings["venues"] and v in VENUES[chain]]
            if not pools:
                continue
            q_addr, q_dec, q_key = toks[spec["quote"]]
            b_addr, b_dec, b_key = toks[spec["base"]]
            quote_usd = 1.0 if q_key == "USD" else prices.get(q_key)
            if not quote_usd:
                continue
            pairs.append({
                "chain": chain,
                "pair": f"{spec['base']}/{spec['quote']}",
                "base": spec["base"], "quote": spec["quote"],
                "base_addr": b_addr, "quote_addr": q_addr,
                "base_dec": b_dec, "quote_dec": q_dec,
                "base_key": b_key,
                "cex": spec.get("cex"),
                "quote_usd": quote_usd,
                "lot_quote": int(lot_usd / quote_usd * 10 ** q_dec),
                "sell_amount": 0,
                "pools": [{
                    "pool_id": pool_id(chain, f"{spec['base']}/{spec['quote']}", v, t),
                    "venue": v, "tier": t,
                    "kind": VENUES[chain][v]["kind"],
                    "label": pool_label(v, t, VENUES[chain][v]["kind"]),
                    "buy": None, "sell": None,
                } for v, t in pools],
            })
    return pairs


def _phase_a(chain, pairs):
    chunks = []
    for pr in pairs:
        calls = []
        for p in pr["pools"]:
            calls.append(quotes.build_call(VENUES[chain][p["venue"]], p["tier"],
                                           pr["quote_addr"], pr["base_addr"], pr["lot_quote"]))
        chunks.append(calls)
    chunks.append(_gas_chunk(chain))
    res = rpc.batch_aggregate3(chain, chunks, extra=[("eth_gasPrice", [])])
    for pr, ch in zip(pairs, res["chunks"]):
        pr["block"] = ch["block"]
        pr["error"] = ch["error"]
        for p, (ok, rd) in zip(pr["pools"], ch["results"]):
            parsed = quotes.parse_result(p["kind"], p["tier"], ok, rd)
            if parsed and parsed["amount_out"] > 0:
                parsed["amount_in"] = pr["lot_quote"]
                p["buy"] = parsed
    gas_price = int(res["extra"][0], 16) if res["extra"][0] else 0
    return {
        "gas_price_wei": gas_price,
        "l1_fee_wei": _parse_l1_fee(chain, res["chunks"][-1]),
        "rpc_url": res["url"], "latency_ms": res["latency_ms"],
        "block": next((pr["block"] for pr in pairs if pr.get("block")), None),
    }


def _phase_b(chain, pairs):
    live = []
    chunks = []
    for pr in pairs:
        outs = [p["buy"]["amount_out"] for p in pr["pools"] if p["buy"]]
        if not outs:
            continue
        pr["sell_amount"] = int(statistics.median(outs))
        chunks.append([quotes.build_call(VENUES[chain][p["venue"]], p["tier"],
                                         pr["base_addr"], pr["quote_addr"], pr["sell_amount"])
                       for p in pr["pools"]])
        live.append(pr)
    if not chunks:
        return {"latency_ms": 0}
    res = rpc.batch_aggregate3(chain, chunks)
    for pr, ch in zip(live, res["chunks"]):
        for p, (ok, rd) in zip(pr["pools"], ch["results"]):
            parsed = quotes.parse_result(p["kind"], p["tier"], ok, rd)
            if parsed and parsed["amount_out"] > 0:
                parsed["amount_in"] = pr["sell_amount"]
                p["sell"] = parsed
    return {"latency_ms": res["latency_ms"], "rpc_url": res["url"]}


def _apply_shock(pairs, shock):
    for pr in pairs:
        for p in pr["pools"]:
            if p["pool_id"] == shock["pool_id"]:
                f = 1 + shock["bps"] / 1e4
                if p["buy"]:
                    p["buy"]["amount_out"] = int(p["buy"]["amount_out"] / f)
                if p["sell"]:
                    p["sell"]["amount_out"] = int(p["sell"]["amount_out"] * f)


def _public_route(r, fx_rate):
    keep = ("strategy", "direction", "buy", "sell", "edge_bps", "lp_fee_bps", "impact_bps",
            "gross_spread_bps", "gross_usd", "gas_usd", "cex_fee_usd", "rebalance_usd", "net_usd",
            "decision", "reason", "routes_evaluated", "simulated")
    out = {k: r[k] for k in keep if k in r}
    out["net_jpy"] = r["net_usd"] * fx_rate
    return out


# --------------------------------------------------------------------- scan

def run_scan(body: dict) -> dict:
    t0 = time.perf_counter()
    timings = {}
    body = body or {}
    s = settings_mod.normalize(body.get("settings"))
    state, alerts = risk.normalize_state(body.get("state"))
    alerts += risk.apply_command(state, body.get("command"))

    # ---- phase 0: CEX + FX
    with ThreadPoolExecutor(max_workers=2) as ex:
        f_fx = ex.submit(market.usdjpy)
        f_books = ex.submit(market.fetch_books, CEX_ASSETS)
        fx = f_fx.result()
        books, cex_errors = f_books.result()
    fx_rate = fx["rate"]
    prices = {a: b["mid"] for a, b in books.items()}
    for a in CEX_ASSETS:
        if a not in prices and market.cached_price(a):
            prices[a] = market.cached_price(a)
    if "ETH" not in prices:
        for chain in s["chains"]:
            try:
                p = _dex_eth_price(chain)
                if p:
                    prices["ETH"] = p
                    market.remember_price("ETH", p)
                    break
            except Exception:
                pass
    timings["market_ms"] = round((time.perf_counter() - t0) * 1000)
    if cex_errors:
        alerts.append({"ts": int(time.time() * 1000), "level": "warn",
                       "message": "CEX価格の取得に一部失敗: " + ", ".join(sorted(cex_errors))
                       + "（DEX間の監視は継続）"})
    if "ETH" not in prices:
        return {"ok": False, "error": "ETH価格を取得できませんでした（CEX・DEXとも応答なし）",
                "state": state, "alerts": alerts, "fx": fx,
                "health": {"rpc": rpc.health_snapshot(), "cex": market.status_snapshot()}}

    pairs = _build_pairs(s, prices, fx_rate)
    by_chain = {c: [p for p in pairs if p["chain"] == c] for c in s["chains"]}

    # ---- phase A / B per chain in parallel
    chain_info = {}

    def run_chain(chain):
        info = {"ok": True, "error": None}
        try:
            ta = time.perf_counter()
            info.update(_phase_a(chain, by_chain[chain]))
            info["phase_a_ms"] = round((time.perf_counter() - ta) * 1000)
            tb = time.perf_counter()
            pb = _phase_b(chain, by_chain[chain])
            info["phase_b_ms"] = round((time.perf_counter() - tb) * 1000)
        except Exception as exc:
            info.update(ok=False, error=str(exc)[:200])
        return chain, info

    t1 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=max(1, len(by_chain))) as ex:
        for chain, info in ex.map(run_chain, list(by_chain)):
            chain_info[chain] = info
    timings["quotes_ms"] = round((time.perf_counter() - t1) * 1000)
    for chain, info in chain_info.items():
        if not info["ok"]:
            alerts.append({"ts": int(time.time() * 1000), "level": "warn",
                           "message": f"{CHAINS[chain]['label']}: 全RPCで見積もりに失敗（このスキャンはスキップ）"})

    # ---- scenario mode: inject a synthetic price shock (clearly flagged)
    shock = None
    if s["mode"] == "scenario":
        ok_pairs = [p for p in pairs if chain_info.get(p["chain"], {}).get("ok")]
        shock = paper.make_shock(ok_pairs)
        if shock:
            _apply_shock(pairs, shock)

    # ---- evaluation
    t2 = time.perf_counter()
    eth_usd = prices["ETH"]
    candidates, pair_out, routes_total = [], [], 0
    for pr in pairs:
        info = chain_info.get(pr["chain"], {})
        if not info.get("ok"):
            continue
        costs = {"gas_price_wei": info.get("gas_price_wei", 0), "l1_fee_wei": info.get("l1_fee_wei", 0),
                 "eth_usd": eth_usd}
        pr["costs"] = costs
        for p in pr["pools"]:
            p["buy_px"], p["sell_px"], p["impact_bps"] = strategy.pool_prices(p, pr)
        valid = [p for p in pr["pools"] if p["buy_px"] or p["sell_px"]]
        mids = [(p["buy_px"] + p["sell_px"]) / 2 for p in valid if p["buy_px"] and p["sell_px"]]
        mid = statistics.median(mids) if mids else None
        if mid and pr["base_key"] not in (None, "USD") and pr["base_key"] not in prices:
            prices[pr["base_key"]] = mid * pr["quote_usd"]
        if pr["base"] == "cbETH" and mid:
            prices["cbETH"] = mid * pr["quote_usd"]

        sim = shock is not None and shock["pair"] == pr["pair"] and shock["chain"] == pr["chain"]
        best = []
        if s["strategies"]["dex_dex"] and len(valid) >= 2:
            routes = strategy.evaluate_dex_dex(pr, costs, s)
            routes_total += len(routes)
            if routes:
                r = routes[0]
                r["routes_evaluated"] = len(routes)
                best.append(r)
        if s["strategies"]["cex_dex"] and pr["cex"] in books:
            routes = strategy.evaluate_cex_dex(pr, books[pr["cex"]], costs, s)
            routes_total += len(routes)
            if routes:
                r = routes[0]
                r["routes_evaluated"] = len(routes)
                best.append(r)
        for r in best:
            r["simulated"] = sim
            r["decision"], r["reason"] = strategy.classify(r, s, fx_rate)
            if r["decision"] == "candidate":
                candidates.append((r, pr))
        pr["_best"] = best
        pr["_mid"] = mid
    detected_at = time.perf_counter()
    timings["eval_ms"] = round((detected_at - t2) * 1000)

    # ---- risk gate + concurrency
    allowed, why = risk.can_execute(state, s, fx_rate)
    candidates.sort(key=lambda x: x[0]["net_usd"], reverse=True)
    to_run, used_pairs = [], set()
    for r, pr in candidates:
        key = (pr["chain"], pr["pair"])
        if not allowed:
            r["decision"], r["reason"] = "skip", why
        elif len(to_run) >= s["max_executions_per_scan"] or key in used_pairs:
            r["decision"], r["reason"] = "watch", "同時実行上限（より利益の大きい機会を優先）"
        else:
            r["decision"], r["reason"] = "execute", "ペーパー実行"
            to_run.append((r, pr))
            used_pairs.add(key)

    # ---- paper execution
    t3 = time.perf_counter()
    executions = []
    if to_run:
        if shock:
            shock["persist"] = min(1.0, random.uniform(0.2, 1.3))

        def run_one(item):
            r, pr = item
            sh = shock if r.get("simulated") else None
            try:
                if r["strategy"] == "dex_dex":
                    return paper.execute_dex_dex(r, pr, pr["costs"], s, sh, detected_at)
                return paper.execute_cex_dex(r, pr, pr["costs"], s, sh, detected_at)
            except Exception as exc:
                return {"error": str(exc)[:200], "pair": pr["pair"], "chain": pr["chain"]}

        with ThreadPoolExecutor(max_workers=len(to_run)) as ex:
            for t in ex.map(run_one, to_run):
                if "error" in t:
                    alerts.append({"ts": int(time.time() * 1000), "level": "warn",
                                   "message": f"ペーパー実行エラー {t['pair']}: {t['error']}"})
                    continue
                t["net_jpy"] = t["net_usd"] * fx_rate
                executions.append(t)
                alerts += risk.record_trade(state, t, s, fx_rate)
    timings["exec_ms"] = round((time.perf_counter() - t3) * 1000)

    # ---- response
    out_pairs = []
    for pr in pairs:
        if "_best" not in pr:
            continue
        out_pairs.append({
            "chain": pr["chain"], "pair": pr["pair"], "block": pr.get("block"),
            "mid": pr["_mid"], "quote": pr["quote"], "quote_usd": pr["quote_usd"],
            "lot_usd": pr["lot_quote"] / 10 ** pr["quote_dec"] * pr["quote_usd"],
            "pools": [{
                "pool_id": p["pool_id"], "label": p["label"], "venue": p["venue"],
                "buy_px": p["buy_px"], "sell_px": p["sell_px"], "impact_bps": p["impact_bps"],
                "fee_bps": ((p["buy"] or p["sell"])["fee_ppm"] / 100) if (p["buy"] or p["sell"]) else None,
                "gas": (p["buy"] or p["sell"] or {}).get("gas"),
            } for p in pr["pools"]],
            "routes": [_public_route(r, fx_rate) for r in pr["_best"]],
            "simulated": shock is not None and shock["pair"] == pr["pair"] and shock["chain"] == pr["chain"],
        })

    chains_out = {}
    for chain, info in chain_info.items():
        chains_out[chain] = {
            "label": CHAINS[chain]["label"], "ok": info["ok"], "error": info.get("error"),
            "block": info.get("block"),
            "gas_gwei": info.get("gas_price_wei", 0) / 1e9,
            "l1_fee_usd": info.get("l1_fee_wei", 0) / 1e18 * eth_usd,
            "rpc_host": (info.get("rpc_url") or "").split("/")[2] if info.get("rpc_url") else None,
            "latency_ms": info.get("latency_ms"),
            "phase_a_ms": info.get("phase_a_ms"), "phase_b_ms": info.get("phase_b_ms"),
        }

    timings["total_ms"] = round((time.perf_counter() - t0) * 1000)
    return {
        "ok": True,
        "ts": int(time.time() * 1000),
        "mode": s["mode"],
        "timings": timings,
        "fx": fx,
        "prices": prices,
        "chains": chains_out,
        "pairs": out_pairs,
        "executions": executions,
        "scenario": shock,
        "state": state,
        "alerts": alerts,
        "stats": {
            "pairs": len(out_pairs),
            "pools": sum(len(p["pools"]) for p in out_pairs),
            "quotes": sum(1 for pr in pairs for p in pr["pools"] for k in ("buy", "sell") if p[k]),
            "routes": routes_total,
        },
        "health": {"rpc": rpc.health_snapshot(), "cex": market.status_snapshot()},
        "settings": s,
    }
