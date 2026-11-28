"""Navigation turn-point speed limiting.

The V2 navigation stream exposes the next maneuver distance and type through
navInstruction.  When the vehicle is approaching a turn/roundabout, cap the
planner's cruise target so the longitudinal planner has a smooth speed target
instead of waiting until the intersection is already too close.

This module only supplies a speed ceiling; the normal longitudinal planner,
lead following, traffic stop and driver override remain in control.
"""

from __future__ import annotations

import math
from typing import Any

DEFAULT_TURN_SPEED_KPH = 20.0
DEFAULT_DECEL_MPS2 = 1.0
TARGET_HOLD_TIME_S = 2.0
MAX_TARGET_KPH = 250.0
TURN_MANEUVER_TYPES = frozenset({"turn", "rotary"})


class NavTurnSpeedLimiter:
  def __init__(self, turn_speed_kph: float = DEFAULT_TURN_SPEED_KPH,
               decel_mps2: float = DEFAULT_DECEL_MPS2) -> None:
    self.turn_speed_kph = float(turn_speed_kph)
    self.decel_mps2 = float(decel_mps2)
    # 最近一次 update 的结果，给 UI/日志用：active 表示确实压低了 v_cruise，
    # cap_mps 是被压到多少（未生效时为 0）。
    self.active = False
    self.cap_mps = 0.0

  def _target_mps(self, distance_m: float) -> float:
    target_mps = self.turn_speed_kph / 3.6
    hold_m = target_mps * TARGET_HOLD_TIME_S
    remaining_m = max(0.0, distance_m - hold_m)
    target_mps = math.sqrt(target_mps * target_mps + 2.0 * self.decel_mps2 * remaining_m)
    return min(MAX_TARGET_KPH / 3.6, target_mps)

  def update(self, sm: Any, v_cruise_mps: float) -> float:
    """Return a possibly reduced cruise target in m/s."""
    self.active = False
    self.cap_mps = 0.0
    try:
      valid = getattr(sm, "valid", None)
      if not isinstance(valid, dict) or not valid.get("navInstruction", False):
        return v_cruise_mps

      ni = sm["navInstruction"]
      maneuver_type = str(getattr(ni, "maneuverType", "") or "").lower()
      if maneuver_type not in TURN_MANEUVER_TYPES:
        return v_cruise_mps

      modifier = str(getattr(ni, "maneuverModifier", "") or "").lower()
      if maneuver_type == "turn" and modifier not in ("left", "right", "uturn"):
        # A V1 instruction without a direction is often a straight-ahead
        # instruction; do not slow down for those.
        return v_cruise_mps

      distance_m = float(getattr(ni, "maneuverDistance", 0.0) or 0.0)
      if not math.isfinite(distance_m) or distance_m < 0.0:
        return v_cruise_mps

      target_mps = self._target_mps(distance_m)
      if target_mps < float(v_cruise_mps):
        self.active = True
        self.cap_mps = target_mps
        return target_mps
      return float(v_cruise_mps)
    except (KeyError, TypeError, ValueError, AttributeError):
      return v_cruise_mps
