"""carrotNavi(7714) 的 navRoute 兜底。

route_source.select 没选中时 navRoute 会变成 0 点，mapsd 随后以
reason=route 只输出空白占位图（8088 页面的 map.png）。这里让
carrotNavi 中已有的路线持续下发，避免地图空白。
"""
import time
from typing import Any, Dict, List, Optional

from openpilot.selfdrive.carrot.carrot_navi_route_sig import route_signature

Point = Dict[str, float]


def v2_route_points(sm: Any) -> Optional[List[Point]]:
  """读取 carrotNavi 的路线点；无有效路线时返回 None（交回原逻辑撤销）。"""
  try:
    if not sm.valid['carrotNavi']:
      return None
    points = [{'latitude': p.latitude, 'longitude': p.longitude}
              for p in sm['carrotNavi'].route.polyline]
    return points if len(points) >= 2 else None
  except Exception:
    return None


def resolve_nav_route(carrot_man: Any) -> List[Point]:
  """返回本次要下发的 navRoute 点，并在路线变化时更新 CarrotMan 的状态。"""
  points = v2_route_points(carrot_man.sm)
  if points is None:
    carrot_man._v2_route_sig = None
    return [{'latitude': lat, 'longitude': lon}
            for lat, lon in carrot_man.route_source.selected[1]]

  # 只在路线内容变化时换 id，mapsd 才会重建 tracker；内容重发不动 id，避免地图每 2s 抖一次
  signature = route_signature(points)
  if signature != getattr(carrot_man, '_v2_route_sig', None):
    carrot_man._v2_route_sig = signature
    carrot_man.navi_points = [(c['longitude'], c['latitude']) for c in points]
    carrot_man.navi_points_start_index = 0
    carrot_man.navi_points_active = True
    carrot_man.nav_route_id = time.monotonic_ns()
  return points
