"""JSON-RPC client with automatic failover and per-endpoint health tracking.

* Endpoints are tried in order of health (recent errors / latency).
* Transport problems (timeouts, HTTP 429/5xx, rate-limit errors) put the
  endpoint on a short cool-down and the next one is used, so a single RPC
  outage never stops the bot ("RPC自動切替").
* Call-level errors (revert, out of gas) are a property of the call, not of
  the endpoint, and are returned to the caller without failing over.
* Multicall3.aggregate3 packs many quotes into one eth_call so that all
  quotes for a pair are evaluated against the same block, and several
  aggregate3 chunks are sent as one JSON-RPC batch (one HTTP round trip).
"""

import json
import os
import threading
import time
import urllib.error
import urllib.request

from . import abi

MULTICALL3 = "0xcA11bde05977b3631167028862bE2a173976CA11"

DEFAULT_ENDPOINTS = {
    "arbitrum": [
        "https://arb1.arbitrum.io/rpc",
        "https://arbitrum-one-rpc.publicnode.com",
        "https://1rpc.io/arb",
        "https://arbitrum.drpc.org",
    ],
    "base": [
        "https://mainnet.base.org",
        "https://base-rpc.publicnode.com",
        "https://1rpc.io/base",
        "https://base.drpc.org",
    ],
}

COOLDOWN_SEC = 30
TIMEOUT_SEC = 6
_TRANSPORT_HINTS = ("rate", "limit", "too many", "capacity", "timeout", "unavailable", "batch")


class RpcError(Exception):
    pass


class _Health:
    def __init__(self):
        self.ok = 0
        self.err = 0
        self.last_latency_ms = None
        self.last_error = None
        self.last_used = 0.0
        self.cooldown_until = 0.0

    def score(self):
        lat = self.last_latency_ms if self.last_latency_ms is not None else 400
        return (1 if time.time() < self.cooldown_until else 0, self.err * 250 + lat)


_health = {}
_lock = threading.Lock()


def endpoints_for(chain: str):
    env = os.environ.get(f"{chain.upper()}_RPC_URLS")
    urls = [u.strip() for u in env.split(",") if u.strip()] if env else []
    return urls + [u for u in DEFAULT_ENDPOINTS[chain] if u not in urls]


def _h(url):
    with _lock:
        if url not in _health:
            _health[url] = _Health()
        return _health[url]


def _post(url: str, payload):
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        url, data=body,
        headers={"Content-Type": "application/json", "User-Agent": "arbiscope-prototype/1.0"},
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT_SEC) as r:
        return json.loads(r.read())


def _is_transport_error(err_obj) -> bool:
    msg = str(err_obj.get("message", "")).lower() if isinstance(err_obj, dict) else str(err_obj).lower()
    code = err_obj.get("code") if isinstance(err_obj, dict) else None
    if code in (-32005, -32029, 429):
        return True
    if any(k in msg for k in ("revert", "gas", "execution", "invalid opcode")):
        return False
    return any(h in msg for h in _TRANSPORT_HINTS)


def request(chain: str, payload):
    """Send a JSON-RPC payload (single or batch) with failover.

    Returns (response, url, latency_ms). The response may still contain
    call-level "error" objects, which the caller must handle.
    """
    urls = sorted(endpoints_for(chain), key=lambda u: _h(u).score())
    last_exc = None
    for url in urls:
        h = _h(url)
        t0 = time.perf_counter()
        try:
            res = _post(url, payload)
            items = res if isinstance(res, list) else [res]
            if isinstance(payload, list) and (not isinstance(res, list) or len(res) != len(payload)):
                raise RpcError("batch not supported / truncated")
            for it in items:
                if it.get("error") and _is_transport_error(it["error"]):
                    raise RpcError(it["error"].get("message", "rpc error"))
            h.ok += 1
            h.err = max(0, h.err - 1)
            h.last_latency_ms = round((time.perf_counter() - t0) * 1000)
            h.last_used = time.time()
            return res, url, h.last_latency_ms
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, RpcError) as exc:
            h.err += 1
            h.last_error = f"{type(exc).__name__}: {exc}"[:160]
            h.cooldown_until = time.time() + COOLDOWN_SEC
            last_exc = exc
    raise RpcError(f"all endpoints failed for {chain}: {last_exc}")


def eth_call(chain: str, to: str, data: bytes, block="latest"):
    res, url, ms = request(chain, {
        "jsonrpc": "2.0", "id": 1, "method": "eth_call",
        "params": [{"to": to, "data": "0x" + data.hex()}, block],
    })
    if res.get("error"):
        raise RpcError(res["error"].get("message"))
    return bytes.fromhex(res["result"][2:]), url, ms


def _aggregate3_calldata(calls) -> bytes:
    full = [(MULTICALL3, abi.encode_call("getBlockNumber()"))] + list(calls)
    return abi.encode_call("aggregate3((address,bool,bytes)[])", [(t, True, cd) for t, cd in full])


def batch_aggregate3(chain: str, chunks, extra=None):
    """Run several aggregate3 chunks (+ optional extra RPC calls) in one HTTP batch.

    chunks: list of lists of (target, calldata)
    extra:  list of (method, params) e.g. [("eth_gasPrice", [])]
    Returns dict:
      chunks: list of {"ok": bool, "results": [(success, bytes)], "block": int, "error": str}
      extra:  list of raw "result" values (or None)
      url, latency_ms
    """
    extra = extra or []
    payload = []
    for i, calls in enumerate(chunks):
        payload.append({
            "jsonrpc": "2.0", "id": i, "method": "eth_call",
            "params": [{"to": MULTICALL3, "data": "0x" + _aggregate3_calldata(calls).hex()}, "latest"],
        })
    for j, (method, params) in enumerate(extra):
        payload.append({"jsonrpc": "2.0", "id": len(chunks) + j, "method": method, "params": params})

    res, url, ms = request(chain, payload)
    by_id = {it.get("id"): it for it in res}
    out_chunks = []
    for i, calls in enumerate(chunks):
        it = by_id.get(i, {})
        if it.get("error") or "result" not in it:
            err = (it.get("error") or {}).get("message", "no result")
            out_chunks.append({"ok": False, "results": [(False, b"")] * len(calls), "block": None, "error": err})
            continue
        (results,) = abi.decode(["(bool,bytes)[]"], bytes.fromhex(it["result"][2:]))
        block = abi.decode(["uint256"], results[0][1])[0] if results[0][0] else None
        out_chunks.append({"ok": True, "results": [(ok, rd) for ok, rd in results[1:]], "block": block, "error": None})
    out_extra = []
    for j in range(len(extra)):
        it = by_id.get(len(chunks) + j, {})
        out_extra.append(it.get("result"))
    return {"chunks": out_chunks, "extra": out_extra, "url": url, "latency_ms": ms}


def health_snapshot():
    out = []
    now = time.time()
    with _lock:
        items = list(_health.items())
    for url, h in items:
        chain = next((c for c, us in DEFAULT_ENDPOINTS.items() if url in us), "custom")
        out.append({
            "chain": chain,
            "url": url,
            "host": url.split("/")[2],
            "ok": h.ok,
            "errors": h.err,
            "latency_ms": h.last_latency_ms,
            "cooling_down": now < h.cooldown_until,
            "last_error": h.last_error,
            "last_used": h.last_used,
        })
    return sorted(out, key=lambda r: (r["chain"], -r["last_used"]))
