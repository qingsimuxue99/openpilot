"""前雷达点云（0x238 十槽）与视觉前车的融合闸门。

设计依据：herizon1054/openpilot 0680518（dragonpilot Custin 雷达融合，
实车 rlog 验证）的核心匹配防线，按 B 分支原生 radard 架构重写。

原则：
  - 关闭 /data/carrot_state/custin_radar 时本模块完全不介入，原逻辑零改动。
  - 点云轨（TID 200~209）只有在视觉明确看到同一辆车、且严格匹配并连续确认后，
    才允许进入前车候选池；视觉无 lead 时一律不放行，从根源杜绝幽灵压速。
  - 不改 ESCC（panda 侧 0x2AB）与原有视觉/弯道纯视觉逻辑。
"""
import os
import time

SWITCH_FILE = "/data/carrot_state/custin_radar"
CLOUD_TID_MIN = 200
CLOUD_TID_MAX = 209
RADAR_TO_CAMERA = 1.52

# 严格距离门（原厂 25% 太宽，护栏会被误当车；实车由 56% 误匹配帧降到 4%，
# 原厂 ACC 主目标仍 99% 匹配）
GATE_DIST_FRAC = 0.07
GATE_DIST_MIN = 2.0
SAME_OBJECT_DV = 1.5
SAME_OBJECT_DY = 2.0
MAX_SAME_OBJECT_DIST_GAP = 50.0
MIN_SAME_OBJECT_HEADWAY = 0.6
MIN_HEADWAY_GATE_SPEED = 4.17

# 静止近物过滤（视觉前车静止时，比它近很多的静止雷达点不采用，防杆子/路缘）
STOPPED_V = 2.0
STOPPED_NEARER = 0.30
STOPPED_NEARER_MIN = 5.0

# 上一帧偏好轨（减少雷达/视觉来回切换）
PREFERRED_DIST_FRAC = 0.12
PREFERRED_DIST_MIN = 4.0
PREFERRED_DV = 2.5
PREFERRED_DY = 3.0
PREFERRED_VEL_MAX = 13.0
PREFERRED_MIN_SPEED = 3.0

# 连续确认：同一条点云轨 + 视觉持续有 lead 达帧数且秒数才放行；
# 视觉短暂丢失（隧道/逆光/急弯）立即清零，不误丢正在跟的真车
CONFIRM_FRAMES = 15
CONFIRM_S = 0.75

# 模型置信度短降时的前车保持（≤3s、45m 内、概率不低于 0.2）
LEAD_HOLD_MAX_DIST = 45.0
LEAD_HOLD_MIN_PROB = 0.2
LEAD_HOLD_MAX_TIME = 3.0
LEAD_HOLD_MIN_SPEED = 3.0

# 第四道 RADAR_KEEP：视觉刚确认过的点云轨，2 s 内横向一致且视觉没看到明显更近的车时继续采用。
# 夜间/逆光下视觉抖动但雷达仍是同一辆车，这道闸门保证点云补盲不会断档。
RADAR_KEEP_S = 2.0
RADAR_KEEP_DY = 1.0
RADAR_KEEP_NEAR = 0.7
RADAR_KEEP_MAX_DIST = 45.0

# 第五道 lane_mismatch：点云 lead 被原厂 ACC 错切到隔壁车道快车、视觉本车道前车较慢时，
# 连续 0.3 s（20Hz 下 6 帧）改用视觉本车道前车，避免跟着隔壁车道加速。
LANE_MISMATCH_VISION_PROB = 0.9
LANE_MISMATCH_VISION_Y = 0.8
LANE_MISMATCH_RADAR_Y = 1.0
LANE_MISMATCH_DY = 1.0
LANE_MISMATCH_DV = 1.5
LANE_MISMATCH_MAX_DIST = 70.0
LANE_MISMATCH_FRAMES = 6


def is_cloud_track(track_id: int) -> bool:
  return CLOUD_TID_MIN <= int(track_id) <= CLOUD_TID_MAX


def is_enabled() -> bool:
  return os.path.exists(SWITCH_FILE)


class FrontRadarCloudFusion:
  def __init__(self):
    self._preferred_id = -1
    self._confirm_id = -1
    self._confirm_since = None
    self._confirm_frames = 0
    self._held_lead = None
    self._held_since = None
    self._keep_id = -1
    self._keep_since = None
    self._lane_mismatch_frames = 0

  def reset(self):
    self._preferred_id = -1
    self._confirm_id = -1
    self._confirm_since = None
    self._confirm_frames = 0
    self._held_lead = None
    self._held_since = None
    self._keep_id = -1
    self._keep_since = None
    self._lane_mismatch_frames = 0

  def _match(self, v_ego: float, lead, cloud: dict, offset_vision_dist: float):
    """在点云轨中找与视觉前车在距离/横向/速度上最一致的一条。"""
    if not cloud:
      return None

    def stopped_nearer(c):
      return (abs(lead.v[0]) < STOPPED_V and abs(c.vLead) < STOPPED_V and
              offset_vision_dist - c.dRel > max(STOPPED_NEARER * offset_vision_dist, STOPPED_NEARER_MIN))

    def same_object(c):
      ok = (abs(c.vRel + v_ego - lead.v[0]) < SAME_OBJECT_DV and
            abs(c.yRel + lead.y[0]) < SAME_OBJECT_DY)
      if not ok:
        return False
      if abs(c.dRel - offset_vision_dist) >= MAX_SAME_OBJECT_DIST_GAP:
        return False
      return (v_ego <= MIN_HEADWAY_GATE_SPEED or
              c.dRel > MIN_SAME_OBJECT_HEADWAY * v_ego)

    def dist_ok(c, frac, min_dist):
      return abs(c.dRel - offset_vision_dist) < max(offset_vision_dist * frac, min_dist)

    # 视觉明确报了明显更近的车时不信该雷达轨（RADAR_KEEP_NEAR 同源判据），
    # 交给 get_lead 走视觉路径，避免忽略近处危险目标
    def vision_not_nearer(c):
      return offset_vision_dist >= RADAR_KEEP_NEAR * c.dRel

    # 上一帧已采用的轨用略宽的门复核，减少抖动
    preferred = cloud.get(self._preferred_id)
    if preferred is not None and preferred.cnt >= 3:
      pref_same = (abs(preferred.vRel + v_ego - lead.v[0]) < PREFERRED_DV and
                   abs(preferred.yRel + lead.y[0]) < PREFERRED_DY)
      pref_dist = dist_ok(preferred, PREFERRED_DIST_FRAC, PREFERRED_DIST_MIN) or pref_same
      pref_vel = (abs(preferred.vRel + v_ego - lead.v[0]) < PREFERRED_VEL_MAX or
                  v_ego + preferred.vRel > PREFERRED_MIN_SPEED)
      if pref_dist and pref_vel and not stopped_nearer(preferred) and vision_not_nearer(preferred):
        return preferred

    def laplacian_pdf(x, mu, b):
      import math
      return math.exp(-abs(x - mu) / max(b, 1e-4))

    def prob(c):
      return (laplacian_pdf(c.dRel, offset_vision_dist, lead.xStd[0]) *
              laplacian_pdf(c.yRel, -lead.y[0], lead.yStd[0]) *
              laplacian_pdf(c.vRel + v_ego, lead.v[0], lead.vStd[0]))

    best = max(cloud.values(), key=prob)
    if (dist_ok(best, GATE_DIST_FRAC, GATE_DIST_MIN) or same_object(best)) and not stopped_nearer(best) and vision_not_nearer(best):
      return best
    return None

  def select_lead_tracks(self, v_ego: float, lead_msg, tracks: dict, time_s: float) -> dict:
    """返回可进入 get_lead 的候选轨：原有轨照常 + 经视觉严格确认的点云轨。"""
    cloud = {tid: t for tid, t in tracks.items() if is_cloud_track(tid)}
    other = {tid: t for tid, t in tracks.items() if not is_cloud_track(tid)}
    if not cloud:
      self._preferred_id = -1
      self._confirm_id = -1
      self._confirm_since = None
      self._confirm_frames = 0
      self._keep_id = -1
      self._keep_since = None
      return other

    prob = float(lead_msg.prob)

    # 第四道 RADAR_KEEP：视觉刚确认过的点云轨在 2 s 内继续采用，
    # 避免夜间/逆光下视觉抖动导致点云补盲断档；超时或该轨消失即失效。
    keep_track = cloud.get(self._keep_id)
    keep_age = (time_s - self._keep_since if (keep_track is not None and
                self._keep_since is not None and time_s is not None) else 1e9)
    if keep_track is not None and 0 <= keep_age <= RADAR_KEEP_S and keep_track.cnt >= 3 and keep_track.dRel < RADAR_KEEP_MAX_DIST:
      if prob <= 0.5:
        # 视觉概率短降，无可靠横向参照；已是视觉确认过的真车，短暂维持。
        # 但若视觉仍明确报出远得多的高速目标，说明并非置信度抖动而是换了目标，
        # 此时不维持近处点云，避免把它当成主前车误刹。
        try:
          vis_dist = float(lead_msg.x[0]) - RADAR_TO_CAMERA
          vis_v = float(lead_msg.v[0])
          if vis_dist - keep_track.dRel <= 15.0 or vis_v - keep_track.vLead <= 4.0:
            other[self._keep_id] = keep_track
            return other
        except Exception:
          other[self._keep_id] = keep_track
          return other
      else:
        try:
          vis_dist = float(lead_msg.x[0]) - RADAR_TO_CAMERA
          keep_ok = (abs(keep_track.yRel + float(lead_msg.y[0])) < RADAR_KEEP_DY and
                     vis_dist >= RADAR_KEEP_NEAR * keep_track.dRel)
        except Exception:
          keep_ok = False
        if keep_ok:
          other[self._keep_id] = keep_track
          self._keep_since = time_s
          return other
    elif keep_age > RADAR_KEEP_S:
      self._keep_id = -1
      self._keep_since = None

    # 视觉无 lead：一律不放行新点云轨，并立即清零确认计时
    if prob <= 0.5:
      self._confirm_id = -1
      self._confirm_since = None
      self._confirm_frames = 0
      return other

    try:
      offset_vision_dist = float(lead_msg.x[0]) - RADAR_TO_CAMERA
      match = self._match(v_ego, lead_msg, cloud, offset_vision_dist)
    except Exception:
      return other

    if match is None:
      self._confirm_id = -1
      self._confirm_since = None
      self._confirm_frames = 0
      return other

    tid = int(match.identifier)
    if tid != self._confirm_id:
      self._confirm_id = tid
      self._confirm_since = time_s
      self._confirm_frames = 1
    else:
      self._confirm_frames += 1

    frames_ok = self._confirm_frames >= CONFIRM_FRAMES
    seconds_ok = (self._confirm_since is not None and time_s is not None and
                  time_s >= self._confirm_since and (time_s - self._confirm_since) >= CONFIRM_S)
    if frames_ok and seconds_ok:
      other[tid] = match
      self._preferred_id = tid
      self._keep_id = tid
      self._keep_since = time_s
    return other

  def check_lane_mismatch(self, lead: dict, lead_msg, tracks: dict) -> bool:
    """第五道：只针对点云 lead，原厂把目标错切到隔壁车道快车时连续 0.3 s 改用视觉本车道前车。

    ESCC 主目标（0x2AB）不参与本判据；横向位置取原始雷达轨，
    因为 B 分支 get_custom_yrel 会把 lead_dict['yRel'] 覆写成视觉横向值。
    """
    tid = lead.get('radarTrackId', -1) if isinstance(lead, dict) else -1
    if not (isinstance(lead, dict) and lead.get('present') and lead.get('radar') and is_cloud_track(tid)):
      self._lane_mismatch_frames = 0
      return False
    trk = tracks.get(tid)
    if trk is None:
      self._lane_mismatch_frames = 0
      return False
    try:
      vis_y = -float(lead_msg.y[0])
      hit = (float(lead_msg.prob) > LANE_MISMATCH_VISION_PROB and
             abs(vis_y) < LANE_MISMATCH_VISION_Y and
             abs(trk.yRel) > LANE_MISMATCH_RADAR_Y and
             abs(trk.yRel - vis_y) > LANE_MISMATCH_DY and
             lead['vLead'] - float(lead_msg.v[0]) > LANE_MISMATCH_DV and
             lead['dRel'] < LANE_MISMATCH_MAX_DIST)
    except Exception:
      hit = False
    self._lane_mismatch_frames = self._lane_mismatch_frames + 1 if hit else 0
    return self._lane_mismatch_frames >= LANE_MISMATCH_FRAMES

  def hold_lead(self, lead_dict: dict, lead_prob: float, v_ego: float, time_s: float, lead_msg=None) -> dict:
    """视觉置信度短暂掉落时沿用上一个已确认的点云 lead，避免跟车突然丢失。"""
    if lead_dict.get('present') and is_cloud_track(lead_dict.get('radarTrackId', -1)):
      self._held_lead = dict(lead_dict)
      self._held_since = time_s
      return lead_dict

    if (self._held_lead is not None and self._held_since is not None and
        LEAD_HOLD_MIN_PROB < lead_prob <= 0.5 and
        self._held_lead['dRel'] < LEAD_HOLD_MAX_DIST and
        v_ego >= LEAD_HOLD_MIN_SPEED and
        time_s - self._held_since <= LEAD_HOLD_MAX_TIME):
      # 视觉置信度低但明确报出远得多的高速目标时，不恢复旧点云，避免误刹。
      if lead_msg is not None:
        try:
          vis_dist = float(lead_msg.x[0]) - RADAR_TO_CAMERA
          vis_v = float(lead_msg.v[0])
          if (vis_dist - self._held_lead['dRel'] > 15.0 and
              vis_v - self._held_lead['vLead'] > 4.0):
            self._held_lead = None
            self._held_since = None
            return lead_dict
        except Exception:
          pass
      held = dict(self._held_lead)
      held['dRel'] = max(held['dRel'] + held['vRel'] * 0.05, 0.0)
      return held

    self._held_lead = None
    self._held_since = None
    return lead_dict
