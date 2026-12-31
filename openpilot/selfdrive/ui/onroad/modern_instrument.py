"""左下角现代仪表栏：按官方 C3 speed-block 规范复刻的绘制与动画。

范围只限左下角仪表栏本身（当前速度 / 设定速度 / 速度原因 / 车距条 /
档位·驾驶模式·eGPU 状态点），画面其余元素一律沿用原有绘制。

数据来源与数值全部对应上游 carrot-wip：
  crates/components/src/tokens.rs          （C3 字号、配色、几何、motion 常量）
  crates/components/src/motion.rs          （Phase / Stay / Change / Latch 状态机）
  crates/components/src/layout/speed_block.rs（C3 相对布局、三位数迟滞）
  crates/components/src/drive/*.rs         （set_speed / speed_reason / gap_bar /
                                            speed / drive_mode / state_glow）
  crates/components/src/state.rs           （巡航状态与状态色）
  crates/components/src/words.rs           （中文模式文案：节能/安全/标准/高速）
  crates/components/src/status/compute_badge.rs（eGPU 6 态 / 5 色 / 3 种点形）

界面文案按本设备要求全部使用中文；官方规范里"不翻译 vturn / cam"等约定在此
以中文词表覆盖。C3XL 无驾驶员监测（DM），仪表栏底行原 DM 状态点位置
按设备要求改为 eGPU 状态点，形状、颜色、文案对齐官方 compute-badge；
状态由 ◎ 的 5 色 / 3 点形表达，圆圈后面是从右下角铭牌搬来的温度 / 功率
两行米白小字（36° / 55w），现代仪表下右下角 eGPU 铭牌不再绘制。

绘制不经过 OverlayLayer 缓存，由 HudRenderer._render 每帧调用，保证 20Hz 动画
与官方 motion::STEP=0.05 对齐。开关用 /data/carrot_state/instrument_mode 文件参数：
1 = 经典仪表（设备原有），2 = 现代仪表，缺省 1。
"""

import math
import os
import time

import pyray as rl

from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.hardware.usbgpu import usbgpu_badge_state
from openpilot.system.ui.lib.application import FONT_SCALE
from openpilot.system.ui.lib.text_draw import draw_text_ui_style
from openpilot.system.ui.lib.text_measure import measure_text_cached

# ---- 数字锐利绘制 ------------------------------------------------------------
# 设备 LanguageSetting=main_zh-CHS 属于 UNIFONT_LANGUAGES，application.py 的
# font_fallback() 会把「任何文本」强制换成 FontWeight.DISPLAY（KaiGenGothicKR-Bold
# 48px 图集）。也就是说 draw_text_ui_style / rl.draw_text_ex 里传 Inter-Bold 200px
# 字体是无效的：数字实际从 48px 图集放大 4 倍，再叠加 FONT_SCALE、八向描边和
# TRILINEAR mipmap，这正是速度数字一直发糊的根因。
# 这里走未被 patch 覆盖的原始 pyray 绑定（不乘 FONT_SCALE、不做 font_fallback），
# 用 Inter-Bold 200px 图集按整数 mip 级（1:1 / 1:2 / 1:4）绘制，坐标取整、无描边。
SHARP_ATLAS = 200.0       # Inter-Bold.fnt / Inter-Medium.fnt 的 baseSize


def sharp_px(size: float) -> float:
  """设计字号 → 实际绘制像素，对齐到图集尺寸的整数 mip 级。"""
  target = max(1.0, size * FONT_SCALE)
  level = 2.0 ** round(math.log2(max(1e-6, SHARP_ATLAS / target)))
  return SHARP_ATLAS / level


def sharp_measure(font, text: str, px: float):
  """原始测宽：与 sharp_draw 同一字体、同一尺寸体系，不经过 font_fallback。"""
  raw = getattr(rl, "_orig_measure_text_ex", None)
  return (raw or rl.measure_text_ex)(font, text, float(px), 0)


def sharp_draw(font, text: str, x: float, y_top: float, px: float, color: rl.Color) -> None:
  """在整数像素位置按 1:1 / 1:2 图集级绘制单个字形，无描边、无阴影。"""
  pos = rl.Vector2(float(round(x)), float(round(y_top)))
  raw = getattr(rl, "_orig_draw_text_ex", None)
  (raw or rl.draw_text_ex)(font, text, pos, float(px), 0, color)

# ---- 文件参数（与点云开关 custin_radar / 彩虹亮度 rainbow_bright 同一范式）----
CARROT_STATE_DIR = "/data/carrot_state"
INSTRUMENT_MODE_FILE = "instrument_mode"
CLASSIC = 1
MODERN = 2

# ---- motion tokens：所有时长都是 STEP(0.05s) 的倍数，单位为秒 ----
STEP = 0.05
SHOW = 0.2          # 出现
HIDE = 0.25         # 消失
ROLL = 0.2          # 变化数字滑入
SETTLE = 0.45       # 变化数字的光晕沉降
CHANGE = 0.9        # 值变化后的冷却
GAP_TIME = 0.6      # 画面中断超过此时长直接落终态
FLOOR = 0.35        # 出现首帧的浓度
FLOW_ON = 0.7       # 点亮时光流动一次
FLOW_OFF = 0.5      # 熄灭时光收拢一次

# ---- C3 布局（官方设计系统也是 2160x1080）----
SCREEN_W = 2160.0
SCREEN_H = 1080.0
PAD_X = 52.0
FOOT = 1050.0       # VIEW_Y(30) + VIEW_HEIGHT(1020)
BOTTOM = 44.0       # 底行基线距 foot
ROW = 80.0          # 底行基线到当前速度基线
CAP = 0.727         # 数字实际高度 / 字号

# 实时速度：按设备要求整体缩小，与经典仪表 current_speed(176) 同字号，
# 同时正好贴近 _font_bold 的 200px 字形图集（放大倍率≈1，最清晰）。
SPEED_SIZE = 176.0
SPEED_TRACKING = -5.0
SET_SIZE = 92.0
REASON_SIZE = 60.0
MODE_SIZE = 60.0
MODE_GAP = 18.0
SIDE_DIGITS = 3.4   # 设定速度与速度原因共用的栏宽（数字位）
SIDE = 22.0         # 设定速度栏到当前速度的间距
STACK = 18.0        # 设定速度与上方速度原因的间距

# 车距条：官方 tokens.rs::gap_bar::C3 原值（宽 38、偏移 20、外扩 4、圆角 5.4、格距比 0.07）
GAP_WIDTH = 38.0
GAP_OFFSET = 20.0
GAP_GROW = 4.0
GAP_RADIUS = 5.4
GAP_RATIO = 0.07    # 格间距 / 整条高度（官方 gap_bar::c3::GAP_RATIO）
GAP_EMPTY_ALPHA = 0.3
GAP_UNDER_ALPHA = 0.7

# 底行状态点位置：沿用原 DM 状态点的几何常量（位置完全不变，只换内容与配色）
DM_RADIUS = 34.0
DM_GAP = 37.2
DM_WORD_GAP = 17.28
DM_WORD_SIZE = 48.0       # 与官方 compute_badge::C3.size = 48 一致

# 原 DM 区右侧：温度 / 功率两行，取代右下角 eGPU 铭牌的文字部分。
# 状态仍由 ◎ 的 5 色 / 3 点形表达；两行文字收在上方实时速度数字的栏宽内。
EGPU_STAT_SIZE = 34.0     # 相对原状态词 48 适当缩小
EGPU_STAT_LINE = 34.0     # 两行基线间距
EGPU_STAT_CENTER_DY = 5.0 # 两行整体相对底行中轴的微调

HEAD_START = 0.05   # 变化数字第一帧已走过的时间
TRAVEL = 0.3        # 滑入距离 / 字号
SET_GLOW_ALPHA = 0.7
RISE = 0.12         # 状态光亮起时间常数
FALL = 0.28         # 状态光变暗时间常数
OVERRIDE_STRENGTH = 0.72
THREE_DIGIT_ON = 99.5   # 三位数槽位迟滞上限
THREE_DIGIT_OFF = 94.5  # 回到两位数槽位的下限

# ---- 配色（官方 color::text / color::status / 各组件 tokens）----
C_PRIMARY = rl.Color(0xF7, 0xF5, 0xF2, 255)    # 当前速度、档位、闪白、驾驶员介入
C_SECONDARY = rl.Color(0xE6, 0xE2, 0xDA, 255)  # 速度原因、驾驶模式
C_DIM = rl.Color(0x9A, 0x94, 0x8A, 255)        # 无值 --
C_ENGAGED = rl.Color(0xF0, 0x82, 0x3E, 255)    # 巡航开启（胡萝卜橙）
C_CAUTION = rl.Color(0xF5, 0xC8, 0x4C, 255)    # 减速注意 / compute_badge busy
C_DANGER = rl.Color(0xF0, 0x38, 0x4E, 255)     # compute_badge error
C_CARROT = rl.Color(0x52, 0xF2, 0x9A, 255)     # 胡萝卜巡航接管速度 / jetSON 连接绿
C_SWEEP = rl.Color(0xF3, 0xB2, 0x85, 255)      # 点亮时流过的光
C_SCRIM = rl.Color(0x05, 0x05, 0x04, 255)      # 暗边 / 阴影（compute_badge under）
C_OFF = rl.Color(0x6F, 0x6A, 0x62, 255)        # 关闭项

# ---- 官方 compute_badge：6 种状态 / 5 种颜色 / 3 种点形 ----
# tokens.rs::compute_badge::C3：active #F7F5F2、ready #E6E2DA、
# busy #F5C84C（Loading / CompilePending / NotCompiled 共用）、error #F0384E；
# jetSON Active / Ready 特例用 color::status::CARROT #52F29A。
EGPU_WORDS = {
  "active": "已连接", "loading": "加载中", "compile_pending": "待重启",
  "not_compiled": "待编译", "ready": "就绪", "error": "错误",
}
EGPU_DOT_SHAPE = {
  "active": "solid", "error": "solid", "loading": "arc",
  "ready": "ring", "compile_pending": "ring", "not_compiled": "ring",
}
EGPU_STATE_COLOR = {
  "active": C_PRIMARY, "ready": C_SECONDARY,
  "loading": C_CAUTION, "compile_pending": C_CAUTION, "not_compiled": C_CAUTION,
  "error": C_DANGER,
}

# 日期时间：官方 tokens.rs::clock::C3 + layout::c3（左上角，受 ShowDateTime 控制）
DT_X = 52.0             # layout::c3::PAD_X
DT_Y = 128.0            # clock::C3.y / layout::c3::ROW1
DT_TIME_SIZE = 108.0    # clock::C3.size
DT_TRACKING = -2.0      # clock::C3.tracking
DT_DATE_SIZE = 60.0     # clock::C3.date_size
DT_DATE_Y = 200.0       # clock::C3.date_y / layout::c3::ROW2

# 顶部设备状态行：字号/间距沿用官方 tokens.rs::device_status::C3，
# 按设备要求靠右排布给左上角日期时间让位（不做居中）、名称全部中文、无背景板。
STATUS_Y = 128.0
# 按设备要求名称与值统一字号、统一基线高度
STATUS_VALUE_SIZE = 48.0
STATUS_NAME_SIZE = 48.0
STATUS_NAME_GAP = 9.0
STATUS_GAP = 24.0
STATUS_NAME_ALPHA = 0.76
STATUS_CLOCK_MARGIN = 16.0
STATUS_NAMES = ("CPU 温度", "内存", "磁盘", "电压")

# 驾驶模式：官方 words.rs 的中文词表
MODE_WORDS = {1: "节能", 2: "安全", 3: "标准", 4: "高速"}
# 速度原因：官方不翻译的功能名按本设备要求中文化
REASON_WORDS = {
  "eco": "节能", "cam": "测速", "section": "区间", "bump": "减速带",
  "police": "警车", "waze": "路况", "road": "道路", "turn": "转弯",
  "route": "路线", "curve": "弯道", "ramp": "匝道", "atc": "弯道",
  "school": "学区", "gas": "油门", "vturn": "弯道", "model": "模型",
  "apply": "限速", "max": "上限", "navi": "导航", "vnavi": "导航",
  "slow": "减速", "carrot": "巡航", "carrot+": "巡航+",
}


def _c(color: rl.Color, alpha: float) -> rl.Color:
  """按 0~1 的 alpha 取色，官方 p.faded() 与 Rgba::alpha() 的等价实现。"""
  return rl.Color(color.r, color.g, color.b, int(max(0.0, min(1.0, alpha)) * 255))


def _mix(a: rl.Color, b: rl.Color, t: float) -> rl.Color:
  """官方 Rgba::mix()：由 a 向 b 线性过渡。"""
  t = max(0.0, min(1.0, t))
  return rl.Color(int(a.r + (b.r - a.r) * t),
                  int(a.g + (b.g - a.g) * t),
                  int(a.b + (b.b - a.b) * t),
                  int(a.a + (b.a - a.a) * t))


def _ease_out(u: float) -> float:
  u = max(0.0, min(1.0, u))
  return 1.0 - (1.0 - u) ** 3


def _smooth(u: float) -> float:
  """上游 curve_wall::smooth 的 smoothstep，用于设定速度光晕沉降。"""
  u = max(0.0, min(1.0, u))
  return u * u * (3.0 - 2.0 * u)


def _jumped(dt: float) -> bool:
  return not (-0.02 <= dt <= GAP_TIME)


def _fitted(size: float, width: float, column: float) -> float:
  """超出栏宽时按 2px 步进缩小，避免数值每帧变化都要重新排字。"""
  if width > column:
    return float(int(size * column / width / 2.0) * 2)
  return size


def _cn(label: str) -> str:
  """界面文案全中文；未登记的功能名也截成中文友好的短标签。"""
  key = str(label or "").strip().lower().rstrip(":")
  if key in REASON_WORDS:
    return REASON_WORDS[key]
  # 上游 label 可能带 :v / :n / :c 之类来源后缀，先剥掉再查表
  if key.endswith((":v", ":n", ":c")):
    key = key[:-2]
  # 上游若新增未登记的来源名，不让英文露到界面上，统一归入"减速"
  return REASON_WORDS.get(key, "减速")


def instrument_mode(now: float | None = None) -> int:
  """读取文件参数，带 0.2s 缓存；缺省 1（经典仪表），不改动设备现状。"""
  global _MODE_CACHE
  now = time.monotonic() if now is None else now
  cached_at, value = _MODE_CACHE
  if now - cached_at < 0.2:
    return value
  try:
    with open(os.path.join(CARROT_STATE_DIR, INSTRUMENT_MODE_FILE), "rb") as f:
      value = int(f.read().strip() or CLASSIC)
  except (OSError, ValueError):
    value = CLASSIC
  value = CLASSIC if value != MODERN else MODERN
  _MODE_CACHE = (now, value)
  return value


_MODE_CACHE: tuple[float, int] = (0.0, CLASSIC)


class Phase:
  """官方 motion::Phase：出现 0.2s ease_out、消失 0.25s 线性、首帧即到位。"""

  def __init__(self):
    self.last: float | None = None
    self.on = False
    self.since: float | None = None
    self.start = 0.0
    self.k = 0.0

  def follow(self, now: float, on: bool):
    goal = 1.0 if on else 0.0
    if self.last is None or _jumped(now - self.last):
      self.last, self.on, self.since, self.start, self.k = None, on, None, goal, goal
    if self.on != on:
      self.on, self.since, self.start = on, now, self.k
    self.last = now
    if self.since is None:
      return self.k, on, None
    age = now - self.since
    t = _ease_out(age / SHOW) if on else max(0.0, min(1.0, age / HIDE))
    self.k = self.start + (goal - self.start) * t
    flow = age / (FLOW_ON if on else FLOW_OFF)
    return self.k, on, (flow if 0.0 <= flow < 1.0 else None)


class Stay:
  """官方 motion::Stay：消失动画期间仍保留最后一次内容。"""

  def __init__(self):
    self.phase = Phase()
    self.value = None

  def follow(self, now: float, value):
    k, on, flow = self.phase.follow(now, value is not None)
    if value is not None:
      self.value = value
    elif k < 0.01:
      self.value = None
    if self.value is None:
      return None
    presence = max(k, FLOOR) if on else k
    return self.value, presence


class Change:
  """官方 motion::Change：记住最后一次值变化的时刻，供滑入与闪白使用。"""

  def __init__(self):
    self.last: float | None = None
    self.value = None
    self.since: float | None = None

  def follow(self, now: float, value) -> float | None:
    if self.last is None or _jumped(now - self.last):
      self.value, self.since = value, None
    elif self.value != value:
      self.since = now if value is not None else None
      self.value = value
    self.last = now
    return None if self.since is None else now - self.since


class Latch:
  """官方 motion::Latch：on 置位、off 才复位，用于三位数槽位迟滞。"""

  def __init__(self):
    self.value = False

  def follow(self, on: bool, off: bool) -> bool:
    self.value = on or (self.value and not off)
    return self.value


class Levels:
  """官方 state_glow::Levels：橙与象牙白分别按 rise/fall 指数逼近后交叉淡入。"""

  def __init__(self):
    self.last: float | None = None
    self.on = 0.0
    self.taken_over = 0.0

  def follow(self, now: float, state: str) -> None:
    goal_on = 1.0 if state == "engaged" else 0.0
    goal_override = 1.0 if state == "override" else 0.0
    dt = float("inf") if self.last is None else now - self.last
    self.last = now
    if _jumped(dt) or dt < -0.02:
      self.on, self.taken_over = goal_on, goal_override
      return
    pace = RISE if goal_on > self.on else FALL
    self.on += (goal_on - self.on) * (1.0 - math.exp(-max(0.0, dt) / pace))
    pace = RISE if goal_override > self.taken_over else FALL
    self.taken_over += (goal_override - self.taken_over) * (1.0 - math.exp(-max(0.0, dt) / pace))


class ModernInstrument:
  """官方 C3 speed-block 的 Python 复刻：一次 draw() 完成状态推进与绘制。"""

  def __init__(self):
    self._set_change = Change()
    self._set_last = None
    self._up = 0.0
    self._reason = Stay()
    self._gap_phases = [Phase() for _ in range(4)]
    self._slots = Latch()
    self._levels = Levels()
    self._font_value = None
    self._font_text = None

  # ---------- 取数 ----------
  @staticmethod
  def _drive_state(sm, hud) -> str:
    """对应 state.rs 的 DriveState::of：Waiting / Off / Engaged / Override。"""
    if not ui_state.started:
      return "waiting"
    try:
      state = str(sm["selfdriveState"].state).split(".")[-1].lower()
    except Exception:
      state = ""
    try:
      steering = bool(sm["carState"].steeringPressed)
    except Exception:
      steering = False
    engaged = bool(hud._engaged) or state in ("engaged", "enabled")
    if "override" in state or (steering and engaged):
      return "override"
    return "engaged" if engaged else "off"

  @staticmethod
  def _state_color(state: str) -> rl.Color:
    """对应 DriveState::color：开启橙 / 介入象牙白 / 其余灰。"""
    if state == "override":
      return C_PRIMARY
    if state == "engaged":
      return C_ENGAGED
    return C_DIM

  @staticmethod
  def _reason_text(hud, sm):
    """速度原因：优先设定速度覆盖（eco / 减速来源），其次车机弯道预告。"""
    conv = 1.0 if ui_state.is_metric else 0.621371
    ov = hud._set_speed_override.compute(sm, float(hud.set_speed))
    if ov.active:
      label = _cn(ov.label)
      speed = int(round(ov.speed_kph * conv))
      text = f"{label} {speed}" if label else str(speed)
      # 官方仅在"减速中"用注意色；设备上以速度低于设定速度或减速来源色模式判定
      slowing = ov.speed_kph < float(hud.set_speed) or ov.speed_color_mode in (2, 3, 4)
      return text, C_CAUTION if slowing else C_SECONDARY
    try:
      cm = sm["carrotMan"]
      curve = float(getattr(cm, "vehicleNaviCurveCurrentSpeed", 0.0))
      ramp = bool(getattr(cm, "vehicleNaviCurveIsRamp", False))
    except Exception:
      curve, ramp = 0.0, False
    if 0.0 < curve < 250.0:
      return f"{'匝道' if ramp else '弯道'} {int(round(curve * conv))}", C_CAUTION
    return None

  @staticmethod
  def _egpu_state():
    """返回 (state, label)，与右下角 eGPU 徽章共用同一套判定和覆盖优先级。

    usbgpu_badge_state 的优先级：error > loading > compile_pending >
    active > not_compiled > ready。外部徽章（大模型交付 / jetSON 链路 /
    eGPU 恢复）按 HudRenderer._draw_egpu_badge 的顺序覆盖，保证两处同态。
    """
    try:
      state = usbgpu_badge_state(ui_state.usbgpu_compiled, ui_state.usbgpu_loading,
                                 ui_state.usbgpu_active, ui_state.usbgpu_startup_failed,
                                 ui_state.usbgpu_compile_pending)
    except Exception:
      state = "ready"
    label = "eGPU"
    try:
      delivery = getattr(ui_state, "usbgpu_delivery_badge", None)
      if delivery and not (ui_state.usbgpu_active or ui_state.usbgpu_loading or ui_state.usbgpu_startup_failed):
        label, state = delivery[0], delivery[1]
      jet = getattr(ui_state, "jetlink_badge", None)
      if jet and not ui_state.usbgpu_active:
        label, state = jet[0], jet[1]
      recovery = getattr(ui_state, "usbgpu_recovery_badge", None)
      if recovery and not ui_state.usbgpu_active:
        label, state = recovery[0], recovery[1]
    except Exception:
      pass
    return state, label

  @staticmethod
  def _egpu_dot(state: str, label: str):
    """官方 compute_badge::resolve：返回 (中文状态词, 颜色, 点形)。"""
    jetson = label.startswith("jetSON") and state in ("active", "ready")
    color = C_CARROT if jetson else EGPU_STATE_COLOR.get(state, C_SECONDARY)
    return EGPU_WORDS.get(state, "就绪"), color, EGPU_DOT_SHAPE.get(state, "ring")

  @staticmethod
  def _egpu_stats():
    """原右下角铭牌第三行的温度 / 功率，改用两行小字放在状态点后面。

    数据完全是 HudRenderer._draw_egpu_badge 用的同一份 ui_state.egpu_metrics：
    温度取 TEMP_EDGE → HOTSPOT → LIQUID0，功率取 power_dgpu → power。
    按设备要求文字统一用米白（C_PRIMARY），不再用铭牌的青蓝/琥珀/红分档色；
    状态与告警完全交给 ◎ 的 5 色 / 3 点形表达。
    顺序：温度在前（36°）、功率在后（55w），缺数据用 -- 占位。
    """
    temp = power = None
    try:
      metrics = getattr(ui_state, "egpu_metrics", None) or {}
      temps = metrics.get("temps") or {}
      temp = temps.get("TEMP_EDGE")
      if temp is None:
        temp = temps.get("TEMP_HOTSPOT")
      if temp is None:
        temp = temps.get("TEMP_LIQUID0")
      power = metrics.get("power_dgpu") or metrics.get("power")
      temp = None if temp is None else float(temp)
      power = None if power is None else float(power)
    except Exception:
      pass
    return ("--" if temp is None else f"{int(round(temp))}°",
            "--" if power is None else f"{int(round(power))}w")

  def _draw_egpu_dot(self, cx: float, cy: float, r: float,
                     color: rl.Color, shape: str) -> None:
    """官方 draw_dot 的三种形态：实心圆 / 未闭合弧 / 空心环。

    C3XL 无 DM，这里复用原状态点位置；暗底对应官方 outline + under_alpha=0.8。
    """
    width = r * 0.5                     # 官方 dot 的 stroke 宽度
    rl.draw_circle(int(cx), int(cy), r + r * 0.12, _c(C_SCRIM, 0.8))
    if shape == "solid":
      rl.draw_circle(int(cx), int(cy), r, color)
    elif shape == "arc":
      # 未闭合弧：留一小段缺口，与官方 arc(-PI/2, PI*1.5) 的语义一致
      rl.draw_ring(rl.Vector2(cx, cy), r - width, r, -90.0, 235.0, 48, color)
    else:
      rl.draw_ring(rl.Vector2(cx, cy), r - width, r, 0.0, 360.0, 48, color)

  # ---------- 绘制基元 ----------
  def _digit_width(self, size: float, font=None) -> float:
    if font is None:
      # 数字走锐利绘制体系，测宽必须与 sharp_draw 用同一个字体/尺寸，
      # 否则 layout 按 48px 回退图集算、绘制按 200px 图集画，字距会错。
      return sharp_measure(self._font_value, "0", sharp_px(size)).x
    return measure_text_cached(font, "0", size).x

  def _text_width(self, text: str, size: float) -> float:
    return measure_text_cached(self._font_text, text, size).x

  def _text(self, text: str, x: float, y: float, size: float, color: rl.Color,
            align: str = "left_bottom", alpha: float = 1.0, border: float = 2.0,
            shadow: float = 0.0):
    if not text or alpha <= 0.001:
      return
    ink = rl.Color(0, 0, 0, int(alpha * 200))
    draw_text_ui_style(text, x, y, size, _c(color, alpha),
                       font=self._font_text, border_width=border,
                       shadow_offset=shadow, border_color=ink, shadow_color=ink,
                       align=align, y_offset=0.0)

  def _number(self, text: str, x: float, y: float, size: float, color: rl.Color,
              tracking: float = 0.0, alpha: float = 1.0, border: float = 2.0,
              shadow: float = 0.0):
    """等宽数字逐位绘制：值变化不抖动，对应官方 ui.number()/snug。

    只画字形本体：中文 locale 的全局 font_fallback 会把任何字体换成 48px 中文
    图集，所以这里改走 sharp_draw 的原始绑定，用 Inter-Bold 200px 图集按整数
    mip 级绘制，并把位置取整。描边/阴影不再叠加（八向半透明黑边是发糊主因）。
    """
    px = sharp_px(size)
    glyph = sharp_measure(self._font_value, "0", px)
    step = glyph.x + tracking * FONT_SCALE
    col = _c(color, alpha)
    for i, ch in enumerate(text):
      # draw_text_ui_style 的 y 是基线（内部减掉 text_size.y），原始 DrawTextEx
      # 的 y 是字形顶部，这里显式换算并取整，保证纹理落在整像素上。
      sharp_draw(self._font_value, ch, x + i * step, y - glyph.y, px, col)

  def _glow(self, cx: float, cy: float, rx: float, ry: float,
            color: rl.Color, alpha: float, layers: int = 6) -> None:
    """官方 p.glow() 的椭圆径向柔光近似：由外到内逐层加浓。"""
    if alpha <= 0.005 or rx <= 0 or ry <= 0:
      return
    for i in range(layers, 0, -1):
      t = i / layers
      a = alpha * (1.0 - t + 0.5 / layers) * 0.42
      rl.draw_ellipse(int(cx), int(cy), rx * t, ry * t, _c(color, a))

  def _rounded(self, rect: rl.Rectangle, radius: float, color: rl.Color, alpha: float = 1.0):
    rl.draw_rectangle_rounded(rect, radius / max(1.0, min(rect.width, rect.height)), 8, _c(color, alpha))

  # ---------- 主绘制 ----------
  def draw(self, hud, rect: rl.Rectangle) -> None:
    if self._font_value is None:
      self._font_value = hud._font_bold
      self._font_text = hud._font_medium
    sm = ui_state.sm
    now = time.monotonic()

    # C3 官方坐标按实际画布等比换算，锚定左下角
    s = max(0.1, min(rect.width / SCREEN_W, rect.height / SCREEN_H))
    ox, oy = rect.x, rect.y + rect.height - SCREEN_H * s
    X = lambda v: ox + v * s
    Y = lambda v: oy + v * s
    P = lambda v: v * s

    conv = 1.0 if ui_state.is_metric else 0.621371
    state = self._drive_state(sm, hud)
    state_color = self._state_color(state)
    self._levels.follow(now, state)

    # 底行档位 / 驾驶模式文案先算一次：◎ 的位置以 "D 安全" 为基准，不随速度移动
    gear = hud._get_gear_text() or "D"
    try:
      mode_val = int(sm["longitudinalPlan"].myDrivingMode)
    except Exception:
      mode_val = 0
    mode_text = MODE_WORDS.get(mode_val, "")
    mode_x = PAD_X + self._text_width(gear, P(MODE_SIZE)) / s + MODE_GAP
    row_end = mode_x + self._text_width(mode_text, P(MODE_SIZE)) / s
    dot_x = row_end + DM_GAP + DM_RADIUS
    dot_left = dot_x - DM_RADIUS * 1.12

    # 布局：底行基线、当前速度基线、设定速度栏、当前速度栏
    # 实时速度左边缘对齐底部 ◎ 的左外沿；设定速度栏按剩余空间收窄，字号自适应。
    baseline = FOOT - BOTTOM
    speed_y = baseline - ROW
    set_x = PAD_X + GAP_WIDTH + GAP_OFFSET
    speed_x = dot_left
    column = min(SIDE_DIGITS * self._digit_width(P(SET_SIZE)),
                 max(1.0, (speed_x - SIDE - set_x) * s))
    # 车距条整条高度＝实时速度数字实际可见高度（按数字字体测高，字号变了自动联动）
    gap_h = measure_text_cached(self._font_value, "0", P(SPEED_SIZE)).y * CAP / s
    gap_rect = rl.Rectangle(X(PAD_X), Y(speed_y - gap_h), P(GAP_WIDTH), P(gap_h))

    # 三位数槽位迟滞（99.5 展开 / 94.5 收回）：C3 上当前速度位置恒定，
    # 该状态只决定预留宽度，与官方 SpeedMemory 保持一致。
    slots = 3 if self._slots.follow(hud.speed >= THREE_DIGIT_ON, hud.speed < THREE_DIGIT_OFF) else 2

    is_set = bool(hud.is_cruise_set) and state in ("engaged", "override")
    set_text = str(int(round(float(hud.set_speed) * conv))) if is_set else "--"
    set_number = set_text if is_set else None
    if self._set_last != set_number:
      if self._set_last is not None and set_number is not None:
        try:
          self._up = 1.0 if float(set_number) > float(self._set_last) else -1.0
        except ValueError:
          self._up = 0.0
      else:
        self._up = 0.0
      self._set_last = set_number
    age = self._set_change.follow(now, set_number)
    lit = 0.0 if age is None else max(0.0, 1.0 - _smooth(age / SETTLE))
    # 值变化瞬间闪白 + 琥珀光晕（450ms 衰减）
    set_color = _mix(state_color if is_set else C_DIM, C_PRIMARY, lit)
    # 设定速度字号按收窄后的栏宽自适应，避免挤到实时速度上
    set_size = _fitted(P(SET_SIZE), len(set_text) * self._digit_width(P(SET_SIZE)), column)
    if lit > 0.0 and is_set:
      set_w = len(set_text) * self._digit_width(set_size) / s
      self._glow(X(set_x + set_w / 2), Y(speed_y - (set_size / s) * 0.36),
                 P(set_w * 0.55 + (set_size / s) * 0.4), P((set_size / s) * 0.8),
                 C_ENGAGED, SET_GLOW_ALPHA * lit)
    left = 0.0 if age is None else max(0.0, 1.0 - _ease_out((age + HEAD_START) / ROLL))
    set_slide_y = Y(speed_y + self._up * (set_size / s) * TRAVEL * left)

    # ---- 车距条：4 格各自独立 Phase，填充 0.2s / 消退 0.25s ----
    gap = max(0, min(4, hud._get_cruise_gap()))
    levels = [ph.follow(now, i < gap)[0] for i, ph in enumerate(self._gap_phases)]
    count = len(levels)
    space = gap_rect.height * GAP_RATIO
    cell_h = (gap_rect.height - space * (count - 1)) / count
    for i, level in enumerate(levels):
      cell = rl.Rectangle(gap_rect.x, gap_rect.y + (count - 1 - i) * (cell_h + space),
                          gap_rect.width, cell_h)
      under = rl.Rectangle(cell.x - P(GAP_GROW), cell.y - P(GAP_GROW),
                           cell.width + 2 * P(GAP_GROW), cell.height + 2 * P(GAP_GROW))
      self._rounded(under, P(GAP_RADIUS + GAP_GROW), C_SCRIM, GAP_UNDER_ALPHA)
      self._rounded(cell, P(GAP_RADIUS), C_PRIMARY, GAP_EMPTY_ALPHA)
      if level > 0.01:
        self._rounded(cell, P(GAP_RADIUS), state_color, level)

    # ---- 速度原因：出现 0.2s / 消失 0.25s，消失期间保留最后文案 ----
    reason = self._reason_text(hud, sm)
    if reason is not None:
      text, color = reason
      width = self._text_width(text, P(REASON_SIZE))
      size = _fitted(P(REASON_SIZE), width, column)
      reason = (text, color, size)
    stayed = self._reason.follow(now, reason)
    if stayed is not None:
      (r_text, r_color, r_size), presence = stayed
      self._text(r_text, X(set_x), Y(speed_y - (set_size / s) * CAP - STACK),
                 r_size, r_color, alpha=presence)

    # ---- 设定速度：官方 C3 只有数字（无 eco 标签），旧值立即消失、新值滑入 0.2s ----
    self._number(set_text, X(set_x), set_slide_y,
                 set_size, set_color, tracking=0.0, border=2.0)

    # ---- 当前速度：等宽数字、米白，字号按设备要求缩小到与左侧车距格同高 ----
    # 200px 图集 + 细描边 + 无阴影，避免大字放大与八向粗描边叠加发糊。
    self._number(str(int(round(123 if hud._debug_speed_panel else hud.speed))),
                 X(speed_x), Y(speed_y), P(SPEED_SIZE), C_PRIMARY,
                 tracking=P(SPEED_TRACKING), border=2.0, shadow=0.0)

    # ---- 底行：档位 / 驾驶模式 / eGPU 状态点，无切换动画、无模式配色 ----
    self._text(gear, X(PAD_X), Y(baseline), P(MODE_SIZE), C_PRIMARY, border=2.0)
    # 胡萝卜巡航接管速度时用官方巡航绿；等待态用次要灰，切换不加光不加动画
    carrot_state = ""
    try:
      carrot_state = str(getattr(sm["carrotMan"], "cruiseState", "") or "")
    except Exception:
      pass
    mode_color = C_CARROT if "active" in carrot_state.lower() or "steering" in carrot_state.lower() else C_SECONDARY
    self._text(mode_text, X(mode_x), Y(baseline), P(MODE_SIZE), mode_color, border=2.0)
    # ◎ 状态点与底行 "D 安全" 底部对齐：外沿底＝文字基线，而不是垂直居中。
    dot_cy = baseline - DM_RADIUS * 1.12

    # ---- 原 DM 区：◎ 状态显示 + 后面两行温度 / 功率 ----
    # 6 态 / 5 色 / 3 种点形全部由圆圈承载（官方 compute-badge），文字不再写状态词，
    # 改成从右下角 eGPU 铭牌搬来的温度与功率；右下铭牌在现代仪表下不再绘制。
    # 实时速度左边缘与 ◎ 外沿左边缘同一竖线（以 ◎ 为基准，圆不移动）；
    # 两行文字跟在圆右侧，整块不超出实时速度数字的整块栏宽。
    egpu_state, egpu_label = self._egpu_state()
    _word, dot_color, shape = self._egpu_dot(egpu_state, egpu_label)
    self._draw_egpu_dot(X(dot_x), Y(dot_cy), P(DM_RADIUS), dot_color, shape)

    temp_text, power_text = self._egpu_stats()
    digit_step = self._digit_width(P(SPEED_SIZE)) + P(SPEED_TRACKING)
    speed_col_right = speed_x + max(2, slots) * digit_step / s
    stat_left = dot_x + DM_RADIUS * 1.12 + DM_WORD_GAP
    stat_size = _fitted(P(EGPU_STAT_SIZE),
                        max(self._text_width(temp_text, P(EGPU_STAT_SIZE)),
                            self._text_width(power_text, P(EGPU_STAT_SIZE))),
                        max(1.0, (speed_col_right - stat_left) * s))
    dy = EGPU_STAT_CENTER_DY
    self._text(temp_text, X(stat_left), Y(dot_cy - dy),
               stat_size, C_PRIMARY, border=1.2)
    self._text(power_text, X(stat_left), Y(dot_cy + EGPU_STAT_LINE - dy),
               stat_size, C_PRIMARY, border=1.2)

    # ---- 仪表栏状态光：只以文字/车距条的颜色呈现，不铺设任何背景柔光 ----
    # 官方 state_glow 的亮起 120ms / 变暗 280ms 指数逼近仍由 self._levels 推进，
    # 其结果已通过 state_color 作用于设定速度与车距条（橙↔象牙白交叉淡入）。
    # 按设备要求「左下角仪表盘背景完全透明」，不再绘制覆盖画面的椭圆光晕。

  # ---------- 现代仪表专属：日期时间 + 顶部设备状态行 ----------
  def _draw_datetime(self, hud, rect: rl.Rectangle) -> float:
    """官方 status/clock.rs::draw_wide + wide_end：由 ShowDateTime 控制。

    0 全关 / 1 时间+日期 / 2 只时间 / 3 只日期；只剩日期时上移到第一行。
    返回官方 wide_end（状态行可向左延伸到的边界，设计坐标）。
    """
    try:
      mode = int(getattr(hud, "_show_date_time", 0))
    except Exception:
      mode = 0
    show_time, show_date = mode in (1, 2), mode in (1, 3)
    try:
      hud._refresh_date_time_text(time.localtime())
      time_text, date_text, font = hud._date_time_text, hud._date_text, hud._font_display
    except Exception:
      return PAD_X
    x, y = rect.x + DT_X, rect.y + DT_Y
    if show_time:
      step = self._digit_width(DT_TIME_SIZE, hud._font_display) + DT_TRACKING
      for i, ch in enumerate(time_text):
        draw_text_ui_style(ch, x + i * step, y, DT_TIME_SIZE, C_PRIMARY, font=font,
                           border_width=3.0, shadow_offset=0.0, align="left_bottom", y_offset=0.0)
    if show_date:
      draw_text_ui_style(date_text, x, rect.y + (DT_DATE_Y if show_time else DT_Y),
                         DT_DATE_SIZE, C_PRIMARY, font=font,
                         border_width=3.0, shadow_offset=0.0, align="left_bottom", y_offset=0.0)
    time_w = 5.0 * (self._digit_width(DT_TIME_SIZE, hud._font_display) + DT_TRACKING)
    if show_time:
      return PAD_X + time_w
    if show_date:
      return PAD_X + max(self._text_width(date_text, DT_DATE_SIZE), time_w)
    return PAD_X

  def draw_status_row(self, hud, rect: rl.Rectangle) -> None:
    """现代仪表专属的顶部设备状态行，只在 instrument_mode == MODERN 时调用。

    日期时间仍由显示菜单 ShowDateTime 控制；状态行本身按设备要求：
    名称全部中文、文字直接画在透明画面上（无背景板）、
    不再显示 GPS / NAVI / ROUTE / APM 那一整行。
    排布按设备要求：没有时间显示时整行完全居中；有时间显示时自动往右挪，
    中心落在「时钟右边界～屏幕右边距」这段可用空间的中点，正好避让时钟。
    超阈值的值只把文字改成琥珀色，不再画红色徽章底。
    """
    if self._font_value is None:
      self._font_value = hud._font_bold
      self._font_text = hud._font_medium

    clock_end = self._draw_datetime(hud, rect)
    y = rect.y + STATUS_Y
    try:
      show_state = int(getattr(hud, "_show_device_state", 1)) > 0
    except Exception:
      show_state = True
    if not show_state:
      return

    try:
      cpu = float(hud._cpu_temp)
      cpu_text, cpu_bad = f"{cpu:.0f}°", cpu > 80.0
    except Exception:
      cpu_text, cpu_bad = "--°", False
    try:
      mem = float(str(hud._memory_usage_text).rstrip("%"))
      mem_text, mem_bad = str(hud._memory_usage_text), mem > 85.0
    except Exception:
      mem_text, mem_bad = "--%", False
    try:
      disk = float(str(hud._disk_usage_text).rstrip("%"))
      disk_text, disk_bad = str(hud._disk_usage_text), disk > 85.0
    except Exception:
      disk_text, disk_bad = "--%", False
    try:
      volt_text = str(hud._voltage_text)
      volt_bad = float(volt_text.rstrip("V")) < 11.8
    except Exception:
      volt_text, volt_bad = "--.-V", False

    # 名称中文、顺序沿用官方 device_status::resolve（转向比 SR 按设备要求不显示）；
    # 每格宽度按「最长值」固定，值变化不会挤动旁边文字。
    slots = (("CPU 温度", cpu_text, "88°", cpu_bad),
             ("内存", mem_text, "88%", mem_bad),
             ("磁盘", disk_text, "88%", disk_bad),
             ("电压", volt_text, "88.8V", volt_bad))
    cells = [(name, value, bad,
              self._text_width(widest, STATUS_VALUE_SIZE),
              self._text_width(name, STATUS_NAME_SIZE))
             for name, value, widest, bad in slots]

    # 整行宽度按「最长值」固定，值变化不会挤动旁边文字。
    total = sum(name_w + STATUS_NAME_GAP + value_w
                for _, _, _, value_w, name_w in cells) + STATUS_GAP * (len(cells) - 1)
    left_limit = clock_end + STATUS_CLOCK_MARGIN
    right_end = SCREEN_W - PAD_X
    try:
      show_time = int(getattr(hud, "_show_date_time", 0)) in (1, 2)
    except Exception:
      show_time = False
    # 无时间：屏幕正中；有时间：居中于时钟右侧的可用区间（自然往右移动）。
    center = (left_limit + right_end) / 2.0 if show_time else SCREEN_W / 2.0
    center = max(left_limit + total / 2.0, min(center, right_end - total / 2.0))
    x = center - total / 2.0
    for name, value, bad, value_w, name_w in cells:
      self._text(name, rect.x + x, y, STATUS_NAME_SIZE, C_SECONDARY,
                 alpha=1.0 if bad else STATUS_NAME_ALPHA, border=2.6)
      self._text(value, rect.x + x + name_w + STATUS_NAME_GAP, y, STATUS_VALUE_SIZE,
                 C_CAUTION if bad else C_PRIMARY, border=2.6)
      x += name_w + STATUS_NAME_GAP + value_w + STATUS_GAP
