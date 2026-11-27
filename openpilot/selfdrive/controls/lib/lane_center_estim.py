"""车道宽度自适应回中修正器（默认关闭，不影响普通模式）

目标
----
在**不抽动方向盘**的前提下，按车道宽度自适应地把车**慢慢**拉回车道中心附近。

原理
----
1. 用近端左右车道线到车体的横向距离，估计车辆相对车道中心的偏移 ``off``；
2. 用车道宽 ``w`` 做归一化，使窄道与宽道的行为一致；
3. **只修正超出安全余量的部分**：余量随车道宽缩放，
   即"修到安全区"而不是死磕几何中点 —— 这是不抽动、不来回拉扯的关键；
4. 三重平滑：目标一阶低通(τ) + 修正曲率变化率限制 + 修正曲率幅值上限；
   另有 controlsd 既有 ``clip_curvature`` 的 ISO jerk 限制兜底；
5. 门控不满足（车道线不可信 / 变道 / 低速 / 横向未激活）时，
   修正量**平滑衰减到 0**，而不是突然归零。

符号约定（已用实车日志交叉验证，见《车道居中_日志验证结论.md》）
------------------------------------------------------------------
* 车道线 y：**右为正**（laneLines[1]=左线, laneLines[2]=右线）
* ``center_y`` = (左线y + 右线y)/2 = **车道中心相对车体的位置，右为正**
  ⇒ ``center_y > 0`` 表示中心在车右侧，即**车偏左**
* ``desired_curvature``：**正 = 右转**（依据：corr(实际曲率, 中心y) = -0.520，
  而 corr(转向角, 中心y) = +0.522，转向角正 = 左转 ⇒ 曲率正 = 右转）
* ⇒ 车偏左（center_y > 0）时需要**右转** ⇒ 修正曲率取 **正**
  ``kappa_center = +gain * 2 * excess * sign(center_y) / lookahead²``
  （"车相对中心的偏移·左为正" 与 center_y 是同一个量，两个反号互相抵消）
* 若实车验证发现方向相反，把参数 ``LatCenterSign`` 设为 -1 即可，**无需改代码**。
"""

import json
import os

import numpy as np

from openpilot.common.filter_simple import FirstOrderFilter, MyMovingAverage
from openpilot.selfdrive.controls.lib.lane_center_params_sync import sync_params_to_state
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL


class LaneCenterEstimator:
  # --- 参数读取：不依赖 openpilot Params 的键白名单 ---
  # 新参数若未注册进 common/params_keys.h，Params().get_float 会抛 UnknownKeyName
  # （且未注册键的文件每次开机都会被 unlink）。因此这里按
  #   ① /data/params/d/<key> 文件 → ② carrot_settings.json 里的默认值 → ③ 内置默认
  # 的顺序取值，任何一级缺失都安全降级，绝不抛异常打断横向控制。
  _CATALOG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'carrot_settings.json')
  _PARAMS_DIRS = ('/data/params/d', os.path.expanduser('~/.openpilot/params/d'))
  _catalog_cache = None
  _catalog_mtime = 0.0
  _STATE_FILE = '/data/carrot_state/lat_center_params.json'
  _state_cache = None
  _raw_seen = {}

  def __init__(self):
    try:
      self.params = Params()
    except Exception:
      self.params = None

    # --- 参数（默认值 0 = 整条通道关闭）---
    self.gain = 0.0           # 修正力度 0~1（参数 0~100）
    self.tau = 1.2            # 目标低通时间常数 (s)
    self.fix_time = 6.0       # 期望修正时间常数 T (s)：把"超出死区的量"在 T 秒内修回来
    self.margin_ratio = 0.06  # 安全余量占车道宽比例
    self.margin_min = 0.30    # 安全余量下限 (m)（须 ≥ 车道线定位噪声，否则自激）
    self.max_kappa = 0.0015   # 修正曲率上限 (rad/m)（仿真：0.004 会饱和过冲→极限环）
    self.max_accel = 0.08     # 期望横向加速度上限 (m/s²)
    self.rate_limit = 0.0004  # 修正曲率每帧变化上限 (rad/m)
    self.min_width = 2.4      # 车道宽合理区间 (m)
    self.max_width = 4.6
    self.min_prob = 0.30      # 左右线原始置信度下限（实测原始概率 p05≈0.01 均值≈0.5~0.6）
    self.max_std = 0.50       # 左右线标准差上限（实测 std 分布 0.19~0.49）
    self.min_speed = 5.0      # 启用最低车速 (m/s)
    self.sign = 1.0           # 修正方向，-1 可手动翻转
    self.agree_m = 0.60       # 模型路径与车道几何的最大允许偏差 (m)，超出=模型在主动避让
    self.agree_dist = 6.0     # 比较用的前视距离 (m)
    self.max_lead = 0.30      # 速度前馈预测量的限幅 (m) —— 提供阻尼又不会被尖峰放大

    # --- 状态 ---
    # ★ 两级估计：先用中值移动平均去尖刺（车道线定位噪声实测 0.15~0.5m），
    #   再低通。单纯低通对白噪声的抑制远不如中值，会把测量噪声直接变成方向盘抖动。
    self.off_med = MyMovingAverage(21, 0.0)   # 21 帧 ≈ 0.21s
    self.off_f = FirstOrderFilter(0.0, 1.2, DT_CTRL)
    self.doff_f = FirstOrderFilter(0.0, 1.2, DT_CTRL)
    self.kap_f = FirstOrderFilter(0.0, 1.2, DT_CTRL)
    self.kappa = 0.0
    self.engaged = False
    self.prev_off_raw = 0.0
    self.off_pred = 0.0
    self.prev_center = None
    self.frames = 0

    # --- 观测量（调试/日志用）---
    self.center_y = 0.0
    self.width = 0.0
    self.off = 0.0
    self.norm = 0.0
    self.margin = 0.0
    self.excess = 0.0
    self.valid = False
    self.can_fix = False
    self.display_valid = False
    self.gated = False
    self.sign_warn = False
    self.model_dev = 0.0
    self.single_side = False
    self.limit = 0.75
    self.danger = 0.0

    self._read_countdown = 0

  # ------------------------------------------------------------------ 参数
  @classmethod
  def _catalog(cls):
    """carrot_settings.json 的默认值目录（按 mtime 缓存）。"""
    try:
      mtime = os.path.getmtime(cls._CATALOG_PATH)
    except Exception:
      return {}
    if cls._catalog_cache is None or mtime != cls._catalog_mtime:
      try:
        with open(cls._CATALOG_PATH, encoding='utf-8') as f:
          data = json.load(f)
        cls._catalog_cache = {p['name']: p.get('default') for p in data.get('params', [])}
        cls._catalog_mtime = mtime
      except Exception:
        cls._catalog_cache = {}
    return cls._catalog_cache

  def _param(self, key: str, kind: str, fallback):
    """按 文件 → 持久化 state → catalog 默认 → Params API → 内置默认 的顺序取值。

    ① /data/params/d/<key>：用户通过 UI/网页改的值（若该键已注册进
       common/params_keys.h 才会被保留；未注册的键每次开机会被 unlink）
    ② /data/carrot_state/lat_center_params.json：设备侧持久化副本（开机不被清理）
    ③ carrot_settings.json 里的默认值
    ④ openpilot Params API（仅当键已注册）
    ⑤ 代码内置默认
    任何一级缺失都安全降级，绝不抛异常打断横向控制。
    """
    raw = None
    for d in self._PARAMS_DIRS:
      try:
        with open(os.path.join(d, key), encoding='utf-8') as f:
          txt = f.read().strip()
        if txt:
          raw = txt
          break
      except Exception:
        continue
    if raw is not None:
      try:
        val = int(raw) if kind == 'i' else float(raw)
        self._raw_seen[key] = raw
        return val
      except Exception:
        pass

    val = self._state().get(key)
    if val is not None:
      try:
        return int(val) if kind == 'i' else float(val)
      except Exception:
        pass

    val = self._catalog().get(key)
    if val is not None:
      try:
        return int(val) if kind == 'i' else float(val)
      except Exception:
        pass
    if self.params is not None:
      try:
        return (self.params.get_int(key) if kind == 'i' else self.params.get_float(key))
      except Exception:
        pass
    return fallback

  # ---------- 持久化 state ----------
  @classmethod
  def _state(cls):
    if cls._state_cache is None:
      try:
        with open(cls._STATE_FILE, encoding='utf-8') as f:
          cls._state_cache = json.load(f)
      except Exception:
        cls._state_cache = {}
    return cls._state_cache

  @classmethod
  def _persist_state(cls):
    """把 params/d 里读到的值写进 state 文件（开机不会被清理）。

    实际写盘交给共享模块 lane_center_params_sync，
    这样 UI（常驻进程，未点火时也在跑）和 controlsd 共用同一份逻辑，不会各写各的。
    """
    if not cls._raw_seen:
      return
    try:
      sync_params_to_state(keys=tuple(cls._raw_seen.keys()))
    except Exception:
      pass

  def read_params(self):
    p = self.params
    self.gain = self._param("LatCenterGain", 'f', 0.0) * 0.01   # 100 = 标准力度
    self.tau = max(0.1, self._param("LatCenterTauMs", 'f', 1200.0) * 0.001)   # ms → s
    self.fix_time = max(1.0, self._param("LatCenterFixTimeS", 'f', 120.0) * 0.1)  # 0.1s → s
    self.margin_ratio = self._param("LatCenterMarginPct", 'f', 60.0) * 0.001
    self.margin_min = max(0.0, self._param("LatCenterMarginCm", 'f', 30.0) * 0.01)
    self.max_kappa = self._param("LatCenterMaxKappa", 'f', 15.0) * 0.0001
    self.max_accel = self._param("LatCenterMaxAccel", 'f', 80.0) * 0.001
    self.rate_limit = self._param("LatCenterRateLimit", 'f', 40.0) * 0.00001  # → 0.0004 rad/m per frame
    self.min_width = max(1.5, self._param("LatCenterMinWidthCm", 'f', 240.0) * 0.01)
    self.max_width = max(self.min_width + 0.5, self._param("LatCenterMaxWidthCm", 'f', 460.0) * 0.01)
    self.min_prob = self._param("LatCenterMinProb", 'f', 30.0) * 0.01
    self.max_std = self._param("LatCenterMaxStd", 'f', 50.0) * 0.01
    self.min_speed = self._param("LatCenterMinSpeed", 'f', 50.0) * 0.1
    self.agree_m = max(0.0, self._param("LatCenterModelAgreeM", 'f', 60.0) * 0.01)
    self.agree_dist = max(2.0, self._param("LatCenterAgreeDistM", 'f', 60.0) * 0.1)
    sign_param = self._param("LatCenterSign", 'i', 0)
    self.sign = -1.0 if sign_param < 0 else 1.0
    self.off_f.update_alpha(self.tau)
    self.doff_f.update_alpha(self.tau)
    self.kap_f.update_alpha(self.tau)
    self._persist_state()

  # ------------------------------------------------------------------ 几何
  @staticmethod
  def lane_geometry(model_v2):
    """取近端左右车道线 → (center_y, width, prob_l, prob_r, std_l, std_r)。

    ★ 符号约定（已用 roadEdges 独立验证，238739 帧，差值符号 100% 一致）：
      **车道线 y = 右正**（左线 y 负、右线 y 正）。
      `laneLines[1]` = 左线，`laneLines[2]` = 右线。
      ⇒ `center_y > 0` 表示车道中心在车**右侧**，即**车偏左**。
      ⇒ 修正方向：车偏左 ⇒ 需右转 ⇒ desired_curvature 取**正**。

    只取 **近端**（index 0）：实测远端车道线会发散到几十米，远端不可用。
    单侧识别弱时，用默认车道宽 3.0m 补全另一侧（沿用 carrot 轮胎轨迹 UI 的思路，
    符号已按右正约定修正）。
    """
    lanes = model_v2.laneLines
    if len(lanes) < 4:
      return None
    ll, rl = lanes[1], lanes[2]
    if len(ll.y) < 1 or len(rl.y) < 1:
      return None
    probs = list(model_v2.laneLineProbs)
    stds = list(model_v2.laneLineStds)
    if len(probs) < 3 or len(stds) < 3:
      return None

    left_y = float(ll.y[0])
    right_y = float(rl.y[0])
    if not (-8.0 < left_y < 8.0) or not (-8.0 < right_y < 8.0):
      return None

    # 到两侧车道线的横向距离（都取正数）
    left_m = -left_y
    right_m = right_y

    # 单侧识别弱 → 用默认车道宽补全
    if probs[1] < 0.3 and probs[2] > 0.3:
      left_m = 3.0 - right_m
    elif probs[2] < 0.3 and probs[1] > 0.3:
      right_m = 3.0 - left_m

    total = left_m + right_m
    if total < 0.5:
      total = 3.0
    center_y = (right_m - left_m) / 2.0
    return center_y, total, float(probs[1]), float(probs[2]), float(stds[1]), float(stds[2])

  # ------------------------------------------------------------------ 主循环
  def update(self, model_v2, v_ego, lane_change_active: bool = False, active: bool = True) -> float:
    """返回要叠加到 desired_curvature 上的修正曲率 (rad/m)。"""
    self.frames += 1
    if self._read_countdown <= 0:
      self._read_countdown = 10
      self.read_params()
    else:
      self._read_countdown -= 1

    # ★ 状态估计与「是否真的在修正」解耦：
    #   即使 gain=0（修正器关闭）或横向未激活，UI 的状态条也要能显示
    #   「当前偏了多少 / 车道线可不可信」，否则只能显示默认的"不可判"。
    #   ⇒ 这里先算几何与门控，把 valid/offset/danger 等状态填好；
    #   真正的修正量在下面 gain<=0 时才被抑制。
    geom = self.lane_geometry(model_v2) if model_v2 is not None else None
    if geom is None:
      self.valid = False
      self.gated = True
      self._decay_to_zero()
      if model_v2 is None or not active:
        return 0.0
      return self._decay_to_zero()
    center_y, width, prob_l, prob_r, std_l, std_r = geom

    self.center_y = center_y
    self.width = width

    # ---- 门控：分两层 ----
    #   data_ok  = 车道线数据本身可信（置信度/稳定度/宽度都合格）
    #             ⇒ UI 可以显示偏移量（哪怕车速低、正在变道）
    #   can_fix  = data_ok 且当前允许修正（车速够、不在变道）
    #             ⇒ 才允许输出修正曲率
    both_ok = prob_l >= self.min_prob and prob_r >= self.min_prob
    one_ok = (prob_l >= self.min_prob) or (prob_r >= self.min_prob)
    self.single_side = one_ok and not both_ok
    data_ok = one_ok \
        and std_l <= self.max_std and std_r <= self.max_std \
        and self.min_width <= width <= self.max_width
    can_fix = data_ok \
        and (not lane_change_active) \
        and v_ego >= self.min_speed
    # valid ＝「可以拿来做修正」（严格）
    self.valid = data_ok
    self.can_fix = can_fix

    # ★ display_valid ＝「UI 值得显示这个偏移量」（宽松）。
    #   严格门限 min_prob=30% / max_std=50 在实车上会让状态条频繁跳到
    #   「车道线不可信」（实测原始概率 p05≈0.01、均值 0.50~0.62，p05 附近的帧很多），
    #   看着很跳。UI 显示用宽松门限，修正仍用严格门限 —— 两边解耦。
    loose_prob = max(0.05, self.min_prob * 0.5)
    loose_std = min(1.0, self.max_std * 1.3)
    self.display_valid = (
      (prob_l >= loose_prob or prob_r >= loose_prob)
      and std_l <= loose_std and std_r <= loose_std
      and 1.5 <= width <= 6.5)

    # 偏移量（用于 UI 显示）：即使门控没过也给出测量值，
    # 这样 UI 能显示"偏了多少但当前不可信"，而不是一片空白。
    off_raw = center_y
    off_med = self.off_med.process(off_raw, median=True)
    self.off = off_med
    limit = max(0.1, width / 2.0 - 0.9)
    self.limit = limit
    self.danger = abs(off_med) / limit

    # ---- 修正器本身：关闭 / 未激活 ⇒ 不输出修正量（但保留 valid 供 UI 显示）----
    if self.gain <= 0.0 or model_v2 is None or not active:
      self.gated = not can_fix
      self.engaged = False
      return self._decay_to_zero(clear_valid=False)

    if not can_fix:
      self.gated = True
      return self._decay_to_zero(clear_valid=False)
    self.gated = False

    # ---- ★ 模型优先门控：模型路径明显偏离车道几何 ⇒ 模型在主动避让/让行 ----
    #   此时必须让模型说了算，暂停居中修正，否则会把车拉回中心、正撞障碍。
    if not self._model_agrees(model_v2):
      self.gated = True
      return self._decay_to_zero()

    # ---- 归一化 + 安全余量模型（滞回）----
    # 符号：center_y = 车道中心相对车的位置，**右为正**。
    #   center_y > 0 ⇒ 中心在车右侧 ⇒ 车偏左 ⇒ 需要**右转**（desired_curvature 正）。
    #   因此「车相对中心的偏移，左为正」正好等于 +center_y（两个反号互相抵消）。
    # off_med / limit / danger 已在上面（状态估计段）算好，这里只做滤波与修正量。
    d_off = (off_med - self.prev_off_raw) / DT_CTRL
    d_off = float(np.clip(d_off, -3.0, 3.0))   # ★ 限幅：车道线跳变/启动瞬间的尖峰会
    self.prev_off_raw = off_med                #   经 τ 放大后把 κ 顶到上限
    self.doff_f.update(d_off)

    off = self.off_f.update(off_med)  # ② 低通：目标平滑，不抽动
    self.off = off

    # ★ 速度前馈预测：低通有 τ 秒滞后，若只按"当前偏移"修正会过冲 → 极限环振荡。
    #   预测量**限幅后参与定量**（提供阻尼、提前收手），但限幅很紧，
    #   否则启动/车道线跳变的尖峰会经 τ 放大，把 κ 顶到上限 → 大幅过冲。
    lead = float(np.clip(self.doff_f.x * self.tau, -self.max_lead, self.max_lead))
    off_eff = off + lead
    self.off_pred = off_eff
    dir_sign = 1.0 if (off + lead) > 0 else -1.0

    # 死区随车道宽缩放：宽道的容错空间更大
    margin_in = max(self.margin_min, self.margin_ratio * width)
    if self.single_side:
      margin_in *= 1.5      # 单侧降级：中心估计靠 3.0m 默认宽推出来，精度差 → 死区放大
    margin_out = margin_in * 0.4         # 滞回带下限，防止在阈值附近来回抖
    self.margin = margin_in
    abs_off = abs(off_eff)               # 定量用「实测 + 限幅预测」

    danger = abs_off / limit
    self.danger = danger

    if self.engaged:
      # 已经在修正：只有回到滞回带内才停
      excess = abs_off - margin_out
    else:
      # 未在修正：必须超出进入阈值才开始
      excess = abs_off - margin_in
    self.excess = excess

    if excess <= 0.0 and danger < 1.0:
      self.engaged = False
      # 还在安全区 → 不修（避免中心附近来回拉扯）
      return self._decay_to_zero()
    self.engaged = True
    self.norm = min(1.0, excess / max(width, 1e-3))

    # ---- 期望横向加速度 → 曲率 ----
    # 圆弧近似：横向偏移 ≈ κ·s²/2 ⇒ 要在时间 T 内修回 excess，所需横向加速度
    #   a = 2·excess / T²      （与速度无关 ⇒ 30km/h 与 80km/h 修正节奏一致）
    # 再由 a = κ·v² 反解曲率：κ = a / v²
    # ★ 这样参数化保证 **κ 不会因速度低而饱和**（饱和 = bang-bang = 振荡根源）。
    a_des = 2.0 * excess / (self.fix_time ** 2)
    a_des = min(a_des, self.max_accel)
    # 快要压线了 → 紧急模式，力度加倍（仍受 max_kappa 限幅兜底）
    urgency = 2.0 if danger >= 1.0 else 1.0
    kappa_cmd = self.gain * urgency * self.sign * dir_sign * a_des / max(v_ego ** 2, 25.0)
    kappa_cmd = float(np.clip(kappa_cmd, -self.max_kappa, self.max_kappa))

    # ---- 平滑 + 变化率限制 ----
    kap = self.kap_f.update(kappa_cmd)
    kap = float(np.clip(kap, self.kappa - self.rate_limit, self.kappa + self.rate_limit))
    self.kappa = kap
    self._sign_check(center_y)
    return kap

  # ------------------------------------------------------------------ 工具
  def _model_agrees(self, model_v2) -> bool:
    """模型路径是否仍贴着车道几何。

    carrot fork 的**横向避让完全由模型路径表达**（`PathOffset=0`，没有别的横向
    注入点），模型绕障时路径会明显偏离车道几何中心。此时若还做居中修正，
    就会把车拉回中心、正面撞上障碍 ⇒ 必须让模型说了算。

    判据：模型路径在 ``agree_dist`` 前视处的 y 与该处车道几何中心的 y 之差。
    两者同属模型输出坐标系，可直接相减。
    """
    if self.agree_m <= 0:
      return True
    lanes = model_v2.laneLines
    pos = model_v2.position
    n = min(len(lanes[1].y), len(lanes[2].y), len(pos.y), len(pos.x))
    if n < 4:
      return True
    idx = None
    for i in range(n):
      if pos.x[i] >= self.agree_dist:
        idx = i
        break
    if idx is None:
      idx = n - 1
    lane_center = (float(lanes[1].y[idx]) + float(lanes[2].y[idx])) / 2.0
    dev = abs(float(pos.y[idx]) - lane_center)
    self.model_dev = dev
    return dev <= self.agree_m

  def _decay_to_zero(self, clear_valid: bool = True) -> float:
    """门控失效时平滑退到 0（不突然归零）。

    clear_valid=False 用于「修正器关闭但状态仍可显示」的场景：
    此时 valid 表示「车道线数据可信」，与修正器开不开无关，
    不能因为退到 0 就把它清掉（否则 UI 永远显示"不可判"）。
    """
    kap = self.kap_f.update(0.0)
    kap = float(np.clip(kap, self.kappa - self.rate_limit, self.kappa + self.rate_limit))
    self.kappa = kap
    if clear_valid:
      self.valid = False
    return kap

  def _sign_check(self, center_y_now: float) -> None:
    """方向诊断：修正生效后中心偏移应变小；变大则提示符号可能反了。

    只记录告警，**不自动翻转** —— 翻转请改参数 LatCenterSign。
    """
    prev = self.prev_center
    self.prev_center = center_y_now
    if prev is None or abs(prev) < 0.20 or abs(center_y_now) < 0.20:
      return
    if abs(center_y_now) > abs(prev) + 0.03:
      self.sign_warn = True
