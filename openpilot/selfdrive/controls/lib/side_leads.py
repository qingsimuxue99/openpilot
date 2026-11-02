"""从雷达点云里挑出左右两侧的「侧前目标」，用来填 radarState.leadLeft / leadRight。

上游的 radard 只填 leadOne / leadTwo（本车道内的前车），leadLeft / leadRight
一直是默认值（present=False）。而 carrot 移植过来的两处功能都依赖这两个字段：

* ``selfdrive/carrot/amapnavi/stock_front_blind.py``  —— 算 amapNavi.lFrontBlind
  （UI 第一行的黄色实心圆 = 原车前侧盲区）
* ``selfdrive/ui/amapnavi_overlay.py`` —— 「有侧前目标但没判成盲区」时的浅底黄圈 + 距离

设计约束：

* **没有点云也不能出错**：车没有雷达（radarTracks 为空 / 没有这个服务）时
  tracks 为空，直接返回 (None, None)，两个 lead 保持默认值，不影响任何原有逻辑。
* 只做几何筛选，不做去抖/状态机 —— 那部分交给 stock_front_blind 自己的迟滞。
* 单帧异常一律吞掉（外层 radard 是 100Hz 主循环，不能因为一个坏点崩掉）。

筛选判据对齐 carrot（``carrot/radar_motion/controller.py`` 的 ``_display_leads``
+ ``_pick_side``）：

* 横向度量用 **dPath**（雷达点到**模型预测路径**的带符号法向距离），不是 yRel
  （到车中心线的横向距离）。弯道上 yRel 会把本车道的车误判成邻道，dPath 不会。
* ``|dPath| < 1.8`` 算本车道（归 leadOne/leadTwo），左右按 dPath 符号分。
* 每侧取 ``dRel > 5.0`` 且 ``|dPath| < 3.5`` 里**最近**的那个。
"""
from __future__ import annotations

import math

# 与 carrot controller.py:_display_leads / _pick_side 一致
CENTER_HALF_WIDTH_M = 1.8        # |dPath| 小于此值算本车道
SIDE_MAX_DPATH_M = 3.5           # 侧向目标不得离预测路径太远
SIDE_MIN_DREL_M = 5.0            # 太近的不是「侧前」目标（那属于 leadOne/leadTwo）

# ── leadOne / leadTwo 的护栏过滤（弯道护栏被当成前车猛刹）─────────────────
# 只过滤「远 + 明显偏离预测路径」的目标：近距离一律保留，保证 cut-in 不被误杀。
# 阈值来自实测（11 条路线 60.9 万帧前车帧）：
#   dRel>=12 且 |dPath|>2.0  → 砍掉 100% 的护栏型误刹帧，
#                              只损失 3.2% 的前车帧 / 11.2% 的猛刹帧
#   若改用平坦阈值（不按距离分档）|dPath|>2.0，会砍掉 29.5% 的猛刹帧
#   —— 那里面大量是低速本车道正常跟车，所以必须按距离分档
LEAD_DPATH_GATE_MIN_DREL_M = 12.0   # 只对这么远以外的目标做横向门控
LEAD_MAX_DPATH_M = 2.0              # 离预测路径超过此距离的不当前车


# ---------------------------------------------------------------- dPath
def model_path_polyline(model_x, model_y) -> tuple[tuple[float, float], ...]:
  """把 modelV2.position 的 x/y 序列转成折线。

  y 取反，与 carrot ``predictor._path_geometry`` 的坐标约定一致（模型 y 与
  雷达 yRel 的左右手性相反）。单点非法值跳过。
  """
  out: list[tuple[float, float]] = []
  for x, y in zip(model_x or (), model_y or ()):
    try:
      fx, fy = float(x), -float(y)
    except (TypeError, ValueError):
      continue
    if math.isfinite(fx) and math.isfinite(fy):
      out.append((fx, fy))
  return tuple(out)


def d_path(polyline: tuple[tuple[float, float], ...], x: float, y: float) -> float:
  """自车系雷达点 (x=dRel, y=yRel) 到折线的带符号法向距离。

  投影夹到线段内（不外插），取「点 - 最近点」在路径法向上的分量。公式与
  carrot ``predictor._nearest_segment_python`` 逐字一致：

      d_path = -tangent_y * offset_x + tangent_x * offset_y

  没有可用路径（点数不足）时退回 y 本身 —— 直行路径下 dPath ≈ yRel，退化
  行为与原来用 yRel 的版本一致。
  """
  if not polyline:
    return float(y)
  if len(polyline) == 1:
    return float(y) - polyline[0][1]

  best_sq = math.inf
  best_d = float(y)
  for (x0, y0), (x1, y1) in zip(polyline, polyline[1:]):
    dx, dy = x1 - x0, y1 - y0
    seg_sq = dx * dx + dy * dy
    if seg_sq <= 1e-12:
      continue
    raw = ((x - x0) * dx + (y - y0) * dy) / seg_sq
    ratio = min(1.0, max(0.0, raw))
    cx, cy = x0 + ratio * dx, y0 + ratio * dy
    ox, oy = x - cx, y - cy
    dist_sq = ox * ox + oy * oy
    if dist_sq < best_sq:
      best_sq = dist_sq
      # 单位切向 = (dx, dy)/|seg|；法向分量 = -ty*ox + tx*oy，两边同乘 |seg|
      best_d = (-dy * ox + dx * oy) / math.sqrt(seg_sq)
  return best_d if best_sq < math.inf else float(y)


def lead_is_off_path(polyline, d_rel, y_rel,
                     min_drel: float = LEAD_DPATH_GATE_MIN_DREL_M,
                     max_dpath: float = LEAD_MAX_DPATH_M) -> bool:
  """这个前车目标是不是「冒充前车的护栏/邻道车」——是则返回 True。

  弯道上护栏、路边设施会被雷达当成静止目标，而视觉模型在两个 leadsV3 槽位里都
  给出较高的 prob（实测中位 0.70），于是 get_lead 的视觉-雷达配对会接受它，
  leadOne / leadTwo 同时变成同一个护栏目标，MPC 直接给到 ACCEL_MIN 满刹。

  只靠 prob 过滤没有用（模型很确信）。真正能区分的是**几何**：护栏在弯道外侧，
  到模型预测路径的横向距离 dPath 会稳定地大于本车道半宽。

  刻意按距离分档，而且只拦远处的目标：
  * ``d_rel < min_drel`` 一律放行 —— 近距离的 cut-in / 跟车不能被误杀，
    这是安全底线；MPC 对近距离目标有充分反应时间。
  * ``d_rel >= min_drel`` 且 ``|dPath| > max_dpath`` 才拦 —— 实测这个组合
    能覆盖全部护栏型误刹帧，同时只丢掉 3.2% 的前车帧。

  拿不到模型路径时（polyline 为空）``d_path`` 会退回 y_rel，直路上等价；
  路径异常短时也按 y_rel 判，行为不比改动前更激进。
  """
  try:
    d = float(d_rel)
    y = float(y_rel)
  except (TypeError, ValueError):
    return False
  if not (math.isfinite(d) and math.isfinite(y)):
    return False
  if d < min_drel:
    return False
  return abs(d_path(polyline, d, y)) > max_dpath


# ---------------------------------------------------------------- 选目标
def _lead_dict(track, dpath: float) -> dict:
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


def side_leads(tracks, model_x=None, model_y=None) -> tuple[dict | None, dict | None]:
  """返回 ``(左, 右)``：各自是 LeadData 字典，或 None 表示该侧没有目标。

  判据与 carrot ``_display_leads`` + ``_pick_side`` 一致：按 dPath 分左右，
  每侧取 ``dRel > 5.0`` 且 ``|dPath| < 3.5`` 里最近的。
  """
  try:
    tracks = list(tracks or ())
  except (TypeError, ValueError):
    return None, None
  if not tracks:
    return None, None

  try:
    polyline = model_path_polyline(model_x, model_y)
  except Exception:
    polyline = ()

  best = {"left": None, "right": None}      # (dRel, track, dPath)
  for track in tracks:
    try:
      drel = float(track.dRel)
      yrel = float(track.yRel)
    except (TypeError, ValueError, AttributeError):
      continue
    if not (drel > SIDE_MIN_DREL_M):
      continue
    try:
      dpath = d_path(polyline, drel, yrel)
    except Exception:
      dpath = yrel
    if not (abs(dpath) < SIDE_MAX_DPATH_M):
      continue
    if abs(dpath) < CENTER_HALF_WIDTH_M:
      continue                              # 本车道 -> 归 leadOne/leadTwo
    side = "left" if dpath > 0.0 else "right"
    cur = best[side]
    if cur is None or drel < cur[0]:
      best[side] = (drel, track, dpath)

  out = []
  for side in ("left", "right"):
    cur = best[side]
    out.append(_lead_dict(cur[1], cur[2]) if cur is not None else None)
  return out[0], out[1]
