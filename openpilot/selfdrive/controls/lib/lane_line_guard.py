"""Lane-line guard for DesireHelper.

Keeps the LaneLineCheck policy out of the upstream desire_helper.py so only a
few call sites need to change.

LaneLineCheck:
  0 - disabled
  1 - solid/unknown line types block lane changes (default)
  2 - same as 1, but driver torque may override
"""

try:
  from openpilot.common.params import Params
except Exception:
  Params = None

DEFAULT_LANE_LINE_CHECK = 1


class LaneLineGuard:
  def __init__(self):
    self.params = Params() if Params is not None else None
    self.lane_line_check = DEFAULT_LANE_LINE_CHECK
    self._param_counter = 0
    self.update_params()

  def _read_params(self) -> None:
    if self.params is None:
      return
    try:
      value = self.params.get("LaneLineCheck", return_default=True)
      self.lane_line_check = int(value) if value is not None else DEFAULT_LANE_LINE_CHECK
    except Exception:
      # Older params library without this key: keep the safe default.
      self.lane_line_check = DEFAULT_LANE_LINE_CHECK

  def update_params(self) -> None:
    if self._param_counter % 50 == 0:
      self._read_params()
    self._param_counter += 1

  def side_ok(self, carstate, side: str) -> bool:
    """True if this side's lane marking does not block a lane change.

    -1 means unknown and is allowed so missing external data does not block
    normal lane changes. 0 and 5 are dashed/allowable; 1 (solid) blocks.
    """
    if self.lane_line_check < 1:
      return True
    raw = int(getattr(carstate, f"{side}LaneLine", -1))
    if raw < 0:
      return True
    return (raw % 10) in (0, 5)

  def blocked(self, is_left: bool, is_right: bool, left_ok: bool, right_ok: bool, torque_applied: bool) -> bool:
    """Return True if the requested direction is blocked by a solid line."""
    if self.lane_line_check < 1:
      return False
    blocked = (is_left and not left_ok) or (is_right and not right_ok)
    return blocked and not (torque_applied and self.lane_line_check >= 2)
