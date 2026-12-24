"""存储与内存信息面板（/data 与 RAM 已用/剩余实时读数）。"""
import os
import time
import pyray as rl

from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.sunnypilot.lib.styles import style
from openpilot.system.ui.sunnypilot.widgets.list_view import ListItemSP
from openpilot.system.ui.sunnypilot.lib.utils import NoElideButtonAction
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.scroller_tici import Scroller


def _disk_gb(path: str) -> tuple[float, float, float]:
  st = os.statvfs(path)
  total = st.f_blocks * st.f_frsize / (1024 ** 3)
  free = st.f_bavail * st.f_frsize / (1024 ** 3)
  used = total - (st.f_bfree * st.f_frsize / (1024 ** 3))
  return total, used, free


def _mem_gb() -> tuple[float, float, float]:
  info = {}
  try:
    with open('/proc/meminfo', encoding='utf-8') as f:
      for line in f:
        k, _, v = line.partition(':')
        info[k] = int(v.strip().split()[0]) / (1024 ** 2)
  except OSError:
    return 0.0, 0.0, 0.0
  total = info.get('MemTotal', 0.0)
  avail = info.get('MemAvailable', info.get('MemFree', 0.0))
  return total, max(0.0, total - avail), avail


class StorageLayout(Widget):
  def __init__(self):
    super().__init__()
    self._last = 0.0
    self.items = [
      ListItemSP(title=tr('Storage Total'), action_item=NoElideButtonAction('')),
      ListItemSP(title=tr('Storage Used'), action_item=NoElideButtonAction('')),
      ListItemSP(title=tr('Storage Free'), action_item=NoElideButtonAction('')),
      ListItemSP(title=tr('Memory Total'), action_item=NoElideButtonAction('')),
      ListItemSP(title=tr('Memory Used'), action_item=NoElideButtonAction('')),
      ListItemSP(title=tr('Memory Available'), action_item=NoElideButtonAction('')),
    ]
    self._scroller = Scroller(self.items, line_separator=True, spacing=0)
    self._refresh()

  def _refresh(self):
    dt, du, df = _disk_gb('/data')
    mt, mu, ma = _mem_gb()
    vals = [dt, du, df, mt, mu, ma]
    for item, v in zip(self.items, vals):
      item.action_item.set_value(f'{v:.2f} GB')

  def _update_state(self):
    now = time.monotonic()
    if now - self._last > 2.0:
      self._last = now
      self._refresh()

  def _render(self, rect: rl.Rectangle):
    self._scroller.render(rect)

  def show_event(self):
    self._scroller.show_event()
    self._last = 0.0
