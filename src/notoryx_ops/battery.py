"""Battery voltage to percentage conversion for LiPo/Li-ion cells.

Formula: clamp((V - 3.0) / (4.2 - 3.0) * 100, 0, 100)
Input is millivolts (as stored in the repeater_status table).
"""

from __future__ import annotations

from typing import Any

_V_MIN = 3000   # 3.0 V → 0 %
_V_MAX = 4200   # 4.2 V → 100 %
_V_RANGE = _V_MAX - _V_MIN  # 1200 mV


def mv_to_pct(battery_mv: int | float | None) -> int | None:
    """Return battery percentage (0-100) or None if voltage is unavailable."""
    if battery_mv is None:
        return None
    pct = (battery_mv - _V_MIN) / _V_RANGE * 100
    return max(0, min(100, round(pct)))


def annotate(row: dict[str, Any]) -> dict[str, Any]:
    """Add ``battery_pct`` to a dict that may contain ``battery_mv``. Mutates and returns the row."""
    if "battery_mv" in row:
        row["battery_pct"] = mv_to_pct(row["battery_mv"])
    return row


# ---- forecast ---------------------------------------------------------------
#
# Voltage alone is a rough gauge, so everything below is an estimate and says so. The
# steps: turn volts into charge with a curve for the cell type, work out whether the
# repeater recharges each day (solar), then extend the trend to the point it runs out.

KINDS = {"liion": "Li-ion or LiPo (one cell)", "lifepo4": "LiFePO4 (one cell)", "other": "Something else"}

# Resting voltage (mV) to charge (%), highest first.
_CURVES: dict[str, list[tuple[int, float]]] = {
    "liion": [(4200, 100), (4110, 90), (4020, 80), (3950, 70), (3870, 60), (3840, 50), (3800, 40),
              (3770, 30), (3730, 20), (3690, 10), (3610, 5), (3300, 0)],
    "lifepo4": [(3400, 100), (3350, 90), (3320, 80), (3300, 70), (3270, 60), (3260, 50), (3250, 40),
                (3220, 30), (3200, 20), (3000, 10), (2500, 0)],
}

DAY = 86400.0
HISTORY_DAYS = 7
RISE_MV = 50            # a climb this big after the day's low means it recharged that day
MIN_POINTS = 4
MIN_SPAN_S = 6 * 3600
FAR_OFF_H = 60 * 24     # past this, call it steady rather than quote a number


def charge(battery_mv: float | None, kind: str = "liion") -> float | None:
    """Charge in percent from the cell's voltage curve, or None when the cell type isn't known."""
    curve = _CURVES.get(kind)
    if battery_mv is None or curve is None:
        return None
    if battery_mv >= curve[0][0]:
        return 100.0
    for (v_hi, p_hi), (v_lo, p_lo) in zip(curve, curve[1:], strict=False):
        if battery_mv >= v_lo:
            return p_lo + (battery_mv - v_lo) / (v_hi - v_lo) * (p_hi - p_lo)
    return 0.0


def span_text(hours: float) -> str:
    """'5 h', '2 days': short and rounded, because the number behind it is an estimate."""
    if hours < 1:
        return "under an hour"
    if hours < 48:
        return f"{round(hours)} h"
    return f"{round(hours / 24)} days"


def _slope(xy: list[tuple[float, float]]) -> float:
    """Least squares slope of y over x."""
    n = len(xy)
    mx = sum(x for x, _ in xy) / n
    my = sum(y for _, y in xy) / n
    den = sum((x - mx) ** 2 for x, _ in xy)
    return sum((x - mx) * (y - my) for x, y in xy) / den if den else 0.0


def _days(points: list[tuple[float, int]], now: float) -> list[dict[str, Any]]:
    """Split history into 24 hour blocks counted back from now. Block 0 is the latest."""
    out = []
    for d in range(HISTORY_DAYS):
        block = [p for p in points if now - (d + 1) * DAY < p[0] <= now - d * DAY]
        if len(block) < 3:
            out.append({"day": d, "n": len(block)})
            continue
        low_i = min(range(len(block)), key=lambda i: block[i][1])
        # Biggest climb anywhere in the block, so it still counts when the block happens to end at the day's low.
        rise, floor = 0, block[0][1]
        for _, mv in block:
            floor = min(floor, mv)
            rise = max(rise, mv - floor)
        out.append({"day": d, "n": len(block), "low": block[low_i][1], "low_at": block[low_i][0],
                    "high": max(p[1] for p in block), "charged": rise >= RISE_MV})
    return out


def forecast(points: list[tuple[float, int]], now: float, kind: str = "liion") -> dict[str, Any]:
    """Where a repeater's battery is heading, from its (time, millivolts) history.

    state is one of: unknown, learning, steady, charging, draining, solar_ok, solar_declining,
    not_recharging. hours_left is set when the trend ends in an empty battery.
    """
    pts = sorted((t, mv) for t, mv in points if mv and now - HISTORY_DAYS * DAY <= t <= now + 60)
    out: dict[str, Any] = {"state": "unknown", "kind": kind, "pct": None, "mv": pts[-1][1] if pts else None,
                           "hours_left": None, "empty_at": None, "solar": False, "per_day": None,
                           "confidence": "low", "text": "No battery readings yet.",
                           "readings": len(pts), "span_hours": round((pts[-1][0] - pts[0][0]) / 3600, 1) if pts else 0,
                           "latest_age_hours": round((now - pts[-1][0]) / 3600, 1) if pts else None}
    if not pts:
        return out
    if kind not in _CURVES:
        out["text"] = "No forecast: the battery type is set to something else."
        return out
    last_pct = charge(sum(mv for _, mv in pts[-3:]) / len(pts[-3:]), kind) or 0.0
    out["pct"] = round(last_pct)
    span = pts[-1][0] - pts[0][0]
    if len(pts) < MIN_POINTS or span < MIN_SPAN_S:
        out.update(state="learning", text="Learning: a forecast needs about a day of readings.")
        return out
    out["confidence"] = "ok" if kind == "liion" and len(pts) >= 12 and span >= DAY else "low"

    days = _days(pts, now)
    full = [d for d in days if "low" in d]
    charged = [d for d in full if d["charged"]]
    solar = len(charged) >= 2 or (len(charged) == 1 and len(full) <= 2)
    out["solar"] = solar

    def run_out(per_hour: float, state: str, lead: str) -> dict[str, Any]:
        hours = last_pct / -per_hour
        out.update(state=state, per_day=round(per_hour * 24, 1))
        if hours > FAR_OFF_H:
            out.update(state="steady" if state == "draining" else state, text="Steady: no drain worth worrying about.")
            return out
        out.update(hours_left=round(hours, 1), empty_at=now + hours * 3600,
                   text=f"{lead}about {span_text(hours)} left at this rate.")
        return out

    recent = [d for d in days[:2] if "low" in d]
    if solar and len(recent) == 2 and not any(d["charged"] for d in recent):
        # It used to recharge and has stopped: a covered panel, a dead controller or a long run of dark days.
        tail = [(t / 3600, charge(mv, kind) or 0.0) for t, mv in pts if t >= now - 2 * DAY]
        per_hour = _slope(tail) if len(tail) >= 3 else 0.0
        out.update(state="not_recharging", text="Stopped recharging: no climb in the last two days.")
        if per_hour < -0.02:
            return run_out(per_hour, "not_recharging", "Stopped recharging: ")
        return out

    if solar:
        lows = [(-d["day"], charge(d["low"], kind) or 0.0) for d in full]
        per_day = _slope(lows) if len(lows) >= 3 else 0.0
        out["per_day"] = round(per_day, 1)
        low_now = min(charge(d["low"], kind) or 0.0 for d in full[:2])
        if per_day < -1.5 and low_now / -per_day * 24 <= FAR_OFF_H:
            hours = low_now / -per_day * 24
            out.update(state="solar_declining", hours_left=round(hours, 1), empty_at=now + hours * 3600,
                       text=f"Recharges each day, but each night ends lower: about {span_text(hours)} until it "
                            "doesn't make it through the night.")
            return out
        out.update(state="solar_ok", text="Recharges every day and holds through the night.")
        return out

    window = [(t / 3600, charge(mv, kind) or 0.0) for t, mv in pts if t >= now - 2 * DAY]
    if len(window) < MIN_POINTS:
        window = [(t / 3600, charge(mv, kind) or 0.0) for t, mv in pts]
    per_hour = _slope(window)
    out["per_day"] = round(per_hour * 24, 1)
    if per_hour < -0.02:
        return run_out(per_hour, "draining", "Draining: ")
    if per_hour > 0.05:
        out.update(state="charging", text="Charging.")
    else:
        out.update(state="steady", text="Steady: no drain worth worrying about.")
    return out


# ---- clocks -----------------------------------------------------------------

CLOCK_UNSET_BEFORE = 1735689600  # 2025-01-01: an advert stamped earlier comes from a clock that was never set


def clock_text(offset_s: float | None) -> str | None:
    """'3 h behind', '2 days ahead', or None when the clock is close enough (two minutes)."""
    if offset_s is None or abs(offset_s) < 120:
        return None
    side = "ahead" if offset_s > 0 else "behind"
    a = abs(offset_s)
    if a < 3600:
        return f"{round(a / 60)} min {side}"
    if a < 2 * DAY:
        return f"{round(a / 3600)} h {side}"
    if a < 730 * DAY:
        return f"{round(a / DAY)} days {side}"
    return f"years {side}"
