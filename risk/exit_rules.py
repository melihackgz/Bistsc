"""Canlı pozisyon takibi için tek ortak günlük çıkış kuralı (Swing)."""
from __future__ import annotations
from typing import Any
from config import MAX_HOLD_DAYS_AFTER_T1, MAX_HOLD_DAYS_NO_T1, T1_PARTIAL_FRACTION


def evaluate_exit_bar(
    state: dict[str, Any],
    bar: Any,
    *,
    max_hold_no_t1: int = MAX_HOLD_DAYS_NO_T1,
    max_hold_after_t1: int = MAX_HOLD_DAYS_AFTER_T1,
    partial_fraction: float = T1_PARTIAL_FRACTION,
    cost_buffer: float = 0.00305,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Tek günlük OHLC barını işler:
    1. Stop kontrolü (Gap stop / Stop)
    2. T1 kısmi satış (%33) ve stopun maliyet tamponlu giriş seviyesine çekilmesi
    3. T1 sonrası EMA20 altı kapanış çıkışı
    4. Zaman stopu: T1 alınmadıysa 5 iş günü, alındıysa 15 iş günü.
    """
    s = dict(state)
    actions: list[dict[str, Any]] = []
    s["days"] = int(s.get("days", 0)) + 1

    op = float(bar["Open"])
    hi = float(bar["High"])
    lo = float(bar["Low"])
    cl = float(bar["Close"])
    ema20_val = bar["ema20"] if "ema20" in bar else None
    ema20 = float(ema20_val) if ema20_val is not None and ema20_val == ema20_val else None

    stop = float(s["stop"])
    exit_price = None
    exit_reason = None

    if op <= stop:
        exit_price, exit_reason = op, "Gap stop"
    elif lo <= stop:
        exit_price, exit_reason = stop, "Stop"
    else:
        qty = int(s.get("qty", 0))
        if not s.get("t1_taken", False) and qty >= 2 and hi >= float(s["target1"]):
            sell_qty = min(qty - 1, max(1, round(qty * partial_fraction)))
            if sell_qty > 0:
                actions.append({
                    "type": "PARTIAL",
                    "qty": sell_qty,
                    "price": float(s["target1"]),
                    "reason": "T1 kısmi satış (%33)",
                })
                s["qty"] = qty - sell_qty
                s["t1_taken"] = True
                s["stop"] = max(stop, round(float(s["entry"]) * (1.0 + cost_buffer), 4))

        if s.get("t1_taken", False) and ema20 is not None and cl < ema20:
            exit_price, exit_reason = cl, "EMA20 altı kapanış"
        else:
            limit_days = max_hold_after_t1 if s.get("t1_taken", False) else max_hold_no_t1
            if s["days"] >= limit_days:
                exit_price, exit_reason = cl, f"Zaman stopu ({limit_days} iş günü)"

    if exit_price is not None:
        actions.append({
            "type": "EXIT",
            "qty": int(s.get("qty", 0)),
            "price": float(exit_price),
            "reason": exit_reason,
        })
        s["closed"] = True

    return s, actions


def replay_position_history(
    entry: float,
    initial_stop: float,
    target1: float,
    lot: int,
    history,
    *,
    already_partial: bool = False,
    max_hold_no_t1: int = MAX_HOLD_DAYS_NO_T1,
    max_hold_after_t1: int = MAX_HOLD_DAYS_AFTER_T1,
    partial_fraction: float = T1_PARTIAL_FRACTION,
    cost_buffer: float = 0.00305,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Canlı pozisyonun açılışından itibaren çıkış kurallarını yeniden oynatır."""
    start_stop = (
        max(float(initial_stop), round(float(entry) * (1.0 + cost_buffer), 4))
        if already_partial
        else float(initial_stop)
    )
    state: dict[str, Any] = {
        "entry": float(entry),
        "stop": start_stop,
        "target1": float(target1),
        "qty": int(lot),
        "t1_taken": bool(already_partial),
        "days": 0,
    }
    all_actions: list[dict[str, Any]] = []
    if history is None or history.empty:
        return state, all_actions

    for _, bar in history.iterrows():
        state, actions = evaluate_exit_bar(
            state,
            bar,
            max_hold_no_t1=max_hold_no_t1,
            max_hold_after_t1=max_hold_after_t1,
            partial_fraction=partial_fraction,
            cost_buffer=cost_buffer,
        )
        all_actions.extend(actions)
        if state.get("closed"):
            break
    return state, all_actions
