import math
import os
import time

from opendbc.can import CANParser
from opendbc.car import Bus, structs
from opendbc.car.interfaces import RadarInterfaceBase
from opendbc.car.hyundai.values import DBC

from opendbc.sunnypilot.car.hyundai.radar_interface_ext import RadarInterfaceExt

RADAR_START_ADDR = 0x500
RADAR_MSG_COUNT = 32

# ── 前雷达点云（0x238 起 10 个槽位，bus 1）──
# 开关文件存在即开启，删除即关闭，实时生效；关闭时完全不解析、零开销。
# 与 ESCC(panda 侧 0x2AB) 及原厂 Mando(0x500) 完全独立，不改变任一原路径。
CUSTIN_RADAR_ADDRS = tuple(range(0x238, 0x238 + 10 * 3, 3))  # 0x238~0x253
CUSTIN_RADAR_BUS = 1
CUSTIN_RADAR_DBC = "custin_radar"
CUSTIN_RADAR_TID_BASE = 200
CUSTIN_TRIGGER_ADDR = CUSTIN_RADAR_ADDRS[-1]
CUSTIN_SWITCH_FILE = "/data/carrot_state/custin_radar"
CUSTIN_MIN_RANGE = 2.0
CUSTIN_MIN_SCORE = 30
CUSTIN_MIN_SCORE_IN_LANE = 20
CUSTIN_LANE_HALF_WIDTH = 1.5
CUSTIN_MAX_ABS_Y = 5.5
CUSTIN_PUBLISH_INTERVAL_S = 0.045  # 对齐 B 分支 radarTracks 20Hz 契约
CUSTIN_PUBLISH_TTL_S = 0.12  # 节流窗口内沿用最近点云，保证 radard Track 连续

# POC for parsing corner radars: https://github.com/commaai/openpilot/pull/24221/


def get_radar_can_parser(CP):
  if Bus.radar not in DBC[CP.carFingerprint]:
    return None

  messages = [(f"RADAR_TRACK_{addr:x}", 50) for addr in range(RADAR_START_ADDR, RADAR_START_ADDR + RADAR_MSG_COUNT)]
  return CANParser(DBC[CP.carFingerprint][Bus.radar], messages, 1)


def get_custin_radar_can_parser():
  messages = [(f"RADAR_TRACK_{addr:x}", 20) for addr in CUSTIN_RADAR_ADDRS]
  return CANParser(CUSTIN_RADAR_DBC, messages, CUSTIN_RADAR_BUS)


class RadarInterface(RadarInterfaceBase, RadarInterfaceExt):
  def __init__(self, CP, CP_SP):
    RadarInterfaceBase.__init__(self, CP, CP_SP)
    RadarInterfaceExt.__init__(self, CP, CP_SP)
    self.updated_messages = set()
    self.trigger_msg = RADAR_START_ADDR + RADAR_MSG_COUNT - 1

    self.radar_off_can = CP.radarUnavailable
    self.rcp = get_radar_can_parser(CP)

    if self.rcp is None:
      self.initialize_radar_ext(self.trigger_msg)

    # 前雷达点云：独立 parser 与状态，默认不启用
    self.v_ego = 0.0
    self.custin_updated = set()
    self.custin_last_publish = 0.0
    self.custin_last_points = []
    self.custin_parser = get_custin_radar_can_parser()

  def _update_custin(self, can_strings):
    """解析 0x238~0x253 多目标点云；返回 None 表示本帧不发布。"""
    vls = self.custin_parser.update(can_strings)
    self.custin_updated.update(vls)
    now = time.monotonic()
    if now - self.custin_last_publish < CUSTIN_PUBLISH_INTERVAL_S:
      return self.custin_last_points if (now - self.custin_last_publish) < CUSTIN_PUBLISH_TTL_S else None
    if CUSTIN_TRIGGER_ADDR not in self.custin_updated:
      return None
    self.custin_updated.clear()
    self.custin_last_publish = now

    points = []
    for index, addr in enumerate(CUSTIN_RADAR_ADDRS):
      msg = self.custin_parser.vl.get(addr)
      if msg is None:
        continue
      rng = float(msg['LONG_DIST'])
      y_rel = -float(msg['LAT_DIST'])  # DBC 横向与 openpilot yRel 方向相反
      score = int(msg['SCORE'])
      in_lane = abs(y_rel) < CUSTIN_LANE_HALF_WIDTH
      if not (rng > CUSTIN_MIN_RANGE and abs(y_rel) < CUSTIN_MAX_ABS_Y and
              (score >= CUSTIN_MIN_SCORE or (in_lane and score >= CUSTIN_MIN_SCORE_IN_LANE))):
        continue
      pt = structs.RadarData.RadarPoint()
      pt.trackId = CUSTIN_RADAR_TID_BASE + index  # 200~209 与 ESCC/原厂轨隔离
      pt.dRel = rng
      pt.yRel = y_rel
      # V_ABS 是绝对速度，减本车标定车速得相对速度；不用距离差分（噪声会误判静止车）
      pt.vRel = float(msg['V_ABS']) - self.v_ego
      points.append(pt)
    self.custin_last_points = points
    return points

  def update(self, can_strings):
    # 点云在原有早退分支之前处理：伊兰特无 Bus.radar 也能独立启用
    custin_points = self._update_custin(can_strings) if os.path.exists(CUSTIN_SWITCH_FILE) else None

    if self.radar_off_can or (self.rcp is None):
      rr = super().update(None)
      if custin_points is not None:
        if rr is None:
          rr = structs.RadarData()
        rr.points = list(rr.points) + custin_points
      return rr

    vls = self.rcp.update(can_strings)
    self.updated_messages.update(vls)

    if self.trigger_msg not in self.updated_messages:
      if custin_points is not None:
        rr = structs.RadarData()
        rr.points = custin_points
        return rr
      return None

    rr = self._update(self.updated_messages)
    self.updated_messages.clear()
    if custin_points is not None:
      rr.points = list(rr.points) + custin_points

    return rr

  def _update(self, updated_messages):
    ret = structs.RadarData()
    if self.rcp is None:
      return ret

    if not self.rcp.can_valid:
      ret.errors.canError = True

    if self.use_radar_interface_ext:
      return self.update_ext(ret)

    for addr in range(RADAR_START_ADDR, RADAR_START_ADDR + RADAR_MSG_COUNT):
      msg = self.rcp.vl[f"RADAR_TRACK_{addr:x}"]

      if addr not in self.pts:
        self.pts[addr] = structs.RadarData.RadarPoint()
        self.pts[addr].trackId = self.track_id
        self.track_id += 1

      valid = msg['STATE'] in (3, 4)
      if valid:
        azimuth = math.radians(msg['AZIMUTH'])
        self.pts[addr].dRel = math.cos(azimuth) * msg['LONG_DIST']
        self.pts[addr].yRel = 0.5 * -math.sin(azimuth) * msg['LONG_DIST']
        self.pts[addr].vRel = msg['REL_SPEED']

      else:
        del self.pts[addr]

    ret.points = list(self.pts.values())
    return ret
