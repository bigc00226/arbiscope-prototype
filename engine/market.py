"""Off-chain market data: CEX order books (Binance / OKX) and USD/JPY.

The CEX is used (1) as a USD reference price for sizing and P&L, and
(2) as the second venue of the CEX⇄DEX strategy. The DEX⇄DEX strategy
does not depend on it: if every CEX is unreachable, DEX⇄DEX keeps running.
"""

import json
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .registry import CEX_MARKETS

TIMEOUT_SEC = 4
_cache = {"fx": None, "prices": {}}
_status = {}
_lock = threading.Lock()


def _get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "arbiscope-prototype/1.0"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_SEC) as r:
        return json.loads(r.read())


def _set_status(source: str, ok: bool, ms=None, error=None):
    with _lock:
        s = _status.setdefault(source, {"source": source, "ok": 0, "errors": 0})
        if ok:
            s["ok"] += 1
            s["latency_ms"] = ms
            s["last_error"] = None
        else:
            s["errors"] += 1
            s["last_error"] = str(error)[:160]
        s["healthy"] = ok
        s["last_used"] = time.time()


def _fetch_book(exchange: str, symbol: str):
    t0 = time.perf_counter()
    if exchange == "binance":
        d = _get_json(f"https://api.binance.com/api/v3/depth?symbol={symbol}&limit=50")
        bids = [(float(p), float(q)) for p, q in d["bids"]]
        asks = [(float(p), float(q)) for p, q in d["asks"]]
    elif exchange == "okx":
        d = _get_json(f"https://www.okx.com/api/v5/market/books?instId={symbol}&sz=50")
        if d.get("code") != "0" or not d.get("data"):
            raise ValueError(d.get("msg") or "okx: empty book")
        bk = d["data"][0]
        bids = [(float(r[0]), float(r[1])) for r in bk["bids"]]
        asks = [(float(r[0]), float(r[1])) for r in bk["asks"]]
    else:
        raise ValueError(exchange)
    if not bids or not asks:
        raise ValueError("empty book")
    ms = round((time.perf_counter() - t0) * 1000)
    return {"exchange": exchange, "symbol": symbol, "bids": bids, "asks": asks,
            "mid": (bids[0][0] + asks[0][0]) / 2, "latency_ms": ms, "ts": time.time()}


def fetch_book(asset: str):
    """Order book for asset (vs USDC/USDT), trying each configured exchange in order."""
    last = None
    for exchange, symbol in CEX_MARKETS.get(asset, []):
        try:
            book = _fetch_book(exchange, symbol)
            _set_status(exchange, True, book["latency_ms"])
            book["asset"] = asset
            book["usdc_quoted"] = symbol.endswith("USDC")
            return book
        except Exception as exc:
            _set_status(exchange, False, error=exc)
            last = exc
    raise RuntimeError(f"no CEX book for {asset}: {last}")


def fetch_books(assets):
    books, errors = {}, {}
    assets = list(dict.fromkeys(a for a in assets if a))
    with ThreadPoolExecutor(max_workers=max(1, len(assets))) as ex:
        futs = {a: ex.submit(fetch_book, a) for a in assets}
        for a, f in futs.items():
            try:
                books[a] = f.result()
                with _lock:
                    _cache["prices"][a] = (books[a]["mid"], time.time())
            except Exception as exc:
                errors[a] = str(exc)[:160]
    return books, errors


def cached_price(asset: str, max_age=600):
    with _lock:
        v = _cache["prices"].get(asset)
    if v and time.time() - v[1] < max_age:
        return v[0]
    return None


def remember_price(asset: str, price: float):
    with _lock:
        _cache["prices"][asset] = (price, time.time())


def vwap(levels, base_qty: float):
    """Average fill price for base_qty against levels [(price, qty)]. None if too deep."""
    remaining, cost = base_qty, 0.0
    for price, qty in levels:
        take = min(remaining, qty)
        cost += take * price
        remaining -= take
        if remaining <= 1e-12:
            return cost / base_qty
    return None


def usdjpy():
    """USD/JPY with a 1-hour cache and two independent sources."""
    with _lock:
        c = _cache["fx"]
    if c and time.time() - c["ts"] < 3600:
        return c
    sources = [
        ("open.er-api.com", "https://open.er-api.com/v6/latest/USD", lambda d: d["rates"]["JPY"]),
        ("frankfurter.app", "https://api.frankfurter.app/latest?from=USD&to=JPY", lambda d: d["rates"]["JPY"]),
    ]
    for name, url, pick in sources:
        t0 = time.perf_counter()
        try:
            rate = float(pick(_get_json(url)))
            _set_status("fx", True, round((time.perf_counter() - t0) * 1000))
            fx = {"rate": rate, "source": name, "ts": time.time(), "fallback": False}
            with _lock:
                _cache["fx"] = fx
            return fx
        except Exception as exc:
            _set_status("fx", False, error=exc)
    if c:
        return dict(c, stale=True)
    return {"rate": 150.0, "source": "固定値（取得失敗）", "ts": time.time(), "fallback": True}


def status_snapshot():
    with _lock:
        return [dict(v) for v in _status.values()]
