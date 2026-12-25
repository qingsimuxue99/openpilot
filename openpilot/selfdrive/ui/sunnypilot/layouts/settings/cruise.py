"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import json
import time
from enum import IntEnum
from pathlib import Path

from openpilot.selfdrive.ui.sunnypilot.layouts.settings.cruise_sub_layouts.speed_limit_settings import SpeedLimitSettingsLayout
from openpilot.selfdrive.ui.layouts.settings.toggles import TogglesLayout
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.sunnypilot.widgets.list_view import toggle_item_sp, option_item_sp, simple_button_item_sp, LineSeparatorSP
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
                             "只对伊兰特 2021 生效；改完需熄火再点火才生效。"),
      inline=True)

    self.icbm_toggle = toggle_item_sp(
      title=lambda: tr("Intelligent Cruise Button Management (ICBM) (Alpha)"),
      description="",
      param="IntelligentCruiseButtonManagement")

    self.scc_v_toggle = toggle_item_sp(
      title=lambda: tr("Smart Cruise Control - Vision"),
      description=lambda: tr("Use vision path predictions to estimate the appropriate speed to drive through turns ahead."),
      param="SmartCruiseControlVision")

    self.traffic_stop_toggle = toggle_item_sp(
      title=lambda: tr("红灯停车加强"),
      description=lambda: tr(TRAFFIC_STOP_DESCRIPTION),
      initial_state=_read_traffic_stop(),
      callback=self._on_traffic_stop_toggled)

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
      self._toggles_layout._toggles["VisionOnlyLead"],
      self._toggles_layout._toggles["VisionOnlyLeadOnCurve"],
      self.curve_vision_sensitivity,
      self.scc_v_toggle,
      self.traffic_stop_toggle,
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

    if ui_state.CP is not None and ui_state.CP_SP is not None:
      has_icbm = ui_state.has_icbm
      has_long = ui_state.has_longitudinal_control
      self.traffic_stop_toggle.action_item.set_enabled(has_long)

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
