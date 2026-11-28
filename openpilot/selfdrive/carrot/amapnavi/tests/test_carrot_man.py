"""carrot_man 的解析逻辑测试（对齐 carrot 的 CarrotServ.update）。"""
import unittest

from openpilot.selfdrive.carrot.amapnavi.carrot_man import NaviState, TURN_TYPE_MAP


class TestRoadLimit(unittest.TestCase):
  """carrot 的两个特殊编码 + 6 次去抖。"""

  def _feed(self, state, value, times=6):
    for _ in range(times):
      state.update({"nRoadLimitSpeed": value})

  def test_plain_value_after_debounce(self):
    s = NaviState()
    self._feed(s, 60, times=5)
    self.assertEqual(s.nRoadLimitSpeed, 30)     # 还差一次，没采纳
    self._feed(s, 60, times=1)
    self.assertEqual(s.nRoadLimitSpeed, 60)

  def test_encoded_over_200(self):
    """>200 表示 (v-20)/10，例如 500 -> 48。"""
    s = NaviState()
    self._feed(s, 500)
    self.assertEqual(s.nRoadLimitSpeed, 48)

  def test_120_kept_as_is(self):
    """不再做 120→115 的下修（那是 carrot 给限速控制留的安全余量）。"""
    s = NaviState()
    self._feed(s, 120)
    self.assertEqual(s.nRoadLimitSpeed, 120)

  def test_over_130_capped(self):
    """>130 只给 130。"""
    s = NaviState()
    self._feed(s, 140)
    self.assertEqual(s.nRoadLimitSpeed, 130)

  def test_sdi_limit_capped(self):
    """SDI 限速同样封顶 130。"""
    s = NaviState()
    # SDI 与道路限速是同一帧下来的（update() 只在含 nRoadLimitSpeed 的帧里解析 SDI）
    s.update({"nRoadLimitSpeed": 60, "nSdiType": 1, "nSdiSpeedLimit": 140, "nSdiDist": 500})
    self.assertEqual(s.xSpdLimit, 130)

  def test_non_positive_becomes_30(self):
    s = NaviState()
    self._feed(s, 0)
    self.assertEqual(s.nRoadLimitSpeed, 30)


class TestSDI(unittest.TestCase):
  def test_basic(self):
    s = NaviState()
    s.update({"nRoadLimitSpeed": 80, "nSdiType": 1, "nSdiSpeedLimit": 70, "nSdiDist": 300})
    self.assertEqual(s.xSpdType, 1)
    self.assertEqual(s.xSpdLimit, 70)
    self.assertEqual(s.xSpdDist, 300)

  def test_section_uses_block_distance(self):
    """区间测速（blockType 2/3）用 blockDist 覆盖，类型记为 4。"""
    s = NaviState()
    s.update({"nRoadLimitSpeed": 80, "nSdiType": 2, "nSdiSpeedLimit": 60, "nSdiDist": 900,
              "nSdiBlockType": 2, "nSdiBlockDist": 400})
    self.assertEqual(s.xSpdType, 4)
    self.assertEqual(s.xSpdDist, 400)
    self.assertEqual(s.xSpdLimit, 60)

  def test_speed_bump(self):
    s = NaviState()
    s.update({"nRoadLimitSpeed": 50, "nSdiType": 22, "nSdiPlusType": 22,
              "nSdiPlusSpeedLimit": 30, "nSdiPlusDist": 120})
    self.assertEqual(s.xSpdType, 22)
    self.assertEqual(s.xSpdLimit, 30)
    self.assertEqual(s.xSpdDist, 120)

  def test_none_when_no_sdi(self):
    s = NaviState()
    s.update({"nRoadLimitSpeed": 80, "nSdiType": -1, "nSdiSpeedLimit": 0})
    self.assertEqual(s.xSpdType, -1)
    self.assertEqual(s.xSpdLimit, 0)
    self.assertEqual(s.xSpdDist, 0)


class TestTBT(unittest.TestCase):
  def test_left_turn(self):
    s = NaviState()
    s.update({"nRoadLimitSpeed": 60, "nTBTTurnType": 12, "nTBTDist": 200})
    self.assertEqual(s.xTurnInfo, 1)
    self.assertEqual(s.xDistToTurn, 200)

  def test_uturn_and_arrive(self):
    self.assertEqual(TURN_TYPE_MAP[14], 7)
    self.assertEqual(TURN_TYPE_MAP[201], 8)

  def test_unknown_turn_code(self):
    s = NaviState()
    s.update({"nRoadLimitSpeed": 60, "nTBTTurnType": 999, "nTBTDist": 200})
    self.assertEqual(s.xTurnInfo, -1)
    self.assertEqual(s.xDistToTurn, 0)

  def test_next_distance_accumulates(self):
    """下一转的距离是当前段 + 下一段（carrot: nTBTDistNext + nTBTDist）。"""
    s = NaviState()
    s.update({"nRoadLimitSpeed": 60,
              "nTBTTurnType": 12, "nTBTDist": 200,
              "nTBTTurnTypeNext": 13, "nTBTDistNext": 500})
    self.assertEqual(s.xTurnInfoNext, 2)
    self.assertEqual(s.xDistToTurnNext, 700)

  def test_text_fields(self):
    s = NaviState()
    s.update({"nRoadLimitSpeed": 60, "szTBTMainText": "左转进入中山路",
              "szNearDirName": "中山路", "szFarDirName": "人民广场"})
    self.assertEqual(s.szTBTMainText, "左转进入中山路")
    self.assertEqual(s.szNearDirName, "中山路")
    self.assertEqual(s.szFarDirName, "人民广场")


class TestPosition(unittest.TestCase):
  def test_navi_position(self):
    s = NaviState()
    s.update({"nRoadLimitSpeed": 60, "vpPosPointLat": 31.2304, "vpPosPointLon": 121.4737,
              "nPosAngle": 90.0, "nPosSpeed": 12.5, "szPosRoadName": "延安高架路"})
    self.assertAlmostEqual(s.vpPosPointLat, 31.2304, places=4)
    self.assertAlmostEqual(s.vpPosPointLon, 121.4737, places=4)
    self.assertAlmostEqual(s.nPosAngle, 90.0, places=3)
    self.assertAlmostEqual(s.nPosSpeed, 12.5, places=3)
    self.assertEqual(s.szPosRoadName, "延安高架路")

  def test_null_road_name_becomes_empty(self):
    s = NaviState()
    s.update({"nRoadLimitSpeed": 60, "szPosRoadName": "null"})
    self.assertEqual(s.szPosRoadName, "")

  def test_phone_gps_standalone(self):
    """手机 GPS 可以不带导航字段单独来。"""
    s = NaviState()
    s.update({"latitude": 31.2, "longitude": 121.4, "heading": 45.0, "accuracy": 8.0})
    self.assertAlmostEqual(s.phone_latitude, 31.2, places=4)
    self.assertAlmostEqual(s.phone_heading, 45.0, places=3)


class TestMisc(unittest.TestCase):
  def test_bad_payload_ignored(self):
    s = NaviState()
    self.assertFalse(s.update(None))
    self.assertFalse(s.update("not a dict"))
    self.assertFalse(s.valid)

  def test_string_numbers(self):
    """App 偶尔发字符串数字，应该照样解析。"""
    s = NaviState()
    s.update({"nRoadLimitSpeed": "80", "nSdiType": "1", "nSdiSpeedLimit": "70", "nSdiDist": "300"})
    self.assertEqual(s.xSpdType, 1)
    self.assertEqual(s.xSpdLimit, 70)

  def test_freshness(self):
    s = NaviState()
    self.assertFalse(s.is_fresh(now=0.0))
    s.update({"nRoadLimitSpeed": 60}, now=100.0)
    self.assertTrue(s.is_fresh(now=101.0))
    self.assertFalse(s.is_fresh(now=200.0))     # 超过 STALE_TIMEOUT

  def test_carrot_cmd(self):
    s = NaviState()
    s.update({"nRoadLimitSpeed": 60, "carrotIndex": 42, "carrotCmd": "set", "carrotArg": "speed"})
    self.assertEqual(s.carrotIndex, 42)
    self.assertEqual(s.carrotCmd, "set")
    self.assertEqual(s.carrotArg, "speed")

  def test_snapshot_keys(self):
    s = NaviState()
    s.update({"nRoadLimitSpeed": 60, "nSdiType": 1, "nSdiSpeedLimit": 70})
    snap = s.snapshot()
    for key in ("road_limit_kph", "sdi_type", "sdi_limit_kph", "x_spd_type",
                "tbt_turn_info", "navi_lat", "pos_road_name"):
      self.assertIn(key, snap)
    self.assertEqual(snap["sdi_type"], 1)


class TestStaleNavigation(unittest.TestCase):
  """App 断开后要清字段，否则 UI 会一直显示最后那次导航。"""

  def test_clear_navigation_wipes_published_fields(self):
    s = NaviState()
    payload = {"nRoadLimitSpeed": 60, "nTBTTurnType": 6, "nTBTDist": 120,
               "szTBTMainText": "右前方", "szPosRoadName": "丹梓大道",
               "nGoPosDist": 1200, "nGoPosTime": 120,
               "nSdiType": 1, "nSdiSpeedLimit": 70, "nSdiDist": 300}
    for _ in range(6):                          # 道路限速要连续 6 帧才采纳
      s.update(payload)
    self.assertEqual(s.xTurnInfo, 4)            # 6 = 右岔路
    self.assertEqual(s.nGoPosDist, 1200)
    self.assertNotEqual(s.xSpdType, -1)         # SDI 生效中

    s.clear_navigation()

    self.assertEqual(s.xTurnInfo, -1)
    self.assertEqual(s.xDistToTurn, 0)
    self.assertEqual(s.szTBTMainText, "")
    self.assertEqual(s.szPosRoadName, "")
    self.assertEqual(s.nGoPosDist, 0)
    self.assertEqual(s.nGoPosTime, 0)
    self.assertEqual(s.xSpdType, -1)
    self.assertEqual(s.nSdiType, -1)
    # 道路限速保留（carrot 的 active_carrot 归零也不清它）
    self.assertEqual(s.nRoadLimitSpeed, 60)


if __name__ == "__main__":
  unittest.main()
