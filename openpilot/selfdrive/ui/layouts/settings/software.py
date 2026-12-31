import os
import time
import datetime
from collections.abc import Callable

import pyray as rl

from openpilot.common.time_helpers import system_time_valid
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app, FontWeight, MousePos
from openpilot.system.ui.lib.multilang import tr, trn
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget, DialogResult
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
from openpilot.system.ui.widgets.list_view import (ITEM_PADDING, ITEM_TEXT_FONT_SIZE, ITEM_TEXT_VALUE_COLOR,
                                                   ListItem, TextAction, ItemAction, button_item, toggle_item)
from openpilot.system.ui.widgets.option_dialog import MultiOptionDialog
from openpilot.system.ui.widgets.scroller_tici import Scroller

# TODO: remove this. updater fails to respond on startup if time is not correct
UPDATED_TIMEOUT = 10  # seconds to wait for updated to respond

# 快速启动：预编译标记文件。launch_chffrplus.sh 见标即跳过一次开机编译（[ ! -f $DIR/prebuilt ]）
PREBUILT_MARKER = "/data/openpilot/prebuilt"
# 禁止更新：updated 进程总闸参数（等价命令 echo -en "1" > /data/params/d/DisableUpdates）
DISABLE_UPDATES_PARAM = "/data/params/d/DisableUpdates"


_RAINBOW_CFG_DIR = "/data/carrot_state"
_STEP_BTN_W = 80
_STEP_BTN_H = 100
_VALUE_FONT = 50


def _read_rainbow_cfg(name: str, default: int, lo: int, hi: int) -> int:
  try:
    with open(os.path.join(_RAINBOW_CFG_DIR, name), "rb") as f:
      return int(max(lo, min(hi, int(f.read().strip() or default))))
  except (OSError, ValueError):
    return default


def _write_rainbow_cfg(name: str, value: int) -> None:
  try:
    os.makedirs(_RAINBOW_CFG_DIR, exist_ok=True)
    with open(os.path.join(_RAINBOW_CFG_DIR, name), "wb") as f:
      f.write(str(int(value)).encode())
  except OSError:
    pass


class _RainbowStepper(ItemAction):
  """彩虹设置专用的「- 数字 +」步进器。"""

  def __init__(self, source: str, key: str, default: int, lo: int, hi: int, step: int,
               unit: str = "", scale: float = 1.0, digits: int = 0, width: int = 300,
               labels: dict | None = None):
    super().__init__(width=width)
    self._font = gui_app.font(FontWeight.MEDIUM)
    self._source = source
    self._key = key
    self._default = default
    self._lo = lo
    self._hi = hi
    self._step = step
    self._unit = unit
    self._scale = scale
    self._digits = digits
    self._labels = labels

  def _read_value(self) -> int:
    try:
      if self._source == "mode":
        value = int(ui_state.params.get_int(self._key) or 1)
      elif self._source == "file":
        value = _read_rainbow_cfg(self._key, self._default, self._lo, self._hi)
      else:
        value = int(ui_state.params.get_int(self._key))
    except Exception:
      value = self._default
    return max(self._lo, min(self._hi, int(value)))

  def _write_value(self, value: int) -> None:
    value = max(self._lo, min(self._hi, int(value)))
    try:
      if self._source == "mode":
        ui_state.params.put(self._key, value)
      elif self._source == "file":
        _write_rainbow_cfg(self._key, value)
      else:
        ui_state.params.put(self._key, value)
    except Exception:
      pass

  def _btn_rects(self):
    y = self._rect.y + (self._rect.height - _STEP_BTN_H) / 2
    minus = rl.Rectangle(self._rect.x, y, _STEP_BTN_W, _STEP_BTN_H)
    plus = rl.Rectangle(self._rect.x + self._rect.width - _STEP_BTN_W, y, _STEP_BTN_W, _STEP_BTN_H)
    return minus, plus

  def _display(self, value: int) -> str:
    if self._labels is not None:
      return self._labels.get(value, f"{value}")
    if self._source == "mode":
      return {1: "1 原版", 2: "2 彩虹路径", 3: "3 SP路径"}.get(value, "1 原版")
    return f"{value * self._scale:.{self._digits}f}{self._unit}"

  def _render(self, rect):
    minus_rect, plus_rect = self._btn_rects()
    value = self._read_value()
    mouse = rl.get_mouse_position()
    for btn_rect, label, enabled in (
      (minus_rect, "-", value > self._lo),
      (plus_rect, "+", value < self._hi),
    ):
      hovered = enabled and rl.check_collision_point_rec(mouse, btn_rect)
      bg = (rl.Color(74, 74, 74, 255) if hovered else rl.Color(57, 57, 57, 255)) if enabled else rl.Color(57, 57, 57, 150)
      rl.draw_rectangle_rounded(btn_rect, 0.9, 20, bg)
      size = measure_text_cached(self._font, label, _VALUE_FONT)
      rl.draw_text_ex(self._font, label, rl.Vector2(btn_rect.x + (btn_rect.width - size.x) / 2,
                                                   btn_rect.y + (btn_rect.height - size.y) / 2),
                      _VALUE_FONT, 0, rl.WHITE if enabled else rl.Color(150, 150, 150, 255))
    text = self._display(value)
    size = measure_text_cached(self._font, text, _VALUE_FONT)
    rl.draw_text_ex(self._font, text, rl.Vector2(minus_rect.x + _STEP_BTN_W + 8,
                                                rect.y + (rect.height - size.y) / 2),
                    _VALUE_FONT, 0, ITEM_TEXT_VALUE_COLOR)
    return False

  def _handle_mouse_release(self, mouse_pos):
    if not self.enabled:
      return
    minus_rect, plus_rect = self._btn_rects()
    value = self._read_value()
    if rl.check_collision_point_rec(mouse_pos, minus_rect):
      self._write_value(max(self._lo, value - self._step))
    elif rl.check_collision_point_rec(mouse_pos, plus_rect):
      self._write_value(min(self._hi, value + self._step))


def quick_start_enabled() -> bool:
  """预编译标记是否存在（存在 = 开机跳过编译）"""
  return os.path.exists(PREBUILT_MARKER)


def disable_updates_enabled() -> bool:
  """DisableUpdates 参数是否为 1"""
  try:
    with open(DISABLE_UPDATES_PARAM, "rb") as f:
      return f.read().strip() == b"1"
  except OSError:
    return False

# Mapping updater internal states to translated display strings
STATE_TO_DISPLAY_TEXT = {
  "checking...": tr("checking..."),
  "downloading...": tr("downloading..."),
  "finalizing update...": tr("finalizing update..."),
}


def time_ago(date: datetime.datetime | None) -> str:
  if not date:
    return tr("never")

  if not system_time_valid():
    return date.strftime("%a %b %d %Y")

  now = datetime.datetime.now(datetime.UTC)
  if date.tzinfo is None:
    date = date.replace(tzinfo=datetime.UTC)

  diff_seconds = int((now - date).total_seconds())
  if diff_seconds < 60:
    return tr("now")
  if diff_seconds < 3600:
    m = diff_seconds // 60
    return trn("{} minute ago", "{} minutes ago", m).format(m)
  if diff_seconds < 86400:
    h = diff_seconds // 3600
    return trn("{} hour ago", "{} hours ago", h).format(h)
  if diff_seconds < 604800:
    d = diff_seconds // 86400
    return trn("{} day ago", "{} days ago", d).format(d)
  return date.strftime("%a %b %d %Y")


class VersionTapItem(ListItem):
  """「当前版本」行：连点标题 6 次才显示卸载按钮（防止误卸载）"""

  TAPS_TO_REVEAL = 6

  def __init__(self, *args, on_reveal: Callable[[], None] | None = None, **kwargs):
    super().__init__(*args, **kwargs)
    self._tap_count = 0
    self._on_reveal = on_reveal

  def reset_taps(self) -> None:
    """连点计数清零（切换出软件菜单时调用，下次进入需重新连点）"""
    self._tap_count = 0

  def _handle_mouse_release(self, mouse_pos: MousePos) -> None:
    if not self.is_visible:
      return

    # 右侧控件区（版本值文本）不计数
    if self.action_item:
      action_rect = self.get_right_item_rect(self._rect)
      if rl.check_collision_point_rec(mouse_pos, action_rect):
        return

    # 仅「当前版本」标题区域内的点击计入连点
    title_width = measure_text_cached(self._font, self.title, ITEM_TEXT_FONT_SIZE).x
    title_rect = rl.Rectangle(self._rect.x + ITEM_PADDING, self._rect.y, title_width, self._rect.height)
    if rl.check_collision_point_rec(mouse_pos, title_rect):
      self._tap_count += 1
      if self._tap_count >= self.TAPS_TO_REVEAL:
        self._tap_count = 0
        if self._on_reveal is not None:
          self._on_reveal()
      return

    # 标题以外区域：维持原有行为（展开/收起版本说明）
    self._set_description_visible(not self.description_visible)


class SoftwareLayout(Widget):
  def __init__(self):
    super().__init__()

    self._onroad_label = ListItem(lambda: tr("Updates are only downloaded while the car is off."))

    # 卸载按钮默认隐藏：连点「当前版本」标题 6 次才显示（防止误卸载）
    self._uninstall_btn = button_item(lambda: tr("Uninstall"), lambda: tr("UNINSTALL"), callback=self._on_uninstall)
    self._uninstall_btn.set_visible(False)

    # 「当前版本」行：标题连点 6 次才显示卸载按钮
    self._version_item = VersionTapItem(
      title=lambda: tr("Current Version"),
      action_item=TextAction(ui_state.params.get("UpdaterCurrentDescription") or "", color=ITEM_TEXT_VALUE_COLOR),
      on_reveal=self._reveal_uninstall,
    )

    # 快速启动 / 禁止更新：显示状态分别取自预编译标记文件与 DisableUpdates 参数文件
    self._quick_start_toggle = toggle_item(
      "快速启动",
      "开启后创建预编译标记，开机跳过编译立即启动，并立即重启生效；关闭后删除标记，恢复开机编译。",
      initial_state=quick_start_enabled(),
      callback=self._on_quick_start_toggle,
    )
    self._disable_updates_toggle = toggle_item(
      "禁止更新",
      "开启后设备不再自动更新（写入 DisableUpdates 参数），重启后生效。",
      initial_state=disable_updates_enabled(),
      callback=self._on_disable_updates_toggle,
    )

    self._download_btn = button_item(lambda: tr("Download"), lambda: tr("CHECK"), callback=self._on_download_update)

    # Install button is initially hidden
    self._install_btn = button_item(lambda: tr("Install Update"), lambda: tr("INSTALL"), callback=self._on_install_update)
    self._install_btn.set_visible(False)

    # Track waiting-for-updater transition to avoid brief re-enable while still idle
    self._waiting_for_updater = False
    self._waiting_start_ts: float = 0.0

    # Branch switcher
    self._branch_btn = button_item(lambda: tr("Target Branch"), lambda: tr("SELECT"), callback=self._on_select_branch)
    self._branch_btn.set_visible(not ui_state.params.get_bool("IsTestedBranch"))
    self._branch_btn.action_item.set_value(ui_state.params.get("UpdaterTargetBranch") or "")
    self._branch_dialog: MultiOptionDialog | None = None

    # ---- 仪表界面（目标分支下方、彩虹路径上方）------------------------
    # 文件参数 /data/carrot_state/instrument_mode：1 = 经典，2 = 现代。
    # 不改 params_keys.h（需重编译 Cython 扩展），与点云开关、彩虹亮度同一范式。
    self._instrument_item = ListItem(
      title="仪表界面",
      description="点 − / + 切换左下角仪表栏：1 = 经典仪表；2 = 现代仪表。切换立即生效，无需重启。",
      action_item=_RainbowStepper("file", "instrument_mode", 1, 1, 2, 1,
                                  labels={1: "1 经典仪表", 2: "2 现代仪表"}, width=420),
    )
    self._instrument_item.set_visible(True)

    # ---- 彩虹路径（目标分支下方）------------------------------------
    self._rb_mode_item = ListItem(
      title="彩虹路径",
      description="点 − / + 切换：1 = 原版路径与轮胎轨迹；2 = 彩虹路径（赤橙黄绿青蓝紫顺次流转，两侧边缘带柔和呼吸灯）；"
                  "3 = SP路径（按加减速变色渐变：加速绿、减速红、随距离淡出；横向激活时路径宽度平滑过渡，无彩虹）。",
      action_item=_RainbowStepper("mode", "CarrotRainbowEnabled", 1, 1, 3, 1, width=420),
    )
    self._rb_speed_item = ListItem(
      title="彩虹流动速度",
      description="点 − / + 调节色带流动速度。默认 28，范围 10~60，步进 1。"
                  "数值越大流动越快：10 约 76 秒转一圈，28 约 15 秒，60 约 4 秒。",
      action_item=_RainbowStepper("param", "CarrotRainbowSpeed", 28, 10, 60, 1),
    )
    self._rb_bright_item = ListItem(
      title="彩虹亮度",
      description="点 − / + 调节亮度真实值（不透明度 0~255）。默认 255，步进 1；数值越小色带越淡。",
      action_item=_RainbowStepper("file", "rainbow_bright", 255, 1, 255, 1),
    )
    self._rb_width_item = ListItem(
      title="彩虹路径的宽度",
      description="点 − / + 调节彩虹路径的真实宽度（厘米）。默认 100cm，范围 50~200cm，步进 1cm。",
      action_item=_RainbowStepper("file", "rainbow_width", 100, 50, 200, 1, unit="cm"),
    )
    self._rb_breath_item = ListItem(
      title="边缘呼吸周期",
      description="点 − / + 调节边缘呼吸灯明暗一次的时间。默认 2.4 秒，范围 1.2~4.0 秒，步进 0.2 秒。",
      action_item=_RainbowStepper("param", "CarrotRainbowBreath", 24, 12, 40, 2,
                                  unit="s", scale=0.1, digits=1),
    )
    self._rb_path_width_item = ListItem(
      title="原版路径的宽度",
      description="点 − / + 调节原版（非彩虹）路径的宽度（厘米）：1~8 动画、9~12 复杂、13~15 特殊模式都生效。"
                  "默认 100cm，范围 50~200cm，步进 1cm。彩虹模式不受此项影响，请用上面的「彩虹路径的宽度」。",
      action_item=_RainbowStepper("file", "path_width", 100, 50, 200, 1, unit="cm"),
    )

    # ---- 萝卜 UI 自定义参数：在「软件」菜单内分类放置 -------------------
    # 这 6 个参数已写入 params_keys.h 白名单（params_pyx.so 已重编）并落盘，
    # 此处仅在「软件」面板提供可视化调节控件，使它们从「萝卜」面板移出。
    # 说明：原先放在这里的三个颜色参数（盲区监控护栏颜色 / 雷达前车框颜色 /
    # 视觉前车框颜色）已移至「萝卜 → 显示 → 路径显示」，避免与萝卜菜单重复，
    # 此处不再定义任何颜色控件，也不再需要 ParamStore/StepperAction。
    # 停车状态三参数同样已移到「萝卜 → 显示 → 路径显示」。

    self._scroller = Scroller([
      self._onroad_label,
      self._version_item,
      self._quick_start_toggle,
      self._disable_updates_toggle,
      self._download_btn,
      self._install_btn,
      self._branch_btn,
      self._instrument_item,
      self._rb_mode_item,
      self._rb_speed_item,
      self._rb_bright_item,
      self._rb_width_item,
      self._rb_breath_item,
      self._rb_path_width_item,
      self._uninstall_btn,
    ], line_separator=True, spacing=0)

  def show_event(self):
    super().show_event()
    self._scroller.show_event()

  def hide_event(self):
    super().hide_event()
    self._scroller.hide_event()
    # 切换出软件菜单（或关闭设置）：卸载按钮恢复默认隐藏，连点计数清零
    self._uninstall_btn.set_visible(False)
    self._version_item.reset_taps()

  @staticmethod
  def _make_cycle_item(title: str, key: str, options: list, desc: str) -> ListItem:
    """单按钮循环切换档位。

    用官方 button_item（ButtonAction._render 有 return pressed，点击可靠）。
    """
    def _idx() -> int:
      try:
        cur = ui_state.params.get_int(key)
      except Exception:
        cur = None
      if cur is None:
        return 0
      best, bd = 0, None
      for i, v in enumerate(options):
        d = abs(int(v) - int(cur))
        if bd is None or d < bd:
          best, bd = i, d
      return best

    def _next() -> None:
      i = (_idx() + 1) % len(options)
      ui_state.params.put(key, int(options[i]))

    return button_item(
      title=lambda: "%s（%s）" % (title, options[_idx()]),
      button_text="切换",
      description=desc,
      callback=_next,
    )

  def _render(self, rect):
    self._scroller.render(rect)

  def _update_state(self):
    # Show/hide onroad warning
    self._onroad_label.set_visible(ui_state.is_onroad())

    # 同步两个开关的显示状态（标记/参数文件可能被外部改动）
    self._quick_start_toggle.action_item.set_state(quick_start_enabled())
    self._disable_updates_toggle.action_item.set_state(disable_updates_enabled())

    # Update current version and release notes
    current_desc = ui_state.params.get("UpdaterCurrentDescription") or ""
    current_release_notes = (ui_state.params.get("UpdaterCurrentReleaseNotes") or b"").decode("utf-8", "replace")
    self._version_item.action_item.set_text(current_desc)
    self._version_item.set_description(current_release_notes)

    # Update download button visibility and state
    self._download_btn.set_visible(ui_state.is_offroad())

    updater_state = ui_state.params.get("UpdaterState") or "idle"
    failed_count = ui_state.params.get("UpdateFailedCount") or 0
    fetch_available = ui_state.params.get_bool("UpdaterFetchAvailable")
    update_available = ui_state.params.get_bool("UpdateAvailable")

    if updater_state != "idle":
      # Updater responded
      self._waiting_for_updater = False
      self._download_btn.action_item.set_enabled(False)
      # Use the mapping, with a fallback to the original state string
      display_text = STATE_TO_DISPLAY_TEXT.get(updater_state, updater_state)
      self._download_btn.action_item.set_value(display_text)
    else:
      if failed_count > 0:
        self._download_btn.action_item.set_value(tr("failed to check for update"))
        self._download_btn.action_item.set_text(tr("CHECK"))
      elif fetch_available:
        self._download_btn.action_item.set_value(tr("update available"))
        self._download_btn.action_item.set_text(tr("DOWNLOAD"))
      else:
        last_update = ui_state.params.get("LastUpdateTime")
        if last_update:
          formatted = time_ago(last_update)
          self._download_btn.action_item.set_value(tr("up to date, last checked {}").format(formatted))
        else:
          self._download_btn.action_item.set_value(tr("up to date, last checked never"))
        self._download_btn.action_item.set_text(tr("CHECK"))

      # If we've been waiting too long without a state change, reset state
      if self._waiting_for_updater and (time.monotonic() - self._waiting_start_ts > UPDATED_TIMEOUT):
        self._waiting_for_updater = False

      # Only enable if we're not waiting for updater to flip out of idle
      self._download_btn.action_item.set_enabled(not self._waiting_for_updater)

    # Update target branch button value
    current_branch = ui_state.params.get("UpdaterTargetBranch") or ""
    self._branch_btn.action_item.set_value(current_branch)

    # Update install button
    self._install_btn.set_visible(ui_state.is_offroad() and update_available)
    if update_available:
      new_desc = ui_state.params.get("UpdaterNewDescription") or ""
      new_release_notes = (ui_state.params.get("UpdaterNewReleaseNotes") or b"").decode("utf-8", "replace")
      self._install_btn.action_item.set_text(tr("INSTALL"))
      self._install_btn.action_item.set_value(new_desc)
      self._install_btn.set_description(new_release_notes)
      # Enable install button for testing (like Qt showEvent)
      self._install_btn.action_item.set_enabled(True)
    else:
      self._install_btn.set_visible(False)

  def _on_download_update(self):
    # Check if we should start checking or start downloading
    self._download_btn.action_item.set_enabled(False)
    if self._download_btn.action_item.text == tr("CHECK"):
      # Start checking for updates
      self._waiting_for_updater = True
      self._waiting_start_ts = time.monotonic()
      os.system("pkill -SIGUSR1 -f system.updated.updated")
    else:
      # Start downloading
      self._waiting_for_updater = True
      self._waiting_start_ts = time.monotonic()
      os.system("pkill -SIGHUP -f system.updated.updated")

  def _reveal_uninstall(self):
    # 连点「当前版本」标题达标：显示卸载按钮
    self._uninstall_btn.set_visible(True)

  def _on_quick_start_toggle(self, state: bool):
    if state:
      # 创建预编译标记：launch_chffrplus.sh 见到它且无需强制重建时跳过 build.py
      try:
        with open(PREBUILT_MARKER, "wb") as f:
          f.write(b"")
      except OSError:
        pass
      # 行车中不立即重启（避免行驶中失控风险）：标记已生效，下次开机即跳过编译
      if not ui_state.is_onroad():
        os.system("sudo -n reboot")
    else:
      # 删除标记，恢复开机编译
      try:
        os.remove(PREBUILT_MARKER)
      except OSError:
        pass

  def _on_disable_updates_toggle(self, state: bool):
    # 与 echo -en "1" > /data/params/d/DisableUpdates 等价（关闭时写 "0"），重启后生效
    try:
      with open(DISABLE_UPDATES_PARAM, "wb") as f:
        f.write(b"1" if state else b"0")
    except OSError:
      pass

  def _on_uninstall(self):
    def handle_uninstall_confirmation(result: DialogResult):
      if result == DialogResult.CONFIRM:
        ui_state.params.put_bool("DoUninstall", True)

    dialog = ConfirmDialog(tr("Are you sure you want to uninstall?"), tr("Uninstall"), callback=handle_uninstall_confirmation)
    gui_app.push_widget(dialog)

  def _on_install_update(self):
    # Trigger reboot to install update
    self._install_btn.action_item.set_enabled(False)
    ui_state.params.put_bool("DoReboot", True)

  def _on_select_branch(self):
    # Get available branches and order
    current_git_branch = ui_state.params.get("GitBranch") or ""
    branches_str = ui_state.params.get("UpdaterAvailableBranches") or ""
    branches = [b for b in branches_str.split(",") if b]

    for b in [current_git_branch, "devel-staging", "devel", "nightly", "nightly-dev", "master"]:
      if b in branches:
        branches.remove(b)
        branches.insert(0, b)

    current_target = ui_state.params.get("UpdaterTargetBranch") or ""

    def handle_selection(result: DialogResult):
      # Confirmed selection
      if result == DialogResult.CONFIRM and self._branch_dialog is not None and self._branch_dialog.selection:
        selection = self._branch_dialog.selection
        ui_state.params.put("UpdaterTargetBranch", selection)
        self._branch_btn.action_item.set_value(selection)
        os.system("pkill -SIGUSR1 -f system.updated.updated")
      self._branch_dialog = None

    self._branch_dialog = MultiOptionDialog(tr("Select a branch"), branches, current_target, callback=handle_selection)
    gui_app.push_widget(self._branch_dialog)
