"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import datetime
import subprocess
from pathlib import Path

from openpilot.selfdrive.ui.layouts.settings.software import SoftwareLayout
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.widgets import DialogResult
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog

from openpilot.system.ui.widgets.list_view import text_item
from openpilot.system.ui.sunnypilot.widgets.list_view import toggle_item_sp
from openpilot.system.ui.sunnypilot.widgets.tree_dialog import TreeOptionDialog, TreeNode, TreeFolder


DESCRIPTIONS = {
  'disable_updates_offroad': tr_noop(
    "When enabled, automatic software updates will be off.<br><b>This requires a reboot to take effect.</b>"
  ),
  'disable_updates_onroad': tr_noop(
    "Please enable \"Always Offroad\" mode or turn off the vehicle to adjust these toggles."
  )
}


ALLOWED_BRANCHES = ("3xl", "c3xl-dev")


def _git_output(repo: Path, *args: str) -> str:
  try:
    return subprocess.check_output(
      ["git", *args], cwd=str(repo), stderr=subprocess.DEVNULL, timeout=3
    ).decode("utf-8", "replace").strip()
  except Exception:
    return ""


def _current_version_info() -> tuple[str, str]:
  """直接从当前分支 git 与 version.h 读取版本描述与提交日期，不依赖 updated 后台。"""
  repo = Path(__file__).resolve().parents[6]
  version = ""
  try:
    version = (repo / "openpilot" / "sunnypilot" / "common" / "version.h").read_text().split('"')[1]
  except Exception:
    pass
  branch = _git_output(repo, "rev-parse", "--abbrev-ref", "HEAD")
  commit = _git_output(repo, "rev-parse", "--short", "HEAD")
  ts = _git_output(repo, "show", "-s", "--format=%ct", "HEAD")
  date = datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d") if ts.isdigit() else ""
  desc = " / ".join(x for x in (version, branch, commit) if x)
  return desc, date


class SoftwareLayoutSP(SoftwareLayout):
  def __init__(self):
    super().__init__()
    self._version_desc: str | None = None
    self._update_date: str = ""
    self._date_item = text_item(lambda: tr("Update Date"), "")
    self._scroller._items.insert(1, self._date_item)
    self._date_item.set_touch_valid_callback(self._scroller.scroll_panel.is_touch_valid)

    self.disable_updates_toggle = toggle_item_sp(
      lambda: tr("Disable Updates"),
      description="",
      initial_state=ui_state.params.get_bool("DisableUpdates"),
      callback=self._on_disable_updates_toggled,
    )
    self._scroller.add_widget(self._branch_btn)
    self._scroller.add_widget(self.disable_updates_toggle)

  def _ensure_version_info(self) -> tuple[str, str]:
    if self._version_desc is None:
      self._version_desc, self._update_date = _current_version_info()
      if self._version_desc:
        full_desc = f"{self._version_desc} / {self._update_date}" if self._update_date else self._version_desc
        if ui_state.params.get("UpdaterCurrentDescription") != full_desc:
          ui_state.params.put("UpdaterCurrentDescription", full_desc, block=True)
    return self._version_desc or "", self._update_date

  def _handle_reboot(self, result):
    # 稍等：不做任何操作，参数已写入，等待下次自行重启生效
    if result == DialogResult.CONFIRM:
      ui_state.params.put_bool("DoReboot", True)

  def _on_disable_updates_toggled(self, enabled):
    ui_state.params.put_bool("DisableUpdates", enabled)
    if not enabled:
      return
    dialog = ConfirmDialog(tr("Disable updates enabled. Reboot now to apply?"), tr("Confirm"),
                           cancel_text=tr("Later"), callback=self._handle_reboot)
    gui_app.push_widget(dialog)

  def _on_select_branch(self):
    branches = list(ALLOWED_BRANCHES)
    current_target = ui_state.params.get("UpdaterTargetBranch") or ""
    if current_target not in branches:
      current_target = ""

    top_level_nodes = [TreeNode(branch, {'display_name': branch}) for branch in branches]
    folders = [TreeFolder("", top_level_nodes)]

    def _on_branch_selected(result):
      if result == DialogResult.CONFIRM and self._branch_dialog is not None:
        selection = self._branch_dialog.selection_ref
        if selection:
          ui_state.params.put("UpdaterTargetBranch", selection)
          self._branch_btn.action_item.set_value(selection)
          subprocess.run(["pkill", "-SIGUSR1", "-f", "openpilot.system.updated.updated"], check=False)
      self._branch_dialog = None

    self._branch_dialog = TreeOptionDialog(tr("Select a branch"), folders, current_target, "",
                                           on_exit=_on_branch_selected)

    gui_app.push_widget(self._branch_dialog)

  def _update_state(self):
    super()._update_state()
    version_desc, update_date = self._ensure_version_info()
    self._version_item.action_item.set_text(version_desc or ui_state.params.get("UpdaterCurrentDescription") or "")
    self._date_item.action_item.set_text(update_date)
    self._branch_btn.set_visible(False)
    self.disable_updates_toggle.action_item.set_enabled(ui_state.is_offroad())
    self.disable_updates_toggle.set_visible(True)

    disable_updates_desc = tr(DESCRIPTIONS["disable_updates_offroad"] if ui_state.is_offroad() else DESCRIPTIONS["disable_updates_onroad"])
    self.disable_updates_toggle.set_description(disable_updates_desc)
