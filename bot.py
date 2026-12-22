"""24/7 runner: the same engine as the web demo, in a loop (paper mode).

    py bot.py                          # default settings, scan every 5 s
    py bot.py --config config.json     # settings file (same keys as the dashboard)
    py bot.py --interval 3 --scenario  # scenario mode (synthetic price shocks)

Writes data/trades.jsonl, data/alerts.jsonl and data/state.json, so a
restart continues the same day's risk counters. Set NOTIFY_WEBHOOK_URL
(Slack / Discord compatible) to receive trades and critical alerts.

In production this process runs on a VPS in Tokyo (systemd or Docker)
with a private RPC / own node and WebSocket block subscriptions; the
paper executor is swapped for the on-chain executor contract.
"""

import argparse
import json
import os
import signal
import sys
import time
import urllib.request
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from engine import risk  # noqa: E402
from engine.scanner import run_scan  # noqa: E402
from engine.settings import normalize  # noqa: E402

DATA = os.path.join(ROOT, "data")
_stop = False


def _on_signal(*_):
    global _stop
    _stop = True
    print("\n停止要求を受け付けました。現在のスキャン完了後に終了します…")


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _append(path, obj):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def _notify(text):
    url = os.environ.get("NOTIFY_WEBHOOK_URL")
    if not url:
        return
    try:
        body = json.dumps({"text": text, "content": text}).encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5).read()
    except Exception as exc:
        print(f"  (通知の送信に失敗: {exc})")


def _yen(v):
    body = f"{abs(v):,.0f}" if abs(v) >= 10 or v == 0 else f"{abs(v):,.1f}"
    return f"{'-' if v < 0 else ''}¥{body}"


def main():
    ap = argparse.ArgumentParser(description="ArbiScope paper-trading runner")
    ap.add_argument("--config", help="settings JSON (same keys as the dashboard)")
    ap.add_argument("--interval", type=float, default=5.0, help="seconds between scans")
    ap.add_argument("--scenario", action="store_true", help="inject synthetic price shocks")
    ap.add_argument("--once", action="store_true", help="run a single scan and exit")
    args = ap.parse_args()

    os.makedirs(DATA, exist_ok=True)
    settings = normalize(_load_json(args.config, {}) if args.config else {})
    if args.scenario:
        settings["mode"] = "scenario"
    state_path = os.path.join(DATA, f"state.{settings['mode']}.json")
    state = _load_json(state_path, risk.fresh_state())

    signal.signal(signal.SIGINT, _on_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _on_signal)

    print(f"ArbiScope runner  mode={settings['mode']}  chains={','.join(settings['chains'])}  "
          f"lot={_yen(settings['lot_jpy'])}  min_net={_yen(settings['min_net_profit_jpy'])}  "
          f"interval={args.interval}s  (paper: 資金は動きません)")
    scans = 0
    while not _stop:
        t0 = time.time()
        try:
            r = run_scan({"settings": settings, "state": state})
        except Exception as exc:
            print(f"[{datetime.now():%H:%M:%S}] scan error: {exc}")
            time.sleep(max(args.interval, 5))
            continue
        scans += 1
        if not r.get("ok"):
            print(f"[{datetime.now():%H:%M:%S}] {r.get('error')}")
        else:
            state = r["state"]
            routes = [rt for p in r["pairs"] for rt in p["routes"]]
            best = max(routes, key=lambda x: x["net_usd"], default=None)
            fx = r["fx"]["rate"]
            line = (f"[{datetime.now():%H:%M:%S}] #{scans} {r['timings']['total_ms']}ms "
                    f"pairs={r['stats']['pairs']} quotes={r['stats']['quotes']} routes={r['stats']['routes']} "
                    f"today={_yen(state['daily_pnl_usd'] * fx)} ({state['trades_today']}件)")
            if best:
                line += f" | best {best['buy']['label']}→{best['sell']['label']} {_yen(best['net_jpy'])}"
            if state["halted"]:
                line += f" | 停止中: {state['halt_reason']}"
            print(line)
            for t in r["executions"]:
                _append(os.path.join(DATA, "trades.jsonl"), t)
                msg = (f"  {'✔' if t['status'] == 'success' else '✖'} {t['status']:<7} {t['chain']} {t['pair']} "
                       f"{t['route']}  net={_yen(t['net_jpy'])}  slip={t['slippage_bps']:.1f}bps "
                       f"{t['latency_ms']}ms  {t['reason']}{'  [模擬]' if t['simulated'] else ''}")
                print(msg)
                _notify(f"[ArbiScope paper] {msg.strip()}")
            for a in r["alerts"]:
                _append(os.path.join(DATA, "alerts.jsonl"), a)
                print(f"  ! {a['level']}: {a['message']}")
                if a["level"] == "critical":
                    _notify(f"[ArbiScope] {a['message']}")
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
        if args.once:
            break
        time.sleep(max(0.0, args.interval - (time.time() - t0)))
    print("終了しました。")


if __name__ == "__main__":
    main()
