import unittest

from openpilot.selfdrive.controls.lib.side_leads import side_leads, SIDE_LEAD_MAX_D


class FakeTrack:
  """只带 side_leads 用到的字段，模拟 radard 的 Track。"""

  def __init__(self, d_rel, y_rel, v_rel=0.0, v_lead=0.0, identifier=1):
    self.dRel = d_rel
    self.yRel = y_rel
    self.vRel = v_rel
    self.vLead = v_lead
    self.vLeadK = v_lead
    self.aLeadK = 0.0
    self.aLeadTau = 0.3
    self.identifier = identifier


class TestSideLeads(unittest.TestCase):
  def test_no_points_returns_none(self):
    """没有点云（车没雷达）时必须返回两个 None，绝不能抛异常。"""
    self.assertEqual(side_leads([]), (None, None))

  def test_none_and_garbage_input(self):
    """防御性：None / 非可迭代 / 坏点都要安全退化。"""
    self.assertEqual(side_leads(None), (None, None))
    self.assertEqual(side_leads(0), (None, None))
    self.assertEqual(side_leads([None, object()]), (None, None))

  def test_in_lane_target_is_not_side_lead(self):
    """本车道内的前车归 leadOne，不算侧向。"""
    left, right = side_leads([FakeTrack(20.0, 0.3)])
    self.assertIsNone(left)
    self.assertIsNone(right)

  def test_left_and_right_picked(self):
    tracks = [FakeTrack(15.0, 3.0, identifier=7), FakeTrack(30.0, -3.0, identifier=8)]
    left, right = side_leads(tracks)
    self.assertIsNotNone(left)
    self.assertIsNotNone(right)
    self.assertAlmostEqual(left["dRel"], 15.0)
    self.assertAlmostEqual(left["yRel"], 3.0)
    self.assertTrue(left["present"])
    self.assertEqual(left["radarTrackId"], 7)
    self.assertAlmostEqual(right["dRel"], 30.0)
    self.assertAlmostEqual(right["yRel"], -3.0)
    self.assertEqual(right["radarTrackId"], 8)

  def test_nearest_on_each_side_wins(self):
    tracks = [FakeTrack(40.0, 3.0, identifier=1), FakeTrack(12.0, 3.2, identifier=2)]
    left, _ = side_leads(tracks)
    self.assertEqual(left["radarTrackId"], 2)

  def test_too_far_is_ignored(self):
    left, right = side_leads([FakeTrack(SIDE_LEAD_MAX_D + 1.0, 3.0)])
    self.assertIsNone(left)
    self.assertIsNone(right)

  def test_way_outside_lane_window_ignored(self):
    """横向 8m 已经是隔了两条道，不该算本车侧前。"""
    left, right = side_leads([FakeTrack(20.0, 8.0)])
    self.assertIsNone(left)
    self.assertIsNone(right)

  def test_lane_width_widens_window(self):
    """车道宽 5.5m 时，横向 5.0m 的目标应被算进来（窗口随车道放宽）。"""
    left, right = side_leads([FakeTrack(20.0, 5.0)], lane_width_left=4.2, lane_width_right=4.2)
    self.assertIsNotNone(left)
    self.assertAlmostEqual(left["dRel"], 20.0)

  def test_bad_lane_width_falls_back(self):
    """车道宽给 0 或离谱值时退回默认 3.6m，不抛异常。"""
    for w in (0.0, -1.0, 999.0, None):
      left, _ = side_leads([FakeTrack(20.0, 3.0)], lane_width_left=w)
      self.assertIsNotNone(left, f"lane_width={w}")

  def test_zero_distance_ignored(self):
    left, right = side_leads([FakeTrack(0.0, 3.0), FakeTrack(-5.0, -3.0)])
    self.assertIsNone(left)
    self.assertIsNone(right)


if __name__ == "__main__":
  unittest.main()
