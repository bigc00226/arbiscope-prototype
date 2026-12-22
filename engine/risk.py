"""Risk manager: daily loss limit, consecutive-revert stop, kill switch.

State is a plain dict so it can live in the browser (web demo), in a
JSON file (bot.py) or in a database (production) without code changes.
The day boundary is midnight JST.
"""

from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))


def today_jst() -> str:
    return datetime.now(JST).strftime("%Y-%m-%d")


def _alert(level: str, message: str) -> dict:
    return {"ts": int(datetime.now(JST).timestamp() * 1000), "level": level, "message": message}


def fresh_state() -> dict:
    return {
        "day": today_jst(),
        "daily_pnl_usd": 0.0,
        "trades_today": 0,
        "wins_today": 0,
        "reverts_today": 0,
        "consecutive_reverts": 0,
        "halted": False,
        "halt_kind": None,
        "halt_reason": None,
        "halted_at": None,
    }


def normalize_state(raw) -> (dict, list):
    alerts = []
    s = fresh_state()
    if isinstance(raw, dict):
        for k in s:
            if k in raw and raw[k] is not None:
                s[k] = raw[k]
        for k in ("daily_pnl_usd",):
            s[k] = float(s[k])
        for k in ("trades_today", "wins_today", "reverts_today", "consecutive_reverts"):
            s[k] = int(s[k])
        s["halted"] = bool(s["halted"])
    if s["day"] != today_jst():
        was_daily_stop = s["halted"] and s["halt_kind"] == "daily_loss"
        s.update({k: v for k, v in fresh_state().items()
                  if k in ("day", "daily_pnl_usd", "trades_today", "wins_today", "reverts_today")})
        alerts.append(_alert("info", "日付が変わったため日次の損益・件数をリセットしました"))
        if was_daily_stop:
            s.update(halted=False, halt_kind=None, halt_reason=None, halted_at=None)
            alerts.append(_alert("info", "日次損失上限による停止を解除しました（新しい日）"))
    return s, alerts


def apply_command(state: dict, command) -> list:
    if command == "halt" and not state["halted"]:
        state.update(halted=True, halt_kind="manual", halt_reason="緊急停止ボタン",
                     halted_at=int(datetime.now(JST).timestamp() * 1000))
        return [_alert("critical", "緊急停止：全戦略の実行を停止しました（監視は継続）")]
    if command == "resume" and state["halted"]:
        state.update(halted=False, halt_kind=None, halt_reason=None, halted_at=None,
                     consecutive_reverts=0)
        return [_alert("info", "実行を再開しました")]
    if command == "reset_day":
        keep = {k: state[k] for k in ("halted", "halt_kind", "halt_reason", "halted_at")}
        state.update(fresh_state())
        state.update(keep)
        return [_alert("info", "本日の損益カウンターをリセットしました")]
    return []


def can_execute(state: dict, settings: dict, fx_rate: float):
    if state["halted"]:
        return False, f"停止中（{state['halt_reason']}）"
    limit_usd = settings["daily_loss_limit_jpy"] / fx_rate
    if state["daily_pnl_usd"] <= -limit_usd:
        return False, "日次損失上限に到達"
    return True, None


def record_trade(state: dict, trade: dict, settings: dict, fx_rate: float) -> list:
    alerts = []
    state["trades_today"] += 1
    state["daily_pnl_usd"] += trade["net_usd"]
    if trade["status"] == "revert":
        state["reverts_today"] += 1
        state["consecutive_reverts"] += 1
    else:
        state["consecutive_reverts"] = 0
        if trade["net_usd"] > 0:
            state["wins_today"] += 1

    now = int(datetime.now(JST).timestamp() * 1000)
    limit_usd = settings["daily_loss_limit_jpy"] / fx_rate
    if not state["halted"] and state["daily_pnl_usd"] <= -limit_usd:
        state.update(halted=True, halt_kind="daily_loss", halted_at=now,
                     halt_reason=f"日次損失上限 ¥{settings['daily_loss_limit_jpy']:,.0f} に到達")
        alerts.append(_alert("critical", f"自動停止：{state['halt_reason']}（翌日0時JSTに自動解除）"))
    n = settings["max_consecutive_reverts"]
    if not state["halted"] and state["consecutive_reverts"] >= n:
        state.update(halted=True, halt_kind="reverts", halted_at=now,
                     halt_reason=f"Revertが{n}回連続")
        alerts.append(_alert("critical", f"自動停止：{state['halt_reason']}。市場状況を確認のうえ手動で再開してください"))
    return alerts
