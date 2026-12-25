"""红绿灯 / 停止标志「虚拟停止线」障碍物。

移植自 dragonpilot (dp-herizon1054) 的 ``selfdrive/controls/lib/traffic_stop.py`，
而 dp 那份本身是从 carrot (cp) 分支的 ``carrot_functions.py`` 移植来的。
本模块保留 dp 版的全部常量、纯函数与状态机（逐行对照），只做两处适配：

* 配置项走本分支已有的 ``nav_params.json``（``unified_params`` 同一份文件），
  不走 openpilot Params —— Params 的键要登记在 ``params_keys.h`` 并重编
  C++ 扩展，本分支设备上没有 scons，改完也生效不了。键：
      TrafficStop                0/1  功能开关（默认开）
      TrafficStopDistanceAdjustM -5..5 停止位置微调（米）
  两项都能在 amapnavi 的 web 配置页里改。
* 没有 dp 的 ``longitudinalPlanDP`` UI 消息，改成 ``status()`` 返回字典，
  以后要画 UI 直接取。

工作原理：完全不需要红绿灯识别模型，只用驾驶模型自己预测的行驶轨迹判读
「前方要停车」——模型把红灯/停止标志规划成停车点，预测路径末端速度趋近 0、
末端长度也变短，把这一现象当成停止线即可。检测到之后在车前放一条「虚拟停止线」：
  1. 主用：当成一辆停在那里的静止车喂给 MPC（``stop_dist_m``），由求解器算出
     一整条 jerk 受限的减速曲线，跟车减速一样平顺。
  2. 兜底：``output_v_target`` 参与 planner 的目标速度取最小，保证即使某条路径
     不看 MPC 障碍物，也有一个舒适刹车的速度上限。

dp 版相对 cp 的三处刻意分歧（本移植保留 dp 的做法）：
  * 「必须刹车才给 MPC 障碍物」是**锁存**的：本次 STOPPING 一旦到必须刹车点
    就持续给障碍物，直到离开 STOPPING/STOPPED。cp 原版每帧重判，MPC 一开始
    刹车、车速低于 v_release 就把障碍物拿掉，30~60 km/h 进场会反复启停。
  * 坡顶防护（CREST_*/UPHILL_CONFIRM_S）：上坡接近坡顶时模型看不到坡顶后方，
    预测路径变短、末端速度趋近 0，会被误判成红灯（实测 55 km/h 上坡急刹到 -2.3）。
  * 模型某一帧没判成红灯时，障碍物**保留**但按车速航位推算往前扣距离，让虚拟
    停止线固定在地面上；直接拿掉会让停止线跟着车跑，模型恢复时距离跳变、急刹。
"""
import json
import os
from collections import deque

import numpy as np

from openpilot.common.realtime import DT_MDL

# 不活跃时的目标速度哨兵值：planner 里是取最小，1e6 永远不会赢
V_TARGET_SENTINEL = 1e6

# MPC 障碍物释放阈值（m/s²）。越小越早解除；>= 2.16 保持默认时机。
# 障碍物交出门槛：降到 1.0 m/s²，让 MPC 更早拿到虚拟停止线、平缓减速，
# 避免一直不减速到临界点才一次性大脚刹车。
RELEASE_BRAKE_MPS2 = 1.0
MPC_OBSTACLE_ONLY_WHEN_MUST_BRAKE = True

# 坡顶防护：前方坡度 = 模型预测路面高度差 / 预测距离（modelV2.position.z）
CREST_GRADE_THRESHOLD = 0.015   # 前方坡度 > 1.5% 视为上坡
CREST_HOLD_S = 4.0              # 上坡信号维持秒数（坡顶时坡度会掉到 0，要延续到越过坡顶）
CREST_MIN_SPEED_KPH = 30.0      # 上坡期间且车速 > 30 km/h：不进入 STOPPING
UPHILL_CONFIRM_S = 0.5          # 上坡期间且车速 <= 30 km/h：红灯需连续判定 0.5 秒才进入
CREST_HOLD_FRAMES = round(CREST_HOLD_S / DT_MDL)
UPHILL_CONFIRM_FRAMES = round(UPHILL_CONFIRM_S / DT_MDL)

# ── 状态机状态 ────────────────────────────────────────────────────────
CRUISE, STOPPING, STOPPED = 0, 1, 2
OFF, RED, GREEN = 0, 1, 2

# ── 常量（对照 cp 原始码逐项核对）────────────────────────────────────────
TRAFFIC_STOP_ENTRY_STEERING_LIMIT_DEG = 50.0

TRAFFIC_STOP_DISTANCE_RATIO_SPEED_BP_KPH = (0.0, 100.0)
TRAFFIC_STOP_DISTANCE_RATIO = (1.0, 0.7)
TRAFFIC_STOP_DISTANCE_FADE_BP_M = (0.0, 50.0)

COMFORT_BRAKE_BASE = 2.4          # m/s²
STOPPING_BRAKE_DISCOUNT = 0.9     # 只在 STOPPING 时打折，STOPPED 不打折

STOPPED_SPEED_MS = 0.3            # 单帧触发，不做去抖
STOPPED_GRACE_FRAMES = round(0.5 / DT_MDL)       # STOPPED 后 0.5s 绿灯冷却
GREEN_CONFIRM_FRAMES = round(0.2 / DT_MDL)       # 红灯无去抖，绿灯需要 4 帧 @20Hz
GAS_SUPPRESS_FRAMES = round(10.0 / DT_MDL)       # 踩油门取消后 10s 内不再检测

RECALIBRATE_MIN_DISTANCE_M = 10.0  # 只在大于该距离时重新锁定航位推算累加器

# 前车「取消」门槛。cp 原始码这里是 2.0，且刻意跟「进入」判断（只要有任何前车
# 就阻止，不比距离）用不同条件——这是 cp 的既有设计。2.0 太紧会让最终跟车距离
# 卡在 2m 附近，调大到 4.0 让边界情况下最终距离更宽松，同时保留「前车距离要够
# 接近虚拟停止点才视为同一个相关物体」的判断精神。实际最终距离还会叠加
# long_mpc 的 get_safe_obstacle_distance()/LEAD_DANGER_FACTOR 这层软性惩罚。
CANCEL_LEAD_MARGIN_M = 4.0

MEDIAN_WINDOW = 3
MOVING_AVG_WINDOW = 15
MODEL_V_WINDOW = 10

RATE_LIMIT_CLOSING_MARGIN_M = 0.5  # 只限制逼近速度；后退立即生效

STOP_SIGN_MAX_SPEED_KPH = 82.0
STOP_SIGN_DETECT_DIST_BP_KPH = (60.0, 80.0)
STOP_SIGN_DETECT_DIST_M = (120.0, 150.0)
STOP_SIGN_LATERAL_TOLERANCE_M = 5.0

# 固定的相机到车头保杠修正（不可调），用户微调叠加在其之上
CAMERA_TO_FRONT_M = -1.5

PARAM_POLL_FRAMES = round(1.0 / DT_MDL)  # 1s / 20 帧

# ── 配置（nav_params.json，amapnavi web 配置页可改）────────────────────────
SETTINGS_ENABLED_KEY = "TrafficStop"
SETTINGS_DISTANCE_KEY = "TrafficStopDistanceAdjustM"
SETTINGS_DEFAULTS = {
  SETTINGS_ENABLED_KEY: 1,
  SETTINGS_DISTANCE_KEY: 0,
}


def _default_settings_path() -> str:
  here = os.path.dirname(os.path.abspath(__file__))
  return os.path.realpath(os.path.join(here, "..", "..", "carrot", "amapnavi", "nav_params.json"))


def load_settings(path: str | None = None) -> dict:
  """读 nav_params.json，缺失的键用默认值补齐；文件坏了也不影响主流程。"""
  data = dict(SETTINGS_DEFAULTS)
  try:
    with open(path or _default_settings_path(), encoding="utf-8") as f:
      data.update(json.load(f))
  except (OSError, ValueError):
    pass
  return data


# ── 纯函数（与 cp 官方 test_traffic_stop.py 的数值逐项对齐）──────────────────

def is_traffic_stop_entry_allowed(steering_angle_deg: float) -> bool:
  """方向盘转角过大说明是在转弯，不是在接近停止线。只阻止**新**进入
  STOPPING，不影响已经激活的停车。"""
  return abs(steering_angle_deg) < TRAFFIC_STOP_ENTRY_STEERING_LIMIT_DEG


def get_traffic_stop_reference_speed(v_ego_kph: float, previous_reference_kph: float | None) -> float:
  """锁存本次停车过程中见过的最高车速，单调不减。"""
  return max(0.0, v_ego_kph, previous_reference_kph or 0.0)


def get_virtual_traffic_stop_distance(model_distance: float, v_ego_kph: float) -> float:
  """车速越快，刹车起始点拉得越早（0 kph 100%、100 kph 70%），但最后 50m 内
  比例会淡回 100%，所以无论多快进场，最终都停在正确位置。"""
  distance_ratio = np.interp(v_ego_kph, TRAFFIC_STOP_DISTANCE_RATIO_SPEED_BP_KPH, TRAFFIC_STOP_DISTANCE_RATIO)
  applied_ratio = np.interp(model_distance, TRAFFIC_STOP_DISTANCE_FADE_BP_M, [1.0, distance_ratio])
  return max(0.0, model_distance * applied_ratio)


def get_traffic_stop_obstacle_distance(stop_distance: float, distance_adjust: float) -> float:
  """套用（固定物理修正 + 用户微调）。整条链路只准调用一次——cp 的老 bug
  就是这里被调用两次或一次没调。"""
  return max(0.0, stop_distance + distance_adjust)


def check_model_stopping(hist: deque, stop_sign_count: int, start_sign_count: int, state: int,
                         v_cruise: float, model_v_traj, v_ego: float, a_ego: float,
                         model_x_end: float, model_y_end: float, d_rel: float) -> tuple[int, int, int]:
  """返回 (traffic_state, new_stop_sign_count, new_start_sign_count)。"""
  v_ego_kph = v_ego * 3.6

  hist.append(model_v_traj[-1])
  model_v = sum(hist) / len(hist)

  start_sign = model_v > 5.0 or model_v > (model_v_traj[0] + 2)

  if v_ego_kph < 1.0:
    stop_sign = model_x_end < 20.0 and model_v < 10.0
  elif v_ego_kph < STOP_SIGN_MAX_SPEED_KPH:
    max_detect_dist = np.interp(model_v_traj[0] * 3.6, STOP_SIGN_DETECT_DIST_BP_KPH, STOP_SIGN_DETECT_DIST_M)
    stop_sign = (
      model_x_end < d_rel - 3.0 and
      model_x_end < max_detect_dist and
      (model_v < 3.0 or model_v < model_v_traj[0] * 0.7) and
      abs(model_y_end) < STOP_SIGN_LATERAL_TOLERANCE_M
    )
    if v_cruise != 0 and state == CRUISE and a_ego < -1.0:
      stop_sign = False
  else:
    stop_sign = False

  stop_sign_count = stop_sign_count + 1 if stop_sign else 0
  start_sign_count = start_sign_count + 1 if (start_sign and not stop_sign) else 0

  if stop_sign_count * DT_MDL > 0.0:
    return RED, stop_sign_count, start_sign_count
  if start_sign_count * DT_MDL > 0.2:
    return GREEN, stop_sign_count, start_sign_count
  return OFF, stop_sign_count, start_sign_count


class TrafficStopController:
  """有状态控制器。每个 planner 周期（20Hz）调用一次 update()。"""

  def __init__(self, settings_path: str | None = None):
    self.settings_path = settings_path or _default_settings_path()
    self.is_enabled = False
    self.distance_adjust_m = 0.0
    self._poll_frame = 0
    self._poll_params(force=True)

    self.state = CRUISE
    self.stop_sign_count = 0
    self.start_sign_count = 0
    self.model_v_hist: deque = deque(maxlen=MODEL_V_WINDOW)

    # median(3) -> moving-average(15)，跨停车事件不清空
    self._median_hist: deque = deque(maxlen=MEDIAN_WINDOW)
    self._avg_hist: deque = deque(maxlen=MOVING_AVG_WINDOW)
    self.stop_model_x_raw = 0.0
    self.stop_model_x_rl = 0.0

    self.reference_speed_kph = 0.0
    self.actual_stop_distance = 0.0
    self.gas_suppress_frames = 0
    self.stopped_grace_frames = 0

    self.stop_dist_m: float | None = None        # 给 MPC：闸门后的障碍物距离（None = 不给）
    self.near_stop_dist_m: float | None = None   # 给「接近停止线」判断：不受闸门影响
    self._obstacle_latched = False               # 本次 STOPPING 是否已到必须刹车点
    self.uphill_hold_frames = 0                  # 坡顶防护：最近 CREST_HOLD_S 内是否出现上坡
    self.ahead_grade = 0.0
    self.output_v_target = V_TARGET_SENTINEL
    self.output_a_target = 0.0

  def _poll_params(self, force: bool = False) -> None:
    self._poll_frame += 1
    if not force and self._poll_frame < PARAM_POLL_FRAMES:
      return
    self._poll_frame = 0
    data = load_settings(self.settings_path)
    self.is_enabled = bool(int(data.get(SETTINGS_ENABLED_KEY, 1)))
    self.distance_adjust_m = float(np.clip(float(data.get(SETTINGS_DISTANCE_KEY, 0)), -5, 5))

  def status(self) -> dict:
    """给 UI / 调试用的快照。"""
    return {
      "available": bool(self.is_enabled),
      "enable": bool(self.is_enabled),
      "action": self.state != CRUISE,
      "braking": self.state == STOPPING and self.stop_dist_m is not None,
      "state": self.state,
      "stopDist": None if self.stop_dist_m is None else float(self.stop_dist_m),
      "nearStopDist": None if self.near_stop_dist_m is None else float(self.near_stop_dist_m),
      "vTarget": float(self.output_v_target),
      "aTarget": float(self.output_a_target),
    }

  def _reset(self):
    self.state = CRUISE
    self.stop_sign_count = 0
    self.start_sign_count = 0
    self.actual_stop_distance = 0.0
    self.reference_speed_kph = 0.0
    self.stopped_grace_frames = 0
    self.stop_dist_m = None
    self.near_stop_dist_m = None
    self._obstacle_latched = False
    self.output_v_target = V_TARGET_SENTINEL
    self.output_a_target = 0.0

  def _update_stop_model_x(self, raw_x: float, v_ego: float) -> tuple[float, float]:
    self._median_hist.append(raw_x)
    median_val = float(np.median(self._median_hist))
    self._avg_hist.append(median_val)
    stop_model_x_raw = float(np.mean(self._avg_hist))

    max_step = v_ego * DT_MDL + RATE_LIMIT_CLOSING_MARGIN_M
    if stop_model_x_raw < self.stop_model_x_rl:
      stop_model_x_rl = max(stop_model_x_raw, self.stop_model_x_rl - max_step)
    else:
      stop_model_x_rl = stop_model_x_raw  # 后退：不限速
    return stop_model_x_raw, stop_model_x_rl

  def update(self, model_v2, car_state, radar_state, v_ego: float, a_ego: float, v_cruise: float):
    self._poll_params()

    if not self.is_enabled:
      self._reset()
      return

    model_x_traj = model_v2.position.x
    model_y_traj = model_v2.position.y
    model_v_traj = model_v2.velocity.x
    if len(model_x_traj) < 2 or len(model_v_traj) == 0 or len(model_y_traj) == 0:
      self.stop_dist_m = None
      self.near_stop_dist_m = None
      self.output_v_target = V_TARGET_SENTINEL
      self.output_a_target = 0.0
      return
    model_x_end = model_x_traj[-1]

    # 坡顶防护：前方坡度（模型预测路面高度差 / 预测距离）
    model_z_traj = getattr(model_v2.position, "z", ())  # 缺高度数据时视为平路，防护不作用
    if len(model_z_traj) == len(model_x_traj):
      self.ahead_grade = (model_z_traj[-1] - model_z_traj[0]) / max(model_x_end, 1.0)
    else:
      self.ahead_grade = 0.0
    if self.ahead_grade > CREST_GRADE_THRESHOLD:
      self.uphill_hold_frames = CREST_HOLD_FRAMES
    elif self.uphill_hold_frames > 0:
      self.uphill_hold_frames -= 1

    lead = radar_state.leadOne
    # 注意用 present，不是 status —— status 是旧版 openpilot 的字段名，我们这个
    # schema 的 LeadData 里已经没有它了。直接读 status 会抛 AttributeError，让
    # plannerd 整个崩溃重启循环，一个 longitudinalPlan 都发不出来（实车表现是
    # 「打开红灯停车之后完全不减速」）；而 is_enabled=False 时 update() 在上面就
    # 早退了，碰不到这一行，所以关掉开关反而一切正常，极具迷惑性。
    lead_present = bool(getattr(lead, "present", False))
    d_rel = lead.dRel if lead_present else 1000.0

    steering_angle_deg = car_state.steeringAngleDeg
    gas_pressed = car_state.gasPressed
    left_blinker = car_state.leftBlinker

    self.stop_model_x_raw, self.stop_model_x_rl = self._update_stop_model_x(model_x_traj[-2], v_ego)

    traffic_state, self.stop_sign_count, self.start_sign_count = check_model_stopping(
      self.model_v_hist, self.stop_sign_count, self.start_sign_count, self.state,
      v_cruise, model_v_traj, v_ego, a_ego, model_x_end, model_y_traj[-1], d_rel)

    if gas_pressed and self.state == STOPPING:
      self.gas_suppress_frames = GAS_SUPPRESS_FRAMES
    elif self.gas_suppress_frames > 0:
      self.gas_suppress_frames -= 1

    # 前车取消：用距离门槛判断（cp 原始码的设计），不是「只要有任何前车就取消」
    lead_cancels = lead_present and (d_rel - self.stop_model_x_raw) < CANCEL_LEAD_MARGIN_M

    if self.state == CRUISE:
      entry_allowed = is_traffic_stop_entry_allowed(steering_angle_deg)
      # 坡顶防护：上坡期间车速 > 30 km/h 不进入；<= 30 km/h 需红灯连续判定 UPHILL_CONFIRM_S
      uphill = self.uphill_hold_frames > 0
      crest_ok = not uphill or (v_ego * 3.6 <= CREST_MIN_SPEED_KPH and self.stop_sign_count >= UPHILL_CONFIRM_FRAMES)
      if (not lead_present and traffic_state == RED and
          entry_allowed and self.gas_suppress_frames == 0 and crest_ok):
        self.state = STOPPING
        self._obstacle_latched = False
        self.reference_speed_kph = get_traffic_stop_reference_speed(v_ego * 3.6, None)
        self.actual_stop_distance = get_virtual_traffic_stop_distance(
          self.stop_model_x_rl, self.reference_speed_kph)

    elif self.state == STOPPING:
      if gas_pressed:
        self.state = CRUISE
      elif lead_cancels:
        self.state = CRUISE
      elif traffic_state == GREEN:
        self.state = CRUISE
      else:
        self.reference_speed_kph = get_traffic_stop_reference_speed(v_ego * 3.6, self.reference_speed_kph)
        candidate = get_virtual_traffic_stop_distance(self.stop_model_x_rl, self.reference_speed_kph)
        if candidate > RECALIBRATE_MIN_DISTANCE_M:
          self.actual_stop_distance = candidate
        if v_ego < STOPPED_SPEED_MS:
          self.state = STOPPED
          self.stopped_grace_frames = STOPPED_GRACE_FRAMES

    elif self.state == STOPPED:
      if gas_pressed:
        self.state = CRUISE
      elif lead_cancels:
        self.state = CRUISE
      else:
        if self.stopped_grace_frames == 0:
          if traffic_state == GREEN and not left_blinker:
            self.state = CRUISE
        self.stopped_grace_frames = max(0, self.stopped_grace_frames - 1)

    # 障碍物释放与上面的状态机转移相互独立，不能共用同一条复位路径
    if self.state == CRUISE:
      self.actual_stop_distance = 0.0
      self.reference_speed_kph = 0.0
      self.stopped_grace_frames = 0
      self.stop_dist_m = None
      self.near_stop_dist_m = None
      self._obstacle_latched = False
      self.output_v_target = V_TARGET_SENTINEL
      self.output_a_target = 0.0
      return

    self.actual_stop_distance = max(0.0, self.actual_stop_distance - v_ego * DT_MDL)

    if traffic_state in (OFF, GREEN):
      self.actual_stop_distance = 0.0
      self.output_v_target = V_TARGET_SENTINEL
      self.output_a_target = 0.0
      # 模型这一帧没判成红灯时，障碍物「保留」但按车速航位推算往前扣距离，
      # 让虚拟停止线固定在地面上。直接 return 会把「相对本车距离」冻结在上一帧，
      # 停止线等于跟着车一起往前跑；模型恢复红灯时距离又瞬间跳回真值，MPC 被迫急刹。
      # 刻意不拿掉障碍物：这几帧 v_target 已是哨兵值，障碍物是唯一约束。
      if self.near_stop_dist_m is not None:
        self.near_stop_dist_m = max(0.0, self.near_stop_dist_m - v_ego * DT_MDL)
        if self.state == STOPPING and not self._obstacle_latched:
          # 闸门照常判断：推算期间若已到必须刹车点，一样锁存并交出障碍物
          v_release = (2 * RELEASE_BRAKE_MPS2 * max(self.near_stop_dist_m - 1.0, 0.0)) ** 0.5
          if v_release < v_ego:
            self._obstacle_latched = True
        if self.state == STOPPED or self._obstacle_latched or not MPC_OBSTACLE_ONLY_WHEN_MUST_BRAKE:
          self.stop_dist_m = self.near_stop_dist_m
      return  # 状态不在此回退，只通过上面的转移回退

    self.stop_model_x_rl = self.stop_model_x_raw  # 正在主动停车：每帧强制同步

    contribution = 0.0 if self.actual_stop_distance > 0.0 else self.stop_model_x_rl
    stop_dist = max(0.0, contribution + self.actual_stop_distance)
    # 用户微调取负号：正值 -> 障碍物拉近 -> 停更后面（符合设置说明）
    stop_dist = get_traffic_stop_obstacle_distance(stop_dist, CAMERA_TO_FRONT_M - self.distance_adjust_m)
    self.stop_dist_m = stop_dist
    self.near_stop_dist_m = stop_dist

    if self.state == STOPPED:
      self.output_v_target = 0.0
      self.output_a_target = 0.0
    else:
      comfort_brake = COMFORT_BRAKE_BASE * STOPPING_BRAKE_DISCOUNT
      v_limited = ((2 * comfort_brake * max(stop_dist - 1.0, 0.0)) ** 0.5
                   if stop_dist < 300.0 else float('inf'))
      if v_limited < v_ego:
        self.output_v_target = v_limited
        self.output_a_target = -comfort_brake
      else:
        # 还没到舒适刹车阈值之前不做速度限制
        self.output_v_target = V_TARGET_SENTINEL
        self.output_a_target = 0.0

      # 障碍物闸门：在以 RELEASE_BRAKE_MPS2 减速才停得住之前不给 MPC 障碍物
      # （远处模型距离不准，延后到较近处才开始刹）。到必须刹车点后锁存到本次
      # 停车结束，避免一开始刹车又被放掉。
      v_release = ((2 * RELEASE_BRAKE_MPS2 * max(stop_dist - 1.0, 0.0)) ** 0.5
                   if stop_dist < 300.0 else float('inf'))
      if v_release < v_ego:
        self._obstacle_latched = True
      if MPC_OBSTACLE_ONLY_WHEN_MUST_BRAKE and not self._obstacle_latched:
        self.stop_dist_m = None
