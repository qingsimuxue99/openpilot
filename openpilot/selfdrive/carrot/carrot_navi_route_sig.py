"""carrotNavi 路线签名：判断 App 下发的折点是不是换了一条路线。

单独放在本文件，是为了让 carrot_navi_v2_route.py 的改动只剩一行调用，
尽量少碰原文件和上游 carrot 的代码。
"""
from typing import Dict, List

Point = Dict[str, float]


def route_signature(points: List[Point]) -> tuple:
  """路线内容签名，决定 mapsd 要不要重建 RouteTracker。

  只比（点数、首点、末点）不够：两条备选方案如果在车前 6km 窗口内就汇合、又被抽稀到
  同样的点数，首末点会完全一致（实测同起终点的两条方案首末点相同、点数只差 2 才被识别），
  CP 会把新路线当成旧路线继续按旧折点投影 —— 车一直偏离，车离线超过 50m 后 mapsd
  的 tracker 投不到影，导航渲染只剩黑图。这里再采中间三个点，代价只有 3 次坐标读取。
  """
  n = len(points)
  if n == 0:
    return (0,)
  idx = sorted({0, n // 4, n // 2, (3 * n) // 4, n - 1})
  return (n, *((round(points[i]['latitude'], 5), round(points[i]['longitude'], 5)) for i in idx))
