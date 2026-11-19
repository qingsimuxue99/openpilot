import html

from openpilot.common.params import Params
from openpilot.selfdrive.ui.layouts.settings.eps_flash import EPS_FLASH_DESCRIPTION, EpsFlashWizard
from openpilot.selfdrive.ui.widgets.ssh_key import ssh_key_item
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.list_view import button_item, toggle_item
from openpilot.system.ui.widgets.scroller_tici import Scroller
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.widgets import DialogResult

if gui_app.sunnypilot_ui():
  from openpilot.system.ui.sunnypilot.widgets.list_view import toggle_item_sp as toggle_item

# Description constants
DESCRIPTIONS = {
  'enable_adb': tr_noop(
    "ADB (Android Debug Bridge) allows connecting to your device over USB or over the network. " +
    "See https://docs.comma.ai/how-to/connect-to-comma for more info."
  ),
  'ssh_key': tr_noop(
    "Warning: This grants SSH access to all public keys in your GitHub settings. Never enter a GitHub username " +
    "other than your own. A comma employee will NEVER ask you to add their GitHub username."
  ),
  'alpha_longitudinal': tr_noop(
    "<b>WARNING: sunnypilot longitudinal control is in alpha for this car and may disable Automatic Emergency Braking (AEB).</b><br><br>" +
    "On this car, sunnypilot defaults to the car's built-in ACC instead of sunnypilot's longitudinal control. " +
    "Enable this to switch to sunnypilot longitudinal control. " +
    "Enabling Experimental mode is recommended when enabling sunnypilot longitudinal control alpha. " +
    "Changing this setting will restart sunnypilot if the car is powered on."
  ),
  'navigation': tr_noop(
    "Turn-by-turn navigation with a route map. Set a destination from comma connect."
  ),
}


class DeveloperLayout(Widget):
  def __init__(self):
    super().__init__()
    self._params = Params()
    self._is_release = False  # self._params.get_bool("IsReleaseBranch")

    # Build items and keep references for callbacks/state updates
    self._adb_toggle = toggle_item(
      lambda: tr("Enable ADB"),
      description=lambda: tr(DESCRIPTIONS["enable_adb"]),
      initial_state=self._params.get_bool("AdbEnabled"),
      callback=self._on_enable_adb,
      enabled=ui_state.is_offroad,
    )

    # SSH enable toggle + SSH key management
    self._ssh_toggle = toggle_item(
      lambda: tr("Enable SSH"),
      description="",
      initial_state=self._params.get_bool("SshEnabled"),
      callback=self._on_enable_ssh,
    )
    self._ssh_keys = ssh_key_item(lambda: tr("SSH Keys"), description=lambda: tr(DESCRIPTIONS["ssh_key"]))

    self._joystick_toggle = toggle_item(
      lambda: tr("Joystick Debug Mode"),
      description="",
      initial_state=self._params.get_bool("JoystickDebugMode"),
      callback=self._on_joystick_debug_mode,
      enabled=ui_state.is_offroad,
    )

    self._long_maneuver_toggle = toggle_item(
      lambda: tr("Longitudinal Maneuver Mode"),
      description="",
      initial_state=self._params.get_bool("LongitudinalManeuverMode"),
      callback=self._on_long_maneuver_mode,
    )

    self._lat_maneuver_toggle = toggle_item(
      lambda: tr("Lateral Maneuver Mode"),
      description="",
      initial_state=self._params.get_bool("LateralManeuverMode"),
      callback=self._on_lat_maneuver_mode,
    )

    self._alpha_long_toggle = toggle_item(
      lambda: tr("sunnypilot Longitudinal Control (Alpha)"),
      description=lambda: tr(DESCRIPTIONS["alpha_longitudinal"]),
      initial_state=self._params.get_bool("AlphaLongitudinalEnabled"),
      callback=self._on_alpha_long_enabled,
      enabled=lambda: not ui_state.engaged,
    )

    self._navigation_toggle = toggle_item(
      lambda: tr("Navigation (Alpha)"),
      description=lambda: tr(DESCRIPTIONS["navigation"]),
      initial_state=self._params.get_bool("NavigationEnabled"),
      callback=self._on_navigation_enabled,
      enabled=ui_state.is_offroad,
    )

    self._ui_debug_toggle = toggle_item(
      lambda: tr("UI Debug Mode"),
      description="",
      initial_state=self._params.get_bool("ShowDebugInfo"),
      callback=self._on_enable_ui_debug,
    )
    self._on_enable_ui_debug(self._params.get_bool("ShowDebugInfo"))

    self._extract_secoc_btn = button_item(lambda: tr("Extract SecOC Key"), lambda: tr("EXTRACT"),
                                          callback=self._on_extract_secoc)
    self._secoc_result_dialog: ConfirmDialog | None = None

    self._eps_flash_wizard = EpsFlashWizard()
    self._eps_flash_btn = button_item(lambda: tr("EPS Firmware Flashing"),
                                      lambda: self._eps_flash_wizard.action_text,
                                      description=lambda: tr(EPS_FLASH_DESCRIPTION),
                                      callback=self._on_eps_flash)

    self._scroller = Scroller([
      self._adb_toggle,
      self._ssh_toggle,
      self._ssh_keys,
      self._alpha_long_toggle,
      self._navigation_toggle,
      self._extract_secoc_btn,
      self._eps_flash_btn,
    ], line_separator=True, spacing=0)

    # Toggles should be not available to change in onroad state
    ui_state.add_offroad_transition_callback(self._update_toggles)

  def _update_state(self):
    eps_flash_visible = ui_state.is_offroad()
    eps_flash_supported = self._eps_flash_wizard.vehicle_supported
    self._eps_flash_btn.set_visible(eps_flash_visible)
    self._eps_flash_btn.action_item.set_text(self._eps_flash_wizard.action_text)
    self._eps_flash_btn.action_item.set_enabled(eps_flash_visible and eps_flash_supported and not self._eps_flash_wizard.busy)
    self._eps_flash_wizard.update()

  def _render(self, rect):
    self._scroller.render(rect)

  def show_event(self):
    super().show_event()
    self._scroller.show_event()
    self._update_toggles()

  def _update_toggles(self):
    ui_state.update_params()
    self._extract_secoc_btn.set_visible(ui_state.is_offroad())
    extracting = ui_state.params.get_bool("TSKExtractRunning")
    self._extract_secoc_btn.action_item.set_text(tr("EXTRACTING") if extracting else tr("EXTRACT"))
    self._extract_secoc_btn.action_item.set_enabled(ui_state.is_offroad() and not extracting)
    secoc_result = ui_state.params.get("TSKExtractResult")
    if secoc_result and self._secoc_result_dialog is None:
      self._show_secoc_result(secoc_result)

    # Hide non-release toggles on release builds
    # TODO: we can do an onroad cycle, but alpha long toggle requires a deinit function to re-enable radar and not fault
    for item in (self._joystick_toggle, self._long_maneuver_toggle, self._lat_maneuver_toggle,
                 self._alpha_long_toggle, self._navigation_toggle):
      item.set_visible(not self._is_release)

    # CP gating
    if ui_state.CP is not None:
      alpha_avail = ui_state.CP.alphaLongitudinalAvailable
      if not alpha_avail or self._is_release:
        self._alpha_long_toggle.set_visible(False)
        self._params.remove("AlphaLongitudinalEnabled")
      else:
        self._alpha_long_toggle.set_visible(True)

      long_man_enabled = ui_state.has_longitudinal_control and ui_state.is_offroad()
      self._long_maneuver_toggle.action_item.set_enabled(long_man_enabled)
      self._lat_maneuver_toggle.action_item.set_enabled(ui_state.is_offroad())
    else:
      self._long_maneuver_toggle.action_item.set_enabled(False)
      self._lat_maneuver_toggle.action_item.set_enabled(False)
      self._alpha_long_toggle.set_visible(False)

    # TODO: make a param control list item so we don't need to manage internal state as much here
    # refresh toggles from params to mirror external changes
    for key, item in (
      ("AdbEnabled", self._adb_toggle),
      ("SshEnabled", self._ssh_toggle),
      ("JoystickDebugMode", self._joystick_toggle),
      ("LongitudinalManeuverMode", self._long_maneuver_toggle),
      ("LateralManeuverMode", self._lat_maneuver_toggle),
      ("AlphaLongitudinalEnabled", self._alpha_long_toggle),
      ("NavigationEnabled", self._navigation_toggle),
      ("ShowDebugInfo", self._ui_debug_toggle),
    ):
      item.action_item.set_state(self._params.get_bool(key))

  def _on_navigation_enabled(self, state: bool):
    self._params.put_bool("NavigationEnabled", state, block=True)

  def _on_eps_flash(self):
    self._eps_flash_wizard.start()

  def _on_extract_secoc(self):
    warning = tr("Only use this on supported 2021-2023 Toyota vehicles. Set the car to IGNITION ON / Not Ready "
                 "to Drive with the engine off, turn off A/C, and do not stay in this mode for more than 5 minutes. "
                 "Before retrying, run the engine for 5 minutes. Continue?")

    def handle_extract_confirmation(result: DialogResult):
      if result == DialogResult.CONFIRM:
        ui_state.params.put_bool("DumpSecOC", True, block=True)

    dialog = ConfirmDialog(warning, tr("Extract SecOC Key"), callback=handle_extract_confirmation)
    gui_app.push_widget(dialog)

  def _show_secoc_result(self, result: str):
    def handle_result(dialog_result: DialogResult):
      self._secoc_result_dialog = None
      ui_state.params.remove("TSKExtractResult")
      if dialog_result == DialogResult.CONFIRM:
        ui_state.params.put_bool("DumpSecOC", True, block=True)

    heading = html.escape(tr("TSK Key Extraction Result"))
    details = html.escape(result).replace("\n", "<br>")
    self._secoc_result_dialog = ConfirmDialog(f"{heading}<br><br>{details}", tr("Retry"), tr("Return"),
                                              rich=True, callback=handle_result)
    gui_app.push_widget(self._secoc_result_dialog)

  def _on_enable_ui_debug(self, state: bool):
    self._params.put_bool("ShowDebugInfo", state, block=True)
    gui_app.set_show_touches(state)
    gui_app.set_show_fps(state)
    gui_app.set_show_mouse_coords(state)

  def _on_enable_adb(self, state: bool):
    self._params.put_bool("AdbEnabled", state, block=True)

  def _on_enable_ssh(self, state: bool):
    self._params.put_bool("SshEnabled", state, block=True)

  def _on_joystick_debug_mode(self, state: bool):
    self._params.put_bool("JoystickDebugMode", state, block=True)
    self._params.put_bool("LongitudinalManeuverMode", False, block=True)
    self._long_maneuver_toggle.action_item.set_state(False)
    self._params.put_bool("LateralManeuverMode", False, block=True)
    self._lat_maneuver_toggle.action_item.set_state(False)

  def _on_long_maneuver_mode(self, state: bool):
    self._params.put_bool("LongitudinalManeuverMode", state, block=True)
    self._params.put_bool("JoystickDebugMode", False, block=True)
    self._joystick_toggle.action_item.set_state(False)
    self._params.put_bool("LateralManeuverMode", False, block=True)
    self._lat_maneuver_toggle.action_item.set_state(False)

  def _on_lat_maneuver_mode(self, state: bool):
    self._params.put_bool("LateralManeuverMode", state, block=True)
    self._params.put_bool("JoystickDebugMode", False, block=True)
    self._joystick_toggle.action_item.set_state(False)
    self._params.put_bool("LongitudinalManeuverMode", False, block=True)
    self._long_maneuver_toggle.action_item.set_state(False)

  def _on_alpha_long_enabled(self, state: bool):
    if state:
      def confirm_callback(result: DialogResult):
        if result == DialogResult.CONFIRM:
          self._params.put_bool("AlphaLongitudinalEnabled", True, block=True)
          self._params.put_bool("OnroadCycleRequested", True, block=True)
          self._update_toggles()
        else:
          self._alpha_long_toggle.action_item.set_state(False)

      # show confirmation dialog
      content = (f"<h1>{self._alpha_long_toggle.title}</h1><br>" +
                 f"<p>{self._alpha_long_toggle.description}</p>")

      dlg = ConfirmDialog(content, tr("Enable"), rich=True, callback=confirm_callback)
      gui_app.push_widget(dlg)

    else:
      self._params.put_bool("AlphaLongitudinalEnabled", False, block=True)
      self._params.put_bool("OnroadCycleRequested", True, block=True)
      self._update_toggles()
