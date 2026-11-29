"""Navigation speed limiting (turn / fork / SDI).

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

SDI (测速点/区间测速/收费站伪 SDI) 走 carrotMan 的 xSpdType/xSpdLimit/xSpdDist，
与 carrot 的 calculate_current_speed 同一套算法：留 safe_time 秒按目标速度巡航，
其余距离用固定减速度反推当前允许速度，到测速点时刚好降到 SDI 限速。

This module only supplies a speed ceiling; the normal longitudinal planner,
lead following, traffic stop and driver override remain in control.
"""

from __future__ import annotations

import math
import time
from typing import Any

DEFAULT_TURN_SPEED_KPH = 20.0
DEFAULT_DECEL_MPS2 = 1.0
TARGET_HOLD_TIME_S = 2.0
MAX_TARGET_KPH = 250.0
# navInstruction 超过这么久没更新就当断流：App 断开后最后一条会停在旧距离上，
# 不判新鲜度会把限速（以及 planner 给它的减速度权限）永久挂在早就过去的转弯上。
NAV_STALE_TIMEOUT_S = 2.0
TURN_MANEUVER_TYPES = frozenset({"turn", "rotary"})
FORK_MANEUVER_TYPES = frozenset({"fork", "off ramp"})
# 分叉/匝道开始减速的距离：限速越高越早介入（与 merge 的 start_fork_dist 一致）
FORK_START_LIMIT_KPH = (30.0, 50.0, 100.0)
FORK_START_DIST_M = (160.0, 200.0, 350.0)
# carrot 把"没有限速"记成 30 km/h，这个值不能当真（等于不确定）
FORK_UNKNOWN_LIMIT_KPH = 30.0

# SDI：与 carrot 的 AutoNaviSpeedCtrlEnd / AutoNaviSpeedDecelRate /
# AutoNaviSpeedSafetyFactor 默认值一致（7 秒、1.2 m/s^2、105%）。
SDI_SAFE_TIME_S = 7.0
SDI_DECEL_MPS2 = 1.2
SDI_SAFETY_FACTOR = 1.05
SDI_STALE_TIMEOUT_S = 2.5
SDI_MAX_KPH = 130.0
# carrot 参与 SDI 减速的 nSdiType（0/1/2/3 测速、4 区间、7 流动、8、75/76）。
# 22（减速带）不走这里：本分支没有减速带参数，按"不介入"处理。
SDI_TYPES = frozenset({0, 1, 2, 3, 4, 7, 8, 75, 76})


class NavTurnSpeedLimiter:
  def __init__(self, turn_speed_kph: float = DEFAULT_TURN_SPEED_KPH,
               decel_mps2: float = DEFAULT_DECEL_MPS2) -> None:
    self.turn_speed_kph = float(turn_speed_kph)
    self.decel_mps2 = float(decel_mps2)
    # 最近一次 update 的结果，给 UI/日志用：active 表示确实压低了 v_cruise，
    # cap_mps 是被压到多少（未生效时为 0），reason 是 "turn" / "fork" / "sdi"。
    self.active = False
    self.cap_mps = 0.0
    self.reason = ""

  def _target_mps(self, distance_m: float, target_kph: float | None = None,
                  hold_time_s: float = TARGET_HOLD_TIME_S,
                  decel_mps2: float | None = None) -> float:
    target_mps = (self.turn_speed_kph if target_kph is None else float(target_kph)) / 3.6
    decel = self.decel_mps2 if decel_mps2 is None else float(decel_mps2)
    hold_m = target_mps * hold_time_s
    remaining_m = max(0.0, distance_m - hold_m)
    target_mps = math.sqrt(target_mps * target_mps + 2.0 * decel * remaining_m)
    return min(MAX_TARGET_KPH / 3.6, target_mps)

  @staticmethod
  def _carrot_man(sm: Any) -> Any:
    try:
      return sm["carrotMan"]
    except (KeyError, TypeError, AttributeError):
      return None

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

  @staticmethod
  def _recv_fresh(sm: Any, service: str, timeout_s: float) -> bool:
    """service 是否还在更新。

    订阅方多数用 ignore_valid，`sm.valid` 会一直是 True；只有 recv_time 能反映
    真正的到达时间。取不到 recv_time（离线回放/测试桩）就按"新鲜"处理，保持原行为。
    """
    recv_time = getattr(sm, "recv_time", None)
    if not isinstance(recv_time, dict) or service not in recv_time:
      return True
    try:
      return (time.monotonic() - recv_time[service]) <= timeout_s
    except (TypeError, ValueError):
      return True

  def _nav_fresh(self, sm: Any) -> bool:
    return self._recv_fresh(sm, "navInstruction", NAV_STALE_TIMEOUT_S)

  def _sdi_cap_mps(self, sm: Any) -> float | None:
    """SDI（测速点）允许的当前速度；数据无效/不新鲜时返回 None。

    与 carrot 的 calculate_current_speed 等价：目标速度 = SDI 限速 × 安全系数，
    先留 SDI_SAFE_TIME_S 秒巡航，剩余距离按 SDI_DECEL_MPS2 反推
    （v^2 = v_t^2 + 2ad），到点时刚好降到限速。
    """
    cm = self._carrot_man(sm)
    if cm is None:
      return None
    if not self._recv_fresh(sm, "carrotMan", SDI_STALE_TIMEOUT_S):
      return None
    try:
      spd_type = int(getattr(cm, "xSpdType", -1) or -1)
      limit_kph = float(getattr(cm, "xSpdLimit", 0) or 0)
      distance_m = float(getattr(cm, "xSpdDist", 0) or 0)
    except (TypeError, ValueError):
      return None
    if spd_type not in SDI_TYPES or not math.isfinite(limit_kph) or limit_kph <= 0.0:
      return None
    if not math.isfinite(distance_m) or distance_m <= 0.0:
      return None
    target_kph = min(SDI_MAX_KPH, limit_kph * SDI_SAFETY_FACTOR)
    return self._target_mps(distance_m, target_kph, SDI_SAFE_TIME_S, SDI_DECEL_MPS2)

  def _turn_cap(self, sm: Any) -> tuple[float | None, str]:
    """转弯/环岛/分叉的 cap。返回 (cap_mps, reason)，不介入时为 (None, "")。"""
    valid = getattr(sm, "valid", None)
    if not isinstance(valid, dict) or not valid.get("navInstruction", False):
      return None, ""
    if not self._nav_fresh(sm):
      return None, ""

    ni = sm["navInstruction"]
    maneuver_type = str(getattr(ni, "maneuverType", "") or "").lower()

    distance_m = float(getattr(ni, "maneuverDistance", 0.0) or 0.0)
    if not math.isfinite(distance_m) or distance_m < 0.0:
      return None, ""

    if maneuver_type in FORK_MANEUVER_TYPES:
      # 分叉/匝道按道路限速减速；导航与 App 都没给限速就不介入（否则会凭空调速）
      limit_kph = self._fork_limit_kph(sm, ni)
      if limit_kph <= 0.0 or distance_m > self._fork_start_m(limit_kph):
        return None, ""
      return self._target_mps(distance_m, limit_kph), "fork"

    if maneuver_type not in TURN_MANEUVER_TYPES:
      return None, ""

    modifier = str(getattr(ni, "maneuverModifier", "") or "").lower()
    if maneuver_type == "turn" and modifier not in ("left", "right", "uturn"):
      # A V1 instruction without a direction is often a straight-ahead
      # instruction (and 收费站/隧道 等通知类也走这里); do not slow down.
      return None, ""

    return self._target_mps(distance_m), "turn"

  def update(self, sm: Any, v_cruise_mps: float) -> float:
    """Return a possibly reduced cruise target in m/s."""
    self.active = False
    self.cap_mps = 0.0
    self.reason = ""
    best = float(v_cruise_mps)
    reason = ""
    try:
      turn_cap, turn_reason = self._turn_cap(sm)
      if turn_cap is not None and turn_cap < best:
        best, reason = turn_cap, turn_reason

      sdi_cap = self._sdi_cap_mps(sm)
      if sdi_cap is not None and sdi_cap < best:
        best, reason = sdi_cap, "sdi"

      if reason:
        self.active = True
        self.cap_mps = best
        self.reason = reason
        return best
      return float(v_cruise_mps)
    except (KeyError, TypeError, ValueError, AttributeError):
      return float(v_cruise_mps)
