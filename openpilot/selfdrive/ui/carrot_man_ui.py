"""carrot_man 导航信息框（右下角）。

数据来源：``carrotMan`` cereal —— 由 ``selfdrive/carrot/amapnavi/carrot_man.py``
把 App 从 UDP 7706 发来的导航 JSON 解析后发布。

版式参照 carrot-wip 的 ``hud_renderer._draw_turn_info_hud``，按需求精简掉
「到达时间」那一行。框宽按内容自适应，文字超宽自动截断，保证不溢出框外：

    ┌────────────────────────────────────────┐
    │ S19梅汕高速                   166.6km  │  ← TBT 主文本 / 剩余里程
    │ ↑ 200m                    G35济广高速  │  ← 转向图标+距离 / 当前路名
    └────────────────────────────────────────┘

关于中文：raylib 的字体是按"码点子集"加载的，集合里没有的字会被渲染成 "?"。
框架自带的 CJK 回退字体只包含"翻译文件里出现过的字"，App 下发的路名（樟树塘
立交）不在里面，所以这里自己加载一份 CJK 字体，并把用到的字动态补进去。

说明：
  * 本模块自包含，只依赖 pyray，不改 hud_renderer 的绘图逻辑。
  * 转向图标没有图片资源（carrot 用 PNG 贴图），这里用几何图形画。
  * 数据过期（App 停止下发超过 3 秒）时整块变暗，而不是突然消失，避免闪烁。
"""

import math
import os
import time
import traceback
from importlib.resources import as_file, files

import pyray as rl

from openpilot.common.constants import CV
from openpilot.selfdrive.controls.lib.nav_turn_speed import NavTurnSpeedLimiter

# ---- 日志（这些进程的 stdout 不进 journal，必须写文件才能看到）----
LOG_FILE = "/tmp/carrot_man_ui.log"


def _log(msg: str) -> None:
  try:
    with open(LOG_FILE, "a") as f:
      f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
  except OSError:
    pass


# ---- 字体 ----
FONT_DIR = files("openpilot.selfdrive").joinpath("assets", "fonts")
# 用框架自己那款 CJK 字体：实测 NotoSansCJKsc-Regular 里部分字形（瓦溪龙等）
# 会被 raylib 渲染成 "?"，而 SourceHanSansSC-Bold 就正常（界面里的"最大"就是它）。
CJK_FONT_FILE = "SourceHanSansSC-Bold.otf"
CJK_BASE_SIZE = 48          # 与框架的 CJK 回退字体一致（base size 48）

# 常见导航用字：预先塞进字形集，避免每换一个路名就重建字体。
# 注意：raylib 的字体图集按码点数分配空间，塞得太多会把后面的字挤掉（渲染成 ?）。
# 这里保持一个小而常用的集合，实际用到的字由 _font_for 动态补。
COMMON_CHARS = "路立交高速桥隧道匝道东西南北中大小城市省区县街广场环岛左右转直行"

_known_chars = set(COMMON_CHARS)
_font_cache: dict = {"font": None, "codepoints": 0}


def _font_for(texts):
  """按需要的中文字符集加载 CJK 字体。

  字形集合只增不减 —— 只有出现真正的新字时才重建（实测 20~80ms，
  3000 码点也只要 400ms、图集 32MB）。
  base size 取 48，与框架的 CJK 回退一致，所以显示大小和 UI 里其它中文相同；
  测量和绘制用同一个 size，不走框架那套 1.3x / FONT_SCALE 补偿。
  """
  need = set()
  for t in texts:
    for c in t:
      if ord(c) > 0x2000:          # 只关心非 ASCII
        need.add(c)

  font = _font_cache["font"]
  if font is not None and need.issubset(_known_chars):
    return font

  new_chars = need - _known_chars
  _known_chars.update(need)
  codepoints = sorted(set(range(32, 127)) | {ord(c) for c in _known_chars})
  buf = rl.ffi.new("int[]", codepoints)
  with as_file(FONT_DIR) as fspath:
    new_font = rl.load_font_ex((fspath / CJK_FONT_FILE).as_posix(), CJK_BASE_SIZE,
                               rl.ffi.cast("int *", buf), len(codepoints))
  rl.gen_texture_mipmaps(new_font.texture)
  rl.set_texture_filter(new_font.texture, rl.TextureFilter.TEXTURE_FILTER_TRILINEAR)

  old_font = _font_cache["font"]
  _font_cache["font"] = new_font
  _font_cache["codepoints"] = len(codepoints)
  if old_font is not None:
    try:
      rl.unload_font(old_font)
    except Exception:
      pass
  _log(f"重建字体: 新增 {len(new_chars)} 字 [{''.join(sorted(new_chars))}] "
       f"共 {len(codepoints)} 码点 图集 {new_font.texture.width}x{new_font.texture.height}")
  return new_font


# 字体真正的坑不在这里，而在绘制入口：框架把 rl.draw_text_ex 换掉了，
# 中文环境下会强制改用它的 CJK 回退字体（只含翻译文件里出现过的字），
# 所以 App 下发的任意路名都被画成 ?。见 raw_draw_text_ex。


# ---- 版式 ----
DEBUG_EDGE = False         # 调试标线（品红竖线），排查测宽用，平时关掉
BOX_MIN_W = 470.0
BOX_MAX_W = 780.0
BOX_H = 166.0
MARGIN_R = 40.0          # 距屏幕右边缘
MARGIN_B = 30.0          # 距屏幕下边缘
PAD_X = 38.0             # 框内左右留白（右侧文字离框边更远一点）
GAP_X = 24.0             # 左右两列之间
ROUNDNESS = 0.16
SEGMENTS = 10

BG_COLOR = rl.Color(0, 0, 0, 130)
BORDER_COLOR = rl.Color(255, 255, 255, 90)
STALE_ALPHA = 0.45       # 数据过期时整体透明度

# carrotMan 在 services.py 里频率是 0（按需服务），SubMaster 的 alive/valid
# 恒为 True，消息停了也不会变。所以“数据还在不在更新”只能自己按消息时间判断。
CARROT_MAN_STALE_S = 1.0   # 超过 1s 没有新消息 → 整块变暗（防止抖闪）
CARROT_MAN_HIDE_S = 10.0   # 超过 10s 没有新消息 → 直接不画（App 已经不在了）

TEXT_MAIN_SIZE = 56      # TBT 主文本（"S19梅汕高速"）
TEXT_SUB_SIZE = 40       # 转向距离 / 剩余里程
TEXT_ROAD_SIZE = 40      # 当前路名

COLOR_MAIN = rl.Color(255, 255, 255, 255)
COLOR_SUB = rl.Color(235, 235, 235, 235)
COLOR_ROAD = rl.Color(205, 205, 205, 225)

ICON_SIZE = 62.0         # 转向图标尺寸

# 转向类型（carrot 的 xTurnInfo 编码，见 carrot_serv.turn_type_mapping）
TURN_STRAIGHT = 0        # 直行 / 通知类
TURN_LEFT = 1
TURN_RIGHT = 2
TURN_LANE_LEFT = 3       # 左岔路 / 左变道
TURN_LANE_RIGHT = 4      # 右岔路 / 右变道
TURN_ROUNDABOUT = 5
TURN_TG = 6
TURN_UTURN = 7
TURN_ARRIVE = 8


# ------------------------------------------------------------------ 工具
# 框架在 app 启动时把 rl.draw_text_ex 换成了自己的实现（_patch_text_functions）：
#   * 中文环境下不管传什么字体，一律换成它的 CJK 回退字体
#   * 字号再乘 1.3（CJK）和 FONT_SCALE
# 结果是我们自建的字体被完全忽略 —— 回退字体只含"翻译文件里出现过的字"，
# App 下发的任意路名（梅、隧、溪、岚…）就全画成 ?。
# 所以这里绕过 patch，直接用 raylib 的原始函数；测量和绘制也就一致了
# （以前那个 1.25 的宽度补偿就是给 patch 的 1.3×1.242 兜底的，现在不需要）。
_raw_draw_text_ex = rl.draw_text_ex


def raw_draw_text_ex(font, text, position, size, spacing, color) -> None:
  """绕开框架 patch 的绘制。每次调用时重新取，防止 patch 在 import 之后才装上。"""
  fn = getattr(rl, "_orig_draw_text_ex", _raw_draw_text_ex)
  fn(font, text, position, size, spacing, color)


def _text_width(font, text, size) -> float:
  return rl.measure_text_ex(font, text, size, 0).x


def _fit_text(text, font, size, max_w) -> str:
  """超宽就截断并加省略号，保证不会溢出框外。"""
  if not text or max_w <= 0:
    return ""
  limit = max_w - 4          # 留余量：测量宽度和实际绘制宽度可能差几个像素
  if _text_width(font, text, size) <= limit:
    return text
  ell = "…"
  ell_w = _text_width(font, ell, size)
  out = ""
  for ch in text:
    if _text_width(font, out + ch, size) + ell_w > limit:
      break
    out += ch
  return (out + ell) if out else ""


def _draw_text(font, text, x, y, size, color, align="left", top=False, limit_right=None) -> None:
  """画一行字。

  align: left / right / center；top=True 时 y 是顶边，否则是垂直中心；
  limit_right 给定时保证文字右边界不超过它（再兜一层，防止超出框外）。
  """
  if not text:
    return
  w = _text_width(font, text, size)
  h = rl.measure_text_ex(font, text, size, 0).y
  if align == "right":
    tx = x - w
  elif align == "center":
    tx = x - w / 2
  else:
    tx = x
  if limit_right is not None and tx + w > limit_right:
    tx = limit_right - w
    if tx < x - w:          # 实在放不下就不画，避免溢出
      return
  ty = y if top else y - h / 2
  raw_draw_text_ex(font, text, rl.Vector2(tx, ty), size, 0, color)


def _fmt_dist(dist_m: int, metric: bool) -> str:
  """距离格式化。"""
  if dist_m is None or dist_m <= 0:
    return ""
  if metric:
    return f"{dist_m} m" if dist_m < 1000 else f"{dist_m / 1000.0:.1f}km"
  ft = dist_m * 3.28084
  return f"{int(ft)} ft" if ft < 1609 else f"{ft / 1609.344:.1f}mi"


# ------------------------------------------------------------- 目标速度徽标
# 规划器最终取的最小目标速度，以及是谁在限制它。longitudinalPlanSP 本身已经带 SP 侧
# 速度域的 min（设定 / 视觉弯道 / 地图 / 限速辅助 / 红绿灯停止线）；导航转弯限速是在
# SP 之后才压下去的，所以这里用同一份 NavTurnSpeedLimiter 再算一次包络（同一套常量，
# 不会和规划器漂移）。
TARGET_SOURCES = {
  "cruise": "设定",
  "sccVision": "弯道",
  "sccMap": "地图",
  "speedLimitAssist": "限速",
  "trafficStop": "停止线",
}
KPH_TO_MPH = 0.621371
BADGE_FONT_SIZE = 55
BADGE_PAD_X = 35.0
BADGE_PAD_Y = 14.0
BADGE_GAP = 10.0            # 与导航框之间的间距
BADGE_BG = rl.Color(255, 176, 32, 235)   # 与限速/警告同色系
BADGE_FG = rl.Color(0, 0, 0, 255)

_turn_limiter = NavTurnSpeedLimiter()


def _target_speed(sm):
  """返回 (显示单位的目标速度, 来源文案, 显示单位的设定速度)。

  速度为 0 表示这个限制没有"目标速度"可言（跟车 / 模型 / 停止线），只报来源。
  """
  from openpilot.selfdrive.ui.ui_state import ui_state, UIStatus
  if sm is None or ui_state.status != UIStatus.ENGAGED or not ui_state.has_longitudinal_control:
    return 0.0, "", 0.0
  try:
    cs = sm["carState"]
    v_set_kph = float(cs.vCruiseCluster) or float(cs.vCruise)
  except Exception:
    return 0.0, "", 0.0
  if v_set_kph <= 0.0:
    return 0.0, "", 0.0

  v_set = v_set_kph if ui_state.is_metric else v_set_kph * KPH_TO_MPH
  conv = CV.MS_TO_KPH if ui_state.is_metric else CV.MS_TO_MPH

  speed, label = 0.0, ""
  if sm.alive.get("longitudinalPlanSP", False):
    sp = sm["longitudinalPlanSP"]
    v_target = float(sp.vTarget)
    if v_target > 0.1:
      src = str(sp.longitudinalPlanSource)
      speed, label = v_target * conv, TARGET_SOURCES.get(src, src)

  # 导航转弯：规划器是在 SP 取 min 之后再压的，这里用同一个限速器补算
  try:
    _turn_limiter.update(sm, v_set_kph * CV.KPH_TO_MS)
    cap = _turn_limiter.cap_mps * conv
    if _turn_limiter.active and (speed <= 0.0 or cap < speed - 0.05):
      speed, label = cap, {"fork": "分叉", "sdi": "测速"}.get(_turn_limiter.reason, "转弯")
  except Exception:
    pass

  # 加速度域（跟车 / 模型 / 停止线）接管时没有目标速度，只报原因
  if sm.alive.get("longitudinalPlan", False):
    accel_src = str(sm["longitudinalPlan"].longitudinalPlanSource)
    if accel_src.startswith("lead"):
      return 0.0, "跟车", v_set
    if accel_src == "e2e":
      return 0.0, "模型", v_set
    if accel_src == "trafficStop":
      return 0.0, "停止线", v_set
  return speed, label, v_set


def draw_target_speed_hud(rect, sm=None) -> None:
  """导航框正上方的一枚橙色胶囊：谁把目标速度压到了设定速度以下。

  只在 engaged 且目标确实低于设定速度时出现，平时不占屏。
  """
  speed, label, v_set = _target_speed(sm)
  if not label:
    return
  if speed > 0.0 and speed >= v_set - 1.0:
    return

  text = f"目标 {round(speed)} {label}" if speed > 0.0 else f"减速 {label}"
  font = _font_for([text])
  text_w = _text_width(font, text, BADGE_FONT_SIZE)
  text_h = rl.measure_text_ex(font, text, BADGE_FONT_SIZE, 0).y
  box_w = text_w + BADGE_PAD_X * 2
  box_h = text_h + BADGE_PAD_Y * 2
  box_x = rect.x + rect.width - MARGIN_R - box_w
  box_y = rect.y + rect.height - MARGIN_B - BOX_H - BADGE_GAP - box_h

  rl.draw_rectangle_rounded(rl.Rectangle(box_x, box_y, box_w, box_h), 0.35, 8, BADGE_BG)
  raw_draw_text_ex(font, text, rl.Vector2(box_x + BADGE_PAD_X, box_y + BADGE_PAD_Y),
                   BADGE_FONT_SIZE, 0, BADGE_FG)


def _arrow_tip(cx: float, cy: float, angle_deg: float, length: float, width: float, color) -> None:
  """画一个箭头尖。角度约定：0=上，90=右，180=下，270=左。

  注意顶点顺序：raylib 的 draw_triangle 要求逆时针绕序，否则会被背面剔除
  画不出来（之前箭头尖全是这样消失的）。
  """
  a = math.radians(angle_deg)
  tip_x = cx + math.sin(a) * length / 2
  tip_y = cy - math.cos(a) * length / 2
  base_x = cx - math.sin(a) * length / 2
  base_y = cy + math.cos(a) * length / 2
  rx = math.cos(a) * width / 2
  ry = math.sin(a) * width / 2
  rl.draw_triangle(
    rl.Vector2(tip_x, tip_y),
    rl.Vector2(base_x - rx, base_y - ry),   # 逆时针：先左后右
    rl.Vector2(base_x + rx, base_y + ry),
    color,
  )


def _arrow_stem(cx: float, cy: float, size: float, color) -> None:
  """箭头的竖杆（从圆心往下）。"""
  stem_w = size * 0.15
  rl.draw_rectangle(int(cx - stem_w / 2), int(cy - size * 0.05),
                    int(stem_w), int(size * 0.52), color)


def _draw_turn_icon(font, turn_info: int, cx: float, cy: float, size: float, color) -> None:
  """转向图标（纯几何，替代 carrot 的 PNG 贴图）。

  0 直行 / 1 左转 / 2 右转 / 3 左变道 / 4 右变道 / 5 环岛 / 7 掉头 / 8 到达
  """
  if turn_info == TURN_STRAIGHT:
    # 直行：竖杆 + 朝上的箭头
    _arrow_stem(cx, cy, size, color)
    _arrow_tip(cx, cy - size * 0.18, 0, size * 0.40, size * 0.36, color)

  elif turn_info in (TURN_LEFT, TURN_RIGHT):
    _arrow_stem(cx, cy, size, color)
    arm_len = size * 0.40
    if turn_info == TURN_LEFT:
      rl.draw_rectangle(int(cx - arm_len - size * 0.075), int(cy - size * 0.05 - size * 0.075),
                        int(arm_len), int(size * 0.15), color)
      _arrow_tip(cx - arm_len - size * 0.075, cy - size * 0.05, 270, size * 0.36, size * 0.32, color)
    else:
      rl.draw_rectangle(int(cx - size * 0.075), int(cy - size * 0.05 - size * 0.075),
                        int(arm_len), int(size * 0.15), color)
      _arrow_tip(cx + arm_len + size * 0.075, cy - size * 0.05, 90, size * 0.36, size * 0.32, color)

  elif turn_info == TURN_LANE_LEFT:
    # 左变道：斜向左上的箭头
    _arrow_tip(cx, cy, 315, size * 0.82, size * 0.44, color)

  elif turn_info == TURN_LANE_RIGHT:
    _arrow_tip(cx, cy, 45, size * 0.82, size * 0.44, color)

  elif turn_info == TURN_ROUNDABOUT:
    r = size * 0.34
    try:
      rl.draw_ring(rl.Vector2(cx, cy), r - size * 0.14, r, 0, 360, 32, color)
    except Exception:
      rl.draw_circle(int(cx), int(cy), int(r), color)
    _arrow_tip(cx + r * 0.75, cy - r * 0.75, 225, size * 0.3, size * 0.26, color)

  elif turn_info == TURN_UTURN:
    # 掉头：竖杆 + 朝下的箭头（U 形）
    _arrow_stem(cx, cy, size, color)
    _arrow_tip(cx, cy - size * 0.22, 180, size * 0.42, size * 0.34, color)

  elif turn_info == TURN_TG:
    _draw_text(font, "TG", cx, cy + size * 0.12, 28, color, align="center")

  elif turn_info == TURN_ARRIVE:
    _draw_text(font, "目的地", cx, cy + size * 0.12, 26, color, align="center")


# ------------------------------------------------------------------ 数据
def _read(sm):
  """从 carrotMan 消息里取出要显示的内容。

  注意：CarrotMan 里没有 szNearDirName / szFarDirName（carrot 的 schema 里也没有，
  那两个字段只存在它的 CarrotServ 内存对象里），读不存在的字段会抛
  AttributeError 导致整个框画不出来，所以这里只用 schema 里真实有的字段。
  """
  if sm is None or not sm.alive.get("carrotMan", False):
    return None

  # carrotMan 是 0 频率的按需服务，alive 恒为 True；而原来的 "fresh" 只看
  # App 自己报的 vehicleNaviActive —— App 直接挂掉时最后一条消息里它仍是 True，
  # 导航框会一直亮着不消失。这里改成按消息时间判定：
  # 1s 没更新开始变暗，10s 没更新直接不画。
  age = time.monotonic() - sm.recv_time.get("carrotMan", 0.0)
  if age > CARROT_MAN_HIDE_S:
    return None

  cm = sm["carrotMan"]

  def _s(v):
    return str(v) if v else ""

  def _i(v):
    try:
      return int(v)
    except Exception:
      return 0

  data = {
    "main_text": _s(cm.szTBTMainText),          # TBT 主文案，如"S19梅汕高速"
    "road_name": _s(cm.szPosRoadName),           # 当前路名
    "sdi_descr": _s(cm.szSdiDescr),              # SDI 描述（目前为空）
    "turn_info": _i(cm.xTurnInfo),
    "turn_dist_m": _i(cm.xDistToTurn),
    "go_dist_m": _i(cm.nGoPosDist),
    "fresh": bool(cm.vehicleNaviActive) and age < CARROT_MAN_STALE_S,
  }
  if not any((data["main_text"], data["road_name"], data["sdi_descr"],
              data["turn_info"] >= 0, data["go_dist_m"] > 0)):
    return None
  return data


def _read_nav_instruction(sm):
  """V2 模式下 carrotMan 只剩心跳，TBT 回退到 phone_navi 的 navInstruction。"""
  if sm is None or not sm.valid.get("navInstruction", False):
    return None
  age = time.monotonic() - sm.recv_time.get("navInstruction", 0.0)
  if age > CARROT_MAN_HIDE_S:
    return None
  ni = sm["navInstruction"]
  main_text = str(getattr(ni, "maneuverPrimaryText", "") or "")
  road_name = str(getattr(ni, "maneuverSecondaryText", "") or "")
  if not main_text and not road_name:
    return None
  maneuver_type = str(getattr(ni, "maneuverType", "") or "").lower()
  modifier = str(getattr(ni, "maneuverModifier", "") or "").lower()
  if maneuver_type == "rotary":
    turn_info = TURN_ROUNDABOUT
  elif "uturn" in modifier:
    turn_info = TURN_UTURN
  elif "left" in modifier:
    turn_info = TURN_LEFT
  elif "right" in modifier:
    turn_info = TURN_RIGHT
  else:
    turn_info = TURN_STRAIGHT
  return {
    "main_text": main_text,
    "road_name": road_name,
    "sdi_descr": "",
    "turn_info": turn_info,
    "turn_dist_m": int(getattr(ni, "maneuverDistance", 0) or 0),
    "go_dist_m": int(getattr(ni, "distanceRemaining", 0) or 0),
    "fresh": age < CARROT_MAN_STALE_S,
  }


# ------------------------------------------------------------------ 绘制
_draw_err_logged = False
_last_log = 0.0


def safe_draw_carrot_man_hud(rect: rl.Rectangle, sm=None) -> None:
  """给 hud_renderer 用的入口：任何异常都不允许影响 UI 主循环。"""
  global _draw_err_logged
  try:
    draw_carrot_man_hud(rect, sm)
    draw_target_speed_hud(rect, sm)
  except Exception as e:
    if not _draw_err_logged:
      _draw_err_logged = True
      _log(f"draw failed: {type(e).__name__}: {e}\n{traceback.format_exc()}")


def draw_carrot_man_hud(rect: rl.Rectangle, sm=None) -> None:
  """右下角导航信息框（宽度按内容自适应）。"""
  global _last_log

  data = _read(sm)
  if data is None:
    data = _read_nav_instruction(sm)
  if data is None:
    return

  from openpilot.selfdrive.ui.ui_state import ui_state
  metric = bool(ui_state.is_metric)

  # 先把所有要画的文字算出来，再按需要的字形加载字体
  main_text = data["main_text"]
  go_text = _fmt_dist(data["go_dist_m"], metric)
  turn_text = _fmt_dist(data["turn_dist_m"], metric) if data["turn_info"] >= 0 else ""
  road_name = data["road_name"]

  font = _font_for([main_text, go_text, turn_text, road_name])

  now = time.monotonic()
  if now - _last_log > 2.0:
    _last_log = now
    missing = [c for c in (main_text + road_name) if ord(c) > 0x2000 and c not in _known_chars]
    _log(f"帧: 主={main_text!r} 路={road_name!r} 转向={data['turn_info']} "
         f"码点={_font_cache['codepoints']} 缺字={missing}")
    _log(f"  测宽: 主={_text_width(font, main_text, TEXT_MAIN_SIZE):.1f} "
         f"路={_text_width(font, road_name, TEXT_ROAD_SIZE):.1f} "
         f"(size {TEXT_MAIN_SIZE}/{TEXT_ROAD_SIZE})")

  # 量宽度 → 决定框宽 → 必要时截断文字
  main_w = _text_width(font, main_text, TEXT_MAIN_SIZE) if main_text else 0.0
  go_w = _text_width(font, go_text, TEXT_SUB_SIZE) if go_text else 0.0
  turn_w = _text_width(font, turn_text, TEXT_SUB_SIZE) if turn_text else 0.0
  road_w = _text_width(font, road_name, TEXT_ROAD_SIZE) if road_name else 0.0

  has_icon = True
  # App 没给转向信息（xTurnInfo=-1）时按直行画箭头
  icon_turn = data["turn_info"] if data["turn_info"] >= 0 else TURN_STRAIGHT
  icon_w = ICON_SIZE + 12 if has_icon else 0.0

  row1_w = main_w + (GAP_X + go_w if go_text else 0.0)
  row2_w = icon_w + turn_w + (GAP_X + road_w if road_name else 0.0)
  box_w = min(max(max(row1_w, row2_w) + PAD_X * 2, BOX_MIN_W), BOX_MAX_W)

  # 框内可用宽度 = 框宽 - 左右留白。每一段文字按"同排另一段占掉的宽度"算可用宽度，
  # 超出就截断，保证任何情况下都不会画到框外。
  inner_w = box_w - PAD_X * 2
  left_w = icon_w + turn_w

  if go_text:
    go_text = _fit_text(go_text, font, TEXT_SUB_SIZE,
                        inner_w - (main_w + GAP_X if main_text else 0.0))
  if road_name:
    road_name = _fit_text(road_name, font, TEXT_ROAD_SIZE, inner_w - left_w - GAP_X)
  if main_text:
    main_text = _fit_text(main_text, font, TEXT_MAIN_SIZE,
                          inner_w - (GAP_X + _text_width(font, go_text, TEXT_SUB_SIZE) if go_text else 0.0))

  alpha = 1.0 if data["fresh"] else STALE_ALPHA

  box_x = rect.x + rect.width - box_w - MARGIN_R
  box_y = rect.y + rect.height - BOX_H - MARGIN_B
  box = rl.Rectangle(int(box_x), int(box_y), int(box_w), int(BOX_H))
  inner_right = box_x + box_w - PAD_X     # 框内右边界（文字右端最多到这）

  def _c(color):
    """按数据新鲜度调透明度。"""
    return rl.Color(color.r, color.g, color.b, int(color.a * alpha))

  rl.draw_rectangle_rounded(box, ROUNDNESS, SEGMENTS, _c(BG_COLOR))
  rl.draw_rectangle_rounded_lines_ex(box, ROUNDNESS, SEGMENTS, 2, _c(BORDER_COLOR))

  # 第一行：TBT 主文本（左） + 剩余里程（右）
  row1_top = box_y + 12
  if main_text:
    _draw_text(font, main_text, box_x + PAD_X, row1_top, TEXT_MAIN_SIZE, _c(COLOR_MAIN), top=True)
  if go_text:
    _draw_text(font, go_text, inner_right, row1_top + 10, TEXT_SUB_SIZE, _c(COLOR_SUB),
               align="right", top=True, limit_right=inner_right)

  # 第二行：转向图标 + 转向距离（左） + 当前路名（右）
  row2_y = box_y + BOX_H * 0.66
  if has_icon:
    _draw_turn_icon(font, icon_turn, box_x + PAD_X + ICON_SIZE / 2, row2_y, ICON_SIZE, _c(COLOR_MAIN))
    if turn_text:
      _draw_text(font, turn_text, box_x + PAD_X + ICON_SIZE + 12, row2_y, TEXT_SUB_SIZE, _c(COLOR_MAIN))
  if road_name:
    _draw_text(font, road_name, inner_right, row2_y, TEXT_ROAD_SIZE, _c(COLOR_ROAD),
               align="right", limit_right=inner_right)

  if DEBUG_EDGE:
    # 品红色竖线 = 文字右端"应该"到的位置，用来核对测宽和实际绘制是否一致。
    rl.draw_rectangle(int(inner_right) - 1, int(box_y), 2, int(BOX_H), rl.Color(255, 0, 255, 255))
