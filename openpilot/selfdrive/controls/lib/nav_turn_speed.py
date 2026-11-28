"""Navigation turn-point speed limiting.

The V2 navigation stream exposes the next maneuver distance and type through
navInstruction.  When the vehicle is approaching a turn/roundabout, cap the
planner's cruise target so the longitudinal planner has a smooth speed target
instead of waiting until the intersection is already too close.

Fork / off-ramp maneuvers are handled separately: they are capped to the road
speed limit (not to the turn speed), mirroring carrot-wip-merge 的
update_auto_turn（fork_speed = nRoadLimitSpeed,
start_fork_dist = interp(limit,[30,50,100],[160,200,350])）。道路限速取
navInstruction.speedLimit 与 carrotMan.nRoadLimitSpeed 中较小的一个：后者是
App 匝道减速沿曲线压下来的值，V2 的 speed 项不含它。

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
FORK_MANEUVER_TYPES = frozenset({"fork", "off ramp"})
# 分叉/匝道开始减速的距离：限速越高越早介入（与 merge 的 start_fork_dist 一致）
FORK_START_LIMIT_KPH = (30.0, 50.0, 100.0)
FORK_START_DIST_M = (160.0, 200.0, 350.0)
# carrot 把"没有限速"记成 30 km/h，这个值不能当真（等于不确定）
FORK_UNKNOWN_LIMIT_KPH = 30.0


class NavTurnSpeedLimiter:
  def __init__(self, turn_speed_kph: float = DEFAULT_TURN_SPEED_KPH,
               decel_mps2: float = DEFAULT_DECEL_MPS2) -> None:
    self.turn_speed_kph = float(turn_speed_kph)
    self.decel_mps2 = float(decel_mps2)
    # 最近一次 update 的结果，给 UI/日志用：active 表示确实压低了 v_cruise，
    # cap_mps 是被压到多少（未生效时为 0），reason 是 "turn" / "fork"。
    self.active = False
    self.cap_mps = 0.0
    self.reason = ""

  def _target_mps(self, distance_m: float, target_kph: float | None = None) -> float:
    target_mps = (self.turn_speed_kph if target_kph is None else float(target_kph)) / 3.6
    hold_m = target_mps * TARGET_HOLD_TIME_S
    remaining_m = max(0.0, distance_m - hold_m)
    target_mps = math.sqrt(target_mps * target_mps + 2.0 * self.decel_mps2 * remaining_m)
    return min(MAX_TARGET_KPH / 3.6, target_mps)

  @staticmethod
  def _carrot_road_limit_kph(sm: Any) -> float:
    """carrotMan 里的道路限速（App 的匝道减速会沿曲线把它压下来）。

    App 的"匝道提前减速"只改 nRoadLimitSpeed（UDP 老通道），V2 的 speed 项
    仍然是高德原始限速，所以分叉要真减速必须看这个值。
    30 是 carrot 的"未知"默认值（见 carrot_man._update_road_limit），不能当成
    真实限速去刹车，否则任何分叉都会被压到 30 km/h。
    """
    try:
      valid = getattr(sm, "valid", None)
      if not isinstance(valid, dict) or not valid.get("carrotMan", False):
        return 0.0
      limit_kph = float(getattr(sm["carrotMan"], "nRoadLimitSpeed", 0) or 0)
    except (KeyError, TypeError, ValueError, AttributeError):
      return 0.0
    if not math.isfinite(limit_kph) or limit_kph <= FORK_UNKNOWN_LIMIT_KPH:
      return 0.0
    return limit_kph

  def _fork_limit_kph(self, sm: Any, ni: Any) -> float:
    """分叉/匝道的目标限速：导航限速与 App 匝道限速取小，都没有就不介入。"""
    nav_kph = float(getattr(ni, "speedLimit", 0.0) or 0.0) * 3.6
    if not math.isfinite(nav_kph) or nav_kph <= 0.0:
      nav_kph = 0.0
    carrot_kph = self._carrot_road_limit_kph(sm)
    if nav_kph > 0.0 and carrot_kph > 0.0:
      return min(nav_kph, carrot_kph)
    return nav_kph or carrot_kph

  @staticmethod
  def _fork_start_m(limit_kph: float) -> float:
    """分叉限速开始起作用的距离（低于 30 用 160 m，高于 100 用 350 m）。"""
    if limit_kph <= FORK_START_LIMIT_KPH[0]:
      return FORK_START_DIST_M[0]
    if limit_kph >= FORK_START_LIMIT_KPH[-1]:
      return FORK_START_DIST_M[-1]
    for i in range(len(FORK_START_LIMIT_KPH) - 1):
      lo, hi = FORK_START_LIMIT_KPH[i], FORK_START_LIMIT_KPH[i + 1]
      if lo <= limit_kph <= hi:
        ratio = (limit_kph - lo) / (hi - lo)
        return FORK_START_DIST_M[i] + ratio * (FORK_START_DIST_M[i + 1] - FORK_START_DIST_M[i])
    return FORK_START_DIST_M[-1]

  def _apply(self, target_mps: float, reason: str, v_cruise_mps: float) -> float:
    if target_mps < float(v_cruise_mps):
      self.active = True
      self.cap_mps = target_mps
      self.reason = reason
      return target_mps
    return float(v_cruise_mps)

  def update(self, sm: Any, v_cruise_mps: float) -> float:
    """Return a possibly reduced cruise target in m/s."""
    self.active = False
    self.cap_mps = 0.0
    self.reason = ""
    try:
      valid = getattr(sm, "valid", None)
      if not isinstance(valid, dict) or not valid.get("navInstruction", False):
        return v_cruise_mps

      ni = sm["navInstruction"]
      maneuver_type = str(getattr(ni, "maneuverType", "") or "").lower()

      distance_m = float(getattr(ni, "maneuverDistance", 0.0) or 0.0)
      if not math.isfinite(distance_m) or distance_m < 0.0:
        return v_cruise_mps

      if maneuver_type in FORK_MANEUVER_TYPES:
        # 分叉/匝道按道路限速减速；导航与 App 都没给限速就不介入（否则会凭空调速）
        limit_kph = self._fork_limit_kph(sm, ni)
        if limit_kph <= 0.0 or distance_m > self._fork_start_m(limit_kph):
          return v_cruise_mps
        return self._apply(self._target_mps(distance_m, limit_kph), "fork", v_cruise_mps)

      if maneuver_type not in TURN_MANEUVER_TYPES:
        return v_cruise_mps

      modifier = str(getattr(ni, "maneuverModifier", "") or "").lower()
      if maneuver_type == "turn" and modifier not in ("left", "right", "uturn"):
        # A V1 instruction without a direction is often a straight-ahead
        # instruction (and 收费站/隧道 等通知类也走这里); do not slow down.
        return v_cruise_mps

      return self._apply(self._target_mps(distance_m), "turn", v_cruise_mps)
    except (KeyError, TypeError, ValueError, AttributeError):
      return v_cruise_mps
