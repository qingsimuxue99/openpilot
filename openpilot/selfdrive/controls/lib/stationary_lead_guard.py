"""静止前车确认闸：防止弯道护栏/路边静止物被当成 leadOne 而满刹。

规则取自 carrot-wip-merge 的 radar_motion：

* ``POSITION_ONLY_MAX_ABS_VLEAD_MPS``：静止目标仅凭位置不能升为 lead
* track state / 连续观测：同一 trackId 必须稳定跟踪一段时间
* 视觉-雷达互证：距离与横向位置要一致

3xl 原有的 ``_reject_off_path_lead`` 在弯道上会失效：模型预测路径常常只有
几米，投影被夹到端点后 dPath 退化为 yRel≈0，护栏因此“看起来就在车道正中”。
所以这里不再依赖 dPath，而是看目标自身的稳定性。

本文件是新增文件，upstream 合并时不会冲突；radard.py 只需几行接入。
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Any


# 静止判据：与 carrot-wip-merge 的 POSITION_ONLY_MAX_ABS_VLEAD_MPS 一致
POSITION_ONLY_MAX_ABS_VLEAD_MPS = 2.5

# 确认时间：普通工况 0.3s，转向较大时 0.5s
MIN_CONFIRM_S = 0.30
MIN_CONFIRM_S_IN_TURN = 0.50
TURN_STEER_DEG = 20.0
MIN_TRACK_FRAMES = 2

# 同一 track 的连续性门限
MAX_SAMPLE_GAP_S = 0.25
MAX_DREL_STEP_M = 4.0
MAX_YREL_STEP_M = 0.8
MAX_VLEAD_STEP_MPS = 3.0

# 视觉-雷达互证门限（仅在视觉 lead 可用时检查）
RADAR_TO_CAMERA = 1.52
VISION_MAX_DREL_ERROR_M = 8.0
VISION_MAX_YREL_ERROR_M = 1.5


@dataclass
class _Stream:
  since: float
  last_t: float
  d_rel: float
  y_rel: float
  v_lead: float
  frames: int


class StationaryLeadGuard:
  """对静止 lead 做时间确认；不改动运动目标的原有行为。"""

  def __init__(self, time_fn=time.monotonic):
    self._time = time_fn
    self._streams: dict[int, _Stream] = {}
    self.rejected = 0
    self.accepted = 0

  def reset(self) -> None:
    self._streams.clear()
    self.rejected = 0
    self.accepted = 0

  def observe(self, tracks: dict[int, Any]) -> None:
    """用 radard 的 Track 字典更新每个 radarTrackId 的稳定性。"""
    now = self._time()
    alive: set[int] = set()
    for tid, track in tracks.items():
      try:
        d, y, v = float(track.dRel), float(track.yRel), float(track.vLead)
      except (AttributeError, TypeError, ValueError):
        continue
      if not (math.isfinite(d) and math.isfinite(y) and math.isfinite(v)):
        continue
      alive.add(tid)
      prev = self._streams.get(tid)
      continuous = bool(
        prev is not None
        and 0.0 < now - prev.last_t <= MAX_SAMPLE_GAP_S
        and abs(d - prev.d_rel) <= MAX_DREL_STEP_M
        and abs(y - prev.y_rel) <= MAX_YREL_STEP_M
        and abs(v - prev.v_lead) <= MAX_VLEAD_STEP_MPS
      )
      if continuous:
        prev.last_t, prev.d_rel, prev.y_rel, prev.v_lead = now, d, y, v
        prev.frames += 1
      else:
        self._streams[tid] = _Stream(now, now, d, y, v, 1)
    for tid in list(self._streams):
      if tid not in alive:
        self._streams.pop(tid, None)

  def filter(self, lead: dict, vision=None, steer_deg: float = 0.0,
             radar_available: bool = True) -> dict:
    """静止且未被确认的 lead 返回 ``{'present': False}``，其余原样返回。"""
    if not isinstance(lead, dict) or not lead.get("present"):
      return lead
    if not radar_available:
      # 无雷达车型：没有 track 可供确认，沿用原来的纯视觉 lead 逻辑
      return lead

    try:
      v_lead = float(lead.get("vLead", 0.0))
    except (TypeError, ValueError):
      return lead
    if not math.isfinite(v_lead) or abs(v_lead) >= POSITION_ONLY_MAX_ABS_VLEAD_MPS:
      return lead

    tid = int(lead.get("radarTrackId", -1) or -1)
    if not lead.get("radar", False) or tid < 0:
      # 静止 + 只有视觉：不给升为 lead 的机会
      self.rejected += 1
      return {"present": False}

    stream = self._streams.get(tid)
    try:
      steer = abs(float(steer_deg or 0.0))
    except (TypeError, ValueError):
      steer = 0.0
    need = MIN_CONFIRM_S_IN_TURN if steer > TURN_STEER_DEG else MIN_CONFIRM_S
    if (stream is None or stream.frames < MIN_TRACK_FRAMES
        or (self._time() - stream.since) < need):
      self.rejected += 1
      return {"present": False}

    # 只有视觉确实参与了这次配对时才做互证。低速覆盖（potential_low_speed_lead）
    # 产生的 lead 是 radar-only、modelProb=0，此时视觉 lead 的位置与本目标无关，
    # 拿它去比会误杀真实静止前车。
    try:
      model_prob = float(lead.get("modelProb", 0.0) or 0.0)
    except (TypeError, ValueError):
      model_prob = 0.0
    if vision is not None and model_prob > 0.4:
      try:
        vision_d = float(vision.x[0]) - RADAR_TO_CAMERA
        vision_y = -float(vision.y[0])
        if (abs(float(lead["dRel"]) - vision_d) > VISION_MAX_DREL_ERROR_M
            or abs(float(lead["yRel"]) - vision_y) > VISION_MAX_YREL_ERROR_M):
          self.rejected += 1
          return {"present": False}
      except (AttributeError, IndexError, TypeError, ValueError):
        pass

    self.accepted += 1
    return lead
