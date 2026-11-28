"""side_leads 的判据测试。

判据对齐 carrot（controller.py 的 _display_leads + _pick_side）：
横向度量用 dPath（到模型预测路径的法向距离），不是 yRel（到车中心线）。
弯道场景是重点 —— 那里两者会给出相反的结论。
"""
import math
import unittest

from openpilot.selfdrive.controls.lib.side_leads import (
  CENTER_HALF_WIDTH_M, SIDE_MAX_DPATH_M, SIDE_MIN_DREL_M,
  d_path, model_path_polyline, side_leads,
)


class FakeTrack:
  """只带 side_leads 用到的字段，模拟 radard 的 Track。"""

  def __init__(self, drel, yrel, ident=0, vrel=0.0):
    self.dRel = float(drel)
    self.yRel = float(yrel)
    self.identifier = ident
    self.vRel = float(vrel)
    self.vLead = 0.0
    self.vLeadK = 0.0
    self.aLeadK = 0.0
    self.aLeadTau = None


def straight_path(n=33, step=5.0):
  """直行预测路径：x 从 0 往前，y 恒 0。"""
  return [i * step for i in range(n)], [0.0] * n


def arc_polyline(radius=100.0, n=33, step=5.0):
  """折线坐标系下的左转弯（y 正 = 左），也就是 d_path 的查询坐标系。"""
  pts = []
  for i in range(n):
    s = i * step
    th = s / radius
    pts.append((radius * math.sin(th), radius * (1.0 - math.cos(th))))
  return tuple(pts)


def polyline_as_model(poly):
  """折线 -> model_path_polyline 的输入（y 取反，让它取反回来）。"""
  return [p[0] for p in poly], [-p[1] for p in poly]


class TestDPath(unittest.TestCase):
  def test_straight_path_dpath_equals_yrel(self):
    p = model_path_polyline(*straight_path())
    # 直行路径下 dPath 就是 yRel（符号约定：+ = 左）
    self.assertAlmostEqual(d_path(p, 10.0, 3.0), 3.0, places=5)
    self.assertAlmostEqual(d_path(p, 10.0, -2.5), -2.5, places=5)

  def test_positive_dpath_is_left(self):
    """符号约定必须和 carrot 一致：yRel>0 -> dPath>0 -> 左。"""
    p = model_path_polyline(*straight_path())
    self.assertGreater(d_path(p, 10.0, 2.0), 0.0)
    self.assertLess(d_path(p, 10.0, -2.0), 0.0)

  def test_curve_measures_to_path_not_centerline(self):
    """弯道：目标贴着预测路径时 dPath 应等于法向偏移，而不是 yRel。"""
    poly = arc_polyline(radius=100.0)
    i = 10
    x0, y0 = poly[i]
    theta = (i * 5.0) / 100.0
    nx, ny = -math.sin(theta), math.cos(theta)     # 指向弯内侧的法向
    tx, ty = x0 + 3.0 * nx, y0 + 3.0 * ny
    self.assertAlmostEqual(abs(d_path(poly, tx, ty)), 3.0, delta=0.1)
    # 同一点的 yRel（到车中心线的横向距离）明显不是 3
    self.assertGreater(abs(ty), 3.5)

  def test_empty_path_falls_back_to_yrel(self):
    self.assertAlmostEqual(d_path((), 10.0, 2.5), 2.5)


class TestSideLeads(unittest.TestCase):
  def test_garbage_input_is_safe(self):
    self.assertEqual(side_leads([]), (None, None))
    self.assertEqual(side_leads(None), (None, None))
    self.assertEqual(side_leads(0), (None, None))
    self.assertEqual(side_leads([None, object()]), (None, None))

  def test_no_tracks_when_lidar_has_none(self):
    left, right = side_leads([], *straight_path())
    self.assertIsNone(left)
    self.assertIsNone(right)

  def test_straight_path_left_right_by_sign(self):
    left, right = side_leads(
      [FakeTrack(20.0, 3.0, 1), FakeTrack(25.0, -3.0, 2)], *straight_path())
    self.assertIsNotNone(left)
    self.assertIsNotNone(right)
    self.assertEqual(left["dRel"], 20.0)
    self.assertEqual(right["dRel"], 25.0)

  def test_center_lane_excluded(self):
    """|dPath| < 1.8 算本车道，归 leadOne/leadTwo，不该出侧前目标。"""
    left, right = side_leads([FakeTrack(20.0, 1.0)], *straight_path())
    self.assertIsNone(left)
    self.assertIsNone(right)

  def test_too_close_excluded(self):
    """dRel <= 5 不是「侧前」目标。"""
    left, right = side_leads(
      [FakeTrack(SIDE_MIN_DREL_M - 0.1, 3.0)], *straight_path())
    self.assertIsNone(left)
    self.assertIsNone(right)

  def test_too_far_from_path_excluded(self):
    """|dPath| >= 3.5 已经是隔壁第二条道了。"""
    left, right = side_leads(
      [FakeTrack(20.0, SIDE_MAX_DPATH_M + 0.5)], *straight_path())
    self.assertIsNone(left)
    self.assertIsNone(right)

  def test_picks_nearest_on_each_side(self):
    left, right = side_leads(
      [FakeTrack(30.0, 3.0, 1), FakeTrack(12.0, 3.2, 2),
       FakeTrack(18.0, -3.0, 3), FakeTrack(40.0, -3.4, 4)], *straight_path())
    self.assertEqual(left["dRel"], 12.0)
    self.assertEqual(right["dRel"], 18.0)

  def test_curve_uses_path_not_centerline(self):
    """核心回归：弯道上用 dPath 而不是 yRel，两者会给出相反结论。

    目标 A 贴着预测路径 3m（dPath≈3，该算侧前目标），但它离车中心线 14.9m
    —— 旧的 yRel 窗口 [1.8, 5.0] 会把它当成「隔两条道」直接丢掉。
    目标 B 在车正前方（yRel=0，旧判据认为在本车道），但它离预测路径 12m
    —— 用 dPath 判就该排除。
    """
    poly = arc_polyline(radius=100.0)
    i = 10
    x0, y0 = poly[i]
    theta = (i * 5.0) / 100.0
    nx, ny = -math.sin(theta), math.cos(theta)     # 指向弯内侧
    near_path = FakeTrack(x0 + 3.0 * nx, y0 + 3.0 * ny, 1)
    off_path = FakeTrack(50.0, 0.0, 2)

    left, right = side_leads([near_path, off_path], *polyline_as_model(poly))
    self.assertIsNotNone(left, "贴着预测路径的目标该被选中（旧 yRel 判据会丢掉）")
    self.assertEqual(left["radarTrackId"], 1)
    self.assertIsNone(right)

  def test_curve_far_from_path_rejected_despite_small_yrel(self):
    """yRel 看着在本车道、实际离预测路径很远的目标必须排除。"""
    poly = arc_polyline(radius=100.0)
    left, right = side_leads([FakeTrack(50.0, 0.0, 7)], *polyline_as_model(poly))
    self.assertIsNone(left)
    self.assertIsNone(right)

  def test_path_sign_matches_carrot(self):
    """dPath 符号约定必须和 carrot 一致：正 = 左。"""
    poly = model_path_polyline(*straight_path())
    self.assertGreater(d_path(poly, 10.0, 2.0), 0.0)
    left, right = side_leads([FakeTrack(20.0, 3.0, 1)], *straight_path())
    self.assertIsNotNone(left)
    self.assertIsNone(right)

  def test_no_path_degrades_to_yrel(self):
    """拿不到模型路径时退回 yRel 判据，行为与旧版一致。"""
    left, right = side_leads([FakeTrack(20.0, 3.0, 1)], None, None)
    self.assertIsNotNone(left)
    self.assertIsNone(right)


if __name__ == "__main__":
  unittest.main()
