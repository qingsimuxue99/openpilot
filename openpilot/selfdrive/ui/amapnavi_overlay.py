"""AmapNavi 外挂雷达/盲区 HUD 面板（自包含，不依赖 carrot 的 UI 组件）。

=================== 布局约束（本分支 3xl）===================
屏幕 2160x1080，顶部中央是「当前车速」：
    数字：字号 176，中心 y=180  ->  横向约占 中心 ±150
    单位：字号  66，中心 y=290  ->  在数字正下方
左上角另有 MAX 方框（x≈60~260, y≈45~249）。

因此本面板：
  * **中间整块留空**（不画任何东西，车速区完全不受影响）
  * 图标分列车速**左右两侧**，起始列位 = 中心 ± ICON_COL_OFFSET(320)
      - 左侧列 x=760，右侧列 x=1400（2160 宽时）
      - 左侧离 MAX 方框(≤260) 还有 500px，不会打架
  * 两行竖排：原车前雷达 / 四角激光·摄像头
      （原车后盲区不重复画 —— 3xl 自身已有盲区图标）
  * _safe_cx() 做硬性保护：即便改了常量，也不会让图标侵入中间车速区
=====================================================
"""

import time

import pyray as rl

from openpilot.system.ui.lib.application import gui_app

# amapNavi 是 20Hz 发布的按需服务，超过这个时间没有新消息就当作掉线
# （20Hz 下相当于丢了 20 帧，正常抖动不会误判）。
AMAP_STALE_TIMEOUT_S = 1.0

# ---- 中间车速区（禁止绘制）----
SPEED_ZONE_HALF_WIDTH = 190.0   # 车速数字 + 单位在横向的最大半宽
SPEED_ZONE_MARGIN = 30.0        # 再留一点余量

# ---- 布局 ----
ICON_COL_OFFSET = 320.0         # 图标列距屏幕中心的横向距离
# 两行圆心：原车前雷达 / 四角激光·摄像头。
# 原车后盲区不再重复画 —— 3xl 分支自身已有盲区图标，画了会重复。
ROW_YS = (72.0, 184.0)          # 行距 112（与 carrot 一致）
RADIUS = 46.0                   # 与 carrot 一致

ARROW_HEAD_WIDTH = 46.0
ARROW_HEAD_LENGTH = 30.0
ARROW_INSET = 8.0               # 箭头尖端距圆边的留白（保证箭头在圆内）

DIST_FONT_SIZE = 50             # 与 carrot 一致
DIST_TEXT_OFFSET_X = 30.0
DIST_TEXT_OFFSET_Y = 35.0
DIST_BG_COLOR = rl.Color(0, 0, 0, 150)
DIST_BG_PAD_X = 10
DIST_BG_PAD_Y = 6

SOLID_BAR_WIDTH = 20   # 与 carrot 一致；必须 int，draw_rectangle 不接受 float

BADGE_W = 70.0
BADGE_H = 44.0

# ---- 配色（与 carrot 一致）----
ICON_RED = rl.Color(255, 0, 0, 255)
ICON_YELLOW = rl.Color(255, 215, 0, 255)
ICON_BLUE = rl.Color(0, 120, 255, 255)
ICON_PURPLE = rl.Color(138, 43, 226, 255)
LINE_YELLOW = rl.Color(255, 255, 0, 255)
ARROW_RED = rl.Color(255, 0, 0, 255)
ARROW_YELLOW = rl.Color(255, 215, 0, 255)
DIST_TEXT_YELLOW = rl.Color(255, 255, 0, 255)
BADGE_OK = rl.Color(0, 190, 110, 230)

# 设备在线（但没判出盲区）时的"浅底 + 粗环"样式：
# 浅底色固定，圈的对比度不随摄像头画面变化；粗环比细双环醒目。
RING_BACKDROP = rl.Color(238, 238, 238, 255)
RING_WIDTH = 16
DEVICE_LIDAR = 1                # amapNavi.leftDevice/rightDevice: bit0 = 激光雷达在线

# ---- 外挂转向灯图标（与 carrot-wip 同款：icons_mici/onroad/turn_signal_left.png）----
# amapNavi.extBlinker 是外挂转向灯板**实际**在打的灯（0=灭 1=左 2=右），由
# amapnavi/protocol.py 从板子回传里取，不是 CP 下发的期望值。
BLINKER_LEFT = 1
BLINKER_RIGHT = 2
# 闪烁节奏照搬 c3-dev：每 0.75s 冲到最亮，其余时间按一阶衰减到 20%（心跳式，不是硬开关）
TURN_SIGNAL_BLINK_PERIOD = 1 / (80 / 60)
TURN_LAMP_TEX = "icons_mici/onroad/turn_signal_left.png"
TURN_LAMP_W = 198               # 贴图原始 120x109，放大到 198x180
TURN_LAMP_H = 180
# 画在「减速停车」提示框下方：左右两盏对称分列中心两侧，和上面雷达图标同列。
# 提示框中心 y=385、高约 80（sunnypilot traffic_stop_indicator），盒底 425，留 15px 间隙。
TURN_LAMP_TOP_Y = 440.0
TURN_LAMP_X_OFFSET = 320.0      # 与 ICON_COL_OFFSET 一致，正好落在雷达图标正下方
TURN_LAMP_DIM = 0.2             # 暗态亮度比例

SIDES = ("left", "right")


def _safe_cx(center_x: float, side: str) -> float:
  """给某一侧算图标列位，并硬性推离中间车速区。"""
  need = SPEED_ZONE_HALF_WIDTH + SPEED_ZONE_MARGIN + RADIUS
  offset = max(ICON_COL_OFFSET, need)
  return center_x - offset if side == "left" else center_x + offset


def _circle(cx: float, cy: float, radius: float, color: rl.Color) -> None:
  rl.draw_circle(int(cx), int(cy), radius, color)


def _ring(cx: float, cy: float, radius: float, color: rl.Color, width: int = RING_WIDTH) -> None:
  """不透明浅色底 + 粗彩色环（激光在线但当前没有盲区时用）。"""
  rl.draw_circle(int(cx), int(cy), int(radius), RING_BACKDROP)
  rl.draw_ring(rl.Vector2(float(cx), float(cy)), max(0.0, radius - width), radius,
               0, 360, 48, color)


def _tri(x1: float, y1: float, x2: float, y2: float, x3: float, y3: float,
         color: rl.Color) -> None:
  """画一个三角形，两层保护避免被背面剔除整块剔掉（做法与 carrot-wip-merge 一致）。

  raylib 的 draw_triangle 按视觉逆时针渲染，绕序反了会被背面剔除直接跳过 ——
  表现就是「只有部分箭头能显示」：向上/向下正常，向左/向右整块消失，看起来
  像「实心圆亮着但没有盲区方向标志」。

  1. 画之前临时关掉背面剔除（``cluster_renderer`` 同款做法）；
  2. 再以相反绕序画一遍同一个三角形 —— 两个三角形完全重合，视觉上无差别，
     但无论当前剔除状态如何，总有一遍能通过，彻底避免「箭头整块消失」。
  """
  try:
    rl.rl_disable_backface_culling()
  except Exception:
    pass

  v1 = rl.Vector2(float(x1), float(y1))
  v2 = rl.Vector2(float(x2), float(y2))
  v3 = rl.Vector2(float(x3), float(y3))
  rl.draw_triangle(v1, v2, v3, color)
  rl.draw_triangle(v1, v3, v2, color)

  try:
    rl.rl_enable_backface_culling()
  except Exception:
    pass


def _arrow(cx: float, cy: float, direction: str, color: rl.Color) -> None:
  """圆内箭头：up=前方来车，down=后方来车，left/right=侧方来车。

  尖端收在半径 ARROW_INSET 之内，整个三角形保证不越出圆形图标。
  """
  w, h, inset = ARROW_HEAD_WIDTH, ARROW_HEAD_LENGTH, ARROW_INSET
  r_in = RADIUS - inset
  if direction in ("up", "down"):
    sign = -1 if direction == "up" else 1
    tip_y = cy + sign * r_in
    base_y = tip_y - sign * h
    _tri(cx, tip_y, cx - w / 2, base_y, cx + w / 2, base_y, color)
  else:
    sign = -1 if direction == "left" else 1
    tip_x = cx + sign * r_in
    base_x = tip_x - sign * h
    _tri(tip_x, cy, base_x, cy - w / 2, base_x, cy + w / 2, color)


def _text_bg(text: str, x: float, y: float, size: int, color: rl.Color, align: str) -> None:
  """带半透明黑底的距离文字（画面背景花，纯文字看不清）。"""
  tw = rl.measure_text(text, size)
  if align == "right_center":
    tx = x - tw
  elif align == "left_center":
    tx = x
  else:
    tx = x - tw / 2
  box = rl.Rectangle(tx - DIST_BG_PAD_X, y - size / 2 - DIST_BG_PAD_Y,
                     tw + DIST_BG_PAD_X * 2, size + DIST_BG_PAD_Y * 2)
  rl.draw_rectangle_rounded(box, 0.4, 6, DIST_BG_COLOR)
  rl.draw_text(text, int(tx), int(y - size / 2), size, color)


# ---------------------------------------------------------------- 转向灯图标
# 闪烁状态放在模块级：两侧共用同一节奏（与 c3-dev 的单个 timer 行为一致）
_turn_lamp_timer = 0.0
_turn_lamp_alpha = 0.0


def turn_lamp_alpha() -> int:
  """转向灯图标当前亮度(0~255)：每 0.75s 冲到最亮，其余时间衰减到 20%。"""
  global _turn_lamp_timer, _turn_lamp_alpha
  now = time.monotonic()
  if now - _turn_lamp_timer > TURN_SIGNAL_BLINK_PERIOD:
    _turn_lamp_timer = now
    _turn_lamp_alpha = 255.0
  else:
    _turn_lamp_alpha += (255.0 * TURN_LAMP_DIM - _turn_lamp_alpha) * 0.12
  return int(max(0.0, min(255.0, _turn_lamp_alpha)))


def draw_turn_lamp(center_x: float, is_left: bool) -> None:
  """在「减速停车」提示框下方左右对称地画转向灯图标（c3-dev 同款贴图 + 心跳闪烁）。

  不画在正中间：左灯在中心左侧、右灯在中心右侧，各偏移 TURN_LAMP_X_OFFSET，
  与上方雷达图标同列；纵向在提示框下方，避开雷达图标和四角距离文字。
  """
  cx = center_x - TURN_LAMP_X_OFFSET if is_left else center_x + TURN_LAMP_X_OFFSET
  icon_left = cx - TURN_LAMP_W / 2
  try:
    tex = gui_app.texture(TURN_LAMP_TEX, TURN_LAMP_W, TURN_LAMP_H, flip_x=not is_left)
  except Exception:
    return                      # 资产缺失时不影响其它绘制
  if tex is None:
    return
  rl.draw_texture_ex(tex, rl.Vector2(float(icon_left), float(TURN_LAMP_TOP_Y)), 0.0, 1.0,
                     rl.Color(255, 255, 255, turn_lamp_alpha()))


# ---------------------------------------------------------------- 数据
def _read(sm):
  """解出面板需要的数据；amapNavi 不可用时返回 None。"""
  if sm is None or not sm.alive.get("amapNavi", False):
    return None

  # amapNavi 在 services.py 里频率是 0，属于“按需服务”：SubMaster 对这类服务
  # 的 alive/valid 恒为 True，发布方停了也不会变 False，而 sm["amapNavi"] 还会
  # 一直返回最后收到的那一份。只靠 alive 判断的话，外挂 App 掉线/挂掉之后
  # UI 会拿旧消息一直画图标（雷达图标永远不消失）。这里再按消息时间判一次新鲜度。
  if time.monotonic() - sm.recv_time.get("amapNavi", 0.0) > AMAP_STALE_TIMEOUT_S:
    return None

  a = sm["amapNavi"]
  d = {
    "ext_state": int(a.extState),
    # 外挂转向灯板实际在打的灯（0=灭 1=左 2=右），用于雷达图标外侧的闪烁转向灯
    "ext_blinker": int(getattr(a, "extBlinker", 0)),
    # 设备在线位图（bit0=激光雷达, bit1=摄像头）：在线但没判出盲区也要画图标
    "device": {"left": int(a.leftDevice), "right": int(a.rightDevice)},
    "front": {"left": bool(a.lFrontBlind), "right": bool(a.rFrontBlind)},
    # 原车前雷达的侧前目标（有目标但没判成盲区时，画浅底粗黄圈 + 距离）
    "lead": _radar_side_leads(sm),
    # 注意：两侧统一用 front/rear 作为键，绘制代码才能共用同一套逻辑
    # （早先左侧用 lf/lb、右侧用 rf/rb，导致右侧 KeyError 直接崩掉 UI）
    "blind": {
      "left": {"lidar": bool(a.blindLidarL), "car": bool(a.blindCarL),
               "front": bool(a.blindLidarLf), "rear": bool(a.blindLidarLb),
               "combined": bool(a.blindCombinedL), "lane": bool(a.laneBlindL)},
      "right": {"lidar": bool(a.blindLidarR), "car": bool(a.blindCarR),
                "front": bool(a.blindLidarRf), "rear": bool(a.blindLidarRb),
                "combined": bool(a.blindCombinedR), "lane": bool(a.laneBlindR)},
    },
    # capnp 里 ??Drel 的单位是 dm（源端 mm/100），再 /10 才是米
    "dist": {
      "lf": (bool(a.lfDrelValid), a.lfDrel / 10.0),
      "lb": (bool(a.lbDrelValid), a.lbDrel / 10.0),
      "rf": (bool(a.rfDrelValid), a.rfDrel / 10.0),
      "rb": (bool(a.rbDrelValid), a.rbDrel / 10.0),
    },
  }
  return d


def _radar_side_leads(sm) -> dict:
  """原车前雷达的侧向目标（`radarState.leadLeft` / `leadRight`）。

  UI 的 SubMaster 本来就订阅了 radarState，直接取用，单位就是米。
  注意用 alive 而不是 valid 当门控：radarState.valid 反映的是雷达 CAN 错误
  状态（本车前雷达走另一条链路，经常为 False），但 leadLeft/leadRight 本身
  仍然有效 —— 用 valid 会让距离永远不显示。目标有没有车看 lead.present
  （capnp 里叫 present，carrot 原版写的 status 是旧字段名，恒为 False）。

  :return: ``{"left": (是否有目标, 纵向距离 m), "right": (...)}``
  """
  out = {"left": (False, 0.0), "right": (False, 0.0)}
  try:
    if sm is None or not (sm.alive.get("radarState", False) or sm.valid.get("radarState", False)):
      return out
    radar = sm["radarState"]
    for side, key in (("left", "leadLeft"), ("right", "leadRight")):
      lead = getattr(radar, key, None)
      if lead is not None and (getattr(lead, "present", False) or getattr(lead, "status", False)):
        out[side] = (True, float(getattr(lead, "dRel", 0.0) or 0.0))
  except Exception:
    pass
  return out


def _icon_color(b: dict) -> rl.Color:
  """按来源配色：激光=蓝，车身=紫，摄像头=红。"""
  if b["lidar"]:
    return ICON_BLUE
  if b["car"]:
    return ICON_PURPLE
  return ICON_RED


# ---------------------------------------------------------------- 绘制
_draw_err_logged = False


def safe_draw_amapnavi_hud(rect: rl.Rectangle, sm=None) -> None:
  """给 upstream 用的唯一入口：任何异常都不允许影响 UI 主循环。

  曾因一个 KeyError 让 UI 每帧抛异常、被 manager 反复拉起。这里统一兜底，
  同一类错误只打印一次，避免刷日志。
  """
  global _draw_err_logged
  try:
    draw_amapnavi_hud(rect, sm)
  except Exception as e:
    if not _draw_err_logged:
      _draw_err_logged = True
      print(f"[amapnavi] overlay draw failed: {type(e).__name__}: {e}")


def draw_amapnavi_hud(rect: rl.Rectangle, sm=None) -> None:
  """在主 HUD 之后调用。图标分列车速左右两侧，中间保持空白。"""
  d = _read(sm)
  if d is None:
    return

  has_any = (d["ext_state"] > 0 or d["ext_blinker"] > 0
             or d["device"]["left"] or d["device"]["right"]
             or d["front"]["left"] or d["front"]["right"]
             or d["lead"]["left"][0] or d["lead"]["right"][0]
             or any(v for side in SIDES for v in d["blind"][side].values())
             or any(d["dist"][k][0] for k in d["dist"]))
  if not has_any:
    return

  center_x = rect.x + rect.width / 2
  y_front, y_lidar = ROW_YS

  # ---------------- 第一行：原车前雷达（前盲区 / 侧前目标）----------------
  for side in SIDES:
    cx = _safe_cx(center_x, side)
    lead_valid, lead_dist = d["lead"][side]
    if d["front"][side]:
      # 判定为前盲区 → 黄实心圆 + 向上红箭头
      _circle(cx, y_front, RADIUS, ICON_YELLOW)
      _arrow(cx, y_front, "up", ARROW_RED)
    elif lead_valid:
      # 有原车雷达侧前目标但未判为盲区 → 浅底粗黄圈（不带箭头）
      _ring(cx, y_front, RADIUS, LINE_YELLOW)
    if lead_valid:
      # 距离文字：格式/颜色/黑底与第二行四角激光距离保持一致
      text_x = cx + (-1 if side == "left" else 1) * (RADIUS + DIST_TEXT_OFFSET_X)
      align = "right_center" if side == "left" else "left_center"
      _text_bg(f"{lead_dist:.1f}", text_x, y_front, DIST_FONT_SIZE, DIST_TEXT_YELLOW, align)

  # ---------------- 第二行：四角激光/摄像头 + 距离 ----------------
  for side in SIDES:
    cx = _safe_cx(center_x, side)
    b = d["blind"][side]

    front_corner, rear_corner = ("lf", "lb") if side == "left" else ("rf", "rb")
    text_x = cx + (-1 if side == "left" else 1) * (RADIUS + DIST_TEXT_OFFSET_X)
    align = "right_center" if side == "left" else "left_center"
    f_valid, f_dist = d["dist"][front_corner]
    r_valid, r_dist = d["dist"][rear_corner]
    if f_valid:
      _text_bg(f"{f_dist:.1f}", text_x, y_lidar - DIST_TEXT_OFFSET_Y,
               DIST_FONT_SIZE, DIST_TEXT_YELLOW, align)
    if r_valid:
      _text_bg(f"{r_dist:.1f}", text_x, y_lidar + DIST_TEXT_OFFSET_Y,
               DIST_FONT_SIZE, DIST_TEXT_YELLOW, align)

    # 判出盲区 → 实心圆 + 箭头；
    # 激光雷达在线但当前没有盲区 → 浅底 + 粗蓝环（和参考分支 carrot-wip-merge 一致）。
    # 两者样式区分明显：实心圆=真的报了盲区，空心蓝环=设备在线、当前无目标。
    if b["combined"] or b["lidar"] or b["car"] or b["front"] or b["rear"]:
      _circle(cx, y_lidar, RADIUS, _icon_color(b))
      if b["front"]:
        _arrow(cx, y_lidar, "up", ARROW_RED)
      if b["rear"]:
        _arrow(cx, y_lidar, "down", ARROW_RED)
      if not (b["front"] or b["rear"]):
        _arrow(cx, y_lidar, side, ARROW_RED)
    elif d["device"][side] & DEVICE_LIDAR:
      _ring(cx, y_lidar, RADIUS, ICON_BLUE)

    # 实线：靠近车辆一侧的黄色竖条
    if b["lane"]:
      bar_x = (cx + RADIUS + 6) if side == "left" else (cx - RADIUS - 6 - SOLID_BAR_WIDTH)
      rl.draw_rectangle(int(bar_x), int(y_lidar - RADIUS), int(SOLID_BAR_WIDTH), int(RADIUS * 2), LINE_YELLOW)

    # 外挂转向灯图标：转向灯板**实际**在打该侧灯时才显示（闪烁节奏与 c3-dev 一致），
    # 位置固定在车速「减速停车」提示框下方居中，不占用左右雷达图标区域。
    if d["ext_blinker"] == (BLINKER_LEFT if side == "left" else BLINKER_RIGHT):
      draw_turn_lamp(center_x, side == "left")

  # ---------------- 外挂客户端数量徽标 ----------------
  # 放在左列（激光）图标正下方：距圆心 18px，右侧避开「左后距离」文字（右对齐到 cx-76）
  if d["ext_state"] > 0:
    bx = _safe_cx(center_x, "left") - BADGE_W / 2
    by = y_lidar + RADIUS + 18
    rl.draw_rectangle_rounded(rl.Rectangle(bx, by, BADGE_W, BADGE_H), 0.4, 8, BADGE_OK)
    text = f"D{d['ext_state']}"
    tw = rl.measure_text(text, 34)
    rl.draw_text(text, int(bx + (BADGE_W - tw) / 2), int(by + 5), 34, rl.WHITE)
