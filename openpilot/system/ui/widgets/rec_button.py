"""
录屏开关按钮 —— 复刻旧版 CP v9 的 ScreenRecoder 外观

=================== 旧版原始定义（逐行核对）===================
来源：cp-8.1/data/openpilot/selfdrive/ui/qt/screenrecorder/screenrecorder.cc

    const int size = 190;
    setFixedSize(size, size);                       // 控件 190x190

    QRect r = QRect(0, 0, width(), height());       // (0,0,190,190)
    r -= QMargins(5, 5, 5, 5);                      // (5,5,180,180)
    p.setPen(QPen(QColor::fromRgbF(1,1,1,0.4), 10, ...));
    p.setBrush(QBrush(QColor::fromRgbF(0,0,0,0)));
    //p.drawEllipse(r);        ← 白色圆环被注释掉，不画

    r -= QMargins(40, 40, 40, 40);                  // (45,45,100,100)
    p.setPen(Qt::NoPen);
    QColor bg = recording ? recording_color : QColor::fromRgbF(0, 0, 0, 0.3);
    p.setBrush(QBrush(bg));
    p.drawEllipse(r);                               // ← 唯一可见元素：实心圆 100px

    void applyColor() {                             // 闪烁节奏
      if (frame % (UI_FREQ/2) == 0) {
        if (frame % UI_FREQ < (UI_FREQ/2))
          recording_color = QColor::fromRgbF(1, 0, 0, 0.6);   // 亮：纯红 60%
        else
          recording_color = QColor::fromRgbF(0, 0, 0, 0.3);   // 暗：纯黑 30%
      }
    }

结论：旧版就是一个直径 100px 的纯实心圆，没有圆点、圆环、文字或方块。
      录制闪烁是「红 60% ↔ 黑 30%」交替，且暗相与待机颜色完全相同。

=================== 本实现 ====================
1. 视觉严格复刻：100px 实心圆，颜色用旧版 fromRgbF 的精确值
     fromRgbF(0,0,0,0.3) → (0, 0, 0, 77)
     fromRgbF(1,0,0,0.6) → (255, 0, 0, 153)

2. 保留上一轮的「视觉与热区解耦」：
   rect 只决定位置和可点范围，视觉半径由 VIS_R 固定。
   热区 240x130（约 17x9.2mm）远大于 100px 圆（约 7.1mm），
   解决「要按很多次才按到」—— 这是旧版没有的改进，不能丢。

3. 行为完全不变：start/stop_recording 与 ScreenRecord 参数同步原样保留。
"""
import pyray as rl

from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets import Widget

# 复刻旧版：实心圆直径 100（旧版控件 190 内缩 5+40 后得到）
VIS_R = 50

# 旧版底色是 fromRgbF(0, 0, 0, 0.3) = alpha 77。
# 按要求逐步调淡：30% → 20% → 10%（alpha 26）。
# 保留 26 而非 0：仍有可见轮廓，不会完全透明到找不到按钮。
# 录制暗相同用这个常量，所以「暗相 = 待机」的旧版关系保持不变。
COLOR_IDLE = rl.Color(0, 0, 0, 26)        # 10%，旧版 0.3(77) 的淡版
# 旧版 fromRgbF(1, 0, 0, 0.6) = alpha 153，实测太亮刺眼。
# 按要求降到 30%（alpha 77），红色仍可辨但不抢注意力。
COLOR_REC_ON = rl.Color(255, 0, 0, 77)    # 30%，旧版 0.6(153) 的一半


class RecButton(Widget):
  """录屏按钮。

  rect 决定位置与可点范围（热区），视觉尺寸由 VIS_R 固定，
  所以可以做到「看着是旧版那个小圆、按着是大热区」。
  """

  def __init__(self, diameter: int = 76):
    super().__init__()
    # 保留 diameter 参数以兼容旧调用点；视觉尺寸已由 VIS_R 决定
    self._diameter = int(diameter)

  def _handle_mouse_release(self, _) -> None:
    super()._handle_mouse_release(_)
    recording = gui_app.is_recording()
    if recording:
      gui_app.stop_recording()
    else:
      gui_app.start_recording()
    # 同步 ScreenRecord 参数，让网页端/语音助手看到同样的状态
    try:
      from openpilot.selfdrive.ui.ui_state import ui_state
      ui_state.params.put_bool_nonblocking("ScreenRecord", not recording)
    except Exception:
      pass

  def _render(self, rect: rl.Rectangle) -> None:
    # pyray 几何接口只接受整数，float 会直接抛 TypeError 把 UI 打死
    cx = int(rect.x + rect.width / 2)
    cy = int(rect.y + rect.height / 2)

    recording = gui_app.is_recording()
    if recording:
      # 旧版 applyColor：每 UI_FREQ/2（0.5s）切换，周期 1s
      # 亮相互为「纯红 60%」，暗相回到「纯黑 30%」——与待机完全一样
      blink = int(rl.get_time() * 2) % 2 == 0
      color = COLOR_REC_ON if blink else COLOR_IDLE
    else:
      color = COLOR_IDLE

    rl.draw_circle(cx, cy, VIS_R, color)
