"""左右车道宽 / 到路沿距离的估算（对齐 carrot-wip）。

carrot 在 ``modelV2.meta`` 里写了三个 fork 专有字段，本分支没有，只能现场算：

    meta.laneWidthLeft            <- DH.left.lane_width
    meta.laneWidthRight           <- DH.right.lane_width
    meta.distanceToRoadEdgeLeft   <- DH.left.dist_to_edge
    meta.distanceToRoadEdgeRight  <- DH.right.dist_to_edge

它们来自 carrot 的 ``desire_lib/lane_math.calculate_lane_width()``：::

    t = 1.0
    current_lane_y   = interp(t, T_IDXS, current_lane.y)   # 本车道边线
    lane_y           = interp(t, T_IDXS, lane.y)           # 外侧线
    road_edge_y      = interp(t, T_IDXS, road_edge.y)      # 路沿
    distance_to_lane = |current_lane_y - lane_y|
    distance_to_edge = |current_lane_y - road_edge_y|
    lane_width       = min(distance_to_lane, distance_to_edge)

线序（与 DesireHelper 里的调用一致）::

    left : outer=laneLines[0], current=laneLines[1], edge=roadEdges[0]
    right: outer=laneLines[3], current=laneLines[2], edge=roadEdges[1]

注意 carrot **不做概率过滤**：只要几何上算得出就上报，概率字段
(``l_lane_prob`` 等) 单独发给 App 自行判断。这里保持一致。
carrot 另外对 lane_width 做了 1 秒滑动平均（deque maxlen=1/DT_MDL），
本模块保持无状态，不做平滑。
"""

import time
from collections import deque

import numpy as np

from openpilot.selfdrive.modeld.constants import ModelConstants

T_IDXS = list(ModelConstants.T_IDXS)   # 与 carrot lane_math 用同一套标称时间轴
T_SAMPLE = 1.0       # s  carrot 固定取未来 1 秒处的横向偏移
SMOOTH_WINDOW_S = 1.0  # s  carrot: deque(maxlen=1/DT_MDL)，即 1 秒滑动平均


def _interp_y(line, ts, t=T_SAMPLE):
  """按给定时间轴取某条线在 t 时刻的横向偏移；数据不足返回 None。"""
  try:
    ys = list(line.y)
    ts = list(ts)
  except (AttributeError, TypeError):
    return None
  if len(ys) < 2 or len(ys) != len(ts):
    return None
  if t <= ts[0]:
    return float(ys[0])
  if t >= ts[-1]:
    return float(ys[-1])
  return float(np.interp(t, ts, ys))


def _y_at(line, t=T_SAMPLE):
  """取某条线在 t 时刻的横向偏移；数据不足返回 None。

  插值用 ``ModelConstants.T_IDXS``，**不用** ``line.t``。与 carrot 的
  ``desire_lib/lane_math.calculate_lane_width`` 逐字对齐::

      current_lane_y = np.interp(t, ModelConstants.T_IDXS, current_lane.y)

  ``line.t`` 装的是 ``LINE_T_IDXS``（fill_model_msg 按**当前 plan**算出来的
  实际到达时间），和 carrot 用的固定标称时间轴不是一回事，取到的不是同一个
  采样点。而且 plan 不前进时（停车/低速）``LINE_T_IDXS`` 会被填成 10s，
  此时插值会夹到 y[0] —— 拿到的是车头正下方，不是 1 秒后。
  """
  return _interp_y(line, T_IDXS, t)


def _side(modelV2, outer_idx, cur_idx, edge_idx):
  """返回 (车道宽, 到路沿距离)，单位米；算不出的项为 None。

  与 carrot ``desire_lib/lane_math.calculate_lane_width`` 逐字对齐::

      distance_to_lane       = |current_lane_y - lane_y|
      distance_to_road_edge  = |current_lane_y - road_edge_y|
      lane_width             = min(distance_to_lane, distance_to_road_edge)

  正常几何下路沿在外侧、distance_to_road_edge 更大，min 取到的就是
  distance_to_lane。min 是给「没有相邻车道、路沿就是边界」那种窄路兜底的。
  """
  lines = modelV2.laneLines
  edges = modelV2.roadEdges
  if cur_idx >= len(lines):
    return None, None

  cur_y = _y_at(lines[cur_idx])
  if cur_y is None:
    return None, None

  lane_y = _y_at(lines[outer_idx]) if outer_idx < len(lines) else None
  edge_y = _y_at(edges[edge_idx]) if edge_idx < len(edges) else None

  dist_lane = abs(cur_y - lane_y) if lane_y is not None else None
  dist_edge = abs(cur_y - edge_y) if edge_y is not None else None

  if dist_lane is None and dist_edge is None:
    width = None
  elif dist_lane is None:
    width = dist_edge
  elif dist_edge is None:
    width = dist_lane
  else:
    width = min(dist_lane, dist_edge)     # carrot: min(distance_to_lane, distance_to_edge)

  return width, dist_edge


def lane_geometry(modelV2):
  """返回 ``(左车道宽, 右车道宽, 左到路沿, 右到路沿)``，单位米。

  对应 carrot 的 laneWidthLeft / laneWidthRight /
  distanceToRoadEdgeLeft / distanceToRoadEdgeRight；算不出的项为 None。
  """
  try:
    if len(modelV2.laneLines) < 4:
      return None, None, None, None
  except (AttributeError, TypeError):
    return None, None, None, None

  wl, el = _side(modelV2, 0, 1, 0)     # 左侧：line0 / line1 / edge0
  wr, er = _side(modelV2, 3, 2, 1)     # 右侧：line3 / line2 / edge1
  return wl, wr, el, er


class LaneWidthSmoother:
  """车道宽 1 秒滑动平均（对齐 carrot 的 lane_width_queue）。

  carrot 用 ``deque(maxlen=1/DT_MDL)`` 对 lane_width 做 O(1) 滑动平均，
  **只平滑宽度，不平滑 distanceToRoadEdge**（后者 carrot 一直是原始值）。
  这里按时间窗口而不是帧数，这样调用频率变化（modeld 20Hz / amapnavi 10Hz）
  都仍然是"最近 1 秒"的均值。
  """

  def __init__(self, window_s: float = SMOOTH_WINDOW_S):
    self.window_s = window_s
    self._left = deque()
    self._right = deque()

  def _mean(self, q, now, value):
    if value is not None:
      q.append((now, float(value)))
    while q and now - q[0][0] > self.window_s:
      q.popleft()
    if not q:
      return None
    return sum(v for _, v in q) / len(q)

  def update(self, left, right, now=None):
    """传入本帧原始宽度，返回平滑后的 ``(left, right)``。"""
    if now is None:
      now = time.monotonic()
    return self._mean(self._left, now, left), self._mean(self._right, now, right)

