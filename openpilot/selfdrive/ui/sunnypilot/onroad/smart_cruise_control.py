"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import pyray as rl

from openpilot.selfdrive.ui.onroad.hud_renderer import COLORS
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.sunnypilot.lib.utils import AlertFadeAnimator
from openpilot.system.ui.widgets import Widget

SCC_ICON_FONT_SIZE = 36
SCC_ICON_PADDING_V = 5
SCC_ICON_WIDTH = 160
SCC_ICON_GAP = 12

# 图标行中心的 y（绝对坐标，和 hud_renderer 里车速用的 180 同一个坐标系）。
# 车速数字（字号 176、中心 180）实测占 122~260，盒子高约 64，
# 中心放在 82 时盒底 114，正好压在数字上方，留 8px 间隙。
SCC_ICON_ROW_CENTER_Y = 82


class SmartCruiseControlRenderer(Widget):
  def __init__(self):
    super().__init__()
    self.vision_enabled = False
    self.vision_active = False
    self.map_enabled = False
    self.map_active = False
    self.long_override = False

    self._vision_fade = AlertFadeAnimator(gui_app.target_fps)
    self._map_fade = AlertFadeAnimator(gui_app.target_fps)

    self.font = gui_app.font(FontWeight.BOLD)

  def update(self):
    sm = ui_state.sm
    if sm.updated["longitudinalPlanSP"]:
      lp_sp = sm["longitudinalPlanSP"]
      vision = lp_sp.smartCruiseControl.vision
      map_ = lp_sp.smartCruiseControl.map

      self.vision_enabled = vision.enabled
      self.vision_active = vision.active
      self.map_enabled = map_.enabled
      self.map_active = map_.active

    if sm.updated["carControl"]:
      self.long_override = sm["carControl"].cruiseControl.override

    self._vision_fade.update(self.vision_active)
    self._map_fade.update(self.map_active)

  def _draw_icon(self, box_x, box_y, box_width, box_height, name, alpha=1.0):
    if alpha <= 0.01:
      return

    sz = measure_text_cached(self.font, name, SCC_ICON_FONT_SIZE)

    if self.long_override:
      color = COLORS.OVERRIDE
      box_color = rl.Color(color.r, color.g, color.b, int(alpha * 255))
    else:
      box_color = rl.Color(0, 255, 0, int(alpha * 255))

    text_color = rl.Color(0, 0, 0, int(alpha * 255))

    # Draw rounded background box
    rl.draw_rectangle_rounded(rl.Rectangle(box_x, box_y, box_width, box_height), 0.2, 10, box_color)

    # Draw text centered in the box (black color for contrast against bright green/grey)
    text_pos_x = box_x + (box_width - sz.x) / 2
    text_pos_y = box_y + (box_height - sz.y) / 2

    rl.draw_text_ex(self.font, name, rl.Vector2(text_pos_x, text_pos_y), SCC_ICON_FONT_SIZE, 0, text_color)

  def _render(self, rect: rl.Rectangle):
    """SCC-V / SCC-M 图标：放在车速显示上方，始终单行居中。

    只显示一个时它自己居中，两个都在时并排在同一行并整体居中。
    以前是竖排在车速左侧（x 偏移 -260），会盖住 AmapNavi 的盲区雷达图标。
    """
    items = []
    if self.vision_enabled:
      items.append(("SCC-V", self._vision_fade.alpha if self.vision_active else 1.0))
    if self.map_enabled:
      items.append(("SCC-M", self._map_fade.alpha if self.map_active else 1.0))

    if not items:
      return

    total_width = SCC_ICON_WIDTH * len(items) + SCC_ICON_GAP * (len(items) - 1)
    box_x = rect.x + (rect.width - total_width) / 2

    for name, alpha in items:
      box_height = int(measure_text_cached(self.font, name, SCC_ICON_FONT_SIZE).y + SCC_ICON_PADDING_V * 2)
      box_y = SCC_ICON_ROW_CENTER_Y - box_height / 2
      self._draw_icon(box_x, box_y, SCC_ICON_WIDTH, box_height, name, alpha)
      box_x += SCC_ICON_WIDTH + SCC_ICON_GAP
