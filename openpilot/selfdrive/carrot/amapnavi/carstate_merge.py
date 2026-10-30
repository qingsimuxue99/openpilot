"""把 AmapNavi 外挂设备的盲区/虚实线合并进 CarState。

``card.py`` 里只保留一行调用，逻辑全部收在这里，减少对 upstream 的改动。

合并语义（对齐 carrot 的 card.py）：
  * 盲区「只加不清」：原车已报警时不清掉，外挂报警只做 OR 叠加
  * **实线并入盲区**：本分支 CarState 没有车道线字段，实线在语义上等价于
    「该侧不允许变道」，因此直接并进 left/rightBlindspot（desire_helper 会
    据此阻止变道）。开关为 Web 参数 LaneMergeToBlindspot
  * 若平台有 leftLaneLine 字段，则改为只替换类型位、保留颜色编码（十位）
  * 归一化与来源筛选在 amapnavi 侧完成（XiaogeBlindSources），这里不重复判断
"""

from opendbc.car.structs import car

# 本分支(3xl) 的 CarState 只有 53 个字段，没有 leftLaneLine/rightLaneLine
# （车道线由 modelV2 提供），所以虚实线合并在本分支没有落点。
# 这里按 schema 探测一次：有字段才合并，没有就跳过（不抛异常、不刷日志）。
_HAS_LANE_LINE_FIELDS = "leftLaneLine" in car.CarState.schema.fields

# 没有车道线字段时，把「实线」并入该侧盲区：
#   实线在语义上就是「这一侧不允许变道」，与盲区的效果完全一致
#   （desire_helper 用 blindspot_detected 阻止变道）。
# 是否启用由 Web 参数 LaneMergeToBlindspot 决定，amapnavi 会随 amapNavi 下发。

_merge_err_logged = False


def merge_lane_type(current: int, detected: int) -> int:
  """只替换车道线类型位，保留原车给出的颜色编码（十位）。

  与 carrot 的 merge_xiaoge_lane_type 一致：detected < 0 表示未知，保持原值。
  """
  if detected < 0:
    return current
  color = (current // 10) * 10 if current >= 10 else 0
  return color + detected


def merge_amap_into_carstate(cs, amap) -> None:
  """就地把 amapNavi 的盲区/线型写进 CarState。

  内部兜底：任何异常都不会打断 card.py 的主循环，且同一类错误只打印一次。
  """
  global _merge_err_logged
  try:
    cs.leftBlindspot = bool(cs.leftBlindspot) or bool(amap.xiaogeBlindL)
    cs.rightBlindspot = bool(cs.rightBlindspot) or bool(amap.xiaogeBlindR)

    # 实线并入盲区（本分支没有车道线字段时的落点）
    # 开关来自 Web 参数 LaneMergeToBlindspot，缺省视为开启
    if getattr(amap, "laneAsBlind", True) and not _HAS_LANE_LINE_FIELDS and bool(amap.xiaogeLineValid):
      if bool(amap.laneBlindL):
        cs.leftBlindspot = True
      if bool(amap.laneBlindR):
        cs.rightBlindspot = True

    if _HAS_LANE_LINE_FIELDS and bool(amap.xiaogeLineValid):
      if int(amap.xiaogeLeftLine) >= 0:
        cs.leftLaneLine.type = merge_lane_type(int(cs.leftLaneLine.type), int(amap.xiaogeLeftLine))
      if int(amap.xiaogeRightLine) >= 0:
        cs.rightLaneLine.type = merge_lane_type(int(cs.rightLaneLine.type), int(amap.xiaogeRightLine))
  except Exception as e:
    if not _merge_err_logged:
      _merge_err_logged = True
      print(f"[amapnavi] carState merge failed: {type(e).__name__}: {e}")
