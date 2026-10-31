"""红绿灯/停止标志自动停车的状态提示。

数据来自 ``longitudinalPlanSP.trafficStop``（由 planner 的
``TrafficStopController.status()`` 填）。显示在车速数字正下方：

  正在为虚拟停止线减速 -> 琥珀色「减速停车 xx m」
  已经停稳            -> 深琥珀「已停稳」

和 SCC 图标一样用 ``AlertFadeAnimator`` 淡入淡出，避免闪烁。
"""
import pyray as rl

from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.sunnypilot.lib.utils import AlertFadeAnimator
from openpilot.system.ui.widgets import Widget

INDICATOR_FONT_SIZE = 40
INDICATOR_PADDING_H = 24
INDICATOR_PADDING_V = 10

# 提示行中心的 y（绝对坐标，与 hud_renderer 里车速的 180 同一坐标系）。
# 实测：车速数字占 122~260，单位「km/h」到 y≈329 才结束，提示盒子高约 80。
# 中心放在 385 时盒顶 345、盒底 425，与单位底部留 15px 间隙，
# 也不碰两侧 y≈184 的盲区雷达图标（横向各在 ±320）。
INDICATOR_ROW_CENTER_Y = 385

BRAKING_COLOR = rl.Color(255, 176, 32, 255)   # 琥珀：正在减速
STOPPED_COLOR = rl.Color(255, 132, 48, 255)   # 深琥珀：已停稳
TEXT_COLOR = rl.Color(0, 0, 0, 255)

# 与 traffic_stop.py 的状态机常量一致
STATE_CRUISE, STATE_STOPPING, STATE_STOPPED = 0, 1, 2


class TrafficStopIndicator(Widget):
  def __init__(self):
    super().__init__()
    self.state = STATE_CRUISE
    self.stop_dist = -1.0
    self._fade = AlertFadeAnimator(gui_app.target_fps)
    self.font = gui_app.font(FontWeight.BOLD)

  def update(self):
    sm = ui_state.sm
    if sm.updated["longitudinalPlanSP"]:
      ts = sm["longitudinalPlanSP"].trafficStop
      self.state = ts.state if ts.enable else STATE_CRUISE
      self.stop_dist = ts.stopDist

    self._fade.update(self.state != STATE_CRUISE)

  def _label(self) -> str:
    if self.state == STATE_STOPPED:
      return "已停稳"
    if self.stop_dist > 0.0:
      return f"减速停车 {self.stop_dist:.0f}m"
    return "减速停车"

  def _render(self, rect: rl.Rectangle) -> None:
    alpha = self._fade.alpha
    if alpha <= 0.01 or self.state == STATE_CRUISE:
      return

    label = self._label()
    sz = measure_text_cached(self.font, label, INDICATOR_FONT_SIZE)
    box_width = int(sz.x + INDICATOR_PADDING_H * 2)
    box_height = int(sz.y + INDICATOR_PADDING_V * 2)

    box_x = rect.x + (rect.width - box_width) / 2
    box_y = INDICATOR_ROW_CENTER_Y - box_height / 2

    color = BRAKING_COLOR if self.state == STATE_STOPPING else STOPPED_COLOR
    box_color = rl.Color(color.r, color.g, color.b, int(alpha * 255))
    text_color = rl.Color(TEXT_COLOR.r, TEXT_COLOR.g, TEXT_COLOR.b, int(alpha * 255))

    rl.draw_rectangle_rounded(rl.Rectangle(box_x, box_y, box_width, box_height), 0.3, 12, box_color)
    rl.draw_text_ex(self.font, label,
                    rl.Vector2(box_x + (box_width - sz.x) / 2, box_y + (box_height - sz.y) / 2),
                    INDICATOR_FONT_SIZE, 0, text_color)
