import html
import os
import time

from openpilot.common.eps_flash_state import read_status, reset_control_state, submit_request, update_status
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.nrdr.tools.eps import flash as eps_flash
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.widgets import DialogResult
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog, alert_dialog
from openpilot.system.ui.widgets.option_dialog import MultiOptionDialog

EPS_FLASH_DESCRIPTION = tr_noop(
  "Guided Honda/Acura EPS diagnostics, dry run, and firmware write. Offroad only. "
  "Every dangerous action requires a separate confirmation."
)

EPS_FLASH_WARNING = tr_noop(
  "Flashing the wrong firmware can permanently damage the EPS and disable power steering. "
  "Keep the vehicle stationary with stable power throughout. Do not disconnect power, turn off the "
  "ignition, or leave this screen while an operation is running."
)

EPS_PREFLIGHT_CHECKLIST = tr_noop(
  "Confirm the vehicle is stationary with ignition ON, engine OFF, A/C off, OBD connected, "
  "and a stable power supply. The first operation only reads EPS diagnostics and does not write firmware."
)

EPS_DRY_RUN_NOTICE = tr_noop(
  "The dry run validates the image and walks the EPS security/erase sequence, but aborts before the "
  "first mutating command. It does not write firmware."
)

EPS_FINAL_WARNING = tr_noop(
  "FINAL CONFIRMATION: The next operation erases and writes EPS firmware. If the image is wrong, the EPS "
  "may be permanently bricked. Do not touch the vehicle or disconnect power. Write the selected firmware now?"
)


def guided_images() -> list[tuple[str, str]]:
  """Return only the reviewed CLI allowlist, never every file in the library."""
  images = []
  for relative in eps_flash.GUIDED_FLASH_FILES:
    path = os.path.join(eps_flash.RWD_DIR, *relative.split("/"))
    if os.path.isfile(path):
      images.append((relative, path))
  return images


def compatible_guided_images() -> tuple[list[tuple[str, str]], str | None]:
  images = guided_images()
  car_fw = eps_flash.car_eps_fw()
  if not car_fw:
    return images, None

  normalized = eps_flash.norm_fw(car_fw)
  compatible = []
  for label, path in images:
    supported = eps_flash.rwd_supported_versions(path)
    if supported and normalized in supported:
      compatible.append((label, path))
  return compatible, car_fw


def _result_html(heading: str, result: str, success: bool) -> str:
  details = html.escape(result[-12000:]).replace("\n", "<br>")
  status = tr("Completed successfully.") if success else tr("Operation failed. Review the details before retrying.")
  return f"<h1>{html.escape(heading)}</h1><p>{html.escape(status)}</p><p>{details}</p>"


class EpsFlashWizard:
  """Sequential, fail-closed EPS flashing workflow backed by manager-side checks."""

  def __init__(self):
    self._pending_action: str | None = None
    self._request_id = ""
    self._status_cache: dict = {}
    self._status_cache_ts = 0.0
    self._selected_image_label = ""
    self._selected_image_path = ""
    self._selected_bus = ""
    self._current_eps_fw = ""
    self._result_dialog: ConfirmDialog | None = None
    self._last_result = ""
    self._brand_cache = ""
    self._brand_cache_ts = 0.0

  def _current_brand(self) -> str:
    if ui_state.CP is not None and ui_state.CP.brand:
      return ui_state.CP.brand

    now = time.monotonic()
    if now - self._brand_cache_ts >= 1.0:
      self._brand_cache_ts = now
      self._brand_cache = ""
      data = ui_state.params.get("CarParamsPersistent")
      if data:
        try:
          from opendbc.car.structs import car
          with car.CarParams.from_bytes(data) as cp:
            self._brand_cache = cp.brand
        except Exception:
          pass
    return self._brand_cache

  @property
  def vehicle_supported(self) -> bool:
    return self._current_brand() == "honda"

  def _status(self, force: bool = False) -> dict:
    now = time.monotonic()
    if force or now - self._status_cache_ts >= 0.25:
      self._status_cache = read_status()
      self._status_cache_ts = now
    return self._status_cache

  @property
  def busy(self) -> bool:
    return self._pending_action is not None or bool(self._status().get("running", False))

  @property
  def action_text(self) -> str:
    action = self._pending_action
    if action == "diag":
      return tr("DIAGNOSING")
    if action == "dry_run":
      return tr("DRY RUNNING")
    if action == "flash":
      return tr("FLASHING")
    return tr("START")

  def start(self):
    if not ui_state.is_offroad():
      gui_app.push_widget(alert_dialog(tr("EPS flashing is only available while offroad.")))
      return

    if not self.vehicle_supported:
      gui_app.push_widget(alert_dialog(tr("EPS flashing is only available on Honda and Acura vehicles.")))
      return

    if self.busy:
      gui_app.push_widget(alert_dialog(tr("An EPS operation is already running. Wait for it to finish.")))
      return

    self._reset_state()
    content = (
      f"<h1>{html.escape(tr('EPS Firmware Flashing'))}</h1>"
      f"<p>{html.escape(tr(EPS_FLASH_WARNING))}</p>"
      f"<p>{html.escape(tr('Only Honda and Acura vehicles supported by this EPS tool should continue.'))}</p>"
    )
    dialog = ConfirmDialog(content, tr("I Understand"), tr("Cancel"), rich=True,
                           callback=self._handle_warning)
    gui_app.push_widget(dialog)

  def update(self):
    """Poll manager results and advance the next modal step exactly once."""
    status = self._status(force=True)
    if status.get("running", False):
      return

    result = str(status.get("result", ""))
    if not result or result == self._last_result:
      return

    action = str(status.get("result_action", "")) or self._pending_action or ""
    if action not in ("diag", "dry_run", "flash"):
      return

    success = bool(status.get("success", False))
    self._last_result = result
    self._pending_action = None

    if action == "diag":
      self._show_diag_result(success, result)
    elif action == "dry_run":
      self._show_dry_run_result(success, result)
    elif action == "flash":
      self._show_flash_result(success, result)

  def _handle_warning(self, result: DialogResult):
    if result == DialogResult.CONFIRM:
      self._select_image()

  def _select_image(self):
    images, car_fw = compatible_guided_images()
    self._current_eps_fw = car_fw or ""
    if not images:
      message = tr("No reviewed EPS firmware images were found.")
      if car_fw:
        message = tr("No reviewed firmware matches the detected EPS. UI flashing is blocked.")
      gui_app.push_widget(alert_dialog(message))
      return

    labels = [relative for relative, _ in images]
    dialog = MultiOptionDialog(tr("Select EPS firmware"), labels, current="",
                               callback=lambda result: self._handle_image_selection(result, dialog))
    dialog.select_button.set_enabled(True)
    gui_app.push_widget(dialog)

  def _handle_image_selection(self, result: DialogResult, dialog: MultiOptionDialog):
    if result != DialogResult.CONFIRM:
      return

    images, _ = compatible_guided_images()
    match = next(((label, path) for label, path in images if label == dialog.selection), None)
    if match is None:
      gui_app.push_widget(alert_dialog(tr("Select a reviewed EPS firmware image.")))
      return

    self._selected_image_label, self._selected_image_path = match
    self._select_bus()

  def _select_bus(self):
    options = [tr("CAN bus 1 (recommended)"), tr("CAN bus 0")]
    bus_by_label = {options[0]: "1", options[1]: "0"}
    dialog = MultiOptionDialog(tr("Select EPS CAN bus"), options, current="",
                               callback=lambda result: self._handle_bus_selection(result, dialog, bus_by_label))
    dialog.select_button.set_enabled(True)
    gui_app.push_widget(dialog)

  def _handle_bus_selection(self, result: DialogResult, dialog: MultiOptionDialog, bus_by_label: dict[str, str]):
    if result != DialogResult.CONFIRM:
      return

    self._selected_bus = bus_by_label.get(dialog.selection, "")
    if self._selected_bus not in ("0", "1"):
      gui_app.push_widget(alert_dialog(tr("Select an EPS CAN bus.")))
      return

    self._confirm_preflight()
  def _confirm_preflight(self):
    content = (
      f"<h1>{html.escape(tr('Run EPS Diagnostic'))}</h1>"
      f"<p>{html.escape(tr('Firmware'))}: {html.escape(self._selected_image_label)}</p>"
      f"<p>{html.escape(tr('Current EPS'))}: {html.escape(self._current_eps_fw or tr('Not detected'))}</p>"
      f"<p>{html.escape(tr('CAN bus'))}: {html.escape(self._selected_bus)}</p>"
      f"<p>{html.escape(tr(EPS_PREFLIGHT_CHECKLIST))}</p>"
    )
    dialog = ConfirmDialog(content, tr("Run diagnostic"), tr("Cancel"), rich=True,
                           callback=self._handle_preflight)
    gui_app.push_widget(dialog)

  def _handle_preflight(self, result: DialogResult):
    if result == DialogResult.CONFIRM:
      self._start_action("diag")

  def _confirm_dry_run(self):
    content = (
      f"<h1>{html.escape(tr('Run EPS Dry Run'))}</h1>"
      f"<p>{html.escape(tr(EPS_DRY_RUN_NOTICE))}</p>"
      f"<p>{html.escape(tr('Firmware'))}: {html.escape(self._selected_image_label)}</p>"
      f"<p>{html.escape(tr('CAN bus'))}: {html.escape(self._selected_bus)}</p>"
    )
    dialog = ConfirmDialog(content, tr("Run dry run"), tr("Cancel"), rich=True,
                           callback=lambda r: self._start_action("dry_run") if r == DialogResult.CONFIRM else None)
    gui_app.push_widget(dialog)

  def _confirm_final_write(self):
    content = (
      f"<h1>{html.escape(tr('Final EPS Write Confirmation'))}</h1>"
      f"<p>{html.escape(tr(EPS_FINAL_WARNING))}</p>"
      f"<p>{html.escape(tr('Firmware'))}: {html.escape(self._selected_image_label)}</p>"
      f"<p>{html.escape(tr('CAN bus'))}: {html.escape(self._selected_bus)}</p>"
    )
    dialog = ConfirmDialog(content, tr("WRITE FIRMWARE"), tr("Cancel"), rich=True,
                           callback=lambda r: self._start_action("flash") if r == DialogResult.CONFIRM else None)
    gui_app.push_widget(dialog)

  def _start_action(self, action: str):
    if not ui_state.is_offroad():
      gui_app.push_widget(alert_dialog(tr("EPS flashing is only available while offroad.")))
      return
    if self._status(force=True).get("running", False):
      gui_app.push_widget(alert_dialog(tr("An EPS operation is already running. Wait for it to finish.")))
      return

    self._clear_result_params()
    self._request_id = submit_request(action, self._selected_image_path, self._selected_bus)
    self._pending_action = action

  def _show_diag_result(self, success: bool, result: str):
    if success:
      dialog = ConfirmDialog(_result_html(tr("EPS Diagnostic Result"), result, True),
                             tr("Continue to dry run"), tr("Return"), rich=True,
                             callback=self._handle_diag_success)
    else:
      dialog = ConfirmDialog(_result_html(tr("EPS Diagnostic Result"), result, False),
                             tr("Retry diagnostic"), tr("Return"), rich=True,
                             callback=self._handle_diag_failure)
    self._push_result_dialog(dialog)

  def _handle_diag_success(self, result: DialogResult):
    self._clear_result_params()
    if result == DialogResult.CONFIRM:
      self._confirm_dry_run()

  def _handle_diag_failure(self, result: DialogResult):
    self._clear_result_params()
    if result == DialogResult.CONFIRM:
      self._start_action("diag")

  def _show_dry_run_result(self, success: bool, result: str):
    if success:
      dialog = ConfirmDialog(_result_html(tr("EPS Dry Run Result"), result, True),
                             tr("Continue"), tr("Return"), rich=True,
                             callback=self._handle_dry_run_success)
    else:
      dialog = ConfirmDialog(_result_html(tr("EPS Dry Run Result"), result, False),
                             tr("Retry dry run"), tr("Return"), rich=True,
                             callback=self._handle_dry_run_failure)
    self._push_result_dialog(dialog)

  def _handle_dry_run_success(self, result: DialogResult):
    self._clear_result_params()
    if result == DialogResult.CONFIRM:
      self._confirm_final_write()

  def _handle_dry_run_failure(self, result: DialogResult):
    self._clear_result_params()
    if result == DialogResult.CONFIRM:
      self._start_action("dry_run")

  def _show_flash_result(self, success: bool, result: str):
    dialog = ConfirmDialog(_result_html(tr("EPS Flash Result"), result, success), tr("OK"),
                           cancel_text="", rich=True, callback=lambda _r: self._clear_result_params())
    self._push_result_dialog(dialog)

  def _push_result_dialog(self, dialog: ConfirmDialog):
    self._result_dialog = dialog
    gui_app.push_widget(dialog)

  def _reset_state(self):
    reset_control_state()
    self._status_cache = {}
    self._status_cache_ts = 0.0
    self._last_result = ""

  def _clear_result_params(self):
    update_status(request_id="", action="", running=False, result_action="", success=False, result="")
    self._status_cache = {}
    self._status_cache_ts = 0.0
    self._result_dialog = None
    self._last_result = ""
