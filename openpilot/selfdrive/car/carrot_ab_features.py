#!/usr/bin/env python3
"""B 分支两项独立巡航辅助功能 + 上路诊断日志。

功能默认全部关闭，关闭时对应代码路径直接返回，不改变原车行驶逻辑：
  1. 自动同步巡航速度 0=关 / 1=踩油门超速时同步设定巡航速度
  2. 巡航开启距离     0=关 / >0=前车距离小于该值(厘米)时自动开启巡航

参数文件: /data/carrot_state/ab_features.json
诊断日志: /data/carrot_state/ab_features_diag.log (超过 512KB 轮转为 .log.1)
"""
import json
import os
import time
import traceback
from pathlib import Path

from opendbc.car.structs import car

from openpilot.common.constants import CV

GearShifter = car.CarState.GearShifter

STATE_DIR = Path("/data/carrot_state")
PARAM_FILE = STATE_DIR / "ab_features.json"
LOG_FILE = STATE_DIR / "ab_features_diag.log"
LOG_MAX_BYTES = 512 * 1024

# 参数键 -> (最小值, 最大值, 中文说明)
PARAM_SPEC = {
  "自动同步巡航速度": (0, 1, "自动同步巡航速度"),
  "巡航开启距离": (0, 2000, "巡航开启距离"),
}
DEFAULT_PARAMS = {k: 0 for k in PARAM_SPEC}

ONROAD_SPEED_MS = 3.0          # 约 10.8 km/h，与 A 分支上路判据一致
TRIGGER_COOLDOWN_S = 3.0       # 自动触发冷却，避免连续请求
ACTIVATE_WAIT_S = 2.0          # 发出请求后等待状态机确认的时长
CONDITION_REPORT_S = 10.0      # 条件未满足时的诊断提示间隔
PARAM_REFRESH_S = 0.5

_log_throttle = {}


def _log(level: str, feature: str, msg: str, throttle: float = 1.0) -> None:
  """落盘诊断日志；任何写失败都必须静默，绝不影响车辆控制。"""
  now = time.monotonic()
  key = (level, feature, msg.split(" ")[0])
  if throttle > 0 and now - _log_throttle.get(key, -1e9) < throttle:
    return
  _log_throttle[key] = now
  try:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if LOG_FILE.exists() and LOG_FILE.stat().st_size > LOG_MAX_BYTES:
      os.replace(LOG_FILE, LOG_FILE.with_suffix(".log.1"))
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    with LOG_FILE.open("a", encoding="utf-8") as f:
      f.write(f"{ts} [{level}] [{feature}] {msg}\n")
  except Exception:
    pass


def read_params(log_errors: bool = True) -> dict:
  """读取两个参数；文件缺失或单项非法时按关闭处理并记录日志。"""
  try:
    raw = PARAM_FILE.read_text(encoding="utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
      raise ValueError("参数文件根节点不是对象")
    changed = False
    for old_key in ("上路自动激活", "自动激活巡航", "开机自动激活横向控制"):
      if old_key in data:
        data.pop(old_key)
        changed = True
    if changed:
      try:
        PARAM_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
      except Exception:
        pass
  except FileNotFoundError:
    return dict(DEFAULT_PARAMS)
  except Exception as e:
    if log_errors:
      _log("ERROR", "Params", f"读取参数文件失败: {e}，两项功能按全关处理")
    return dict(DEFAULT_PARAMS)

  out = {}
  for key, (lo, hi, _) in PARAM_SPEC.items():
    try:
      value = int(data.get(key, DEFAULT_PARAMS[key]))
      if value < lo or value > hi:
        raise ValueError(f"取值 {value} 超出范围 [{lo}, {hi}]")
      out[key] = value
    except Exception as e:
      if log_errors:
        _log("ERROR", key, f"参数非法: {data.get(key)!r} ({e})，按关闭处理")
      out[key] = DEFAULT_PARAMS[key]

  for key in data:
    if key not in PARAM_SPEC:
      _log("WARN", "Params", f"发现未知参数键: {key}", throttle=10.0)
  return out


def write_param(key: str, value: int) -> bool:
  """原子写入单个参数，供车载设置页调用。"""
  if key not in PARAM_SPEC:
    return False
  lo, hi, _ = PARAM_SPEC[key]
  try:
    value = int(value)
    if value < lo or value > hi:
      return False
    data = read_params(log_errors=False)
    data[key] = value
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = PARAM_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, PARAM_FILE)
    _log("INFO", key, f"参数已修改为 {value}", throttle=0.0)
    return True
  except Exception as e:
    _log("ERROR", key, f"写入参数失败: {e}")
    return False


def is_onroad(CS) -> bool:
  return bool(CS.canValid and CS.gearShifter == GearShifter.drive and CS.vEgo >= ONROAD_SPEED_MS)


class ABFeatures:
  """两项功能的状态机与诊断，全部运行在 card 进程内（100Hz）。"""

  def __init__(self):
    self.params = read_params(log_errors=False)
    self._last_param_read = time.monotonic()
    self._was_enabled = False
    self._cruise_dist_cooldown = 0.0
    self._cruise_dist_pending = 0.0
    self._onroad_since = 0.0
    self._cond_since = {}             # 功能 -> 首次条件未满足时间

  def _refresh_params(self, now: float) -> None:
    if now - self._last_param_read < PARAM_REFRESH_S:
      return
    self._last_param_read = now
    old = self.params
    self.params = read_params(log_errors=True)
    for key in PARAM_SPEC:
      if old[key] != self.params[key]:
        _log("INFO", key, f"参数变化: {old[key]} -> {self.params[key]}", throttle=0.0)

  def _cond_wait(self, feature: str, now: float, missing: str, throttle: float = CONDITION_REPORT_S) -> None:
    """记录某功能开启但条件未满足的诊断信息（限频，不视为故障刷屏）。"""
    if feature not in self._cond_since:
      self._cond_since[feature] = now
    if now - self._cond_since[feature] >= CONDITION_REPORT_S:
      _log("WARN", feature, f"已开启但条件未满足，未介入控制: {missing}", throttle=throttle)

  def _cond_ok(self, feature: str) -> None:
    self._cond_since.pop(feature, None)

  def pre_update(self, CS, sm, enabled: bool) -> None:
    """在 v_cruise_helper.update_v_cruise 之前调用，必要时置 CS.buttonEnable。"""
    now = time.monotonic()
    self._refresh_params(now)

    if not is_onroad(CS):
      self._onroad_since = 0.0
      self._cond_since.clear()
      self._cruise_dist_pending = 0.0
      self._was_enabled = enabled
      return

    if self._onroad_since == 0.0:
      self._onroad_since = now
      _log("INFO", "Diag", f"上路状态开始，参数={self.params}", throttle=0.0)

    self._was_enabled = enabled

    inject = False
    try:
      inject |= self._cruise_on_dist(CS, sm, enabled, now)
    except Exception as e:
      _log("ERROR", "巡航开启距离", f"运行异常已隔离: {e} | {traceback.format_exc().splitlines()[-1]}", throttle=5.0)

    if inject:
      CS.buttonEnable = True

  def _cruise_on_dist(self, CS, sm, enabled: bool, now: float) -> bool:
    threshold_cm = self.params["巡航开启距离"]
    if threshold_cm == 0:
      self._cond_ok("巡航开启距离")
      return False

    if enabled:
      self._cond_ok("巡航开启距离")
      if self._cruise_dist_pending:
        _log("INFO", "巡航开启距离", "前车距离触发激活已确认成功", throttle=0.0)
        self._cruise_dist_pending = 0.0
      return False

    missing = []
    if not CS.cruiseState.available:
      missing.append("巡航不可用")
    if CS.brakePressed or CS.gasPressed:
      missing.append("踏板占用")
    if now < self._cruise_dist_cooldown:
      missing.append("触发冷却中")

    radar_ok = bool(sm.seen.get("radarState", False)) and bool(sm.alive.get("radarState", False))
    if not radar_ok:
      missing.append("radarState 无数据")
      self._cond_wait("巡航开启距离", now, ", ".join(missing))
      return False

    lead = sm["radarState"].leadOne
    d_rel = float(lead.dRel)
    present = bool(getattr(lead, "present", False))
    if not present or d_rel <= 0.0 or d_rel > 200.0:
      _log("WARN", "巡航开启距离", f"前车距离数据异常: present={present} dRel={d_rel:.2f}m", throttle=5.0)
      self._cond_wait("巡航开启距离", now, "前车距离无效")
      return False

    if missing:
      self._cond_wait("巡航开启距离", now, ", ".join(missing))
      return False

    if d_rel >= threshold_cm * 0.01:
      self._cond_wait("巡航开启距离", now, f"前车距离 {d_rel:.1f}m >= 阈值 {threshold_cm * 0.01:.1f}m", throttle=30.0)
      return False

    self._cond_ok("巡航开启距离")
    self._cruise_dist_cooldown = now + TRIGGER_COOLDOWN_S
    self._cruise_dist_pending = now
    _log("ACTION", "巡航开启距离",
         f"发出自动激活请求 dRel={d_rel:.2f}m < 阈值 {threshold_cm * 0.01:.2f}m", throttle=0.0)
    return True

  def post_update(self, CS, v_cruise_helper, enabled: bool) -> None:
    """在 update_v_cruise 之后调用：油门同步设定速度 + 激活确认诊断。"""
    now = time.monotonic()
    if not is_onroad(CS):
      return

    try:
      self._gas_sync_speed(CS, v_cruise_helper, enabled, now)
    except Exception as e:
      _log("ERROR", "自动同步巡航速度", f"运行异常已隔离: {e} | {traceback.format_exc().splitlines()[-1]}", throttle=5.0)

    pending = self._cruise_dist_pending
    if pending and now - pending > ACTIVATE_WAIT_S:
      _log("WARN", "巡航开启距离",
           f"已发出自动激活请求，但 {ACTIVATE_WAIT_S:.0f}s 内未进入 enabled，可能被安全条件拦截", throttle=5.0)
      self._cruise_dist_pending = 0.0

  def _gas_sync_speed(self, CS, v_cruise_helper, enabled: bool, now: float) -> None:
    if self.params["自动同步巡航速度"] == 0:
      self._cond_ok("自动同步巡航速度")
      return

    if not enabled:
      self._cond_wait("自动同步巡航速度", now, "巡航未激活")
      return
    if not CS.gasPressed:
      self._cond_ok("自动同步巡航速度")
      return
    if not v_cruise_helper.v_cruise_initialized:
      self._cond_wait("自动同步巡航速度", now, "设定巡航速度未初始化")
      return

    v_ego_kph = CS.vEgo * CV.MS_TO_KPH
    if v_ego_kph <= 0.0 or v_ego_kph > 200.0:
      _log("WARN", "自动同步巡航速度", f"车速读数异常: {v_ego_kph:.1f}km/h，跳过同步", throttle=5.0)
      return

    current = v_cruise_helper.v_cruise_kph
    if v_ego_kph > current + 0.5:
      new_speed = min(max(v_ego_kph, v_cruise_helper.v_cruise_min), 145)
      self._cond_ok("自动同步巡航速度")
      v_cruise_helper.v_cruise_kph = new_speed
      v_cruise_helper.v_cruise_cluster_kph = new_speed
      _log("ACTION", "自动同步巡航速度",
           f"油门超速同步设定速度 {current:.1f} -> {new_speed:.1f}km/h (vEgo={v_ego_kph:.1f})", throttle=0.0)
    else:
      self._cond_ok("自动同步巡航速度")
