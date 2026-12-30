import math
import os
import time
from collections import deque

from opendbc import DBC_PATH
from opendbc.can import CANParser
from opendbc.car import Bus, structs
from opendbc.car.interfaces import RadarInterfaceBase
from opendbc.car.hyundai.values import DBC, HyundaiFlags, HyundaiExtFlags, HyundaiFlagsSP
from openpilot.common.params import Params
from openpilot.selfdrive.carrot.radar.diag_log import RadarDiagLogger, num
from opendbc.car.hyundai.hyundaicanfd import CanBus
from opendbc.car.hyundai.radar_group3 import Group3Object, Group3TrackIds

SCC_TID = 0
ESCC_TID = 1
RADAR_START_ADDR = 0x500
# ── 库斯途/伊兰特前雷达多目标点云（0x238 组，bus1）──
# 来源：HYUNDAI_ELANTRA_2021 rlog 2026-12-02 实测。原车 ESCC(0x2AB, TID=1)
# 只给 1 个主目标，这套 0x238 组补上最多 10 个目标的场景感知。
#
# 报文结构：起始地址 0x238，步长 3，10 个 CAN 地址（0x238/0x23B/.../0x253），
# 用 custin_radar.dbc 解出每槽的 LONG_DIST / LAT_DIST / V_ABS / SCORE。
# 槽位号不等于车辆 ID：同一槽位会在不同目标间切换，所以解析层要做
# 帧间速度/距离跳变拒收（CUSTIN_MAX_V_ABS_STEP、CUSTIN_CTRL_MAX_POSITION_STEP_M）。
# CANParser 按 20Hz 期望登记，帧间位移门槛也按约 20Hz 标定；早期注释里的
# 33Hz 是同组报文的原始密度，两者都以「帧间正常位移 <1m」为基准，不冲突。
#
# TID 分配：200~209 专供点云，与 ESCC_TID=1、普通雷达路径 t_id=32 起隔离，
# 于是「筛掉点云」和「筛掉邻道点」都能只按 trackId 区间判断，互不误伤。
#
# ★ 全链路分工（注释以真实代码为准，勿再写成「仅显示」）：
#   ① radarcan 本文件：10 槽全量写进 self.pts，随 ret.points 发布为 liveTracks；
#      每个点额外带一个 aRel 标记（-999 = 控制禁入，nan = 控制候选）。
#   ② radard 的 controller.py：显示侧走 include_control_excluded=True 全量快照，
#      控制侧只保留 aRel>=-100 且通过视觉/ESCC 交叉确认的点云点。
#   ③ 显示侧 → DPathRadarOutput.leads_left/center/right → radarState.leads*
#      → 屏幕散点（含邻道、低分、静止杂波，一个不砍）；
#      控制侧 → 主匹配/leadOne/leadTwo/切入预测 → 纵向规划。
#   ④ 诊断：diag_log.py 的 src 流逐帧记录 10 槽原始信号与解析判定（含开关状态），
#      ctl 流记录门控输入与最终决策，可用 radar_diag_replay.py 离线回放验证。
#   ⑤ 总开关 CUSTIN_SWITCH_FILE：关闭时 ①② 整条点云链路都不发生，只剩 ESCC。
# 一句话：显示是全量，控制是分层放行，两者从 self.pts 分叉、互不污染。
CUSTIN_RADAR_START_ADDR = 0x238
CUSTIN_RADAR_STRIDE = 3
CUSTIN_RADAR_TRACKS = 10
CUSTIN_RADAR_ADDRS = tuple(range(CUSTIN_RADAR_START_ADDR,
                                 CUSTIN_RADAR_START_ADDR + CUSTIN_RADAR_STRIDE * CUSTIN_RADAR_TRACKS,
                                 CUSTIN_RADAR_STRIDE))
# 注意：不能带 _generated 后缀，opendbc_repo/.gitignore 会忽略 *_generated.dbc
CUSTIN_RADAR_DBC = "custin_radar"
CUSTIN_RADAR_BUS = 1
CUSTIN_RADAR_TID_BASE = 200          # 与 ESCC_TID(1)、普通路径(t_id=32 起) 隔离
# ── 显示层有效性过滤（只决定「这个槽位要不要出散点」，与能不能控车无关）──
# 这几项直接决定 self.pts 里有没有这个点，因此也决定屏幕上有没有这个散点。
# 邻道点、低分点、静止点在这里都不砍，正是「显示全量」的实现方式。
CUSTIN_MIN_RANGE = 2.0               # 保险杠杂波，空槽读 0
CUSTIN_MIN_SCORE = 30                # 通用分数门限（原提交实车标定值）
CUSTIN_MIN_SCORE_IN_LANE = 20        # 本车道内适当放宽
CUSTIN_LANE_HALF_WIDTH = 1.5         # 本车道判定半宽
CUSTIN_MAX_ABS_Y = 5.5               # 本车道 + 两侧各一车道
CUSTIN_MAX_V_ABS_STEP = 3.0             # 同槽位单帧绝对速度跳变上限(m/s)，防槽位切换伪点
# ── 第一层：雷达端原始质量（只给控制候选打标，不删点）──
# 分层可信度门控（2026-12-29）：解析层只判「雷达端原始质量」，最终裁决交给
# 匹配层的视觉/ESCC 交叉确认（controller.py:_custin_cross_checked_ids）。
# 通过 ⇒ aRel=nan（控制候选）；不通过 ⇒ aRel=-999（控制禁入），点照常显示。
# 分数门槛按 2026-12-29 全量日志实车分布标定：主槽本车道真实目标集中在
# 30~33 分，40 分以上几乎全是静止杂物，原 40/45 让点云形同虚设。
CUSTIN_CONTROL_MIN_SCORE = 30            # 本车道控制候选最低分数
CUSTIN_CONTROL_MIN_SCORE_ADJ = 45        # 邻道(|y|>=1.5m)控制候选最低分数
CUSTIN_CTRL_EXCLUDED_A_REL = -999.0      # 控制禁入标记（UI 不使用 aRel）
CUSTIN_CTRL_MIN_MOVING_SPEED = 1.0       # 静止点一律不进控制（雷达静态点不直接急刹）
CUSTIN_CTRL_MIN_STABLE_FRAMES = 3        # 同槽位连续稳定帧数（过滤瞬态点/孤立单点）
CUSTIN_CTRL_MAX_POSITION_STEP_M = 2.5    # 帧间距离跳变上限（约 20Hz，正常帧间位移<1m）
# 对齐 0680518a 原资料 CUSTIN_PRIMARY_ONLY：第一层只放行 0x238 主槽(TID200)
# 且 |yRel|<1.5m 的点，其余 9 槽与邻道点在 aRel 打上 -999，仍全量显示。
# 注意「主槽」只是槽位号 index==0，不是「本车道最近的车」；真正的目标
# 确认由 controller.py 的视觉/ESCC 交叉确认完成，本层不做目标级判断。
CUSTIN_CONTROL_PRIMARY_ONLY = True
CUSTIN_PRIMARY_MIN_RANGE = 0.5            # 主目标允许近距离停等（非主目标 2.0m）
# ── 点云总开关（设置→功能→「前雷达点云」直接读写此文件，不绑 Params 参数）──
# update() 每帧重查：文件存在 ⇒ 解析 0x238 十槽，显示散点与控制候选都生效；
# 文件删除 ⇒ 跳过解析，并清掉 200~209 残留点与 4 个时序历史字典，
# 于是屏幕散点消失、控制侧也没有点云，纵向只剩 ESCC 主目标。
# 创建/删除即时生效，无需重启 radard；回滚只需删掉文件。
CUSTIN_SWITCH_FILE = "/data/carrot_state/custin_radar"

# 诊断日志用进程内单例：radarcan 输入故障会重建 RadarInterface，
# 每实例一个 logger 会不停新建分片并把旧日志轮转掉。
_CUSTIN_DIAG_LOGGER = None


def custin_diag_logger():
  global _CUSTIN_DIAG_LOGGER
  if _CUSTIN_DIAG_LOGGER is None:
    _CUSTIN_DIAG_LOGGER = RadarDiagLogger("src", constants={
      "min_score": CUSTIN_MIN_SCORE,
      "min_score_in_lane": CUSTIN_MIN_SCORE_IN_LANE,
      "control_min_score": CUSTIN_CONTROL_MIN_SCORE,
      "control_min_score_adj": CUSTIN_CONTROL_MIN_SCORE_ADJ,
      "ctrl_min_moving_speed": CUSTIN_CTRL_MIN_MOVING_SPEED,
      "ctrl_min_stable_frames": CUSTIN_CTRL_MIN_STABLE_FRAMES,
      "ctrl_max_position_step_m": CUSTIN_CTRL_MAX_POSITION_STEP_M,
      "max_v_abs_step": CUSTIN_MAX_V_ABS_STEP,
      "primary_only": CUSTIN_CONTROL_PRIMARY_ONLY,
      "lane_half_width": CUSTIN_LANE_HALF_WIDTH,
      "excluded_a_rel": CUSTIN_CTRL_EXCLUDED_A_REL,
      "switch_file": CUSTIN_SWITCH_FILE,
    })
  return _CUSTIN_DIAG_LOGGER

RADAR_MSG_COUNT = 64
RADAR_REQUIRED_MSG_COUNT = 32
RADAR_MSG_COUNT4 = 8
RADAR_GROUP4_MAX_LONG_DIST = 325.0
RADAR_GROUP4_MAX_YREL = 6.0
RADAR_START_ADDR_CANFD1 = 0x210
RADAR_MSG_COUNT1 = 16
RADAR_START_ADDR_CANFD2 = 0x3A5  # Group 2; Group 1 uses two 0x210 messages. Pending validation.
RADAR_MSG_COUNT2 = 32
RADAR_START_ADDR_CANFD3 = 0x400
RADAR_MSG_COUNT3 = 30
CORNER_OBJECT_235_START_ADDR = 0x235
CORNER_OBJECT_235_MSG_COUNT = 20
CORNER_OBJECT_235_TRACK_ID_OFFSET = 200
CORNER_OBJECT_235_DBC = 'hyundai_canfd_corner_radar_235_generated'
CORNER_OBJECT_180_START_ADDR = 0x180
CORNER_OBJECT_180_MSG_COUNT = 5
CORNER_OBJECT_180_SLOTS_PER_MSG = 2
CORNER_OBJECT_180_TRACK_ID_OFFSET = 240
CORNER_OBJECT_180_DBC = 'hyundai_canfd_corner_radar_180_generated'
CORNER_OBJECT_430_LEFT_START_ADDR = 0x430
CORNER_OBJECT_430_RIGHT_START_ADDR = 0x440
CORNER_OBJECT_430_MSG_COUNT_PER_SIDE = 8
CORNER_OBJECT_430_SLOTS_PER_MSG = 7
CORNER_OBJECT_430_TRACK_ID_OFFSET = 300
CORNER_OBJECT_430_DBC = 'hyundai_canfd_corner_radar_430_generated'


def canfd_group2_track_status(msg):
  """Return the existing age gate and the radar-native object state."""
  return msg['VALID_CNT'] > 10, int(msg['VALID'])


CORNER_OBJECT_430_EMPTY_RAW_VALUES = (0x010d1f40, 0x00010d1f)
CORNER_OBJECT_430_DEFAULT_DISTANCE_RAW_MIN = 2520  # 126.0 m
CORNER_OBJECT_430_DEFAULT_DISTANCE_RAW_MAX = 2600  # 130.0 m
CORNER_OBJECT_430_MAX_DREL = 120.0
CORNER_OBJECT_430_MAX_TRACKS_PER_SIDE = 4
CORNER_OBJECT_430_DT = 0.05
CORNER_OBJECT_430_MAX_DREL_DELTA = 1.5
CORNER_OBJECT_430_CANDIDATE_META_BYTE_3 = (2,)
CORNER_OBJECT_430_CANDIDATE_EXCLUDED_SLOTS = (1,)
CORNER_OBJECT_430_CANDIDATE_RAW_DELTA = 200
CORNER_OBJECT_430_STRONG_META_BYTE_2 = (10,)
CORNER_OBJECT_430_WEAK_META_BYTE_2 = (5, 6, 7, 8, 9)
CORNER_OBJECT_430_STRONG_MIN_SUPPORT = 2
CORNER_OBJECT_430_WEAK_MIN_SUPPORT = 3
CORNER_OBJECT_430_CLUSTER_RAW_GAP = 200
CORNER_OBJECT_430_TRACK_MATCH_MAX_DREL_DELTA = 3.0
CORNER_OBJECT_430_MAX_ABS_VREL = 20.0
CORNER_OBJECT_430_MAX_ABS_YVREL = 3.0
CORNER_OBJECT_430_VREL_ALPHA = 0.35
CORNER_OBJECT_430_YVREL_ALPHA = 0.35
CORNER_OBJECT_430_LATERAL_CELL_MSG_WEIGHT = 0.35
CORNER_OBJECT_430_LATERAL_CELL_SLOT_WEIGHT = 0.65
CORNER_OBJECT_430_YREL_OFFSET = 5.8
CORNER_OBJECT_430_YREL_SCALE = 1.1
CORNER_OBJECT_430_RIGHT_CELL_MIRROR = 7.0
CORNER_OBJECT_430_MIN_ABS_YREL = 0.8
CORNER_OBJECT_430_MAX_ABS_YREL = 4.2
CORNER_OBJECT_430_HISTORY_SIZE = 8
CORNER_OBJECT_430_MIN_HISTORY = 5
CORNER_OBJECT_430_MIN_INWARD_YREL_DELTA = 0.35
CORNER_OBJECT_430_MIN_RECENT_INWARD_YREL_DELTA = 0.05
CORNER_OBJECT_430_MIN_INWARD_RATIO = 0.65
CORNER_OBJECT_430_INWARD_CENTER_ABS_YREL = 1.55
CORNER_OBJECT_430_INWARD_KEEP_YVREL_ABS_YREL = 2.2
CORNER_OBJECT_430_EARLY_INWARD_NONCENTER_FRAMES = 2
CORNER_OBJECT_430_SIDE_KEEP_ABS_YREL = 2.0
CORNER_OBJECT_STABLE_TRACK_ID_START = 1000
CORNER_OBJECT_IDENTITY_STALE_CYCLES = 3
CORNER_OBJECT_IDENTITY_MAX_DREL_DELTA = 7.0
CORNER_OBJECT_IDENTITY_MAX_YREL_DELTA = 3.2
CORNER_OBJECT_HANDOFF_MAX_DREL_DELTA = 2.0
CORNER_OBJECT_HANDOFF_MAX_YREL_DELTA = 1.0
CORNER_OBJECT_HANDOFF_MAX_VREL_DELTA = 3.0
CORNER_SIDE_OBJECT_MAX_DREL = 0.2
CORNER_SIDE_OBJECT_MIN_ABS_YREL = 1.4
CORNER_SIDE_OBJECT_MAX_ABS_YREL = 4.5

# POC for parsing corner radars: https://github.com/commaai/openpilot/pull/24221/


class CornerObjectTrackIdManager:
  def __init__(self):
    self.next_track_id = CORNER_OBJECT_STABLE_TRACK_ID_START
    self.source_cycles: dict[str, int] = {}
    self.track_states: dict[tuple[str, int], tuple[int, int, int, float, float, int]] = {}

  def clear_source(self, source: str):
    self.track_states = {key: value for key, value in self.track_states.items() if key[0] != source}
    self.source_cycles.pop(source, None)

  def get_track_ids(self, source: str, candidates) -> dict[int, int]:
    cycle = self.source_cycles.get(source, 0) + 1
    self.source_cycles[source] = cycle
    previous = {
      track_id: state for (state_source, track_id), state in self.track_states.items()
      if state_source == source and cycle - state[5] <= CORNER_OBJECT_IDENTITY_STALE_CYCLES
    }
    used_track_ids = set()
    assignments = {}

    # Prefer the previous CAN slot, then permit a physically continuous slot
    # handoff. Object IDs are not globally unique: two distant objects can use
    # the same ID at the same time.
    for candidate in candidates:
      slot_id, object_id, age, _, d_rel, y_rel, *_ = candidate
      matches = []
      for track_id, state in previous.items():
        previous_slot, previous_object_id, previous_age, previous_d_rel, previous_y_rel, _ = state
        if track_id in used_track_ids or object_id != previous_object_id or age < previous_age:
          continue
        d_delta = abs(d_rel - previous_d_rel)
        y_delta = abs(y_rel - previous_y_rel)
        if d_delta > CORNER_OBJECT_IDENTITY_MAX_DREL_DELTA or y_delta > CORNER_OBJECT_IDENTITY_MAX_YREL_DELTA:
          continue
        matches.append((previous_slot != slot_id, d_delta + y_delta * 1.5, track_id))

      if matches:
        track_id = min(matches)[2]
      else:
        track_id = self.next_track_id
        self.next_track_id += 1
      assignments[slot_id] = track_id
      used_track_ids.add(track_id)
      self.track_states[(source, track_id)] = (slot_id, object_id, age, d_rel, y_rel, cycle)

    self.track_states = {
      key: state for key, state in self.track_states.items()
      if key[0] != source or cycle - state[5] <= CORNER_OBJECT_IDENTITY_STALE_CYCLES
    }
    return assignments


def deduplicate_corner_candidates(candidates):
  objects = []
  for candidate in candidates:
    _, object_id, age, quality, d_rel, y_rel, v_rel, *_ = candidate
    duplicate_index = None
    for index, previous in enumerate(objects):
      if object_id != previous[1]:
        continue
      if (abs(d_rel - previous[4]) <= CORNER_OBJECT_HANDOFF_MAX_DREL_DELTA and
          abs(y_rel - previous[5]) <= CORNER_OBJECT_HANDOFF_MAX_YREL_DELTA and
          abs(v_rel - previous[6]) <= CORNER_OBJECT_HANDOFF_MAX_VREL_DELTA):
        duplicate_index = index
        break
    if duplicate_index is None:
      objects.append(candidate)
    elif (age, quality) > (objects[duplicate_index][2], objects[duplicate_index][3]):
      objects[duplicate_index] = candidate
  return objects


def corner_object_position_valid(d_rel: float, y_rel: float) -> bool:
  normal_object = 0.2 < d_rel < 180.0
  clipped_side_object = (
    0.0 <= d_rel <= CORNER_SIDE_OBJECT_MAX_DREL and
    CORNER_SIDE_OBJECT_MIN_ABS_YREL <= abs(y_rel) <= CORNER_SIDE_OBJECT_MAX_ABS_YREL
  )
  return (normal_object or clipped_side_object) and abs(y_rel) < 40.0


def get_radar_can_parser(CP, radar_tracks, escc, msg_start_addr, msg_count, required_msg_count, radar_group4=False):
  if escc:
    lead_src, bus = "ESCC", 0
    messages = [(lead_src, 50)]
    print(f"get_radar_can_parser, lead_src={lead_src},bus={bus}")
    return CANParser(DBC[CP.carFingerprint][Bus.pt], messages, bus)
  if not radar_tracks:
    return None
  #if Bus.radar not in DBC[CP.carFingerprint]:
  #  return None
  print("RadarInterface: RadarTracks...")

  if CP.flags & HyundaiFlags.CANFD:
    CAN = CanBus(CP)
    messages = [(f"RADAR_TRACK_{addr:x}", 20) for addr in range(msg_start_addr, msg_start_addr + msg_count)]
    return CANParser('hyundai_canfd_radar_generated', messages, CAN.ACAN)
  else:
    # Legacy Mando radars expose either 32 or 64 consecutive slots. Keep the
    # first 32 mandatory for timing/CAN validity and accept the upper bank when
    # present, so a 32-slot radar remains fully compatible.
    messages = [(f"RADAR_TRACK_{addr:x}", 20 if index < required_msg_count else math.nan)
                for index, addr in enumerate(range(msg_start_addr, msg_start_addr + msg_count))]
  #return CANParser(DBC[CP.carFingerprint][Bus.radar], messages, 1)
    dbc_name = 'hyundai_kia_denso_front_radar_generated' if radar_group4 else 'hyundai_kia_mando_front_radar_generated'
    return CANParser(dbc_name, messages, 1)

def get_corner_object_can_parser(CP, enabled):
  if not enabled or not (CP.flags & HyundaiFlags.CANFD):
    return None

  dbc_path = os.path.join(DBC_PATH, f"{CORNER_OBJECT_235_DBC}.dbc")
  if not os.path.exists(dbc_path):
    print(f"RadarInterface: missing {CORNER_OBJECT_235_DBC}.dbc, 0x235 corner radar disabled")
    return None

  CAN = CanBus(CP)
  messages = [(f"CORNER_RADAR_235_OBJECTS_{addr:x}", 33) for addr in range(CORNER_OBJECT_235_START_ADDR, CORNER_OBJECT_235_START_ADDR + CORNER_OBJECT_235_MSG_COUNT)]
  return CANParser(CORNER_OBJECT_235_DBC, messages, CAN.ACAN)

def get_corner_object_180_can_parser(CP, enabled):
  if not enabled or not (CP.flags & HyundaiFlags.CANFD):
    return None

  dbc_path = os.path.join(DBC_PATH, f"{CORNER_OBJECT_180_DBC}.dbc")
  if not os.path.exists(dbc_path):
    print(f"RadarInterface: missing {CORNER_OBJECT_180_DBC}.dbc, 0x180 corner radar disabled")
    return None

  CAN = CanBus(CP)
  messages = [(f"CORNER_RADAR_180_OBJECTS_{addr:x}", 33) for addr in range(CORNER_OBJECT_180_START_ADDR, CORNER_OBJECT_180_START_ADDR + CORNER_OBJECT_180_MSG_COUNT)]
  return CANParser(CORNER_OBJECT_180_DBC, messages, CAN.ACAN)

def get_corner_object_430_can_parser(CP, enabled):
  if not enabled or not (CP.flags & HyundaiFlags.CANFD):
    return None

  dbc_path = os.path.join(DBC_PATH, f"{CORNER_OBJECT_430_DBC}.dbc")
  if not os.path.exists(dbc_path):
    print(f"RadarInterface: missing {CORNER_OBJECT_430_DBC}.dbc, 0x430/0x440 corner radar disabled")
    return None

  CAN = CanBus(CP)
  messages = [(f"CORNER_RADAR_430_OBJECTS_{addr:x}", 33) for addr in range(CORNER_OBJECT_430_LEFT_START_ADDR, CORNER_OBJECT_430_LEFT_START_ADDR + CORNER_OBJECT_430_MSG_COUNT_PER_SIDE)]
  messages += [(f"CORNER_RADAR_430_OBJECTS_{addr:x}", 33) for addr in range(CORNER_OBJECT_430_RIGHT_START_ADDR, CORNER_OBJECT_430_RIGHT_START_ADDR + CORNER_OBJECT_430_MSG_COUNT_PER_SIDE)]
  return CANParser(CORNER_OBJECT_430_DBC, messages, CAN.ACAN)

def get_custin_radar_can_parser():
  """0x238 组多目标 parser：bus1，10 个槽位，CANParser 期望频率 20Hz。

  messages 里的 20 是 CANParser 判 can_valid 用的期望频率，不是报文物理周期；
  槽位地址由 CUSTIN_RADAR_ADDRS 给出，DBC 为 custin_radar。这里只把报文解成
  vl 字典，有效性判定与 aRel 打标都在 _update_custin_tracks() 里做。
  """
  messages = [(f"RADAR_TRACK_{addr:x}", 20) for addr in CUSTIN_RADAR_ADDRS]
  return CANParser(CUSTIN_RADAR_DBC, messages, CUSTIN_RADAR_BUS)


def get_radar_can_parser_scc(CP):
  CAN = CanBus(CP)
  if CP.flags & HyundaiFlags.CANFD:
    messages = [("SCC_CONTROL", 50)]
    bus = CAN.ECAN
  else:
    messages = [("SCC11", 50)]
    bus = CAN.ECAN

  print("$$$$$$$$ ECAN = ", CAN.ECAN)    
  bus = CAN.CAM if CP.flags & HyundaiFlags.CAMERA_SCC else bus
  return CANParser(DBC[CP.carFingerprint][Bus.pt], messages, bus)

class RadarInterface(RadarInterfaceBase):
  def __init__(self, CP):
    super().__init__(CP)
    
    self.canfd = True if CP.flags & HyundaiFlags.CANFD else False
    self.radar_group1 = False
    self.radar_group3 = False
    self.radar_group4 = not self.canfd and bool(CP.extFlags & HyundaiExtFlags.RADAR_GROUP4.value)
    if self.canfd:
      if CP.extFlags & HyundaiExtFlags.RADAR_GROUP1.value:
        self.radar_start_addr = RADAR_START_ADDR_CANFD1
        self.radar_msg_count = RADAR_MSG_COUNT1
        self.radar_group1 = True
      elif CP.extFlags & HyundaiExtFlags.RADAR_GROUP3.value:
        self.radar_start_addr = RADAR_START_ADDR_CANFD3
        self.radar_msg_count = RADAR_MSG_COUNT3
        self.radar_group3 = True
      else:
        self.radar_start_addr = RADAR_START_ADDR_CANFD2
        self.radar_msg_count = RADAR_MSG_COUNT2
    else:
      self.radar_start_addr = RADAR_START_ADDR
      self.radar_msg_count = RADAR_MSG_COUNT4 if self.radar_group4 else RADAR_MSG_COUNT
    self.radar_required_msg_count = self.radar_msg_count
    if not self.canfd and not self.radar_group4:
      self.radar_required_msg_count = RADAR_REQUIRED_MSG_COUNT

    self.params = Params()
    self.radar_tracks = self.params.get_int("EnableRadarTracks") >= 1
    self.enhanced_scc = (CP.spFlags & HyundaiFlagsSP.SP_ENHANCED_SCC) and (Bus.radar not in DBC[CP.carFingerprint] or not self.radar_tracks)
    self.corner_object_tracks = bool(CP.extFlags & HyundaiExtFlags.CORNER_RADAR_OBJECTS_235.value) and self.params.get_int("EnableCornerRadar") > 0
    self.corner_object_180_tracks = bool(CP.extFlags & HyundaiExtFlags.CORNER_RADAR_OBJECTS_180.value) and self.params.get_int("EnableCornerRadar") > 0
    # The 0x430/0x440 DBC exposes unvalidated range-bin candidates rather than
    # confirmed objects. Promoting them can create false side tracks and unsafe
    # lead selection, so retain the decoder for offline analysis only.
    self.corner_object_430_tracks = False
    self.updated_tracks = set()
    self.updated_scc = set()
    self.updated_corner_objects = set()
    self.updated_corner_objects_180 = set()
    self.updated_corner_objects_430 = set()
    self.corner_object_missed_updates = 0
    self.corner_object_180_missed_updates = 0
    self.corner_object_430_missed_updates = 0
    self.corner_object_track_ids = CornerObjectTrackIdManager()
    self.rcp_tracks = get_radar_can_parser(
      CP, self.radar_tracks, self.enhanced_scc, self.radar_start_addr,
      self.radar_msg_count, self.radar_required_msg_count, self.radar_group4,
    )
    # 0x238 点云总开关按 CUSTIN_SWITCH_FILE 每帧判定（见 update()）；parser 常建、
    # 关闭时零解析开销。这里只初始化解析用的历史字典：
    # 10 槽全量进 self.pts → liveTracks 是显示侧与控制侧共用的输入，
    # 控制候选靠 aRel 打标，最终能否进控制由 controller.py 的交叉确认裁决。
    self.custin_radar = os.path.exists(CUSTIN_SWITCH_FILE)
    self.updated_custin = set()
    self.custin_v_abs_prev = {}          # 同 TID 上一帧绝对速度基线（速度跳变拒收）
    self.custin_ctrl_streak = {}         # 同 TID 连续稳定帧计数（第一层稳定帧门槛）
    self.custin_prev_drel = {}           # 同 TID 上一帧纵向距离基线（距离跳变拒收）
    self.all_points = []                 # self.pts 的全量内存快照（含 ESCC/corner 等所有源），仅观察用
    self.rcp_custin = get_custin_radar_can_parser()
    self.rcp_corner_objects = get_corner_object_can_parser(CP, self.corner_object_tracks)
    self.rcp_corner_objects_180 = get_corner_object_180_can_parser(CP, self.corner_object_180_tracks)
    self.rcp_corner_objects_430 = get_corner_object_430_can_parser(CP, self.corner_object_430_tracks)
    # Enabling raw radar tracks on legacy CAN disables the stock SCC11 stream on
    # some Hyundai/Kia platforms. Camera-SCC cars may still use SCC11.
    # ESCC 模式（EnableEscc=1、0x2AB 在 bus0，且 enhanced_scc 成立）下必须一并关掉
    # SCC parser：openpilot 自己会往 bus0 发 SCC11/SCC12（hyundaican.py），此后 bus0
    # 上不再有车辆侧的 SCC11 RX，只剩 panda 把本机发出的帧回显成 src=128。
    # 继续订阅会让这个 CANParser 永远 can_valid=False -> RadarData.errors.canError
    # -> liveTracks.valid=False -> radarState.valid=False
    # -> 屏幕打出「CAN错误：请检查连接！！」。
    # 与下面 scc_ready 的 "not self.enhanced_scc" 保持一致：ESCC 模式不建 SCC parser。
    use_scc_parser = (not self.enhanced_scc and
                      not (self.radar_tracks and not self.canfd and not (CP.flags & HyundaiFlags.CAMERA_SCC)))
    self.rcp_scc = get_radar_can_parser_scc(CP) if use_scc_parser else None
    self.trigger_msg_scc = 416 if self.canfd else 0x420

    self.trigger_msg_tracks = self.radar_start_addr + self.radar_required_msg_count - 1
    if self.enhanced_scc:
      self.trigger_msg_tracks = 683
    self.trigger_msg_corner_objects = CORNER_OBJECT_235_START_ADDR + CORNER_OBJECT_235_MSG_COUNT - 1
    self.trigger_msg_corner_objects_180 = CORNER_OBJECT_180_START_ADDR + CORNER_OBJECT_180_MSG_COUNT - 1
    self.trigger_msg_corner_objects_430 = CORNER_OBJECT_430_RIGHT_START_ADDR + CORNER_OBJECT_430_MSG_COUNT_PER_SIDE - 1
    self.track_id = 0

    self.corner_objects_available = self.rcp_corner_objects is not None or self.rcp_corner_objects_180 is not None or self.rcp_corner_objects_430 is not None
    # ESCC 生效时不能用 radarUnavailable 把整个接口短路：radarUnavailable 只是
    # 启动指纹里"有没有看到 0x500"的一次快照，会误判（雷达实际在发、只是指纹
    # 窗口没抓到）。一旦短路，ESCC（0x2AB）解析器建了也永远不会被 update()，
    # 一个点都出不来 -> 只剩视觉 lead（UI 蓝框）。
    self.radar_off_can = CP.radarUnavailable and not self.corner_objects_available and not self.enhanced_scc
    print(
      "RadarInterface: "
      f"radarUnavailable={CP.radarUnavailable} radarTracks={self.radar_tracks} "
      f"group4={self.radar_group4} "
      f"corner235={self.rcp_corner_objects is not None} corner180={self.rcp_corner_objects_180 is not None} "
      f"corner430={self.rcp_corner_objects_430 is not None} "
      f"radarOffCan={self.radar_off_can}"
    )

    self.vRel_last = 0
    self.dRel_last = 0
    self.corner_object_430_prev_d_rel = {}
    self.corner_object_430_prev_v_rel = {}
    self.corner_object_430_prev_y_rel = {}
    self.corner_object_430_prev_yv_rel = {}
    self.corner_object_430_prev_code = {}
    self.corner_object_430_history = {}
    self.corner_object_430_noncenter_inward_frames = {}

    self.group3_track_ids = Group3TrackIds()

    # Initialize pts
    if self.rcp_tracks is not None:
      total_tracks = self.radar_msg_count * (2 if self.radar_group1 else 1)
      for track_id in range(total_tracks):
        t_id = track_id + 32
        self.pts[t_id] = structs.RadarData.RadarPoint()
        self.pts[t_id].measured = False
        self.pts[t_id].trackId = t_id

    if self.rcp_scc is not None:
      self.pts[SCC_TID] = structs.RadarData.RadarPoint()
      self.pts[SCC_TID].trackId = SCC_TID
      self.pts[SCC_TID].radarSource = "scc"
    if self.enhanced_scc:
      self.pts[ESCC_TID] = structs.RadarData.RadarPoint()
      self.pts[ESCC_TID].measured = False
      self.pts[ESCC_TID].trackId = ESCC_TID
      # capnp 的 RadarSource 枚举只有 frontRadar/scc/corner235/corner180/corner430，
      # 没有 escc。写非法枚举名会让 capnp 抛 AttributeError，card 进程直接崩溃
      # （EnableEscc=1 + 车型识别成功 = 必崩，openpilot 完全不可用）。
      # ESCC（0x2AB）是原车 SCC 雷达选出的唯一目标，语义上就是原车 SCC 目标，
      # 所以按 scc 处理：这样它才能进入 EnableRadarTracks<=0 的 scc 选源范围
      # （select_primary_radar_points 的候选 + allowed_output_sources 白名单）。
      # 之前借 frontRadar 会让没有原始雷达点的车在默认档位被当成前雷达点排除，
      # 候选集为空 -> 只剩视觉 lead -> UI 画蓝框。
      self.pts[ESCC_TID].radarSource = "scc"
    if self.rcp_corner_objects is not None:
      for slot in range(CORNER_OBJECT_235_MSG_COUNT):
        t_id = CORNER_OBJECT_235_TRACK_ID_OFFSET + slot
        self.pts[t_id] = structs.RadarData.RadarPoint()
        self.pts[t_id].measured = False
        self.pts[t_id].trackId = t_id
        self.pts[t_id].radarSource = "corner235"
    if self.rcp_corner_objects_180 is not None:
      for slot in range(CORNER_OBJECT_180_MSG_COUNT * CORNER_OBJECT_180_SLOTS_PER_MSG):
        t_id = CORNER_OBJECT_180_TRACK_ID_OFFSET + slot
        self.pts[t_id] = structs.RadarData.RadarPoint()
        self.pts[t_id].measured = False
        self.pts[t_id].trackId = t_id
        self.pts[t_id].radarSource = "corner180"
    if self.rcp_corner_objects_430 is not None:
      for slot in range(CORNER_OBJECT_430_MSG_COUNT_PER_SIDE * 2 * CORNER_OBJECT_430_SLOTS_PER_MSG):
        t_id = CORNER_OBJECT_430_TRACK_ID_OFFSET + slot
        self.pts[t_id] = structs.RadarData.RadarPoint()
        self.pts[t_id].measured = False
        self.pts[t_id].trackId = t_id
        self.pts[t_id].radarSource = "corner430"

    self.frame = 0
    # 0x238 点云诊断日志（旁路记录，IO 失败自动停用，绝不影响雷达控制链路）
    self.custin_diag = custin_diag_logger()


  def update(self, can_strings):
    self.frame += 1
    if self.radar_off_can or (self.rcp_tracks is None and self.rcp_scc is None and self.rcp_corner_objects is None and self.rcp_corner_objects_180 is None and self.rcp_corner_objects_430 is None):
      return super().update(None)

    if self.rcp_scc is not None:
      vls_s = self.rcp_scc.update(can_strings)
      self.updated_scc.update(vls_s)

    track_ready = False
    if (self.radar_tracks or self.enhanced_scc) and self.rcp_tracks is not None:
      vls_t = self.rcp_tracks.update(can_strings)
      self.updated_tracks.update(vls_t)
      track_ready = self.trigger_msg_tracks in self.updated_tracks
    # 点云总开关每帧重查：文件存在才 update parser，关闭时零解析开销。
    # 设置页创建/删除文件即时生效，无需重启 radard。
    self.custin_radar = os.path.exists(CUSTIN_SWITCH_FILE)
    if self.custin_radar:
      vls_custin = self.rcp_custin.update(can_strings)
      self.updated_custin.update(vls_custin)

    corner_ready = False
    if self.rcp_corner_objects is not None:
      vls_c = self.rcp_corner_objects.update(can_strings)
      self.updated_corner_objects.update(vls_c)
      corner_ready = self.trigger_msg_corner_objects in self.updated_corner_objects

    corner_180_ready = False
    if self.rcp_corner_objects_180 is not None:
      vls_180 = self.rcp_corner_objects_180.update(can_strings)
      self.updated_corner_objects_180.update(vls_180)
      corner_180_ready = self.trigger_msg_corner_objects_180 in self.updated_corner_objects_180

    corner_430_ready = False
    if self.rcp_corner_objects_430 is not None:
      vls_430 = self.rcp_corner_objects_430.update(can_strings)
      self.updated_corner_objects_430.update(vls_430)
      corner_430_ready = self.trigger_msg_corner_objects_430 in self.updated_corner_objects_430

    scc_ready = not self.radar_tracks and not self.enhanced_scc and self.frame % 5 == 0 and self.rcp_scc is not None

    if track_ready:
      self._update(self.updated_tracks)
      self.updated_tracks.clear()

    if corner_ready:
      self._update_corner_objects(self.updated_corner_objects)
      self.corner_object_missed_updates = 0
      self.updated_corner_objects.clear()

    if corner_180_ready:
      self._update_corner_objects_180(self.updated_corner_objects_180)
      self.corner_object_180_missed_updates = 0
      self.updated_corner_objects_180.clear()

    if corner_430_ready:
      self._update_corner_objects_430(self.updated_corner_objects_430)
      self.corner_object_430_missed_updates = 0
      self.updated_corner_objects_430.clear()

    # Corner radar runs at its own cadence. Do not let corner-only frames publish
    # RadarData, since liveTracks uses a fixed radarTimeStep for aLead/jLead.
    publish_ready = track_ready or scc_ready
    if not publish_ready:
      return None

    if self.rcp_scc is not None:
      self._update_scc(self.updated_scc)
    if self.rcp_corner_objects is not None:
      if self.updated_corner_objects:
        self._update_corner_objects(self.updated_corner_objects)
        self.corner_object_missed_updates = 0
      else:
        self.corner_object_missed_updates += 1
        if self.corner_object_missed_updates > 10:
          self._clear_corner_objects()
    if self.rcp_corner_objects_180 is not None:
      if self.updated_corner_objects_180:
        self._update_corner_objects_180(self.updated_corner_objects_180)
        self.corner_object_180_missed_updates = 0
      else:
        self.corner_object_180_missed_updates += 1
        if self.corner_object_180_missed_updates > 10:
          self._clear_corner_objects_180()
    if self.rcp_corner_objects_430 is not None:
      if self.updated_corner_objects_430:
        self._update_corner_objects_430(self.updated_corner_objects_430)
        self.corner_object_430_missed_updates = 0
      else:
        self.corner_object_430_missed_updates += 1
        if self.corner_object_430_missed_updates > 10:
          self._clear_corner_objects_430()
    self.updated_scc.clear()
    self.updated_corner_objects.clear()
    self.updated_corner_objects_180.clear()
    self.updated_corner_objects_430.clear()

    # 叠加 0x238 多目标点云：在 ret 构造前写入 self.pts，随 ret.points 全量发布为
    # liveTracks（显示侧与控制侧共用的输入）；aRel=-999 的点只被控制侧排除，显示照常出散点。
    if self.custin_radar:
      self._update_custin_tracks()
    else:
      self._clear_custin_tracks()
    self.updated_custin.clear()

    ret = structs.RadarData()
    if ((self.rcp_tracks is not None and (self.radar_tracks or self.enhanced_scc) and not self.rcp_tracks.can_valid) or
        (self.rcp_scc is not None and not self.corner_objects_available and not self.rcp_scc.can_valid) or
        (self.rcp_corner_objects is not None and not self.rcp_corner_objects.can_valid) or
        (self.rcp_corner_objects_180 is not None and not self.rcp_corner_objects_180.can_valid) or
        (self.rcp_corner_objects_430 is not None and not self.rcp_corner_objects_430.can_valid)):
      ret.errors.canError = True
    ret.points = [point for point in self.pts.values() if point.measured]
    return ret

  def _clear_custin_tracks(self):
    """点云总开关关闭：清掉 200~209 残留点、4 个时序历史字典与 parser 缓存。

    self.pts 里只剩 ESCC/普通雷达/corner 点，所以显示散点消失、控制侧也不再
    有点云候选，纵向回到只认 ESCC 主目标；下次开启从干净基线重建稳定帧计数。
    另写一条 sw=0 的空诊断帧，事后能区分「雷达没看到」和「点云被手动关掉」。
    """
    for _i in range(CUSTIN_RADAR_TRACKS):
      self.pts.pop(CUSTIN_RADAR_TID_BASE + _i, None)
    self.updated_custin.clear()
    self.custin_v_abs_prev.clear()
    self.custin_ctrl_streak.clear()
    self.custin_prev_drel.clear()
    self.all_points = list(self.pts.values())
    diag = getattr(self, "custin_diag", None)
    if diag is not None:
      try:
        diag.write({"t": round(time.time(), 3), "ve": num(self.v_ego), "sw": 0, "slots": []})
      except Exception:
        pass

  def _update_custin_tracks(self):
    """把 0x238 的 10 个槽位解成 self.pts 里的点，供 liveTracks / DPathRadarController 使用。

    与 ESCC 主目标并存：ESCC_TID=1 保持不动，这里用 200~209。
    vRel 由 V_ABS 减本车速度得到（不用距离差分——30m 处差分会引入约 1.5m
    噪声，把静止车误判成正在远离，原提交实测会导致诱导加速）。

    每个槽位按「有效性 → 时序连续性 → 打标」三步处理：
      有效性/连续性不通过 ⇒ pop 掉该槽并清空该槽的 4 个历史字典，
      下一帧无条件重建基线；这类拒收连显示散点也不会有，
      diag_log.py 的 src 流仍会记下该槽的原始信号，便于事后区分
      「雷达没看到」和「门控砍掉了」。
      打标：通过的槽位写成 RadarPoint，aRel=-999（控制禁入）或 nan（控制候选），
      两种都写进 self.pts，所以显示侧始终拿到全量点。
    点云点刻意不赋 trackState（默认 0），原因见下方回归防护标注。
    本函数只在 CUSTIN_SWITCH_FILE 存在时被调用；关闭时由 update() 清残留点
    并写一条 sw=0 的空诊断帧，开启时每条诊断帧带 sw=1。
    """
    for index, addr in enumerate(CUSTIN_RADAR_ADDRS):
      tid = CUSTIN_RADAR_TID_BASE + index
      msg = self.rcp_custin.vl.get(addr)
      if msg is None:
        self.pts.pop(tid, None)
        self.custin_v_abs_prev.pop(tid, None)
        self.custin_ctrl_streak.pop(tid, None)
        self.custin_prev_drel.pop(tid, None)
        continue
      rng = float(msg['LONG_DIST'])
      score = int(msg['SCORE'])
      # 横向：DBC 的 LAT_DIST 与 openpilot yRel 方向相反，取负
      y_rel = -float(msg['LAT_DIST'])
      v_abs = float(msg['V_ABS'])
      # [防误刹] 负速度伪点过滤：V_ABS 异常解码会出现负值，直接丢弃
      if v_abs < -0.5 or not math.isfinite(v_abs):
        self.pts.pop(tid, None)
        self.custin_v_abs_prev.pop(tid, None)
        self.custin_ctrl_streak.pop(tid, None)
        self.custin_prev_drel.pop(tid, None)
        continue
      # [防误刹] 同槽位绝对速度一致性门控：0x238 槽位会在目标间切换，
      # 实测逆光段 TID200 相对速度单帧从 +2.3 跳到 -8.8 m/s，造成 4~5m 假近点误减速。
      # 同一槽位单帧 v_abs 跳变超过 3 m/s 视为槽位切换/解码噪声，拒收该帧并清历史，
      # 下一帧无条件重建基线；真实目标加速度远低于此门槛，不受影响。
      prev_v_abs = self.custin_v_abs_prev.get(tid)
      if prev_v_abs is not None and abs(v_abs - prev_v_abs) > CUSTIN_MAX_V_ABS_STEP:
        self.pts.pop(tid, None)
        self.custin_v_abs_prev.pop(tid, None)
        self.custin_ctrl_streak.pop(tid, None)
        self.custin_prev_drel.pop(tid, None)
        continue
      # 对齐 Henry Chen 0680518 原资料：解析层只做基本有效性过滤（距离/分数/横向/
      # 负速度/同槽位速度跳变），不按邻道或静止状态砍点。原资料的防误刹门控位于
      # 视觉-雷达匹配层：stopped_nearer(0.30/5m)、dist_sane(7%/2m + same_object
      # 0.6s headway, v_ego>15km/h)、vel_sane、lane_mismatch。
      # 设备 primary.py 已有等价门控：STATIONARY_VISION_DISTANCE_FRACTION=0.30、
      # _stationary_vision_base_cost 6m 下限、VISION_RADAR_MAX_DISTANCE_ERROR_M=15m、
      # 速度与横向一致性，并由 trackState=0 回归防护兜底。
      in_lane = abs(y_rel) < CUSTIN_LANE_HALF_WIDTH
      score_ok = score >= CUSTIN_MIN_SCORE or (in_lane and score >= CUSTIN_MIN_SCORE_IN_LANE)
      primary = (index == 0)
      floor = CUSTIN_PRIMARY_MIN_RANGE if primary else CUSTIN_MIN_RANGE
      keep = rng > floor and score_ok and (primary or abs(y_rel) < CUSTIN_MAX_ABS_Y)
      if not keep:
        self.pts.pop(tid, None)
        self.custin_v_abs_prev.pop(tid, None)
        self.custin_ctrl_streak.pop(tid, None)
        self.custin_prev_drel.pop(tid, None)
        continue
      # 时序跟踪 + 逆光假近点防护（属于有效性过滤，会 pop 该槽 ⇒ 显示也没这个点）。
      # 0x238 约 20Hz，帧间相对位移正常 <1m；
      # 今日全量日志实证：逆光段主槽会单帧突然变近 3~6m（视觉 prob<0.4，41/47 次），
      # 造成假近点误减速。超过 2.5m 视为槽位切换/多径反射伪点：拒收该帧并清历史，
      # 下一帧无条件重建基线，与 CUSTIN_MAX_V_ABS_STEP 的速度跳变防护保持一致。
      prev_d_rel = self.custin_prev_drel.get(tid)
      if prev_d_rel is not None and abs(rng - prev_d_rel) > CUSTIN_CTRL_MAX_POSITION_STEP_M:
        self.pts.pop(tid, None)
        self.custin_v_abs_prev.pop(tid, None)
        self.custin_ctrl_streak.pop(tid, None)
        self.custin_prev_drel.pop(tid, None)
        continue
      self.custin_ctrl_streak[tid] = self.custin_ctrl_streak.get(tid, 0) + 1
      stable = self.custin_ctrl_streak[tid] >= CUSTIN_CTRL_MIN_STABLE_FRAMES
      # ============================================================
      # ★ 回归防护标注（2026-12-19，禁止删除/禁止给点云补 trackState）★
      # 下方点云点刻意不赋值 trackState，capnp 默认 = 0。这是防误刹的关键：
      # 主匹配 primary.py 里所有「静止物升级成主车」的确认门槛都要求
      # trackState >= 2（STATIONARY_FRONT_POSITION_LOCK_MIN_TRACK_STATE、
      # radar-only stationary promotion、closing range 等）。
      # 点云 trackState=0 ⇒ 静止点云杂波拿不到升级资格 ⇒ 不会误当静止前车急刹。
      # ⚠️ 若给点云补上 trackState（尤其 >=2），静止杂波将被当作静止目标采纳，
      #    「前面没车却急刹」会显著恶化。除非同步重做防误刹验证，否则禁止补值。
      # 代价：点云静止目标可能跟不稳（拿不到位置锁定增强）——方向对误刹有利，可接受。
      # ============================================================
      point = structs.RadarData.RadarPoint()
      point.trackId = tid
      point.radarSource = "frontRadar"
      point.measured = True
      point.dRel = rng
      point.yRel = y_rel
      point.vRel = v_abs - self.v_ego
      point.vLead = v_abs
      control_min_score = (CUSTIN_CONTROL_MIN_SCORE_ADJ if abs(y_rel) >= CUSTIN_LANE_HALF_WIDTH
                           else CUSTIN_CONTROL_MIN_SCORE)
      # 第一层：雷达端原始质量，四个条件全过才是「控制候选」(aRel=nan)：
      #   分数达标（本车道 30 / 邻道 45）、主槽且本车道（CUSTIN_CONTROL_PRIMARY_ONLY）、
      #   V_ABS>1.0（排除静止点）、同槽连续稳定 >=3 帧。
      # 只是候选，还要在 controller.py 过第三层视觉/ESCC 交叉确认才真正进控制；
      # 2026-12-29 早上误刹段 96 帧 SCORE 30~32 但视觉概率仅 0.1~0.38、ESCC 0 帧，
      # 正是被第三层挡住。不通过写 aRel=-999，点仍留在 self.pts 供显示。
      control_ok = (score >= control_min_score
                    and (not CUSTIN_CONTROL_PRIMARY_ONLY or (primary and in_lane))
                    and v_abs > CUSTIN_CTRL_MIN_MOVING_SPEED
                    and stable)
      point.aRel = (CUSTIN_CTRL_EXCLUDED_A_REL if not control_ok
                    else float('nan'))
      point.yvRel = 0.0
      self.custin_v_abs_prev[tid] = v_abs
      self.custin_prev_drel[tid] = rng
      self.pts[tid] = point

    self.all_points = list(self.pts.values())

    # 诊断：记录 10 个槽位本帧的原始信号与解析结果（含被丢弃/禁入的槽位）。
    # 纯只读快照，不参与上面的任何判定，也不改 self.pts。
    diag = getattr(self, "custin_diag", None)
    if diag is not None:
      try:
        slots = []
        for index, addr in enumerate(CUSTIN_RADAR_ADDRS):
          tid = CUSTIN_RADAR_TID_BASE + index
          msg = self.rcp_custin.vl.get(addr)
          row = {"id": tid}
          if msg is not None:
            row.update({
              "r": num(msg["LONG_DIST"]),
              "y": num(msg["LAT_DIST"]),
              "va": num(msg["V_ABS"]),
              "sc": int(msg["SCORE"]),
              "st": int(self.custin_ctrl_streak.get(tid, 0)),
            })
          pt = self.pts.get(tid)
          row["keep"] = int(pt is not None)
          row["ctrl"] = int(pt is not None and not (float(pt.aRel) < -100.0))
          row["d"] = num(pt.dRel) if pt is not None else None
          row["ar"] = num(pt.aRel) if pt is not None else None
          slots.append(row)
        diag.write({"t": round(time.time(), 3), "ve": num(self.v_ego), "sw": 1, "slots": slots})
      except Exception:
        pass

  def _update(self, updated_messages):
    if self.enhanced_scc:
      msg = self.rcp_tracks.vl["ESCC"]
      valid = msg['ACC_ObjStatus'] and msg['ACC_ObjDist'] < 204.6
      ii = ESCC_TID
      if valid:
        self.pts[ii].measured = True
        self.pts[ii].trackId = ESCC_TID
        self.pts[ii].dRel = msg['ACC_ObjDist']
        self.pts[ii].yRel = -msg['ACC_ObjLatPos']
        self.pts[ii].vRel = msg['ACC_ObjRelSpd']
        self.pts[ii].vLead = self.pts[ii].vRel + self.v_ego
        self.pts[ii].aRel = 0.0
        self.pts[ii].yvRel = 0.0
      else:
        self.pts[ii].measured = False
        self.pts[ii].dRel = 0
        self.pts[ii].yRel = 0
        self.pts[ii].vRel = 0
        self.pts[ii].vLead = self.v_ego
        self.pts[ii].aRel = float('nan')
        self.pts[ii].yvRel = 0
      return

    if self.radar_group3:
      objects = {
        addr: Group3Object.from_signals(self.rcp_tracks.vl[f"RADAR_TRACK_{addr:x}"])
        for addr in range(self.radar_start_addr, self.radar_start_addr + self.radar_msg_count)
        if addr in updated_messages
      }
      assignments = self.group3_track_ids.update(objects)
      # Remove old slot entries, including migrated IDs. An unmeasured copy in
      # the previous slot would otherwise reset the surviving object's filter.
      for slot in range(32, 32 + self.radar_msg_count):
        self.pts.pop(slot, None)
      for addr, track_id in assignments.items():
        obj = objects[addr]
        point = structs.RadarData.RadarPoint()
        point.trackId, point.radarSource, point.measured = track_id, "frontRadar", True
        point.dRel, point.yRel, point.vRel = obj.d_rel, obj.y, obj.v
        point.vLead, point.aRel, point.yvRel = self.v_ego + obj.v, float("nan"), 0.0
        self.pts[32 + addr - self.radar_start_addr] = point
      return

    t_id = 32
    for addr in range(self.radar_start_addr, self.radar_start_addr + self.radar_msg_count):

      msg = self.rcp_tracks.vl[f"RADAR_TRACK_{addr:x}"]
      track_state = 0
      optional_track_stale = (addr >= self.radar_start_addr + self.radar_required_msg_count and
                              addr not in updated_messages)

      if self.radar_group1:
        valid = msg['VALID_CNT1'] > 10
      elif self.canfd:
        valid, track_state = canfd_group2_track_status(msg)
      elif self.radar_group4:
        # EN: DNMWR006 exposes eight stable tracked-object slots at 0x500-0x507.
        #     Messages from 0x508 onward are distance-sorted raw detections without
        #     stable IDs, so they are excluded. OBJECT_STATE 3 is a confirmed track;
        #     empty slots use LONG_DIST raw 0xfff8 (409.55 m). Driving logs reached
        #     317.80 m, so 325 m preserves every observed confirmed track while
        #     retaining margin from the empty-slot sentinel. Keep the +/-6 m
        #     ego/adjacent-lane envelope to suppress farther roadside reflections.
        # KO: DNMWR006의 안정적인 추적 객체 슬롯은 0x500~0x507의 8개임.
        #     0x508 이후 메시지는 고정 ID가 없는 거리순 raw detection이므로 제외함.
        #     OBJECT_STATE 3은 확정 추적 객체이며, 빈 슬롯은 LONG_DIST raw
        #     0xfff8(409.55m)을 사용함. 주행 로그의 최대값은 317.80m였으므로
        #     325m 상한으로 관측된 확정 트랙을 모두 보존하면서 빈 슬롯 값과 충분한
        #     여유를 확보함. 원거리 도로변 반사를 줄이기 위해 좌우 6m 범위를 유지함.
        valid = (msg['OBJECT_STATE'] == 3 and 0.2 < msg['LONG_DIST'] < RADAR_GROUP4_MAX_LONG_DIST and
                 abs(msg['LAT_DIST']) <= RADAR_GROUP4_MAX_YREL)
      else:
        valid = msg['STATE'] in (3, 4)

      # Optional slots do not participate in CAN validity. Therefore explicitly
      # require a fresh frame in each radar cycle instead of retaining a valid
      # object from the last cycle if the upper bank stops transmitting.
      valid = valid and not optional_track_stale

      self.pts[t_id].measured = bool(valid)
      if not valid:
        self.pts[t_id].dRel = 0
        self.pts[t_id].yRel = 0
        self.pts[t_id].vRel = 0
        self.pts[t_id].vLead = self.pts[t_id].vRel + self.v_ego
        self.pts[t_id].aRel = float('nan')
        self.pts[t_id].yvRel = 0
      elif self.radar_group1:
        self.pts[t_id].dRel = msg['LONG_DIST1']
        self.pts[t_id].yRel = msg['LAT_DIST1']
        self.pts[t_id].vRel = msg['REL_SPEED1']
        self.pts[t_id].vLead = self.pts[t_id].vRel + self.v_ego
        self.pts[t_id].aRel = msg['REL_ACCEL1']
        self.pts[t_id].yvRel = msg['LAT_SPEED1']
      elif self.canfd:
        self.pts[t_id].dRel = msg['LONG_DIST']
        self.pts[t_id].yRel = msg['LAT_DIST']
        self.pts[t_id].vRel = msg['REL_SPEED']
        self.pts[t_id].vLead = self.pts[t_id].vRel + self.v_ego
        self.pts[t_id].aRel = msg['REL_ACCEL']
        self.pts[t_id].yvRel = msg['LAT_SPEED']
        self.pts[t_id].trackState = track_state
      elif self.radar_group4:
        self.pts[t_id].dRel = msg['LONG_DIST']
        self.pts[t_id].yRel = -msg['LAT_DIST']
        self.pts[t_id].vRel = msg['REL_SPEED']
        self.pts[t_id].vLead = self.pts[t_id].vRel + self.v_ego
        self.pts[t_id].aRel = float('nan')
        self.pts[t_id].yvRel = 0.0
      else:
        azimuth = math.radians(msg['AZIMUTH'])
        self.pts[t_id].dRel = math.cos(azimuth) * msg['LONG_DIST']
        self.pts[t_id].yRel = 0.5 * -math.sin(azimuth) * msg['LONG_DIST']
        self.pts[t_id].vRel = msg['REL_SPEED']
        self.pts[t_id].vLead = self.pts[t_id].vRel + self.v_ego
        self.pts[t_id].aRel = msg['REL_ACCEL']
        self.pts[t_id].yvRel = 0.0

      t_id += 1
    # Radar group 1 carries two messages per object.
    if self.radar_group1:
      for addr in range(self.radar_start_addr, self.radar_start_addr + self.radar_msg_count):
        msg = self.rcp_tracks.vl[f"RADAR_TRACK_{addr:x}"]

        optional_track_stale = (addr >= self.radar_start_addr + self.radar_required_msg_count and
                                addr not in updated_messages)
        valid = msg['VALID_CNT2'] > 10 and not optional_track_stale
        self.pts[t_id].measured = bool(valid)
        if not valid:
          self.pts[t_id].dRel = 0
          self.pts[t_id].yRel = 0
          self.pts[t_id].vRel = 0
          self.pts[t_id].vLead = self.pts[t_id].vRel + self.v_ego
          self.pts[t_id].aRel = float('nan')
          self.pts[t_id].yvRel = 0
        else:
          self.pts[t_id].dRel = msg['LONG_DIST2']
          self.pts[t_id].yRel = msg['LAT_DIST2']
          self.pts[t_id].vRel = msg['REL_SPEED2']
          self.pts[t_id].vLead = self.pts[t_id].vRel + self.v_ego
          self.pts[t_id].aRel = msg['REL_ACCEL2']
          self.pts[t_id].yvRel = msg['LAT_SPEED2']

        t_id += 1

  def _update_corner_objects(self, updated_messages):
    if self.rcp_corner_objects is None:
      return

    if not updated_messages:
      self._clear_corner_objects()
      return

    candidates = []
    for slot, addr in enumerate(range(CORNER_OBJECT_235_START_ADDR, CORNER_OBJECT_235_START_ADDR + CORNER_OBJECT_235_MSG_COUNT)):
      t_id = CORNER_OBJECT_235_TRACK_ID_OFFSET + slot
      msg = self.rcp_corner_objects.vl[f"CORNER_RADAR_235_OBJECTS_{addr:x}"]

      d_rel = msg["OBJ_REL_POS_X"]
      y_rel = msg["OBJ_REL_POS_Y"]
      v_rel = msg["OBJ_REL_VEL_X"]
      yv_rel = msg["OBJ_REL_VEL_Y"]
      a_rel = msg["OBJ_REL_ACCEL_X"]
      # Side objects are clipped to x=0 by the corner radar. Quality, identity,
      # and lateral motion still describe a real object, so keep them for
      # corner-confirmed front-radar association in radard.
      valid = msg["OBJ_QUAL_LEVEL"] > 0 and corner_object_position_valid(d_rel, y_rel) and v_rel > -99.0

      if not valid:
        continue
      candidates.append((t_id, int(msg["OBJ_OBJECT_ID"]), int(msg["OBJ_AGE"]), int(msg["OBJ_QUAL_LEVEL"]),
                         d_rel, y_rel, v_rel, yv_rel, a_rel))

    self._apply_corner_objects("corner235", candidates,
                               range(CORNER_OBJECT_235_TRACK_ID_OFFSET,
                                     CORNER_OBJECT_235_TRACK_ID_OFFSET + CORNER_OBJECT_235_MSG_COUNT))

  def _update_corner_objects_180(self, updated_messages):
    if self.rcp_corner_objects_180 is None:
      return

    if not updated_messages:
      self._clear_corner_objects_180()
      return

    candidates = []
    for msg_index, addr in enumerate(range(CORNER_OBJECT_180_START_ADDR, CORNER_OBJECT_180_START_ADDR + CORNER_OBJECT_180_MSG_COUNT)):
      msg = self.rcp_corner_objects_180.vl[f"CORNER_RADAR_180_OBJECTS_{addr:x}"]
      for slot_index in range(CORNER_OBJECT_180_SLOTS_PER_MSG):
        t_id = CORNER_OBJECT_180_TRACK_ID_OFFSET + msg_index * CORNER_OBJECT_180_SLOTS_PER_MSG + slot_index
        prefix = f"SLOT{slot_index + 1}_"
        d_rel = msg[f"{prefix}REL_POS_X"]
        y_rel = msg[f"{prefix}REL_POS_Y"]
        v_rel = msg[f"{prefix}REL_VEL_X"]
        yv_rel = msg[f"{prefix}REL_VEL_Y"]
        a_rel = msg[f"{prefix}REL_ACCEL_X"]
        valid = msg[f"{prefix}QUAL_LEVEL"] > 0 and corner_object_position_valid(d_rel, y_rel) and v_rel > -99.0

        if not valid:
          continue
        candidates.append((t_id, int(msg[f"{prefix}OBJECT_ID"]), int(msg[f"{prefix}AGE"]), int(msg[f"{prefix}QUAL_LEVEL"]),
                           d_rel, y_rel, v_rel, yv_rel, a_rel))

    self._apply_corner_objects("corner180", candidates,
                               range(CORNER_OBJECT_180_TRACK_ID_OFFSET,
                                     CORNER_OBJECT_180_TRACK_ID_OFFSET + CORNER_OBJECT_180_MSG_COUNT * CORNER_OBJECT_180_SLOTS_PER_MSG))

  def _apply_corner_objects(self, source, candidates, slot_ids):
    for t_id in slot_ids:
      self._clear_point(t_id)

    # The same object can occupy two CAN slots for one cycle during a slot handoff.
    # Only merge physically close copies. The radar can assign one object ID to
    # two distant objects concurrently, so object ID alone is not an identity.
    objects = deduplicate_corner_candidates(candidates)
    track_ids = self.corner_object_track_ids.get_track_ids(source, objects)

    for t_id, _, _, _, d_rel, y_rel, v_rel, yv_rel, a_rel in objects:
      point = self.pts[t_id]
      point.measured = True
      point.trackId = track_ids[t_id]
      point.radarSource = source
      point.dRel = d_rel
      point.yRel = y_rel
      point.vRel = v_rel
      point.vLead = v_rel + self.v_ego
      point.aRel = a_rel
      point.yvRel = yv_rel

  def _update_corner_objects_430(self, updated_messages):
    if self.rcp_corner_objects_430 is None:
      return

    if not updated_messages:
      self._clear_corner_objects_430()
      return

    bank_defs = (
      (CORNER_OBJECT_430_LEFT_START_ADDR, 1.0, 0),
      (CORNER_OBJECT_430_RIGHT_START_ADDR, -1.0, CORNER_OBJECT_430_MSG_COUNT_PER_SIDE * CORNER_OBJECT_430_SLOTS_PER_MSG),
    )
    for start_addr, side_sign, track_base in bank_defs:
      bins = []
      for msg_index, addr in enumerate(range(start_addr, start_addr + CORNER_OBJECT_430_MSG_COUNT_PER_SIDE)):
        msg = self.rcp_corner_objects_430.vl[f"CORNER_RADAR_430_OBJECTS_{addr:x}"]
        for slot_index in range(CORNER_OBJECT_430_SLOTS_PER_MSG):
          prefix = f"SLOT{slot_index + 1}_"
          distance_raw = int(msg[f"{prefix}DISTANCE_RAW"])
          raw = (
            distance_raw |
            (int(msg[f"{prefix}META_13_15"]) << 13) |
            (int(msg[f"{prefix}META_BYTE_2"]) << 16) |
            (int(msg[f"{prefix}META_BYTE_3"]) << 24)
          )
          code = (
            int(msg[f"{prefix}META_13_15"]),
            int(msg[f"{prefix}META_BYTE_2"]),
            int(msg[f"{prefix}META_BYTE_3"]),
          )
          d_rel = distance_raw * 0.05
          default_distance = CORNER_OBJECT_430_DEFAULT_DISTANCE_RAW_MIN <= distance_raw <= CORNER_OBJECT_430_DEFAULT_DISTANCE_RAW_MAX
          base_valid = (
            raw not in CORNER_OBJECT_430_EMPTY_RAW_VALUES and
            distance_raw not in (0, 8000, 8191) and
            not default_distance and
            0.2 < d_rel < CORNER_OBJECT_430_MAX_DREL
          )
          candidate_valid = (
            base_valid and
            slot_index + 1 not in CORNER_OBJECT_430_CANDIDATE_EXCLUDED_SLOTS and
            code[2] in CORNER_OBJECT_430_CANDIDATE_META_BYTE_3 and
            code[1] in CORNER_OBJECT_430_STRONG_META_BYTE_2 + CORNER_OBJECT_430_WEAK_META_BYTE_2
          )
          bins.append({
            "msg_index": msg_index,
            "slot_index": slot_index,
            "distance_raw": distance_raw,
            "d_rel": d_rel,
            "code": code,
            "candidate_valid": candidate_valid,
          })

      supported_bins = []
      candidates = [b for b in bins if b["candidate_valid"]]
      for b in candidates:
        support = 1
        for other in candidates:
          if other is b:
            continue
          if abs(other["msg_index"] - b["msg_index"]) > 1:
            continue
          if abs(other["slot_index"] - b["slot_index"]) > 2:
            continue
          if abs(other["distance_raw"] - b["distance_raw"]) > CORNER_OBJECT_430_CANDIDATE_RAW_DELTA:
            continue
          support += 1
        min_support = (CORNER_OBJECT_430_STRONG_MIN_SUPPORT if b["code"][1] in CORNER_OBJECT_430_STRONG_META_BYTE_2
                       else CORNER_OBJECT_430_WEAK_MIN_SUPPORT)
        if support >= min_support:
          supported_bins.append({**b, "support": support})

      clusters = []
      for b in sorted(supported_bins, key=lambda item: item["distance_raw"]):
        if not clusters or b["distance_raw"] - clusters[-1][-1]["distance_raw"] > CORNER_OBJECT_430_CLUSTER_RAW_GAP:
          clusters.append([b])
        else:
          clusters[-1].append(b)
      clusters = sorted(clusters, key=lambda cluster: sum(b["distance_raw"] for b in cluster) / len(cluster))[:CORNER_OBJECT_430_MAX_TRACKS_PER_SIDE]

      cluster_objects = []
      for cluster in clusters:
        msg_index = sum(b["msg_index"] for b in cluster) / len(cluster)
        slot = sum(b["slot_index"] + 1 for b in cluster) / len(cluster)
        lateral_cell = (CORNER_OBJECT_430_LATERAL_CELL_MSG_WEIGHT * msg_index +
                        CORNER_OBJECT_430_LATERAL_CELL_SLOT_WEIGHT * slot)
        mapped_cell = lateral_cell if side_sign > 0.0 else CORNER_OBJECT_430_RIGHT_CELL_MIRROR - lateral_cell
        y_abs = max(CORNER_OBJECT_430_MIN_ABS_YREL,
                    min(CORNER_OBJECT_430_MAX_ABS_YREL,
                        CORNER_OBJECT_430_YREL_OFFSET - CORNER_OBJECT_430_YREL_SCALE * mapped_cell))
        cluster_objects.append({
          "d_rel": sum(b["d_rel"] for b in cluster) / len(cluster),
          "y_rel": side_sign * y_abs,
          "code": max((b["code"] for b in cluster), key=lambda code: sum(1 for item in cluster if item["code"] == code)),
        })

      active_t_ids = set()
      side_track_ids = [
        CORNER_OBJECT_430_TRACK_ID_OFFSET + track_base + slot
        for slot in range(CORNER_OBJECT_430_MAX_TRACKS_PER_SIDE)
      ]
      unmatched_track_ids = {t_id for t_id in side_track_ids if t_id in self.corner_object_430_prev_d_rel}
      unused_track_ids = [t_id for t_id in side_track_ids if t_id not in unmatched_track_ids]

      for cluster in cluster_objects:
        d_rel = cluster["d_rel"]
        code = cluster["code"]
        matched_t_id = None
        if unmatched_track_ids:
          nearest_t_id = min(unmatched_track_ids, key=lambda t_id: abs(d_rel - self.corner_object_430_prev_d_rel[t_id]))
          if abs(d_rel - self.corner_object_430_prev_d_rel[nearest_t_id]) <= CORNER_OBJECT_430_TRACK_MATCH_MAX_DREL_DELTA:
            matched_t_id = nearest_t_id
            unmatched_track_ids.remove(matched_t_id)
        if matched_t_id is None and unused_track_ids:
          matched_t_id = unused_track_ids.pop(0)
        if matched_t_id is None:
          continue

        t_id = matched_t_id
        active_t_ids.add(t_id)
        prev_d_rel = self.corner_object_430_prev_d_rel.get(t_id)
        prev_code = self.corner_object_430_prev_code.get(t_id)
        self.corner_object_430_prev_d_rel[t_id] = d_rel
        self.corner_object_430_prev_y_rel[t_id] = cluster["y_rel"]
        self.corner_object_430_prev_code[t_id] = code
        reset_track = prev_d_rel is None or code != prev_code or abs(d_rel - prev_d_rel) > CORNER_OBJECT_430_MAX_DREL_DELTA
        if reset_track:
          self.corner_object_430_prev_v_rel.pop(t_id, None)
          self.corner_object_430_prev_yv_rel.pop(t_id, None)
          self.corner_object_430_history.pop(t_id, None)
          self.corner_object_430_noncenter_inward_frames.pop(t_id, None)

        history = self.corner_object_430_history.setdefault(t_id, deque(maxlen=CORNER_OBJECT_430_HISTORY_SIZE))
        history.append((d_rel, cluster["y_rel"]))
        if len(history) < CORNER_OBJECT_430_MIN_HISTORY:
          self._clear_point(t_id)
          continue

        window_dt = CORNER_OBJECT_430_DT * (len(history) - 1)
        first_d_rel, first_y_rel = history[0]
        hist_v_rel = (d_rel - first_d_rel) / window_dt
        if abs(hist_v_rel) > CORNER_OBJECT_430_MAX_ABS_VREL:
          self.corner_object_430_prev_v_rel.pop(t_id, None)
          self.corner_object_430_prev_yv_rel.pop(t_id, None)
          self.corner_object_430_history.pop(t_id, None)
          self.corner_object_430_noncenter_inward_frames.pop(t_id, None)
          self._clear_point(t_id)
          continue
        prev_v_rel = self.corner_object_430_prev_v_rel.get(t_id, hist_v_rel)
        v_rel = (1.0 - CORNER_OBJECT_430_VREL_ALPHA) * prev_v_rel + CORNER_OBJECT_430_VREL_ALPHA * hist_v_rel
        self.corner_object_430_prev_v_rel[t_id] = v_rel

        inward_steps = 0
        usable_steps = 0
        prev_abs_y = abs(history[0][1])
        for _, y_rel in list(history)[1:]:
          abs_y = abs(y_rel)
          delta = prev_abs_y - abs_y
          if abs(delta) > 1e-3:
            usable_steps += 1
            if delta > 0.0:
              inward_steps += 1
          prev_abs_y = abs_y
        net_inward_y = abs(first_y_rel) - abs(cluster["y_rel"])
        inward_ratio = inward_steps / usable_steps if usable_steps > 0 else 0.0
        hist_yv_rel = (cluster["y_rel"] - first_y_rel) / window_dt
        recent_inward_y = abs(history[-3][1]) - abs(cluster["y_rel"]) if len(history) >= 3 else net_inward_y
        if (net_inward_y < CORNER_OBJECT_430_MIN_INWARD_YREL_DELTA or
            recent_inward_y < CORNER_OBJECT_430_MIN_RECENT_INWARD_YREL_DELTA or
            inward_ratio < CORNER_OBJECT_430_MIN_INWARD_RATIO or
            abs(hist_yv_rel) > CORNER_OBJECT_430_MAX_ABS_YVREL):
          hist_yv_rel = 0.0
        inward_motion_candidate = hist_yv_rel != 0.0 and abs(cluster["y_rel"]) <= CORNER_OBJECT_430_INWARD_KEEP_YVREL_ABS_YREL
        inward_center_candidate = inward_motion_candidate and abs(cluster["y_rel"]) <= CORNER_OBJECT_430_INWARD_CENTER_ABS_YREL
        y_rel = cluster["y_rel"]
        if inward_motion_candidate:
          if inward_center_candidate:
            self.corner_object_430_noncenter_inward_frames[t_id] = 0
            prev_yv_rel = self.corner_object_430_prev_yv_rel.get(t_id, hist_yv_rel)
            yv_rel = (1.0 - CORNER_OBJECT_430_YVREL_ALPHA) * prev_yv_rel + CORNER_OBJECT_430_YVREL_ALPHA * hist_yv_rel
          else:
            noncenter_frames = self.corner_object_430_noncenter_inward_frames.get(t_id, 0) + 1
            self.corner_object_430_noncenter_inward_frames[t_id] = noncenter_frames
            if noncenter_frames <= CORNER_OBJECT_430_EARLY_INWARD_NONCENTER_FRAMES:
              prev_yv_rel = self.corner_object_430_prev_yv_rel.get(t_id, hist_yv_rel)
              yv_rel = (1.0 - CORNER_OBJECT_430_YVREL_ALPHA) * prev_yv_rel + CORNER_OBJECT_430_YVREL_ALPHA * hist_yv_rel
            else:
              yv_rel = 0.0
          if not inward_center_candidate and abs(y_rel) < CORNER_OBJECT_430_SIDE_KEEP_ABS_YREL:
            y_rel = math.copysign(CORNER_OBJECT_430_SIDE_KEEP_ABS_YREL, y_rel)
        else:
          hist_yv_rel = 0.0
          yv_rel = 0.0
          self.corner_object_430_noncenter_inward_frames[t_id] = 0
          if abs(y_rel) < CORNER_OBJECT_430_SIDE_KEEP_ABS_YREL:
            y_rel = math.copysign(CORNER_OBJECT_430_SIDE_KEEP_ABS_YREL, y_rel)
        self.corner_object_430_prev_yv_rel[t_id] = yv_rel

        self.pts[t_id].measured = True
        self.pts[t_id].trackId = t_id
        self.pts[t_id].dRel = d_rel
        self.pts[t_id].yRel = y_rel
        self.pts[t_id].vRel = v_rel
        self.pts[t_id].vLead = v_rel + self.v_ego
        self.pts[t_id].aRel = float('nan')
        self.pts[t_id].yvRel = yv_rel

      side_track_count = CORNER_OBJECT_430_MSG_COUNT_PER_SIDE * CORNER_OBJECT_430_SLOTS_PER_MSG
      for slot in range(side_track_count):
        t_id = CORNER_OBJECT_430_TRACK_ID_OFFSET + track_base + slot
        if t_id in active_t_ids:
          continue
        self.corner_object_430_prev_d_rel.pop(t_id, None)
        self.corner_object_430_prev_v_rel.pop(t_id, None)
        self.corner_object_430_prev_y_rel.pop(t_id, None)
        self.corner_object_430_prev_yv_rel.pop(t_id, None)
        self.corner_object_430_prev_code.pop(t_id, None)
        self.corner_object_430_history.pop(t_id, None)
        self.corner_object_430_noncenter_inward_frames.pop(t_id, None)
        self._clear_point(t_id)


  def _clear_point(self, t_id):
    self.pts[t_id].measured = False
    self.pts[t_id].dRel = 0
    self.pts[t_id].yRel = 0
    self.pts[t_id].vRel = 0
    self.pts[t_id].vLead = self.v_ego
    self.pts[t_id].aRel = float('nan')
    self.pts[t_id].yvRel = 0

  def _clear_corner_objects(self):
    for slot in range(CORNER_OBJECT_235_MSG_COUNT):
      self._clear_point(CORNER_OBJECT_235_TRACK_ID_OFFSET + slot)
    self.corner_object_track_ids.clear_source("corner235")

  def _clear_corner_objects_180(self):
    for slot in range(CORNER_OBJECT_180_MSG_COUNT * CORNER_OBJECT_180_SLOTS_PER_MSG):
      self._clear_point(CORNER_OBJECT_180_TRACK_ID_OFFSET + slot)
    self.corner_object_track_ids.clear_source("corner180")

  def _clear_corner_objects_430(self):
    self.corner_object_430_prev_d_rel.clear()
    self.corner_object_430_prev_v_rel.clear()
    self.corner_object_430_prev_y_rel.clear()
    self.corner_object_430_prev_yv_rel.clear()
    self.corner_object_430_prev_code.clear()
    self.corner_object_430_history.clear()
    self.corner_object_430_noncenter_inward_frames.clear()
    for slot in range(CORNER_OBJECT_430_MSG_COUNT_PER_SIDE * 2 * CORNER_OBJECT_430_SLOTS_PER_MSG):
      self._clear_point(CORNER_OBJECT_430_TRACK_ID_OFFSET + slot)

  def _update_scc(self, updated_messages):
    cpt = self.rcp_scc.vl
    t_id = SCC_TID
    if self.canfd:
      dRel = cpt["SCC_CONTROL"]['ACC_ObjDist']
      vRel = cpt["SCC_CONTROL"]['ACC_ObjRelSpd']
      new_pts = abs(dRel - self.dRel_last) > 3 or abs(vRel - self.vRel_last) > 1
      vLead = vRel + self.v_ego
      valid = 0 < dRel < 150 and not new_pts #cpt["SCC_CONTROL"]['OBJ_STATUS'] and dRel < 150
      self.pts[t_id].measured = bool(valid)
      if not valid:
        self.pts[t_id].dRel = 0
        self.pts[t_id].yRel = 0
        self.pts[t_id].vRel = 0
        self.pts[t_id].vLead = self.pts[t_id].vRel + self.v_ego
        self.pts[t_id].aRel = float('nan')
        self.pts[t_id].yvRel = 0
      else:
        self.pts[t_id].dRel = dRel
        self.pts[t_id].yRel = 0
        self.pts[t_id].vRel = vRel
        self.pts[t_id].vLead = vLead
        self.pts[t_id].aRel = float('nan')
        self.pts[t_id].yvRel = 0 #float('nan')
    else:
      dRel = cpt["SCC11"]['ACC_ObjDist']
      vRel = cpt["SCC11"]['ACC_ObjRelSpd']
      new_pts = abs(dRel - self.dRel_last) > 3 or abs(vRel - self.vRel_last) > 1
      vLead = vRel + self.v_ego
      valid = cpt["SCC11"]['ACC_ObjStatus'] and dRel < 150 and not new_pts
      self.pts[t_id].measured = bool(valid)
      if not valid:
        self.pts[t_id].dRel = 0
        self.pts[t_id].yRel = 0
        self.pts[t_id].vRel = 0
        self.pts[t_id].vLead = self.pts[t_id].vRel + self.v_ego
        self.pts[t_id].aRel = float('nan')
        self.pts[t_id].yvRel = 0
      else:
        self.pts[t_id].dRel = dRel
        self.pts[t_id].yRel = -cpt["SCC11"]['ACC_ObjLatPos']  # in car frame's y axis, left is negative
        self.pts[t_id].vRel = vRel
        self.pts[t_id].vLead = vLead
        self.pts[t_id].aRel = float('nan')
        self.pts[t_id].yvRel = 0 #float('nan')

    self.dRel_last = dRel
    self.vRel_last = vRel
