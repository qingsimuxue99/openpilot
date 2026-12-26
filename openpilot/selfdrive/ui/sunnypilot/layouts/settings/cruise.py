"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import json
import time
from enum import IntEnum
from pathlib import Path

import pyray as rl
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.sunnypilot.widgets.option_control import OptionControlSP
from openpilot.system.ui.widgets.list_view import ItemAction

from openpilot.selfdrive.car.carrot_ab_features import read_params as _read_ab_params, write_param as _write_ab_param
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.cruise_sub_layouts.speed_limit_settings import SpeedLimitSettingsLayout
from openpilot.selfdrive.ui.layouts.settings.toggles import TogglesLayout
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.sunnypilot.widgets.list_view import (ListItemSP, toggle_item_sp, option_item_sp,
                                                             simple_button_item_sp, LineSeparatorSP)
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.scroller_tici import Scroller


class PanelType(IntEnum):
  CRUISE = 0
  SLA = 1


ICBM_DESC = tr_noop("When enabled, sunnypilot will attempt to manage the built-in cruise control buttons " +
                    "by emulating button presses for limited longitudinal control.")
ICMB_UNAVAILABLE = tr_noop("Intelligent Cruise Button Management is currently unavailable on this platform.")
ICMB_UNAVAILABLE_LONG_AVAILABLE = tr_noop("Disable the sunnypilot Longitudinal Control (alpha) toggle to allow Intelligent Cruise Button Management.")
ICMB_UNAVAILABLE_LONG_UNAVAILABLE = tr_noop("sunnypilot Longitudinal Control is the default longitudinal control for this platform.")

ACC_ENABLED_DESCRIPTION = tr_noop("Enable custom Short & Long press increments for cruise speed increase/decrease.")
ACC_NOLONG_DESCRIPTION = tr_noop("This feature can only be used with sunnypilot longitudinal control enabled.")
ACC_PCMCRUISE_DISABLED_DESCRIPTION = tr_noop("This feature is not supported on this platform due to vehicle limitations.")
ONROAD_ONLY_DESCRIPTION = tr_noop("Start the vehicle to check vehicle compatibility.")
CURVE_VISION_SENSITIVITY_DESCRIPTION = tr_noop(
  "Model-predicted lateral acceleration required to switch to vision-only lead in curves. " +
  "Lower values switch earlier. Default 1.50 m/s2; the exit threshold is automatically 0.50 m/s2 lower."
)
TRAFFIC_STOP_DESCRIPTION = tr_noop(
  "Use the driving model's predicted trajectory to detect red lights and stop signs ahead, placing a " +
  "virtual stop line for a smooth stop (no traffic light recognition model needed). Shows 'Slowing to Stop' " +
  "when active. Shares settings with the 8088 config page."
)
TRAFFIC_STOP_ADJUST_DESCRIPTION = tr_noop(
  "Fine-tune where the vehicle stops relative to the stop line: positive values stop farther back, "
  "negative values stop closer. Stacked on the -1.5 m camera-to-bumper offset; adjust in small steps "
  "from 0. Shares settings with the 8088 config page."
)
TRAFFIC_STOP_ADJUST_KEY = "TrafficStopDistanceAdjustM"
# Internal integer unit is 0.1 m (step 1 => 0.1 m per tap)
TRAFFIC_STOP_ADJUST_MIN = -50
TRAFFIC_STOP_ADJUST_MAX = 50
TRAFFIC_STOP_ADJUST_SCALE = 10

AB_GAS_SYNC_DESC = tr_noop(
  "When enabled, pressing the accelerator past the set cruise speed updates the set speed "
  "to the current speed. Off = original behavior unchanged."
)
AB_CRUISE_DIST_DESC = tr_noop(
  "Automatically engages cruise when a lead vehicle is closer than this distance (cm). "
  "0 = off. Safe engagement conditions still apply. Off = original behavior unchanged."
)

AB_CRUISE_DIST_TOGGLE_DESC = tr_noop(
  "Independent on/off switch for distance-based cruise engagement. Off = original behavior unchanged."
)


def _read_ab_flag(key: str) -> bool:
  return bool(_read_ab_params(log_errors=False).get(key, 0))


def _on_ab_flag(key: str, enabled: bool) -> None:
  _write_ab_param(key, int(bool(enabled)))


AB_DIST_MEMO = Path("/data/carrot_state/ab_features_dist_memo.json")


def _read_ab_dist() -> int:
  try:
    return max(0, min(2000, int(_read_ab_params(log_errors=False).get("巡航开启距离", 0))))
  except (TypeError, ValueError):
    return 0


def _read_ab_dist_memo() -> int:
  try:
    return max(50, min(2000, int(json.loads(AB_DIST_MEMO.read_text(encoding="utf-8")))))
  except (OSError, ValueError, TypeError):
    return 100


def _write_ab_dist_memo(value: int) -> None:
  try:
    AB_DIST_MEMO.parent.mkdir(parents=True, exist_ok=True)
    AB_DIST_MEMO.write_text(json.dumps(max(0, min(2000, int(value)))), encoding="utf-8")
  except OSError:
    pass


def _on_ab_dist_toggle(enabled: bool) -> None:
  _write_ab_param("巡航开启距离", _read_ab_dist_memo() if enabled else 0)


FRONT_RADAR_CLOUD_SWITCH = Path("/data/carrot_state/custin_radar")
FRONT_RADAR_CLOUD_DESC = tr_noop(
  "打开后启用前雷达多目标点云，只在摄像头确认同一辆车时辅助跟车与侧前盲区提示。"
  "关闭后完全不启用，保持原样。"
)


def _read_front_radar_cloud() -> bool:
  return FRONT_RADAR_CLOUD_SWITCH.exists()


def _on_front_radar_cloud_toggled(enabled: bool) -> None:
  try:
    FRONT_RADAR_CLOUD_SWITCH.parent.mkdir(parents=True, exist_ok=True)
    if enabled:
      FRONT_RADAR_CLOUD_SWITCH.touch()
    else:
      FRONT_RADAR_CLOUD_SWITCH.unlink(missing_ok=True)
  except OSError:
    pass


def _traffic_stop_settings_path() -> Path:
  return Path(__file__).resolve().parents[4] / "carrot" / "amapnavi" / "nav_params.json"


def _read_traffic_stop() -> bool:
  try:
    with open(_traffic_stop_settings_path(), encoding="utf-8") as f:
      return bool(int(json.load(f).get("TrafficStop", 1)))
  except (OSError, ValueError):
    return True


def _write_traffic_stop(enabled: bool) -> None:
  path = _traffic_stop_settings_path()
  try:
    with open(path, encoding="utf-8") as f:
      data = json.load(f)
  except (OSError, ValueError):
    data = {}
  data["TrafficStop"] = int(bool(enabled))
  try:
    with open(path, "w", encoding="utf-8") as f:
      json.dump(data, f, ensure_ascii=False, indent=2)
  except OSError:
    pass


def _read_traffic_stop_adjust() -> int:
  try:
    with open(_traffic_stop_settings_path(), encoding="utf-8") as f:
      value = int(round(float(json.load(f).get(TRAFFIC_STOP_ADJUST_KEY, 0)) * TRAFFIC_STOP_ADJUST_SCALE))
    return max(TRAFFIC_STOP_ADJUST_MIN, min(TRAFFIC_STOP_ADJUST_MAX, value))
  except (OSError, ValueError, TypeError):
    return 0


def _write_traffic_stop_adjust(value: int) -> None:
  path = _traffic_stop_settings_path()
  try:
    with open(path, encoding="utf-8") as f:
      data = json.load(f)
  except (OSError, ValueError):
    data = {}
  clamped = max(TRAFFIC_STOP_ADJUST_MIN, min(TRAFFIC_STOP_ADJUST_MAX, int(value)))
  data[TRAFFIC_STOP_ADJUST_KEY] = round(clamped / TRAFFIC_STOP_ADJUST_SCALE, 1)
  try:
    with open(path, "w", encoding="utf-8") as f:
      json.dump(data, f, ensure_ascii=False, indent=2)
  except OSError:
    pass


class _TrafficStopAdjustControl(OptionControlSP):
  """Reads/writes TrafficStopDistanceAdjustM in nav_params.json (same source as 8088 page)."""

  def __init__(self):
    ItemAction.__init__(self, enabled=True)
    self.min_value = TRAFFIC_STOP_ADJUST_MIN
    self.max_value = TRAFFIC_STOP_ADJUST_MAX
    self.value_change_step = 1
    self.value_map = None
    self.label_width = 350
    self._minus_enabled = True
    self._plus_enabled = True
    self._last_param_sync = 0.0
    self._ignore_param_sync_until = 0.0
    self.current_value = _read_traffic_stop_adjust()
    self.label_callback = lambda v: (f"{v / TRAFFIC_STOP_ADJUST_SCALE:+.1f} m"
                                     if v else "0.0 m")
    self._font = gui_app.font(FontWeight.MEDIUM)
    self.minus_btn_rect = rl.Rectangle(0, 0, 0, 0)
    self.plus_btn_rect = rl.Rectangle(0, 0, 0, 0)
    self.label_rect = rl.Rectangle(0, 0, 0, 0)

  def _sync_external_param(self):
    now = time.monotonic()
    if now < self._ignore_param_sync_until or now - self._last_param_sync < 0.25:
      return
    self._last_param_sync = now
    self.current_value = _read_traffic_stop_adjust()

  def set_value(self, value: int):
    value = max(self.min_value, min(self.max_value, int(value)))
    if value == self.current_value:
      return
    self._ignore_param_sync_until = time.monotonic() + 0.75
    self.current_value = value
    _write_traffic_stop_adjust(value)


class _ABDistControl(OptionControlSP):
  """Reads/writes CruiseOnDist (cm, 0=off) in /data/carrot_state/ab_features.json."""

  def __init__(self):
    ItemAction.__init__(self, enabled=True)
    self.min_value = 0
    self.max_value = 2000
    self.value_change_step = 50
    self.value_map = None
    self.label_width = 350
    self._minus_enabled = True
    self._plus_enabled = True
    self._last_param_sync = 0.0
    self._ignore_param_sync_until = 0.0
    self.current_value = int(_read_ab_params(log_errors=False).get("巡航开启距离", 0))
    self.label_callback = lambda v: f"{v} cm"
    self._font = gui_app.font(FontWeight.MEDIUM)
    self.minus_btn_rect = rl.Rectangle(0, 0, 0, 0)
    self.plus_btn_rect = rl.Rectangle(0, 0, 0, 0)
    self.label_rect = rl.Rectangle(0, 0, 0, 0)

  def _sync_external_param(self):
    now = time.monotonic()
    if now < self._ignore_param_sync_until or now - self._last_param_sync < 0.25:
      return
    self._last_param_sync = now
    self.current_value = int(_read_ab_params(log_errors=False).get("巡航开启距离", 0))

  def set_value(self, value: int):
    value = max(self.min_value, min(self.max_value, int(value)))
    if value == self.current_value:
      return
    self._ignore_param_sync_until = time.monotonic() + 0.75
    self.current_value = value
    if value > 0:
      _write_ab_dist_memo(value)
    _write_ab_param("巡航开启距离", value)


class CruiseLayout(Widget):
  def __init__(self):
    super().__init__()
    self._current_panel = PanelType.CRUISE
    self._speed_limit_layout = SpeedLimitSettingsLayout(lambda: self._set_current_panel(PanelType.CRUISE))
    self._toggles_layout = TogglesLayout()
    self._last_ts_sync = 0.0

    items = self._initialize_items()
    self._scroller = Scroller(items, line_separator=True, spacing=0)

  def _initialize_items(self):

    self.speed_calib_item = option_item_sp(
      title=lambda: tr("车速校正系数"),
      param="WheelSpeedFactor",
      min_value=90, max_value=130, value_change_step=1,
      use_float_scaling=True,
      description=lambda: tr("校正 openpilot 测到的车速。数值 = 真实车速 / 它测到的车速："
                             "例如它测到 50 而实际是 55，填 1.11 就把读数放大 11%，"
                             "这样设定 50 就真的跑 50，不会超速。1.00 = 不校正。"
                             "对所有车型生效；改完需熄火再点火才生效。"),
      inline=True)

    self.ab_gas_sync_toggle = toggle_item_sp(
      title=lambda: tr("自动同步巡航速度"),
      description=lambda: tr(AB_GAS_SYNC_DESC),
      initial_state=_read_ab_flag("自动同步巡航速度"),
      callback=lambda state: _on_ab_flag("自动同步巡航速度", state))

    self.ab_cruise_dist_toggle = toggle_item_sp(
      title=lambda: tr("前车自动开启巡航"),
      description=lambda: tr(AB_CRUISE_DIST_TOGGLE_DESC),
      initial_state=_read_ab_dist() > 0,
      callback=_on_ab_dist_toggle)

    self.ab_cruise_dist = ListItemSP(
      title=lambda: tr("巡航开启距离"),
      description=lambda: tr(AB_CRUISE_DIST_DESC),
      action_item=_ABDistControl(),
      inline=True)

    self.icbm_toggle = toggle_item_sp(
      title=lambda: tr("Intelligent Cruise Button Management (ICBM) (Alpha)"),
      description="",
      param="IntelligentCruiseButtonManagement")

    self.scc_v_toggle = toggle_item_sp(
      title=lambda: tr("Smart Cruise Control - Vision"),
      description=lambda: tr("Use vision path predictions to estimate the appropriate speed to drive through turns ahead."),
      param="SmartCruiseControlVision")

    self.front_radar_cloud_toggle = toggle_item_sp(
      title=lambda: tr("前雷达点云"),
      description=lambda: tr(FRONT_RADAR_CLOUD_DESC),
      initial_state=_read_front_radar_cloud(),
      callback=_on_front_radar_cloud_toggled)

    self.traffic_stop_toggle = toggle_item_sp(
      title=lambda: tr("红灯停车加强"),
      description=lambda: tr(TRAFFIC_STOP_DESCRIPTION),
      initial_state=_read_traffic_stop(),
      callback=self._on_traffic_stop_toggled)

    self.traffic_stop_adjust = ListItemSP(
      title=lambda: tr("Stop Position Fine-Tune"),
      description=lambda: tr(TRAFFIC_STOP_ADJUST_DESCRIPTION),
      action_item=_TrafficStopAdjustControl(),
      inline=True)

    self.scc_m_toggle = toggle_item_sp(
      title=lambda: tr("Smart Cruise Control - Map"),
      description=lambda: tr("Use map data to estimate the appropriate speed to drive through turns ahead."),
      param="SmartCruiseControlMap")

    self.accel_boost_toggle = toggle_item_sp(
      title=lambda: tr("Acceleration Boost"),
      description=lambda: tr("Adds a small push on top of sunnypilot's own acceleration, stronger in Aggressive and gentler in Relaxed. " +
                             "Eases off in curves and when sunnypilot slows or stops. Never goes past your set speed, and lead-car following still comes first."),
      param="AccelBoostSP")

    self.custom_acc_toggle = toggle_item_sp(
      title=lambda: tr("Custom ACC Speed Increments"),
      description="",
      param="CustomAccIncrementsEnabled",
      callback=self._on_custom_acc_toggle)

    self.custom_acc_short_increment = option_item_sp(
      title=lambda: tr("Short Press Increment"),
      param="CustomAccShortPressIncrement",
      min_value=1, max_value=10, value_change_step=1,
      inline=True)

    self.custom_acc_long_increment = option_item_sp(
      title=lambda: tr("Long Press Increment"),
      param="CustomAccLongPressIncrement",
      value_map={1: 1, 2: 5, 3: 10},
      min_value=1, max_value=3, value_change_step=1,
      inline=True)

    self.curve_vision_sensitivity = option_item_sp(
      title=lambda: tr("Curve Vision-Only Sensitivity"),
      description=lambda: tr(CURVE_VISION_SENSITIVITY_DESCRIPTION),
      param="CurveVisionOnlyLatAccel",
      min_value=100, max_value=250, value_change_step=10,
      use_float_scaling=True,
      label_callback=lambda v: f"{v / 100.0:.2f} m/s2",
      inline=True)

    self.sla_settings_button = simple_button_item_sp(
      button_text=lambda: tr("Speed Limit"),
      button_width=800,
      callback=lambda: self._set_current_panel(PanelType.SLA)
    )

    items = [
      self._toggles_layout._toggles["LongitudinalPersonality"],
      self._toggles_layout._toggles["IsMetric"],
      self.speed_calib_item,
      self.ab_gas_sync_toggle,
      self.ab_cruise_dist_toggle,
      self.ab_cruise_dist,
      self._toggles_layout._toggles["VisionOnlyLead"],
      self._toggles_layout._toggles["VisionOnlyLeadOnCurve"],
      self.curve_vision_sensitivity,
      self.scc_v_toggle,
      self.front_radar_cloud_toggle,
      self.traffic_stop_toggle,
      self.traffic_stop_adjust,
      self.scc_m_toggle,
      self.sla_settings_button,
      self.accel_boost_toggle,
      self.custom_acc_toggle,
      self.custom_acc_short_increment,
      self.custom_acc_long_increment,
    ]
    return items

  def _render(self, rect):
    if self._current_panel == PanelType.SLA:
      self._speed_limit_layout.render(rect)
    else:
      self._scroller.render(rect)

  def show_event(self):
    self._set_current_panel(PanelType.CRUISE)
    self.traffic_stop_toggle.action_item.set_state(_read_traffic_stop())
    self.traffic_stop_adjust.action_item._ignore_param_sync_until = 0.0
    self.ab_gas_sync_toggle.action_item.set_state(_read_ab_flag("自动同步巡航速度"))
    self.ab_cruise_dist_toggle.action_item.set_state(_read_ab_dist() > 0)
    self.front_radar_cloud_toggle.action_item.set_state(_read_front_radar_cloud())
    self._scroller.show_event()
    self._toggles_layout._update_toggles()
    self.icbm_toggle.show_description(True)
    self.custom_acc_toggle.show_description(True)

  def _set_current_panel(self, panel: PanelType):
    self._current_panel = panel
    if panel == PanelType.SLA:
      self._speed_limit_layout.show_event()

  def _update_state(self):
    super()._update_state()
    self._toggles_layout._update_state()
    self._toggles_layout._update_toggles()

    now = time.monotonic()
    if now - self._last_ts_sync >= 1.0:
      self._last_ts_sync = now
      self.traffic_stop_toggle.action_item.set_state(_read_traffic_stop())
      self.ab_gas_sync_toggle.action_item.set_state(_read_ab_flag("自动同步巡航速度"))
      self.front_radar_cloud_toggle.action_item.set_state(_read_front_radar_cloud())
    self.ab_cruise_dist_toggle.action_item.set_state(_read_ab_dist() > 0)

    if ui_state.CP is not None and ui_state.CP_SP is not None:
      has_icbm = ui_state.has_icbm
      has_long = ui_state.has_longitudinal_control
      self.traffic_stop_toggle.action_item.set_enabled(has_long)
      self.traffic_stop_adjust.action_item.set_enabled(has_long)

      if ui_state.CP_SP.intelligentCruiseButtonManagementAvailable and not has_long:
        self.icbm_toggle.action_item.set_enabled(ui_state.is_offroad())
        self.icbm_toggle.set_description(tr(ICBM_DESC))
      else:
        ui_state.params.remove("IntelligentCruiseButtonManagement")
        self.icbm_toggle.action_item.set_enabled(False)

        long_desc = ICMB_UNAVAILABLE
        if has_long:
          if ui_state.CP.alphaLongitudinalAvailable:
            long_desc += " " + ICMB_UNAVAILABLE_LONG_AVAILABLE
          else:
            long_desc += " " + ICMB_UNAVAILABLE_LONG_UNAVAILABLE

        new_desc = "<b>" + tr(long_desc) + "</b>\n\n" + tr(ICBM_DESC)
        if self.icbm_toggle.description != new_desc:
          self.icbm_toggle.set_description(new_desc)
          self.icbm_toggle.show_description(True)

      self.accel_boost_toggle.action_item.set_enabled(has_long)

      if has_long or has_icbm:
        self.custom_acc_toggle.action_item.set_enabled(((has_long and not ui_state.CP.pcmCruise) or has_icbm) and ui_state.is_offroad())
        self.scc_v_toggle.action_item.set_enabled(True)
        self.scc_m_toggle.action_item.set_enabled(True)
      else:
        ui_state.params.remove("CustomAccIncrementsEnabled")
        ui_state.params.remove("SmartCruiseControlVision")
        ui_state.params.remove("SmartCruiseControlMap")
        self.custom_acc_toggle.action_item.set_enabled(False)
        self.scc_v_toggle.action_item.set_enabled(False)
        self.scc_m_toggle.action_item.set_enabled(False)

    else:
      has_icbm = has_long = False
      self.icbm_toggle.action_item.set_enabled(False)
      self.accel_boost_toggle.action_item.set_enabled(False)
      self.traffic_stop_toggle.action_item.set_enabled(False)
      self.icbm_toggle.set_description(tr(ONROAD_ONLY_DESCRIPTION))

    show_custom_acc_desc = False

    if ui_state.is_offroad():
      new_custom_acc_desc = tr(ONROAD_ONLY_DESCRIPTION)
      show_custom_acc_desc = True
    else:
      if has_long or has_icbm:
        if has_long and ui_state.CP.pcmCruise:
          new_custom_acc_desc = tr(ACC_PCMCRUISE_DISABLED_DESCRIPTION)
          show_custom_acc_desc = True
        else:
          new_custom_acc_desc = tr(ACC_ENABLED_DESCRIPTION)
      else:
        new_custom_acc_desc = tr(ACC_NOLONG_DESCRIPTION)
        show_custom_acc_desc = True
        self.custom_acc_toggle.action_item.set_state(False)

    if self.custom_acc_toggle.description != new_custom_acc_desc:
      self.custom_acc_toggle.set_description(new_custom_acc_desc)
      if show_custom_acc_desc:
        self.custom_acc_toggle.show_description(True)

    self._on_custom_acc_toggle(self.custom_acc_toggle.action_item.get_state())

  def _on_custom_acc_toggle(self, state):
    self.custom_acc_short_increment.set_visible(state)
    self.custom_acc_long_increment.set_visible(state)
    self.custom_acc_short_increment.action_item.set_enabled(self.custom_acc_toggle.action_item.enabled)
    self.custom_acc_long_increment.action_item.set_enabled(self.custom_acc_toggle.action_item.enabled)

  def _on_traffic_stop_toggled(self, enabled):
    _write_traffic_stop(enabled)
