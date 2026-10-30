from openpilot.common.test import OpenpilotTestCase

from openpilot.cereal import log
from openpilot.selfdrive.carrot.amapnavi.lane_width import LaneWidthSmoother, lane_geometry

T = [0.0, 0.5, 1.0, 1.5, 2.0]
X = [0.0, 5.0, 10.0, 15.0, 20.0]


def build(line_ys, probs=(0.9,) * 4, edge_ys=None):
  m = log.ModelDataV2.new_message()
  lines = m.init("laneLines", len(line_ys))
  for i, y in enumerate(line_ys):
    lines[i].t = T
    lines[i].x = X
    lines[i].y = [float(y)] * len(T)
  m.laneLineProbs = [float(p) for p in probs]

  if edge_ys:
    edges = m.init("roadEdges", len(edge_ys))
    for i, y in enumerate(edge_ys):
      edges[i].t = T
      edges[i].x = X
      edges[i].y = [float(y)] * len(T)
    m.roadEdgeStds = [0.1] * len(edge_ys)
  return m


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
    """carrot 不做概率过滤：几何算得出就上报，概率单独下发。"""
    m = build([-3.95, -1.61, 1.08, 3.55], probs=(0.05, 0.17, 0.08, 0.03),
              edge_ys=[-3.32, 5.73])
    lw, rw, le, re = lane_geometry(m)
    self.assertAlmostEqual(lw, 1.71, places=2)   # min(|−1.61−(−3.95)|=2.34, |−1.61−(−3.32)|=1.71)
    self.assertAlmostEqual(le, 1.71, places=2)
    self.assertAlmostEqual(rw, 2.47, places=2)   # min(|1.08−3.55|=2.47, |1.08−5.73|=4.65)
    self.assertAlmostEqual(re, 4.65, places=2)

  def test_missing_lines(self):
    """线数不足 4 条 -> 全部 None，不抛异常。"""
    m = build([-1.75, 1.75])
    self.assertEqual(lane_geometry(m), (None, None, None, None))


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
