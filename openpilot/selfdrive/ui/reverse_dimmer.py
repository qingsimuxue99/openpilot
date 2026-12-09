"""Reverse dim overlay for the big screen.

夜间倒车时 C3 是车内最亮的光源，会映在挡风玻璃和侧窗上，挡住驾驶员看后视镜。
挂入 R 档后整屏压暗，只保留一个低亮度的俯视小车和档位提示；挂出 R 档立即恢复。

只在大屏 (BIG_UI) 生效，小屏 mici 不接入，默认开启且没有开关。
"""
import math

import pyray as rl

from openpilot.cereal import car
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, TextAlignment, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets.label import gui_label

GearShifter = car.CarState.GearShifter

_BASE_W = 536.0
_DIM = rl.Color(0, 0, 0, 214)
_AMBER = rl.Color(201, 150, 63, 255)
_AMBER_SOFT = rl.Color(201, 150, 63, 140)
_CORNER = rl.Color(42, 50, 61, 255)
_TEXT = rl.Color(216, 211, 202, 255)


def _arc(cx: float, cy: float, rx: float, ry: float, start_deg: float, end_deg: float, segments: int = 30):
  points = []
  for index in range(segments + 1):
    angle = math.radians(start_deg + (end_deg - start_deg) * index / segments)
    points.append(rl.Vector2(cx + rx * math.cos(angle), cy + ry * math.sin(angle)))
  return points


def _stroke(points, thick: float, color: rl.Color):
  for start, end in zip(points, points[1:]):
    rl.draw_line_ex(start, end, thick, color)


class ReverseDimOverlay:
  def render(self):
    sm = ui_state.sm
    if not ui_state.started or not sm.alive['carState'] or not sm.valid['carState']:
      return
    if sm['carState'].gearShifter != GearShifter.reverse:
      return

    width, height = gui_app.width, gui_app.height
    scale = width / _BASE_W
    center_x = width / 2.0

    rl.draw_rectangle(0, 0, width, height, _DIM)

    # 四角取景角标
    pad = 19.0 * scale
    arm = 30.0 * scale
    thickness = max(1.0, 1.6 * scale)
    for origin_x, dir_x in ((pad, 1.0), (width - pad, -1.0)):
      for origin_y, dir_y in ((pad, 1.0), (height - pad, -1.0)):
        origin = rl.Vector2(origin_x, origin_y)
        rl.draw_line_ex(origin, rl.Vector2(origin_x + dir_x * arm, origin_y), thickness, _CORNER)
        rl.draw_line_ex(origin, rl.Vector2(origin_x, origin_y + dir_y * arm), thickness, _CORNER)

    # 俯视小车：先填琥珀再盖回遮罩色，得到线框观感
    body_w, body_h = 34.7 * scale, 70.9 * scale
    body_x = center_x - body_w / 2.0
    body_y = 53.6 * scale
    rl.draw_rectangle_rounded(rl.Rectangle(body_x, body_y, body_w, body_h), 0.34, 10, _AMBER)
    inset = max(1.0, 1.9 * scale)
    rl.draw_rectangle_rounded(
      rl.Rectangle(body_x + inset, body_y + inset, body_w - 2 * inset, body_h - 2 * inset), 0.34, 10, _DIM)

    # 前后风挡
    _stroke(_arc(center_x, body_y + 15.0 * scale, body_w * 0.34, 4.2 * scale, 200, 340), max(1.0, 1.6 * scale), _AMBER_SOFT)
    _stroke(_arc(center_x, body_y + body_h - 14.0 * scale, body_w * 0.34, 4.2 * scale, 20, 160),
            max(1.0, 1.6 * scale), _AMBER_SOFT)

    # 四轮
    wheel_w, wheel_h = 5.5 * scale, 15.0 * scale
    for wheel_y in (body_y + 13.0 * scale, body_y + 42.0 * scale):
      rl.draw_rectangle_rounded(rl.Rectangle(body_x - wheel_w * 0.85, wheel_y, wheel_w, wheel_h), 0.5, 6, _AMBER)
      rl.draw_rectangle_rounded(
        rl.Rectangle(body_x + body_w - wheel_w * 0.15, wheel_y, wheel_w, wheel_h), 0.5, 6, _AMBER)

    # 车尾扩散波纹
    arc_y = 132.4 * scale
    wave_thickness = max(1.0, 2.0 * scale)
    for radius_x, radius_y, alpha in ((32.0, 12.5, 115), (44.0, 16.5, 69), (56.0, 20.5, 38)):
      _stroke(_arc(center_x, arc_y, radius_x * scale, radius_y * scale, 16, 164), wave_thickness,
              rl.Color(201, 150, 63, alpha))

    gui_label(rl.Rectangle(0, 196.0 * scale, width, 30.0 * scale), tr("Reversing"),
              max(1, int(21.0 * scale)), _TEXT, font_weight=FontWeight.NORMAL, alignment=TextAlignment.CENTER)
