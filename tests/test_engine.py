"""Offline unit tests (no network):  py -m unittest discover -s tests -v"""

import os
import random
import sys
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine import abi, paper, risk, strategy  # noqa: E402
from engine.keccak import keccak256, selector  # noqa: E402
from engine.market import vwap  # noqa: E402
from engine.settings import DEFAULTS, normalize  # noqa: E402


class TestKeccakAbi(unittest.TestCase):
    def test_keccak_vectors(self):
        self.assertEqual(keccak256(b"").hex(),
                         "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470")
        self.assertEqual(selector("transfer(address,uint256)").hex(), "a9059cbb")
        self.assertEqual(selector("aggregate3((address,bool,bytes)[])").hex(), "82ad56cb")
        self.assertEqual(
            selector("quoteExactInputSingle((address,address,uint256,uint24,uint160))").hex(), "c6a5026a")

    def test_roundtrip_nested(self):
        types = ["uint256", "address[]", "(address,bool,bytes)[]", "int24", "string"]
        vals = [7, ["0x" + "11" * 20], [("0x" + "22" * 20, True, b"\xab" * 40)], -200, "あいう"]
        dec = abi.decode(types, abi.encode(types, vals))
        self.assertEqual(dec[0], 7)
        self.assertEqual(dec[1], ["0x" + "11" * 20])
        self.assertEqual(dec[2][0][2], b"\xab" * 40)
        self.assertEqual(dec[3], -200)
        self.assertEqual(dec[4], "あいう")

    def test_v2_calldata_layout(self):
        data = abi.encode_call("getAmountsOut(uint256,address[])", 1000, ["0x" + "aa" * 20, "0x" + "bb" * 20])
        self.assertEqual(data[:4].hex(), "d06ca61f")
        self.assertEqual(len(data), 4 + 32 * 5)  # amount, offset, length, 2 addresses


def _pair(pools, lot=1_000 * 10 ** 6, sell_amount=10 ** 18):
    return {"chain": "arbitrum", "pair": "WETH/USDC", "base": "WETH", "quote": "USDC",
            "base_dec": 18, "quote_dec": 6, "quote_usd": 1.0, "lot_quote": lot,
            "sell_amount": sell_amount, "cex": "ETH", "pools": pools}


def _pool(pid, buy_out, sell_out, fee=500, gas=100_000, lot=1_000 * 10 ** 6, sell_in=10 ** 18):
    p = {"pool_id": pid, "label": pid, "buy": {"amount_in": lot, "amount_out": buy_out, "gas": gas, "fee_ppm": fee},
         "sell": {"amount_in": sell_in, "amount_out": sell_out, "gas": gas, "fee_ppm": fee}}
    return p


COSTS = {"gas_price_wei": 10 ** 7, "l1_fee_wei": 0, "eth_usd": 1000.0}


class TestStrategy(unittest.TestCase):
    def setUp(self):
        self.s = normalize({"use_flashloan": False})

    def _prep(self, pair):
        for p in pair["pools"]:
            p["buy_px"], p["sell_px"], p["impact_bps"] = strategy.pool_prices(p, pair)
        return pair

    def test_profitable_route_math(self):
        # Pool A sells 1 WETH for 1000 USDC; pool B buys 1 WETH for 1010 USDC.
        a = _pool("A", buy_out=10 ** 18, sell_out=995 * 10 ** 6)
        b = _pool("B", buy_out=99 * 10 ** 16, sell_out=1010 * 10 ** 6)
        pair = self._prep(_pair([a, b]))
        best = strategy.evaluate_dex_dex(pair, COSTS, self.s)[0]
        self.assertEqual(best["buy"]["pool_id"], "A")
        self.assertEqual(best["sell"]["pool_id"], "B")
        self.assertAlmostEqual(best["gross_usd"], 10.0, places=6)
        gas_units = 100_000 * 2 + strategy.TX_OVERHEAD_GAS
        self.assertAlmostEqual(best["gas_usd"], gas_units * 10 ** 7 / 1e18 * 1000, places=9)
        self.assertAlmostEqual(best["net_usd"], 10.0 - best["gas_usd"], places=9)
        self.assertAlmostEqual(best["edge_bps"], 100.0, places=6)

    def test_flashloan_adds_gas(self):
        a = _pool("A", buy_out=10 ** 18, sell_out=995 * 10 ** 6)
        b = _pool("B", buy_out=99 * 10 ** 16, sell_out=1010 * 10 ** 6)
        pair = self._prep(_pair([a, b]))
        s2 = normalize({"use_flashloan": True})
        r1 = strategy.evaluate_dex_dex(pair, COSTS, self.s)[0]
        r2 = strategy.evaluate_dex_dex(pair, COSTS, s2)[0]
        self.assertEqual(r2["gas_units"] - r1["gas_units"], strategy.FLASHLOAN_OVERHEAD_GAS)

    def test_classify_reasons(self):
        fx = 150.0
        base = {"strategy": "dex_dex", "max_leg_impact_bps": 1, "cex_fee_usd": 0, "rebalance_usd": 0}
        self.assertEqual(strategy.classify(dict(base, gross_usd=-1, net_usd=-1.1), self.s, fx)[0], "skip")
        self.assertIn("ガス", strategy.classify(dict(base, gross_usd=0.01, net_usd=-0.01), self.s, fx)[1])
        self.assertEqual(strategy.classify(dict(base, gross_usd=0.1, net_usd=0.09), self.s, fx)[0], "watch")
        self.assertEqual(strategy.classify(dict(base, gross_usd=5, net_usd=4.9), self.s, fx)[0], "candidate")
        thin = dict(base, max_leg_impact_bps=999, gross_usd=5, net_usd=4.9)
        self.assertIn("流動性不足", strategy.classify(thin, self.s, fx)[1])

    def test_cex_dex_both_directions(self):
        p = _pool("A", buy_out=10 ** 18, sell_out=1005 * 10 ** 6)  # DEX: buy @1000, sell @1005
        pair = self._prep(_pair([p]))
        book = {"exchange": "binance", "symbol": "ETHUSDC", "usdc_quoted": True,
                "bids": [(1020.0, 5.0)], "asks": [(990.0, 5.0)]}
        routes = strategy.evaluate_cex_dex(pair, book, COSTS, normalize({"cex_taker_fee_bps": 10,
                                                                        "cex_rebalance_bps": 0}))
        dirs = {r["direction"]: r for r in routes}
        self.assertAlmostEqual(dirs["dex_to_cex"]["gross_usd"], 20.0, places=6)
        self.assertAlmostEqual(dirs["dex_to_cex"]["cex_fee_usd"], 1.02, places=6)
        self.assertAlmostEqual(dirs["cex_to_dex"]["gross_usd"], 15.0, places=6)


class TestRisk(unittest.TestCase):
    def setUp(self):
        self.s = normalize({"daily_loss_limit_jpy": 1500, "max_consecutive_reverts": 3})
        self.st = risk.fresh_state()

    def test_daily_loss_stop(self):
        alerts = risk.record_trade(self.st, {"status": "success", "net_usd": -11.0}, self.s, 150.0)
        self.assertTrue(self.st["halted"])
        self.assertEqual(self.st["halt_kind"], "daily_loss")
        self.assertEqual(alerts[0]["level"], "critical")
        self.assertFalse(risk.can_execute(self.st, self.s, 150.0)[0])

    def test_consecutive_reverts_and_resume(self):
        for _ in range(3):
            risk.record_trade(self.st, {"status": "revert", "net_usd": -0.01}, self.s, 150.0)
        self.assertTrue(self.st["halted"])
        self.assertEqual(self.st["halt_kind"], "reverts")
        risk.apply_command(self.st, "resume")
        self.assertFalse(self.st["halted"])
        self.assertEqual(self.st["consecutive_reverts"], 0)

    def test_success_resets_revert_streak(self):
        risk.record_trade(self.st, {"status": "revert", "net_usd": -0.01}, self.s, 150.0)
        risk.record_trade(self.st, {"status": "success", "net_usd": 1.0}, self.s, 150.0)
        self.assertEqual(self.st["consecutive_reverts"], 0)
        self.assertEqual(self.st["wins_today"], 1)

    def test_day_rollover_clears_daily_stop_only(self):
        old = (datetime.now(risk.JST) - timedelta(days=1)).strftime("%Y-%m-%d")
        st = dict(self.st, day=old, daily_pnl_usd=-50.0, halted=True, halt_kind="daily_loss", halt_reason="x")
        new, alerts = risk.normalize_state(st)
        self.assertFalse(new["halted"])
        self.assertEqual(new["daily_pnl_usd"], 0.0)
        manual = dict(self.st, day=old, halted=True, halt_kind="manual", halt_reason="x")
        new2, _ = risk.normalize_state(manual)
        self.assertTrue(new2["halted"])


class TestMisc(unittest.TestCase):
    def test_vwap(self):
        levels = [(100.0, 1.0), (101.0, 1.0), (102.0, 10.0)]
        self.assertAlmostEqual(vwap(levels, 2.0), 100.5)
        self.assertIsNone(vwap([(100.0, 1.0)], 2.0))

    def test_settings_clamp(self):
        s = normalize({"lot_jpy": -5, "max_slippage_bps": 99999, "chains": ["base", "solana"], "mode": "x"})
        self.assertEqual(s["lot_jpy"], 1_000)
        self.assertEqual(s["max_slippage_bps"], 500)
        self.assertEqual(s["chains"], ["base"])
        self.assertEqual(s["mode"], DEFAULTS["mode"])

    def test_shock_is_deterministic_with_seed(self):
        pairs = [{"chain": "base", "pair": "X/Y", "pools": [{"pool_id": "p1", "label": "p1"},
                                                            {"pool_id": "p2", "label": "p2"}]}]
        s1 = paper.make_shock(pairs, random.Random(1))
        s2 = paper.make_shock(pairs, random.Random(1))
        self.assertEqual(s1, s2)


if __name__ == "__main__":
    unittest.main()
