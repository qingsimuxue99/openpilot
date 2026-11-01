"""lane_geometry 的计算测试。

距离算法与 carrot ``desire_lib/lane_math.calculate_lane_width`` 对齐，这里用
同一组输入跑两边做数值对照，确保下发给 app 的车道宽 / 到路沿距离没问题。
"""
import numpy as np

from openpilot.common.test import OpenpilotTestCase

from openpilot.cereal import log
from openpilot.selfdrive.carrot.amapnavi.lane_width import LaneWidthSmoother, lane_geometry, _y_at
from openpilot.selfdrive.modeld.constants import ModelConstants

T = list(ModelConstants.T_IDXS)          # 33 点标称时间轴
N = len(T)
X = list(ModelConstants.X_IDXS)


def build(line_ys, probs=(0.9,) * 4, edge_ys=None, bad_t=None):
  """造一个 modelV2。line_ys / edge_ys 每项是该线在全部采样点上的 y 序列或常数。"""
  m = log.ModelDataV2.new_message()
  lines = m.init("laneLines", len(line_ys))
  for i, y in enumerate(line_ys):
    lines[i].t = bad_t if bad_t is not None else T
    lines[i].x = X
    lines[i].y = [float(y)] * N if isinstance(y, (int, float)) else [float(v) for v in y]
  m.laneLineProbs = [float(p) for p in probs]

  if edge_ys:
    edges = m.init("roadEdges", len(edge_ys))
    for i, y in enumerate(edge_ys):
      edges[i].t = bad_t if bad_t is not None else T
      edges[i].x = X
      edges[i].y = [float(y)] * N if isinstance(y, (int, float)) else [float(v) for v in y]
    m.roadEdgeStds = [0.1] * len(edge_ys)
  return m


def carrot_reference(current_y, lane_y, edge_y, t=1.0):
  """照抄 carrot lane_math.calculate_lane_width 的三条距离（不含 min 外的返回值）。"""
  cur = np.interp(t, T, current_y)
  lane = np.interp(t, T, lane_y)
  edge = np.interp(t, T, edge_y)
  return abs(cur - lane), abs(cur - edge)


class TestLaneGeometry(OpenpilotTestCase):

  def test_normal(self):
    """线与路沿都正常：宽取 min(线间距, 到路沿)，到路沿单独给。"""
    m = build([-5.25, -1.75, 1.75, 5.25], edge_ys=[-6.0, 6.0])
    lw, rw, le, re = lane_geometry(m)
    self.assertAlmostEqual(lw, 3.5, places=2)    # min(3.5, 4.25)
    self.assertAlmostEqual(rw, 3.5, places=2)
    self.assertAlmostEqual(le, 4.25, places=2)   # |-1.75 - (-6.0)|
    self.assertAlmostEqual(re, 4.25, places=2)   # |1.75 - 6.0|

  def test_road_edge_closer_than_lane(self):
    """路沿比外侧线更近时，宽度取路沿距离（carrot 的 min 语义）。"""
    m = build([-5.0, -1.75, 1.75, 5.0], edge_ys=[-3.0, 3.0])
    lw, rw, le, re = lane_geometry(m)
    self.assertAlmostEqual(lw, 1.25, places=2)   # 路沿更近
    self.assertAlmostEqual(rw, 1.25, places=2)

  def test_without_road_edges(self):
    """没有 roadEdges 时只用线间距，到路沿为 None。"""
    m = build([-5.25, -1.75, 1.75, 5.25])
    lw, rw, le, re = lane_geometry(m)
    self.assertAlmostEqual(lw, 3.5, places=2)
    self.assertAlmostEqual(rw, 3.5, places=2)
    self.assertIsNone(le)
    self.assertIsNone(re)

  def test_no_prob_filtering(self):
    """几何算得出就上报，概率单独下发，不做过滤。"""
    m = build([-3.95, -1.61, 1.08, 3.55], probs=(0.05, 0.17, 0.08, 0.03),
              edge_ys=[-3.32, 5.73])
    lw, rw, le, re = lane_geometry(m)
    self.assertAlmostEqual(lw, 1.71, places=2)   # min(2.34, 1.71)
    self.assertAlmostEqual(le, 1.71, places=2)
    self.assertAlmostEqual(rw, 2.47, places=2)   # min(2.47, 4.65)
    self.assertAlmostEqual(re, 4.65, places=2)

  def test_missing_lines(self):
    """线数不足 4 条 -> 全部 None，不抛异常。"""
    m = build([-1.75, 1.75])
    self.assertEqual(lane_geometry(m), (None, None, None, None))

  def test_matches_carrot_lane_math(self):
    """与 carrot calculate_lane_width 的三条距离逐点数值一致。"""
    cur_y = np.linspace(-1.75, -1.20, N)     # 本车道左线，随时间略偏
    outer_y = np.linspace(-5.25, -4.60, N)
    edge_y = np.linspace(-6.00, -5.10, N)
    m = build([outer_y, cur_y, 1.75, 5.25], edge_ys=[edge_y, 6.0])

    lw, rw, le, re = lane_geometry(m)
    dist_lane, dist_edge = carrot_reference(cur_y, outer_y, edge_y)

    self.assertAlmostEqual(le, dist_edge, places=4)
    self.assertAlmostEqual(lw, min(dist_lane, dist_edge), places=4)

  def test_line_t_is_ignored(self):
    """必须用 ModelConstants.T_IDXS，不能用 line.t（那是 LINE_T_IDXS）。

    fill_model_msg 把 line.t 填成按**当前 plan** 算出的实际到达时间，和 carrot
    lane_math 用的固定标称时间轴不是一回事；plan 不前进时它还会被填成 10s，
    插值会夹到 y[0]（车头正下方），拿到的根本不是 1 秒后。
    """
    # y 沿时间线性变化，取值完全由「t=1.0 落在哪个采样点」决定
    ramp = [float(v) for v in np.linspace(0.0, 32.0, N)]
    sane = build([ramp, ramp, ramp, ramp], edge_ys=[ramp, ramp])
    lw_sane, _, le_sane, _ = lane_geometry(sane)

    # line.t 全是 10s（停车时 plan 不前进的样子）—— 结果必须一模一样
    stuck = build([ramp, ramp, ramp, ramp], edge_ys=[ramp, ramp],
                  bad_t=[10.0] * N)
    lw_stuck, _, le_stuck, _ = lane_geometry(stuck)

    self.assertAlmostEqual(lw_sane, lw_stuck, places=6)
    self.assertAlmostEqual(le_sane, le_stuck, places=6)

    # 而且取到的就是 np.interp(1.0, T_IDXS, y) —— 和 carrot lane_math 同一个式子
    expected = float(np.interp(1.0, T, ramp))
    self.assertAlmostEqual(_y_at(sane.laneLines[0]), expected, places=6)


class TestLaneWidthSmoother(OpenpilotTestCase):
  """1 秒滑动平均（对齐 carrot 的 deque(maxlen=1/DT_MDL)）。"""

  def test_mean_within_window(self):
    s = LaneWidthSmoother(window_s=1.0)
    s.update(3.0, 3.0, now=0.0)
    s.update(3.4, 3.4, now=0.5)
    left, right = s.update(3.8, 3.8, now=0.9)
    self.assertAlmostEqual(left, 3.4, places=3)
    self.assertAlmostEqual(right, 3.4, places=3)

  def test_old_samples_dropped(self):
    s = LaneWidthSmoother(window_s=1.0)
    s.update(1.0, 1.0, now=0.0)
    left, right = s.update(3.0, 3.0, now=1.5)   # 0 秒那个样本已超出窗口
    self.assertAlmostEqual(left, 3.0, places=3)
    self.assertAlmostEqual(right, 3.0, places=3)

  def test_none_skipped(self):
    s = LaneWidthSmoother(window_s=1.0)
    s.update(3.0, None, now=0.0)
    left, right = s.update(None, 3.6, now=0.2)
    self.assertAlmostEqual(left, 3.0, places=3)
    self.assertAlmostEqual(right, 3.6, places=3)

  def test_empty_returns_none(self):
    s = LaneWidthSmoother()
    left, right = s.update(None, None, now=0.0)
    self.assertIsNone(left)
    self.assertIsNone(right)
