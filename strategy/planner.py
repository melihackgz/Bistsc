from __future__ import annotations
from dataclasses import dataclass
from typing import Optional
from data.bist_rules import clamp_to_bist_band, round_to_tick


@dataclass
class TradePlan:
    entry: float
    stop: float
    risk_per_share: float
    target1: float
    target2: float
    is_wide: bool
    plan_note: str
    rr1: float
    rr2: float
    band_clamped: bool = False
    is_valid: bool = True


def compute_smart_plan(
    entry: float,
    raw_support: float,
    daily_atr: float,
    temel_puan: Optional[float],
    tek_puan: float,
    is_swing: bool,
    prev_close: Optional[float] = None,
) -> TradePlan:
    """Tek kaynaklı stop/hedef plan motoru."""
    if is_swing:
        atr_buffer = 0.50
        rr1, rr2 = (2.2, 3.8) if tek_puan >= 80 else (1.8, 3.0)
        plan_note = "Swing stop/hedef seviyeleri teknik destek (EMA20 / 5 günlük dip) ve günlük ATR ile hesaplandı."
    else:
        atr_buffer = 0.30
        rr1 = 1.6 if tek_puan >= 80 else 1.4
        rr2 = 2.6 if tek_puan >= 80 else 2.2
        plan_note = "Teknik destek (EMA/VWAP) ve günlük ATR baz alınarak hesaplandı."

    stop = raw_support - atr_buffer * daily_atr
    min_stop_dist = 0.35 * daily_atr
    if (entry - stop) < min_stop_dist:
        stop = entry - min_stop_dist

    max_stop_dist = (1.8 * daily_atr) if is_swing else (0.9 * daily_atr)

    entry_tick = round_to_tick(entry, direction="nearest")
    stop_tick = round_to_tick(stop, direction="down")
    is_wide_warning = (entry_tick - stop_tick) > max_stop_dist + 1e-9
    if stop_tick >= entry_tick:
        stop_tick = round_to_tick(entry_tick - max(0.01, 0.35 * daily_atr), direction="down")

    risk = max(entry_tick - stop_tick, 0.01)
    t1_tick = round_to_tick(entry_tick + rr1 * risk, direction="up")
    t2_tick = round_to_tick(entry_tick + rr2 * risk, direction="up")

    band_clamped = False
    if prev_close is not None and prev_close > 0:
        stop_c, c1 = clamp_to_bist_band(stop_tick, prev_close)
        t1_c, c2 = clamp_to_bist_band(t1_tick, prev_close)
        t2_c, c3 = clamp_to_bist_band(t2_tick, prev_close)
        if not is_swing:
            stop_tick, t1_tick, t2_tick = stop_c, t1_c, t2_c
            band_clamped = any((c1, c2, c3))

    return TradePlan(
        entry=entry_tick,
        stop=stop_tick,
        risk_per_share=round(max(entry_tick - stop_tick, 0.01), 4),
        target1=t1_tick,
        target2=t2_tick,
        is_wide=is_wide_warning,
        plan_note=plan_note,
        rr1=rr1,
        rr2=rr2,
        band_clamped=band_clamped,
        is_valid=not is_wide_warning,
    )
