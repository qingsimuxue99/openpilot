#!/usr/bin/env python3
"""跟停 / 下坡制动辅助。

把三件互相配合的事集中在一个新文件里，尽量不改上游文件；外部只需要两个调用点
（每个 1~2 行，见文件末尾注释）：

  1. 静止/低速前车：comfort_brake × 0.8，期望跟车距离前移（cpv9 既有行为）
     - 期望距离 = v^2/(2·comfort_brake) + t_follow·v + stop_distance
     - 15.7 m/s 时 76 m -> 89 m，相当于提前约 0.8 s 开始制动
  2. 跟车/停车场景放宽规划减速度下限：-2.0 -> -3.0
     - 平路跟停需要约 1.8 m/s^2，-2.0 只是刚好够；下坡还要再吃掉 0.5~1.0
     - 只放宽"允许范围"，不影响无前车时的巡航手感
  3. 坡度前馈补偿：用 aEgo 与下发命令的稳态差值估计 g·sin(theta)，加回请求
     - 车端把加速度请求按平地标定执行，下坡时 a_actual ≈ a_req + g·sin(theta)
     - 实测事故日志里长期存在 +0.89 m/s^2 的差值（约 5% 坡）
     - 估计量必须和"实际下发的命令"比较，否则补偿会自我抵消

调参：Web 页面「参数设置 → 制动辅助(下坡)」实时生效（amapnavi/nav_params.html），
本模块每秒重读一次 amapnavi/nav_params.json：
  BrakingAssistEnable  0/1               默认 1，整体开关（0 = 完全回到原车纵向）
  GradeCompEnable      0/1               默认 1，只关坡度补偿
  GradeCompMax         百分之一 m/s^2    默认 150 (1.5)，估计量限幅
文件缺失或值非法时回落到本文件顶部的常量。

调试：每 0.5 秒把内部状态写到 /dev/shm/braking_assist.json，车上看：
  cat /dev/shm/braking_assist.json
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL

DEBUG_PATH = Path('/dev/shm/braking_assist.json')
# Web「参数设置 → 制动辅助(下坡)」写的就是这个文件（amapnavi/UnifiedParams）。
NAV_PARAMS_PATH = Path(__file__).resolve().parent / 'amapnavi' / 'nav_params.json'

# --- 跟车减速度下限 ---
A_CRUISE_MIN = -2.0          # 与 longitudinal_planner 里的同名常量保持一致
A_CRUISE_MIN_FOLLOW = -3.0   # 有近距/慢速前车时允许的更深制动
FOLLOW_LEAD_GAP_S = 6.0      # 前车在 v_ego*6 秒的距离内开始放宽
FOLLOW_LEAD_GAP_MIN = 120.0  # 但至少 120 米
FOLLOW_LEAD_GAP_FADE = 2.0   # 到 2 倍的"近距"之外完全回到 -2.0，线性过渡
MIN_ACCEL_SLEW = 1.0         # m/s^2/s，下限本身的变化速率限制，避免阶跃

# --- 静止/低速前车 ---
SLOW_LEAD_V = 5.0            # m/s，约 18 km/h，低于它完全生效
SLOW_LEAD_V_FADE = 7.0       # m/s，高于它完全不生效，中间线性过渡
SLOW_LEAD_COMFORT_FACTOR = 0.8

# --- 坡度估计 ---
GRADE_TAU_ATTACK = 1.0       # 估计值变大（进入下坡）时的跟随时间常数，秒
GRADE_TAU_RELEASE = 4.0      # 估计值变小时的释放时间常数，秒，防抖
GRADE_MAX = 1.5              # 估计量限幅，m/s^2
GRADE_MIN_SPEED = 2.0        # 低于这个车速不更新估计（含停车抖动）
GRADE_DECAY_TAU = 3.0        # 条件不满足时估计值回零的时间常数，秒


class BrakingAssist:
  def __init__(self):
    self.params = Params()
    self._count = 0
    self._load_params()

    self.grade = 0.0        # 估计的坡度加速度，m/s^2，下坡为正
    self._sent = None       # 上一周期实际下发的加速度命令（补偿后）
    self.min_bound = A_CRUISE_MIN  # 当前生效的规划减速度下限（带速率限制）
    self.last_debug: dict[str, float] = {}

  def _load_params(self) -> None:
    # 这三个键不在 params_pyx 的白名单里，写系统参数会被拒，所以 Web 页面
    # （amapnavi/nav_params.json）是唯一生效的入口；文件缺失、字段类型不对时
    # 回落到本文件顶部的常量，保证任何情况下行为都是确定的。
    data = self._read_nav_params()
    self.enable = self._pick_bool(data, "BrakingAssistEnable", True)
    self.enable_grade = self._pick_bool(data, "GradeCompEnable", True)
    hundredths = self._pick_number(data, "GradeCompMax")
    self.max_grade = (hundredths * 0.01 if hundredths is not None and 10 <= hundredths <= 300
                      else GRADE_MAX)

  def _read_nav_params(self) -> dict:
    try:
      with NAV_PARAMS_PATH.open('r', encoding='utf-8') as f:
        data = json.load(f)
      return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
      return {}

  def _pick_bool(self, data: dict, name: str, default: bool) -> bool:
    if name in data:
      raw = data[name]
      if isinstance(raw, bool):
        return raw
      try:
        return bool(int(raw))
      except (TypeError, ValueError):
        pass
    return self._bool_param(name, default)

  def _pick_number(self, data: dict, name: str):
    if name in data:
      try:
        return float(data[name])
      except (TypeError, ValueError):
        pass
    try:
      return self.params.get_float(name)
    except Exception:
      return None

  def _bool_param(self, name: str, default: bool) -> bool:
    try:
      raw = self.params.get(name)
    except Exception:
      return default
    if raw in (None, b''):
      return default
    return raw not in (b'0', b'false', b'False')

  # ------------------------------------------------------------------ 前车相关
  def _slow_weight(self, v_lead: float) -> float:
    """前车越慢权重越大：<=5 m/s 为 1，>=7 m/s 为 0，中间线性过渡。"""
    span = max(SLOW_LEAD_V_FADE - SLOW_LEAD_V, 1e-6)
    return float(min(max((SLOW_LEAD_V_FADE - v_lead) / span, 0.0), 1.0))

  def _gap_weight(self, d_rel: float, v_ego: float) -> float:
    """前车越近权重越大：近距为 1，两倍近距之外为 0。"""
    gap_full = max(FOLLOW_LEAD_GAP_MIN, v_ego * FOLLOW_LEAD_GAP_S)
    gap_zero = gap_full * FOLLOW_LEAD_GAP_FADE
    return float(min(max((gap_zero - d_rel) / max(gap_zero - gap_full, 1e-6), 0.0), 1.0))

  def _lead_weight(self, radar_state, v_ego: float) -> float:
    if not self.enable:
      return 0.0
    lead = radar_state.leadOne
    if not lead.status:
      return 0.0
    return max(self._slow_weight(lead.vLead), self._gap_weight(lead.dRel, v_ego))

  def comfort_brake_factor(self, radar_state) -> float:
    """静止/低速前车时收紧舒适制动，让期望跟车距离变长（按前车速度平滑过渡）。"""
    if not self.enable:
      return 1.0
    lead = radar_state.leadOne
    if not lead.status:
      return 1.0
    weight = self._slow_weight(lead.vLead)
    return 1.0 - weight * (1.0 - SLOW_LEAD_COMFORT_FACTOR)

  def min_accel(self, radar_state, v_ego: float, dt: float = 0.05) -> float:
    """规划减速度下限：前车越近/越慢越深，并按速率限制平滑过去。

    这里只放宽"允许范围"，不直接下发制动，所以斜坡本身不会造成顿挫；
    加速率限制是为了避免 MPC 可行域突变时让 aTarget 跳一下。
    """
    target = A_CRUISE_MIN + self._lead_weight(radar_state, v_ego) * (A_CRUISE_MIN_FOLLOW - A_CRUISE_MIN)
    step = MIN_ACCEL_SLEW * max(dt, 1e-3)
    self.min_bound += min(max(target - self.min_bound, -step), step)
    return self.min_bound

  # ------------------------------------------------------------------ 坡度补偿
  def _update_grade(self, v_ego: float, a_ego: float, gas_pressed: bool,
                    brake_pressed: bool, long_active: bool) -> None:
    valid = (self.enable and self.enable_grade and long_active and self._sent is not None
             and v_ego > GRADE_MIN_SPEED and not gas_pressed and not brake_pressed
             and math.isfinite(a_ego) and math.isfinite(self._sent))
    if valid:
      # 用"实际下发的命令"做基准：a_ego - sent >=> g·sin(theta)，与估计值本身无关，
      # 若改用补偿前的值，补偿会自我抵消、估计收敛到 0。
      error = max(-self.max_grade, min(self.max_grade, a_ego - self._sent))
      # 快跟随、慢释放：进入下坡立刻补，退出时慢慢回零，避免来回抖
      tau = GRADE_TAU_ATTACK if error > self.grade else GRADE_TAU_RELEASE
      alpha = 1. - math.exp(-DT_CTRL / tau)
      self.grade += alpha * (error - self.grade)
    else:
      # 松开油门/踩刹车/低速时放弃外推，慢慢回零
      self.grade -= self.grade * (1. - math.exp(-DT_CTRL / GRADE_DECAY_TAU))

  def apply(self, accel: float, cs, long_active: bool, limit_min: float) -> float:
    """在下发 actuators.accel 之前调用：估计坡度并把它加回请求。"""
    self._count += 1
    if self._count % 100 == 0:
      self._load_params()

    if accel is None or not math.isfinite(accel):
      return accel

    self._update_grade(cs.vEgo, cs.aEgo, cs.gasPressed, cs.brakePressed, long_active)

    compensation = self.grade if (self.enable and self.enable_grade) else 0.0
    out = float(accel) - compensation
    if math.isfinite(limit_min):
      out = max(limit_min, out)      # 不请求超出执行层能力的加速度
    self._sent = out

    if self._count % 50 == 0:
      self._publish(float(accel), out, cs)
    return out

  def _publish(self, accel: float, out: float, cs) -> None:
    self.last_debug = {
      'grade': round(self.grade, 3),
      'min_bound': round(self.min_bound, 3),
      'cmd_in': round(accel, 3),
      'cmd_out': round(out, 3),
      'aEgo': round(float(cs.aEgo), 3) if math.isfinite(cs.aEgo) else 0.0,
      'vEgo': round(float(cs.vEgo), 2),
      'enable': int(self.enable),
      'grade_enable': int(self.enable_grade),
    }
    try:
      DEBUG_PATH.write_text(json.dumps(self.last_debug), encoding='utf-8')
    except OSError:
      pass
