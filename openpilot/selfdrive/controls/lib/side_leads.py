"""从雷达点云里挑出左右两侧的「侧前目标」，用来填 radarState.leadLeft / leadRight。

上游的 radard 只填 leadOne / leadTwo（本车道内的前车），leadLeft / leadRight
一直是默认值（present=False）。而 carrot 移植过来的两处功能都依赖这两个字段：

* ``selfdrive/carrot/amapnavi/stock_front_blind.py``  —— 算 amapNavi.lFrontBlind
  （UI 第一行的黄色实心圆 = 原车前侧盲区）
* ``selfdrive/ui/amapnavi_overlay.py`` —— 「有侧前目标但没判成盲区」时的浅底黄圈 + 距离

所以在这里补上。设计约束：

* **没有点云也不能出错**：车没有雷达（radarTracks 为空 / 没有这个服务）时
  tracks 为空，直接返回 None，两个 lead 保持默认值，不影响任何原有逻辑。
* 只做几何筛选，不做去抖/状态机 —— 那部分交给 stock_front_blind 自己的迟滞。
* 单帧异常一律吞掉（外层 radard 是 100Hz 主循环，不能因为一个坏点崩掉）。
"""

SIDE_LEAD_MAX_D = 60.0          # 只看纵向 60m 内的雷达点
DEFAULT_LANE_WIDTH = 3.6        # 拿不到模型车道宽时的兜底（m）
LAT_MIN_CLAMP = 1.2             # 横向窗口下限：小于此值算本车道内，不算侧向
LAT_MAX_CLAMP = 5.0             # 横向窗口上限：再远就是隔壁两条道了


def _lane_width(lane_width: float | None) -> float:
  """车道宽兜底：模型给的值不合理（0/负数/离谱）时退回默认值。"""
  try:
    w = float(lane_width or 0.0)
  except (TypeError, ValueError):
    w = 0.0
  if not (1.5 <= w <= 6.0):
    return DEFAULT_LANE_WIDTH
  return w


def _lead_dict(track) -> dict:
  """把一条 Track 转成 RadarState.LeadData 的字典形式。"""
  v_lead = float(getattr(track, "vLead", 0.0))
  a_lead_tau = getattr(track, "aLeadTau", None)
  return {
    "dRel": float(track.dRel),
    "yRel": float(track.yRel),
    "vRel": float(getattr(track, "vRel", 0.0)),
    "vLead": v_lead,
    "vLeadK": float(getattr(track, "vLeadK", v_lead)),
    "aLeadK": float(getattr(track, "aLeadK", 0.0)),
    "aLeadTau": float(getattr(a_lead_tau, "x", 0.3) or 0.3),
    "modelProb": 0.0,       # 侧向目标不来自视觉模型
    "present": True,
    "radar": True,
    "radarTrackId": int(getattr(track, "identifier", -1)),
  }


def _pick_side(tracks, sign: int, lat_min: float, lat_max: float):
  """在某一侧挑纵向最近的目标。sign=+1 左，-1 右。没有则返回 None。"""
  best_track = None
  best_d = None
  for track in tracks:
    try:
      d = float(track.dRel)
      y = float(track.yRel) * sign      # 统一成"该侧的横向偏移"，取正
      if not (0.0 < d < SIDE_LEAD_MAX_D):
        continue
      if not (lat_min <= y <= lat_max):
        continue
      if best_d is None or d < best_d:
        best_d, best_track = d, track
    except (TypeError, ValueError, AttributeError):
      continue
  return _lead_dict(best_track) if best_track is not None else None


def side_leads(tracks, lane_width_left: float | None = None,
               lane_width_right: float | None = None) -> tuple[dict | None, dict | None]:
  """返回 ``(左, 右)``：各自是 LeadData 字典，或 None 表示该侧没有目标。

  横向窗口取 ``[0.5 * 车道宽, 1.5 * 车道宽]`` 并夹到 [1.2, 5.0] m：
  下限避开本车道内被 leadOne/leadTwo 覆盖的目标，上限避免把隔一条道也当前车。
  """
  try:
    tracks = list(tracks or ())
  except (TypeError, ValueError):
    return None, None
  if not tracks:
    return None, None

  left = right = None
  for side_sign, raw_w in ((1, lane_width_left), (-1, lane_width_right)):
    try:
      width = _lane_width(raw_w)
      lat_min = max(LAT_MIN_CLAMP, 0.5 * width)
      lat_max = min(LAT_MAX_CLAMP, max(lat_min + 0.5, 1.5 * width))
      picked = _pick_side(tracks, side_sign, lat_min, lat_max)
    except Exception:
      picked = None
    if side_sign > 0:
      left = picked
    else:
      right = picked
  return left, right
