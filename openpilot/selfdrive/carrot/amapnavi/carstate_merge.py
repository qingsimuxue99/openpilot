"""Merge AmapNavi external blindspot and lane-line info into CarState.

``card.py`` keeps a single call to :func:`merge_amap_into_carstate`; all
source handling lives here to keep the upstream diff small.

Semantics match carrot-wip-merge:
  * OEM blindspot stays in ``left/rightBlindspot``.
  * External blindspot goes to ``left/rightBlindspotOnnx`` and the split
    source flag is set, so desire_helper can OR OEM and external sources.
  * External lane type goes to ``left/rightLaneLine``. The OEM colour code
    (tens digit) is preserved when one is present.
  * ``LaneMergeToBlindspot`` is deliberately not used here: solid lines are
    carried by the lane-line fields and checked separately by desire_helper.
"""

_merge_err_logged = False


def merge_lane_type(current: int, detected: int) -> int:
  """Replace only the lane-marking type while preserving a colour code.

  ``detected < 0`` means unknown and keeps the current value.
  """
  if detected < 0:
    return current
  color = (current // 10) * 10 if current >= 10 else 0
  return color + detected


def merge_amap_into_carstate(cs, amap) -> None:
  """Write AmapNavi blindspot and lane-line sources into CarState.

  Any exception is contained so card.py's main loop cannot be interrupted.
  Only the first failure is logged.
  """
  global _merge_err_logged
  try:
    # Keep the OEM value in the original field and expose the external source
    # separately. Consumers that need the effective blindspot OR both fields.
    cs.leftBlindspotOem = bool(cs.leftBlindspot)
    cs.rightBlindspotOem = bool(cs.rightBlindspot)
    cs.leftBlindspotOnnx = bool(getattr(amap, "xiaogeBlindL", False))
    cs.rightBlindspotOnnx = bool(getattr(amap, "xiaogeBlindR", False))
    cs.blindspotSplitSourcesValid = True

    if bool(getattr(amap, "xiaogeLineValid", False)):
      left_line = int(getattr(amap, "xiaogeLeftLine", -1))
      right_line = int(getattr(amap, "xiaogeRightLine", -1))
      if left_line >= 0:
        cs.leftLaneLine = merge_lane_type(int(cs.leftLaneLine), left_line)
      if right_line >= 0:
        cs.rightLaneLine = merge_lane_type(int(cs.rightLaneLine), right_line)
  except Exception as e:
    if not _merge_err_logged:
      _merge_err_logged = True
      print(f"[amapnavi] carState merge failed: {type(e).__name__}: {e}")
