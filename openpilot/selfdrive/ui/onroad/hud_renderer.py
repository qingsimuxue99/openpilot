import math
import time
import pyray as rl
from dataclasses import dataclass
from openpilot.common.constants import CV
from openpilot.selfdrive.carrot.deceleration_source import (
  deceleration_source_presentation,
  external_navigation_connected,
  format_vehicle_navi_junction,
)
from openpilot.selfdrive.ui.amapnavi_overlay import draw_bsd_panel, draw_ext_state_badge, ext_state_from
from openpilot.selfdrive.ui.big_model_badge import progress_info
from openpilot.selfdrive.ui.carrot_gps_badge import draw_phone_gps_badge
from openpilot.selfdrive.ui.onroad.exp_button import ExpButton
from openpilot.selfdrive.ui.onroad.modern_instrument import MODERN, ModernInstrument, instrument_mode
from openpilot.selfdrive.ui.ui_state import ui_state, UIStatus
from openpilot.selfdrive.ui.egpu_display import egpu_stat_colors
from openpilot.system.hardware.usbgpu import usbgpu_badge_state
from openpilot.system.ui.lib.application import font_fallback, font_with_glyphs, gui_app, FontWeight
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.lib.text_draw import draw_text_ui_style
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.rec_button import RecButton
from openpilot.system.ui.lib.overlay_cache import OverlayLayer, DisplayClock

# Constants
SET_SPEED_NA = 255
KM_TO_MILE = 0.621371
CRUISE_DISABLED_CHAR = '–'
CRUISE_SPEED_ANIMATION_START = 120
CRUISE_SPEED_ANIMATION_MAX = 100
CRUISE_SPEED_ANIMATION_STEP = 12
CRUISE_SPEED_ANIMATION_START_SIZE = 300
HUD_PARAM_REFRESH_INTERVAL = 1.0
# eGPU 铭牌第三行的阴影。主字与柔光颜色按温度/功率分档，见 egpu_display.py
EGPU_STAT_SHADOW = rl.Color(0, 0, 0, 150)
# 日期里的周几：msgid 用英文缩写，各语言在 translations/app_*.po 里翻译，
# 不再硬编码韩文，中文/英文界面才不会露出韩文。
WEEKDAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")


@dataclass(frozen=True)
class UIConfig:
  header_height: int = 300
  border_size: int = 30
  button_size: int = 192
  set_speed_width_metric: int = 200
  set_speed_width_imperial: int = 172
  set_speed_height: int = 204
  wheel_icon_size: int = 144


@dataclass(frozen=True)
class FontSizes:
  current_speed: int = 176
  speed_unit: int = 66
  max_speed: int = 40
  set_speed: int = 90


@dataclass(frozen=True)
class Colors:
  WHITE = rl.WHITE
  DISENGAGED = rl.Color(145, 155, 149, 255)
  OVERRIDE = rl.Color(145, 155, 149, 255)  # Added
  ENGAGED = rl.Color(128, 216, 166, 255)
  DISENGAGED_BG = rl.Color(0, 0, 0, 153)
  OVERRIDE_BG = rl.Color(145, 155, 149, 204)
  ENGAGED_BG = rl.Color(128, 216, 166, 204)
  GREY = rl.Color(166, 166, 166, 255)
  DARK_GREY = rl.Color(114, 114, 114, 255)
  BLACK_TRANSLUCENT = rl.Color(0, 0, 0, 166)
  WHITE_TRANSLUCENT = rl.Color(255, 255, 255, 200)
  BORDER_TRANSLUCENT = rl.Color(255, 255, 255, 75)
  HEADER_GRADIENT_START = rl.Color(0, 0, 0, 114)
  HEADER_GRADIENT_END = rl.BLANK
  CARROT_GREEN = rl.Color(0, 203, 0, 255)
  BLACK_90 = rl.Color(0, 0, 0, 90)
  RED_180 = rl.Color(255, 0, 0, 180)
  GREEN_190 = rl.Color(0, 255, 0, 190)
  GREEN_200 = rl.Color(0, 255, 0, 200)
  GREEN_210 = rl.Color(0, 255, 0, 210)
  BLUE_210 = rl.Color(0, 120, 255, 210)
  VEHICLE_NAVI_LAVENDER = rl.Color(199, 125, 255, 230)
  RED_200 = rl.Color(255, 0, 0, 200)
  RED_210 = rl.Color(255, 0, 0, 210)
  YELLOW_210 = rl.Color(255, 255, 0, 210)
  WHITE_210 = rl.Color(255, 255, 255, 210)
  WHITE_220 = rl.Color(255, 255, 255, 220)
  TPMS_LOW = rl.Color(255, 90, 90, 220)
  ORANGE_200 = rl.Color(255, 165, 0, 200)
  ORANGE_230 = rl.Color(255, 165, 0, 230)
  EXTERNAL_NAVI_ORANGE = rl.Color(244, 172, 54, 230)
  RED_SOLID = rl.Color(255, 0, 0, 255)


UI_CONFIG = UIConfig()
FONT_SIZES = FontSizes()
COLORS = Colors()

@dataclass(frozen=True)
class SetSpeedOverrideState:
  active: bool
  speed_kph: float
  label: str
  speed_color_mode: int # 0: white, 1: eco green, 2: orange, 3: vehicle-navigation blue, 4: external-navigation green
  force_persist: bool


class SetSpeedOverride:

  def compute(self, sm, set_speed_kph: float) -> SetSpeedOverrideState:
    # 1) eco (highest)
    cruise_target = None
    try:
      cruise_target = float(sm['longitudinalPlan'].cruiseTarget)
    except Exception:
      cruise_target = None

    if cruise_target is not None and cruise_target > (set_speed_kph + 0.5):
      return SetSpeedOverrideState(
        active=True,
        speed_kph=cruise_target,
        label="eco",
        speed_color_mode=1,
        force_persist=True,   # eco 조건 유지되는 동안 계속 표시
      )

    # 2) apply_speed (desiredSpeed/source)
    desired_speed = None
    desired_source = ""
    vehicle_navi_using = False
    try:
      cm = sm['carrotMan']
      desired_speed = float(cm.desiredSpeed)
      desired_source = str(cm.desiredSource or "")
      carrot_navi_connected = False
      try:
        carrot_navi_connected = bool(
          sm.alive['carrotNavi'] and sm.valid['carrotNavi'] and getattr(sm['carrotNavi'], 'connected', False)
        )
      except Exception:
        carrot_navi_connected = False
      external_nav_active = external_navigation_connected(getattr(cm, 'remote', ''), carrot_navi_connected)
      vehicle_navi_using = bool(getattr(cm, 'vehicleNaviAvailable', False)) and not external_nav_active
    except Exception:
      desired_speed = None
      desired_source = ""
      vehicle_navi_using = False

    if desired_speed is not None and 0 < desired_speed < 200 and desired_speed < set_speed_kph:
      label, speed_color_mode = deceleration_source_presentation(
        desired_source, vehicle_navi_active=vehicle_navi_using,
      )
      return SetSpeedOverrideState(
        active=True,
        speed_kph=desired_speed,
        label=label,
        speed_color_mode=speed_color_mode,
        force_persist=True,   # 조건 유지되는 동안 계속 표시
      )

    # 3) default
    return SetSpeedOverrideState(
      active=False,
      speed_kph=set_speed_kph,
      label=tr("MAX"),
      speed_color_mode=0,
      force_persist=False,
    )


CURVE_SLOT_LABELS = ("curve", "ramp", "vturn")


class HudRenderer(Widget):
  def __init__(self):
    super().__init__()
    self._overlay = OverlayLayer(1)
    self._overlay_state = None
    # 左下角现代仪表：由 _render 每帧直接绘制，不走 OverlayLayer 缓存（动画需 20Hz）
    self._modern_instrument = ModernInstrument()
    self._display_clock = DisplayClock()
    self._blink_phase = 0.0
    self._cruise_speed_animation_started = 0.0
    self.is_cruise_set = False
    self.is_cruise_available = True
    self.set_speed = SET_SPEED_NA
    self.speed = 0.0
    self.v_ego_cluster_seen = False

    self._font_semi_bold = gui_app.font(FontWeight.SEMI_BOLD)
    self._font_bold = gui_app.font(FontWeight.BOLD)
    self._font_medium = gui_app.font(FontWeight.MEDIUM)
    self._font_display = gui_app.font(FontWeight.DISPLAY)

    self._exp_button = ExpButton(UI_CONFIG.button_size, UI_CONFIG.wheel_icon_size)
    # 录屏按钮：悬在 eGPU 铭牌正上方
    self._rec_button = RecButton(76)

    self._txt_speed_bg = gui_app.texture('images/speed_bg.png')

    # traffic light icon들 이름은 실제 프로젝트 리소스 이름에 맞춰 수정 가능
    self._traffic_red_icon = gui_app.texture('images/traffic_red.png')
    self._traffic_green_icon = gui_app.texture('images/traffic_green.png')

    self._ic_turn_l = gui_app.texture('images/turn_l.png')
    self._ic_turn_r = gui_app.texture('images/turn_r.png')
    self._ic_lane_change_l = gui_app.texture('images/lane_change_l.png')
    self._ic_lane_change_r = gui_app.texture('images/lane_change_r.png')
    self._ic_turn_u = gui_app.texture('images/turn_u.png')

    self._set_speed_override = SetSpeedOverride()
    self._debug_speed_panel = False
    self._engaged = False

    # c3-wip cruise-speed animation: center popup -> left Carrot HUD target.
    self._cruise_speed_text_last = ""
    self._cruise_speed_animation_text = ""
    self._cruise_speed_animation_time = -1

    self._blink_timer = 0
    self._disp_timer = 0

    self._cpu_temp = 0.0
    self._cpu_usage = 0.0
    self._memory_usage = 0
    self._free_space = 0.0
    self._voltage = 0.0
    self._device_info_loaded = False
    self._device_info_recv_frames = (-1, -1)
    self._cpu_temp_text = "0°C"
    self._memory_usage_text = "0%"
    self._disk_usage_text = "100%"
    self._voltage_text = "0.0V"
    self._plot_renderer = PlotRenderer()
    self._round_box_rect = rl.Rectangle(0.0, 0.0, 0.0, 0.0)

    self._hud_params_next_refresh_time = 0.0
    self._show_device_state = 0
    self._show_date_time = 0
    self._show_tpms = 1
    self._show_plot_mode = 0
    self._longitudinal_personality = 7

    self._date_time_minute_key: tuple[int, int, int, int, int] | None = None
    self._date_time_text = ""
    self._date_text = ""

  def _refresh_hud_params(self, now: float) -> None:
    if now < self._hud_params_next_refresh_time:
      return

    try:
      show_device_state = ui_state.params.get_int("ShowDeviceState")
      show_date_time = ui_state.params.get_int("ShowDateTime")
      show_tpms = ui_state.params.get_int("ShowTpms")
      show_plot_mode = ui_state.params.get_int("ShowPlotMode")
    except Exception:
      # Keep the last complete snapshot and retry on the next frame.
      return

    personality_read_failed = False
    try:
      longitudinal_personality = ui_state.params.get_int("LongitudinalPersonality")
    except Exception:
      # Preserve the legacy fallback (gap 8) and retry on the next frame.
      longitudinal_personality = 7
      personality_read_failed = True

    self._show_device_state = show_device_state
    self._show_date_time = show_date_time
    self._show_tpms = show_tpms
    self._show_plot_mode = show_plot_mode
    self._longitudinal_personality = longitudinal_personality
    self._hud_params_next_refresh_time = now if personality_read_failed else now + HUD_PARAM_REFRESH_INTERVAL

  def _update_state(self) -> None:
    """Update HUD state based on car state and controls state."""
    self._blink_phase = (self._blink_phase + self._display_clock.tick()) % 64
    self._blink_timer = int(self._blink_phase) % 16
    self._disp_timer = int(self._blink_phase)
    sm = ui_state.sm
    device_info_recv_frames = (sm.recv_frame["deviceState"], sm.recv_frame["peripheralState"])
    if not self._device_info_loaded or device_info_recv_frames != self._device_info_recv_frames:
      self._update_device_info()
      if self._device_info_loaded:
        self._device_info_recv_frames = device_info_recv_frames

    if sm.recv_frame["carState"] < ui_state.started_frame:
      self.is_cruise_set = False
      self.set_speed = SET_SPEED_NA
      self.speed = 0.0
      return

    controls_state = sm['controlsState']
    car_state = sm['carState']

    v_cruise_cluster = car_state.vCruiseCluster
    self.set_speed = (
      controls_state.deprecated.vCruise if v_cruise_cluster == 0.0 else v_cruise_cluster
    )
    self.is_cruise_set = 0 < self.set_speed < SET_SPEED_NA
    self.is_cruise_available = self.set_speed != -1

    #if self.is_cruise_set and not ui_state.is_metric:
    #  self.set_speed *= KM_TO_MILE

    self._engaged = sm['selfdriveState'].enabled
    display_speed = self.set_speed * (1.0 if ui_state.is_metric else KM_TO_MILE)
    self._update_cruise_speed_animation(str(int(round(display_speed))) if self._engaged and self.is_cruise_set else "--")

    v_ego_cluster = car_state.vEgoCluster
    self.v_ego_cluster_seen = self.v_ego_cluster_seen or v_ego_cluster != 0.0
    v_ego = v_ego_cluster if self.v_ego_cluster_seen else car_state.vEgo
    speed_conversion = CV.MS_TO_KPH if ui_state.is_metric else CV.MS_TO_MPH
    self.speed = max(0.0, v_ego * speed_conversion)

  def _render(self, rect: rl.Rectangle) -> None:
    """Render HUD elements to the screen."""
    self._refresh_hud_params(time.monotonic())
    self._plot_renderer.update(self._show_plot_mode)
    state = self._overlay_state
    key = (state.key if state else None, self._blink_timer <= 8, self._disp_timer < 32,
           self._show_plot_mode, instrument_mode())
    self._overlay.draw(rect, self._paint, key, enabled=state is not None and state.enabled,
                       urgent=state is not None and state.urgent)

    # 现代仪表替换了经典仪表栏，其动画由 ModernInstrument 在相机帧率下推进，
    # 因此旧的巡航调速弹字动画（与之语义重叠）在现代模式下不再绘制。
    modern = instrument_mode() == MODERN

    # Input handling and the short speed-change popup remain at camera cadence.
    # 右上角萝卜按钮（img_chffr_wheel.png 的胡萝卜图标）按设备要求整套不绘制，
    # 经典 / 现代仪表都不显示；控件对象保留，user_interacting() 仍可安全读取。
    # button_x = rect.x + rect.width - UI_CONFIG.border_size - UI_CONFIG.button_size
    # button_y = rect.y + UI_CONFIG.border_size
    # self._exp_button.render(rl.Rectangle(button_x, button_y, UI_CONFIG.button_size, UI_CONFIG.button_size))
    if modern:
      self._modern_instrument.draw(self, rect)
    else:
      self._draw_cruise_speed_animation(rect)
    from openpilot.common.indicator_display import draw as draw_indicator
    badge_width = min(500, rect.width * .62)
    draw_indicator(rect.x + (rect.width-badge_width)/2, rect.y+rect.height*.16,
                   badge_width, self._font_display, 26 if rect.width > 1200 else 19)

  def _paint(self, rect: rl.Rectangle) -> None:

    # Draw the header background
    rl.draw_rectangle_gradient_v(
      int(rect.x),
      int(rect.y),
      int(rect.width),
      UI_CONFIG.header_height,
      COLORS.HEADER_GRADIENT_START,
      COLORS.HEADER_GRADIENT_END,
    )

    if self.is_cruise_available:
      self._draw_set_speed_carrot(rect)

    #self._draw_current_speed(rect)

    self._plot_renderer.paint(rect, self._font_display)

    if instrument_mode() == MODERN:
      # 2 现代仪表：日期时间 + 顶部横排设备状态行整套归 ModernInstrument 自绘，
      #   不读经典的 ShowDateTime / ShowDeviceState 参数。
      self._modern_instrument.draw_status_row(self, rect)
    else:
      # 1 经典仪表：与设备原版完全一致，日期时间只由 ShowDateTime 控制。
      self._draw_date_time(rect)
    self._draw_tpms(rect)
    if instrument_mode() != MODERN:
      # 2 现代仪表：eGPU 状态由左下角 ◎ 点形/颜色表达，温度功率已搬到
      #   圆圈后面两行小字，右下角这块铭牌整套不再绘制（经典仪表保持原样）。
      #   录屏按钮位置仍按铭牌最大高度固定，不随模式跳动。
      self._draw_egpu_badge(rect)
    self._draw_rec_button(rect)
    if instrument_mode() != MODERN:
      self._draw_cruise_speed_animation(rect)
    draw_bsd_panel(ui_state.sm, rect, font=self._font_display)  # amapnavi 盲区图标 / 四角距离

  def user_interacting(self) -> bool:
    return self._exp_button.is_pressed


  def _draw_rec_button(self, rect: rl.Rectangle) -> None:
    """录屏按钮：胶囊形，悬在 eGPU 铭牌正上方。

    位置锚定右下角固定坐标，不随 eGPU 铭牌出现/消失而跳动。
    badge_h 取铭牌带温度/功率行时的最大高度 144，按钮因此永远落在铭牌上方；
    铭牌只有两行时只是多留 36px 空隙，不会重叠。

    ★ 视觉与热区分离：热区 240x130，视觉是复刻旧版的 100px 实心圆
      （见 rec_button.py）。旧版 76px 圆的触控目标约 5.4mm，低于 9mm
      推荐下限，朋友反馈「要按很多次才能按到」。现在 rect 只决定位置与
      可点范围，视觉半径由 rec_button 内部常量固定，做到「看着小、按着大」。
      圆心 (2102, 844) 沿用原值；热区右侧超屏部分触摸不到，
      有效可点区仍有 186x130（约 13.2x9.2mm）。
    """
    d = 76          # 旧版圆心基准（沿用上一轮定位，保证视觉位置不变）
    gap = 34
    margin = 20
    badge_h = 144
    cx = rect.x + rect.width - margin - d / 2
    cy = rect.y + rect.height - badge_h - margin - gap - d / 2
    # 触控热区 240x130（有效 178x130 ≈ 12.6x9.2mm）。
    # 旧版 Qt 实现 setFixedSize(190,190)，raylib 重写时被缩成 76x76，
    # 物理尺寸从 13.5mm 掉到 5.4mm，这才是「要按很多次」的真正原因。
    #
    # ★ 热区中心比视觉圆心高 13px，给 eGPU 铭牌让出间距：
    #   视觉圆 794~894 本身距铭牌顶边 916 只有 22px。若热区以圆心为中心，
    #   底边落在 914，与铭牌只剩 2px —— 手指按到铭牌上半部会误触发录屏。
    #   上移 13px 后底边 896，间距 20px，且热区仍完整包住实心圆。
    #   铭牌高度随是否有温度行在 108/144 之间变，顶边最坏情况 916，按此取值。
    hot_w = 240
    hot_h = 130
    hot_cy = cy - 13
    x = cx - hot_w / 2
    y = hot_cy - hot_h / 2
    self._rec_button.render(rl.Rectangle(int(x), int(y), hot_w, hot_h))


  def _draw_egpu_badge(self, rect: rl.Rectangle) -> None:
    # Keep runtime state visible while the shared USB hub re-enumerates; a
    # transient missing sysfs sample must not hide loading or failure details.
    if not (getattr(ui_state, 'jetlink_badge', None) or getattr(ui_state, 'usbgpu_delivery_badge', None) or
            ui_state.usbgpu_present or ui_state.usbgpu_active or
            ui_state.usbgpu_loading or ui_state.usbgpu_startup_failed):
      return

    state = usbgpu_badge_state(ui_state.usbgpu_compiled, ui_state.usbgpu_loading,
                               ui_state.usbgpu_active, ui_state.usbgpu_startup_failed,
                               ui_state.usbgpu_compile_pending)
    # 主字恒为 "eGPU"：状态词统一交给副字（26px）。旧版把状态塞进主字
    # （"eGPU ERROR" ≈198px、"eGPU REBOOT" ≈240px），卡片宽度被它们撑住，
    # 下限 312 也就顺带留了 116px 空白。改到副字后最长文案降到 ≈127px。
    text = "eGPU"
    badge_text = None
    if (getattr(ui_state, "usbgpu_delivery_badge", None) and
        not (ui_state.usbgpu_active or ui_state.usbgpu_loading or ui_state.usbgpu_startup_failed)):
      badge_text, state = ui_state.usbgpu_delivery_badge
    if getattr(ui_state, 'jetlink_badge', None) and not ui_state.usbgpu_active:
      badge_text, state = ui_state.jetlink_badge
    if getattr(ui_state, 'usbgpu_recovery_badge', None) and not ui_state.usbgpu_active:
      badge_text, state = ui_state.usbgpu_recovery_badge
    color = {
      "active": COLORS.GREEN_210,
      "loading": COLORS.YELLOW_210,
      "error": COLORS.RED_210,
      "compile_pending": COLORS.ORANGE_230,
      "not_compiled": COLORS.ORANGE_230,
      "ready": COLORS.WHITE_210,
    }[state]
    # carrot card pinned to the bottom-right corner

    # 副标题先算出来，卡片宽度才能按最长文字自适应，长文案不会被裁掉
    frac, lines, pcolor = progress_info()
    pct = next((ln for ln in lines if "%" in ln), None)
    reboot = lines == ["REBOOT"]
    if pct is not None:
      sub = f"下载 {pct}"
    elif reboot:
      sub = "请重启"
    elif badge_text:
      sub = badge_text
    else:
      sub = {
        "active": "已连接", "loading": "加载中", "error": "错误",
        "compile_pending": "待重启", "not_compiled": "待编译", "ready": "就绪",
      }.get(state, "")

    # eGPU 温度/功率（第三行）。数据来自 worker 采集的 SMU 指标；
    # 采集不可用时 metrics 为 None，这一行就不画。
    metrics = getattr(ui_state, 'egpu_metrics', None)
    stat_line = None
    if metrics:
      temps = metrics.get('temps') or {}
      # 核心边缘温度优先（GPU 核心实际温度）；没有就用热点，再退到冷板
      temp = temps.get('TEMP_EDGE')
      if temp is None:
        temp = temps.get('TEMP_HOTSPOT')
      if temp is None:
        temp = temps.get('TEMP_LIQUID0')
      # 独显功率优先（dGPU 才是显卡）；没独显时用 APU 封装功率
      power = metrics.get('power_dgpu') or metrics.get('power')
      # 顺序按用户要求：功率在前、温度在后
      parts = []
      if power is not None:
        parts.append(f"{power}W")
      if temp is not None:
        parts.append(f"{temp}°C")
      if parts:
        stat_line = " ".join(parts)

    # 主字或副字含中文时必须用带 CJK 字形的 DISPLAY 字体，否则会画成乱码。
    font = gui_app.font(FontWeight.DISPLAY) if not (text.isascii() and sub.isascii()) else self._font_semi_bold

    # 2 倍等比放大：原版 156x54 / 主字18 / 副字13 -> 312x108 / 36 / 26
    # 造型、配色、右下角位置不变；宽度按最长文字自适应，长文案不裁字
    main_size, sub_size = 36, 26
    icon_box, pad_right = 108, 20
    stat_size = 22
    text_w = max(measure_text_cached(font, text, main_size).x,
                  measure_text_cached(font, sub, sub_size).x)
    if stat_line:
      text_w = max(text_w, measure_text_cached(self._font_semi_bold, stat_line, stat_size).x)
    # 固定宽度 255 = 图标区 108 + 最长副字（"下载 100%" ≈127）+ 右边距 20。
    # 外部 badge 文案长度不可控，命中更长时自动加宽，绝不裁字。
    card_w = max(255, icon_box + text_w + pad_right)
    # 有温度/功率行时卡片加高一行，容纳第三行文字。
    card_h = 144 if stat_line else 108
    margin = 20
    card_x = rect.x + rect.width - card_w - margin
    card_y = rect.y + rect.height - card_h - margin
    card = rl.Rectangle(int(card_x), int(card_y), int(card_w), card_h)
    # 背景透明：卡片底色与胡萝卜的墨绿圆盘都不画，只保留 6px 状态色边框。
    rl.draw_rectangle_rounded_lines_ex(card, 0.35, 24, 6, color)

    # carrot on the left side of the card
    # 圆环放大到 r=45，正好把整只萝卜包住；萝卜的形心与环心、卡片中心对齐，
    # 上下各留 9.5px，不再探出卡片（原版叶顶在 -6、主字字顶在 -9，都越界）。
    cx, cy = int(card_x + 56), int(card_y + card_h // 2)
    r = 45
    rl.draw_circle_lines(cx, cy, r, rl.Color(76, 175, 80, 255))
    if pct is not None and frac > 0:
      ring_color = pcolor if pcolor is not None else COLORS.YELLOW_210
      rl.draw_ring(rl.Vector2(cx, cy), r - 8, r, -90.0, -90.0 + 360.0 * frac, 48, ring_color)
    orange = rl.Color(239, 125, 35, 255)
    dark_orange = rl.Color(215, 105, 25, 255)
    # 图形自身的形心比环心高 13.5px（一根胖椭圆 + 顶圆 + 叶片，形心偏上），
    # 这里整体下移 13.5，让萝卜与圆环同心。
    fy = cy + 13.5
    top_y = fy - 28
    # ② 一体胖椭圆：一根竖椭圆当身体 + 顶圆，没有额外的底圆。
    # 轮廓一笔到底，任何角度都不会读成「下面接了个球」；全是正面图元，
    # 也彻底避开背面剔除的坑（amapnavi 箭头画完不会恢复剔除）。
    try:
      rl.rl_disable_backface_culling()
    except Exception:
      pass
    rl.draw_ellipse(cx, int(fy + 1), 19, 30, orange)
    rl.draw_circle(cx, int(top_y + 2), 19, orange)
    leaf, leaf2 = rl.Color(76, 175, 80, 255), rl.Color(93, 196, 89, 255)
    rl.draw_ellipse(cx - 12, int(top_y - 6), 6, 16, leaf)
    rl.draw_ellipse(cx, int(top_y - 12), 6, 18, leaf2)
    rl.draw_ellipse(cx + 12, int(top_y - 6), 6, 16, leaf)
    rl.draw_rectangle_rounded(rl.Rectangle(cx - 12, int(fy - 8), 24, 4), 0.5, 8, dark_orange)
    rl.draw_rectangle_rounded(rl.Rectangle(cx - 10, int(fy + 8), 20, 4), 0.5, 8, dark_orange)
    try:
      rl.rl_enable_backface_culling()
    except Exception:
      pass

    # text on the right side of the card
    # rl.draw_text_ex 的 position 是文字左上角（不是基线），别按基线算。
    # 两行共用文字区中轴（icon_box → card_w-pad_right 的中心）水平居中；
    # 垂直上主字字顶 16、副字字顶 66：两行之间留 14px 空隙，
    # 整块（16~92）在 108 高的卡片里居中，两行都不会沉到框底。
    text_cx = card_x + (icon_box + (card_w - pad_right)) / 2
    main_w = measure_text_cached(font, text, main_size).x
    sub_w = measure_text_cached(font, sub, sub_size).x
    if stat_line:
      # 三行：主字 16 / 副字 62 / 温度功率 104，整体在卡片内居中
      rl.draw_text_ex(font, text, rl.Vector2(text_cx - main_w / 2, card_y + 14), main_size, 0, color)
      rl.draw_text_ex(font, sub, rl.Vector2(text_cx - sub_w / 2, card_y + 60), sub_size, 0, color)
      # 发光用同字号的 8 方向同心描边（放大字号会累积字位偏移，边缘多出半个字形）。
      # 颜色按温度/功率分档：正常青蓝 / 偏高琥珀 / 过高红，阈值见 egpu_display.py。
      # y 按 center_bottom 语义反算（draw_y = y + 6 - 字高），字顶仍是 card_y + 104。
      stat_h = measure_text_cached(self._font_semi_bold, stat_line, stat_size).y
      stat_color, stat_glow = egpu_stat_colors(temp, power)
      draw_text_ui_style(stat_line, text_cx, card_y + 104 + stat_h - 6, stat_size,
                         stat_color, font=self._font_semi_bold,
                         border_width=3.0, border_color=stat_glow,
                         shadow_offset=2.0, shadow_color=EGPU_STAT_SHADOW,
                         align='center_bottom')
    else:
      rl.draw_text_ex(font, text, rl.Vector2(text_cx - main_w / 2, card_y + 16), main_size, 0, color)
      rl.draw_text_ex(font, sub, rl.Vector2(text_cx - sub_w / 2, card_y + 66), sub_size, 0, color)

  def _draw_set_speed(self, rect: rl.Rectangle) -> None:
    """Draw the MAX speed indicator box."""
    set_speed_width = UI_CONFIG.set_speed_width_metric if ui_state.is_metric else UI_CONFIG.set_speed_width_imperial
    x = rect.x + 60 + (UI_CONFIG.set_speed_width_imperial - set_speed_width) // 2
    y = rect.y + 45

    set_speed_rect = rl.Rectangle(x, y, set_speed_width, UI_CONFIG.set_speed_height)
    rl.draw_rectangle_rounded(set_speed_rect, 0.35, 10, COLORS.BLACK_TRANSLUCENT)
    rl.draw_rectangle_rounded_lines_ex(set_speed_rect, 0.35, 10, 6, COLORS.BORDER_TRANSLUCENT)

    max_color = COLORS.GREY
    set_speed_color = COLORS.DARK_GREY
    if self.is_cruise_set:
      set_speed_color = COLORS.WHITE
      if ui_state.status == UIStatus.ENGAGED:
        max_color = COLORS.ENGAGED
      elif ui_state.status == UIStatus.DISENGAGED:
        max_color = COLORS.DISENGAGED
      elif ui_state.status == UIStatus.OVERRIDE:
        max_color = COLORS.OVERRIDE

    max_text = tr("MAX")
    max_text_width = measure_text_cached(self._font_semi_bold, max_text, FONT_SIZES.max_speed).x
    rl.draw_text_ex(
      self._font_semi_bold,
      max_text,
      rl.Vector2(x + (set_speed_width - max_text_width) / 2, y + 27),
      FONT_SIZES.max_speed,
      0,
      max_color,
    )

    set_speed_text = CRUISE_DISABLED_CHAR if not self.is_cruise_set else str(round(self.set_speed))
    speed_text_width = measure_text_cached(self._font_bold, set_speed_text, FONT_SIZES.set_speed).x
    rl.draw_text_ex(
      self._font_bold,
      set_speed_text,
      rl.Vector2(x + (set_speed_width - speed_text_width) / 2, y + 77),
      FONT_SIZES.set_speed,
      0,
      set_speed_color,
    )

  def _draw_current_speed(self, rect: rl.Rectangle) -> None:
    """Draw the current vehicle speed and unit."""
    speed_text = str(round(self.speed))
    speed_text_size = measure_text_cached(self._font_bold, speed_text, FONT_SIZES.current_speed)
    speed_pos = rl.Vector2(rect.x + rect.width / 2 - speed_text_size.x / 2, 180 - speed_text_size.y / 2)
    rl.draw_text_ex(self._font_bold, speed_text, speed_pos, FONT_SIZES.current_speed, 0, COLORS.WHITE)

    unit_text = tr("km/h") if ui_state.is_metric else tr("mph")
    unit_text_size = measure_text_cached(self._font_medium, unit_text, FONT_SIZES.speed_unit)
    unit_pos = rl.Vector2(rect.x + rect.width / 2 - unit_text_size.x / 2, 290 - unit_text_size.y / 2)
    rl.draw_text_ex(self._font_medium, unit_text, unit_pos, FONT_SIZES.speed_unit, 0, COLORS.WHITE_TRANSLUCENT)

  def _draw_round_box(self, x, y, w, h, fill_color,
                      line_color=None,
                      roundness=0.25,
                      segments=8,
                      line_thickness=2):
    rect = self._round_box_rect
    rect.x = float(x)
    rect.y = float(y)
    rect.width = float(w)
    rect.height = float(h)
    rl.draw_rectangle_rounded(rect, roundness, segments, fill_color)
    if line_color is not None and line_thickness > 0:
      rl.draw_rectangle_rounded_lines_ex(rect, roundness, segments, float(line_thickness), line_color)


  def _draw_texture_rect(self, tex, x, y, w, h, tint=rl.WHITE):
    if tex is None:
      return
    rl.draw_texture_pro(
      tex,
      rl.Rectangle(0, 0, float(tex.width), float(tex.height)),
      rl.Rectangle(float(x), float(y), float(w), float(h)),
      rl.Vector2(0, 0),
      0.0,
      tint,
    )

  def _get_gear_text(self) -> str:
    sm = ui_state.sm

    try:
      car_state = sm["carState"]
      gear = car_state.gearShifter
    except Exception:
      return "R"

    # cereal enum → 문자열 변환
    try:
      gear_name = str(gear).split('.')[-1]
    except Exception:
      gear_name = str(gear)

    # DRIVE 처리
    if "DRIVE" in gear_name.upper():
      try:
        step = int(car_state.gearStep)
        if step > 0:
          return str(step)
        else:
          return "D"
      except Exception:
        return "D"

    if "PARK" in gear_name.upper():
      return "P"

    if "REVERSE" in gear_name.upper():
      return "R"

    if "NEUTRAL" in gear_name.upper():
      return "N"

    if "SPORT" in gear_name.upper():
      return "S"

    if "LOW" in gear_name.upper():
      return "L"

    if "BRAKE" in gear_name.upper():
      return "B"

    if "ECO" in gear_name.upper():
      return "E"

    if "UNKNOWN" in gear_name.upper():
      return "U"

    return "M"

  def _get_cruise_gap(self) -> int:
    return int(self._longitudinal_personality) + 1

  def _get_driving_mode_text_and_color(self) -> tuple[str, rl.Color]:
    try:
      mode_val = int(ui_state.sm["longitudinalPlan"].myDrivingMode)
    except Exception:
      return "", COLORS.WHITE_TRANSLUCENT

    if mode_val == 1:   # eco
      return tr("eco"), COLORS.GREEN_200
    if mode_val == 2:   # safe
      return tr("safe"), COLORS.ORANGE_200
    if mode_val == 3:   # normal
      return tr("norm"), COLORS.WHITE_TRANSLUCENT
    if mode_val == 4:   # high
      return tr("high"), COLORS.RED_200

    return "", COLORS.WHITE_TRANSLUCENT

  def _update_device_info(self):
    sm = ui_state.sm
    loaded = True

    self._cpu_temp = 0.0
    self._cpu_usage = 0.0
    self._memory_usage = 0
    self._free_space = 0.0
    self._voltage = 0.0
    #self._plot_renderer = None

    try:
      device_state = sm["deviceState"]
      self._free_space = float(device_state.freeSpacePercent)
      self._memory_usage = int(device_state.memoryUsagePercent)

      try:
        cpu_temps = list(device_state.cpuTempC)
        if len(cpu_temps) > 0:
          self._cpu_temp = sum(cpu_temps) / len(cpu_temps)
      except Exception:
        loaded = False

      try:
        cpu_usages = [float(v) for v in device_state.cpuUsagePercent if float(v) > 0]
        if len(cpu_usages) > 0:
          self._cpu_usage = sum(cpu_usages) / len(cpu_usages)
      except Exception:
        loaded = False
    except Exception:
      loaded = False

    try:
      peripheral_state = sm["peripheralState"]
      self._voltage = float(peripheral_state.voltage) / 1000.0
    except Exception:
      loaded = False

    self._cpu_temp_text = f"{self._cpu_temp:.0f}°C"
    self._memory_usage_text = f"{self._memory_usage}%"
    self._disk_usage_text = f"{100 - self._free_space:.0f}%"
    self._voltage_text = f"{self._voltage:.1f}V"
    self._device_info_loaded = loaded

  def _get_active_carrot(self) -> int:
    try:
      return int(ui_state.sm["carrotMan"].activeCarrot)
    except Exception:
      return 0


  def _get_nav_path_vertex_count(self) -> int:
    try:
      return int(ui_state.sm["carrotMan"].navPathVertexCount)
    except Exception:
      return 0


  def _get_traffic_state(self) -> int:
    try:
      return int(ui_state.sm["carrotMan"].trafficState)
    except Exception:
      return 0


  def _get_traffic_state_carrot(self) -> int:
    try:
      return int(ui_state.sm["carrotMan"].trafficStateCarrot)
    except Exception:
      return 0


  def _get_speed_limit_info(self) -> tuple[int, int, int]:
    """
    return:
      x_spd_limit, x_sign_type, road_limit_speed
    """
    try:
      cm = ui_state.sm["carrotMan"]
    except Exception:
      return 0, 0, 0

    try:
      x_spd_limit = int(cm.xSpdLimit)
    except Exception:
      x_spd_limit = 0

    try:
      x_sign_type = int(cm.xSignType)
    except Exception:
      x_sign_type = 0

    try:
      road_limit_speed = int(cm.nRoadLimitSpeed)
    except Exception:
      road_limit_speed = 0

    return x_spd_limit, x_sign_type, road_limit_speed


  def _gps_has_fix(self) -> bool:
    sm = ui_state.sm

    try:
      return bool(sm["gpsLocationExternal"].hasFix)
    except Exception:
      pass

    try:
      return bool(sm["gpsLocation"].hasFix)
    except Exception:
      pass

    return False

  def _draw_carrot_traffic_light(self, bx: int, by: int):
    from openpilot.selfdrive.ui.signal_status import signal_detection_paused, draw_signal_pause, draw_signal_assist
    if signal_detection_paused(ui_state.sm):
      draw_signal_pause(bx, by + 270, 32)
      return
    traffic_state = self._get_traffic_state()
    traffic_state_carrot = self._get_traffic_state_carrot()

    icon_size = 64
    red_light = traffic_state == 1
    green_light = traffic_state == 2

    icon_red = icon_size
    icon_green = icon_size

    if traffic_state_carrot == 1:
      red_light = True
      icon_red = int(icon_red * 1.5)
    elif traffic_state_carrot == 2:
      green_light = True
      icon_green = int(icon_green * 1.5)

    x = bx
    y = by + 270

    if red_light:
      self._draw_texture_rect(self._traffic_red_icon, x - icon_red / 2, y - icon_red / 2, icon_red, icon_red)
    elif green_light:
      self._draw_texture_rect(self._traffic_green_icon, x - icon_green / 2, y - icon_green / 2, icon_green, icon_green)
    draw_signal_assist(ui_state.sm, x, y, max(icon_red, icon_green) / 2)

  def _draw_carrot_speed_panel(self, bx: int, by: int):
    sm = ui_state.sm
    ov = self._set_speed_override.compute(sm, float(self.set_speed))

    self._draw_texture_rect(self._txt_speed_bg, bx - 100, by - 60, 350, 150)

    cur_speed_int = 123 if self._debug_speed_panel else int(round(self.speed))
    cur_text = str(cur_speed_int)

    draw_text_ui_style(
      cur_text, bx, by + 50, 120, rl.WHITE,
      font=self._font_display,
      border_width=3.0,
      shadow_offset=8.0,
      align="center_bottom",
    )

    if self._engaged and self.is_cruise_set:
      set_speed = float(self.set_speed)
      if not ui_state.is_metric:
        set_speed *= KM_TO_MILE
      cruise_text = str(int(round(set_speed)))
    else:
      cruise_text = "--"

    draw_text_ui_style(
      cruise_text, bx + 170, by + 15, 60, COLORS.CARROT_GREEN,
      font=self._font_display,
      border_width=1.0,
      shadow_offset=5.0,
      align="center_bottom",
    )

    # Curve-family values (vNAVI curve/ramp, vision vturn) always occupy the right-hand curve slot so the number does
    # not hop between the override slot and the preview slot as the deciding source changes.
    ov_is_curve = ov.active and ov.label in CURVE_SLOT_LABELS
    ov_color = rl.GREEN
    ov_text = ov_label = ""
    if ov.active:
      ov_speed = float(ov.speed_kph)
      if not ui_state.is_metric:
        ov_speed *= KM_TO_MILE
      ov_text = str(int(round(ov_speed)))
      ov_label = ov.label

      if ov.speed_color_mode == 1:
        ov_color = rl.GREEN
      elif ov.speed_color_mode == 2:
        ov_color = COLORS.ORANGE_230
      elif ov.speed_color_mode == 3:
        ov_color = COLORS.VEHICLE_NAVI_LAVENDER
      elif ov.speed_color_mode == 4:
        ov_color = COLORS.EXTERNAL_NAVI_ORANGE
      else:
        ov_color = rl.GREEN

      if self._debug_speed_panel:
        ov_text = "111"
        ov_label = "vturn"

    if ov.active and not ov_is_curve:
      draw_text_ui_style(
        ov_text, bx + 250, by - 50 + 5, 50, ov_color,
        font=self._font_display,
        border_width=1.0,
        shadow_offset=5.0,
        align="center_bottom",
      )

      draw_text_ui_style(
        ov_label, bx + 250, by - 100, 30, ov_color,
        font=self._font_display,
        border_width=1.0,
        shadow_offset=5.0,
        align="center_bottom",
      )

    try:
      cm = sm["carrotMan"]
      curve_speed = float(getattr(cm, "vehicleNaviCurveCurrentSpeed", 0.0))
      curve_is_ramp = bool(getattr(cm, "vehicleNaviCurveIsRamp", False))
      junction_badge = format_vehicle_navi_junction(
        int(getattr(cm, "vehicleNaviJunctionType", 0) or 0),
        int(getattr(cm, "vehicleNaviJunctionSide", 0) or 0),
        float(getattr(cm, "vehicleNaviJunctionDistance", 0) or 0),
      )
    except Exception:
      curve_speed = 0.0
      curve_is_ramp = False
      junction_badge = ""

    curve_slot = None
    if ov_is_curve:
      curve_slot = (ov_text, ov_label, ov_color)
    elif 0.0 < curve_speed < 250.0:
      disp_curve = curve_speed if ui_state.is_metric else curve_speed * KM_TO_MILE
      curve_slot = (str(int(round(disp_curve))), "ramp" if curve_is_ramp else "curve", COLORS.VEHICLE_NAVI_LAVENDER)
    if curve_slot is not None:
      curve_text, curve_label, curve_color = curve_slot
      draw_text_ui_style(
        curve_text, bx + 250, by - 50 + 5, 44, curve_color,
        font=self._font_display,
        border_width=1.0,
        shadow_offset=5.0,
        align="center_bottom",
      )
      draw_text_ui_style(
        curve_label, bx + 250, by - 96, 26, curve_color,
        font=self._font_display,
        border_width=1.0,
        shadow_offset=5.0,
        align="center_bottom",
      )

    if junction_badge:
      draw_text_ui_style(
        junction_badge, bx + 250, by - 135, 24, COLORS.VEHICLE_NAVI_LAVENDER,
        font=self._font_display,
        border_width=1.0,
        shadow_offset=4.0,
        align="center_bottom",
      )


  def _update_cruise_speed_animation(self, cruise_text: str) -> None:
    if self._cruise_speed_text_last != cruise_text:
      self._cruise_speed_text_last = cruise_text
      if cruise_text == "--":
        return
      self._cruise_speed_animation_text = cruise_text
      self._cruise_speed_animation_time = CRUISE_SPEED_ANIMATION_START
      self._cruise_speed_animation_started = time.monotonic()

  def _draw_cruise_speed_animation(self, rect: rl.Rectangle) -> None:
    if self._cruise_speed_animation_time <= 0 or not self._cruise_speed_animation_text:
      return

    elapsed = time.monotonic() - self._cruise_speed_animation_started
    self._cruise_speed_animation_time = max(0.0, CRUISE_SPEED_ANIMATION_START - CRUISE_SPEED_ANIMATION_STEP * (1.0 + elapsed * 20.0))
    if elapsed >= 0.5:
      return
    animation_time = self._cruise_speed_animation_time
    interpolation_time = min(animation_time, CRUISE_SPEED_ANIMATION_MAX)

    start_x = rect.x + rect.width / 2.0
    start_y = rect.y + rect.height - 400.0
    target_x = rect.x + 140.0 + 170.0
    target_y = rect.y + rect.height - 230.0 + 15.0
    target_size = 60

    x = int((start_x * interpolation_time + target_x * (CRUISE_SPEED_ANIMATION_MAX - interpolation_time)) /
            CRUISE_SPEED_ANIMATION_MAX)
    y = int((start_y * interpolation_time + target_y * (CRUISE_SPEED_ANIMATION_MAX - interpolation_time)) /
            CRUISE_SPEED_ANIMATION_MAX)
    font_size = int((CRUISE_SPEED_ANIMATION_START_SIZE * interpolation_time +
                     target_size * (CRUISE_SPEED_ANIMATION_MAX - interpolation_time)) /
                    CRUISE_SPEED_ANIMATION_MAX)

    if animation_time >= CRUISE_SPEED_ANIMATION_MAX:
      border_width = 9.0
      shadow_offset = 8.0
    else:
      border_width = 3.0
      shadow_offset = 0.0

    draw_text_ui_style(
      self._cruise_speed_animation_text,
      x,
      y,
      font_size,
      COLORS.CARROT_GREEN,
      font=self._font_display,
      border_width=border_width,
      shadow_offset=shadow_offset,
      align="center_bottom",
    )

  def _draw_carrot_lower_status(self, bx: int, by: int):
    mode_text, mode_color = self._get_driving_mode_text_and_color()
    if self._debug_speed_panel:
      mode_text = "safe"
      mode_color = COLORS.ORANGE_230

    # driving mode
    if mode_text:
      dx = bx - 50
      dy = by + 175

      self._draw_round_box(
        dx - 55, dy - 38, 110, 48,
        mode_color,
        line_color=rl.WHITE,
        roundness=0.25,
        segments=8,
        line_thickness=2,
      )

      draw_text_ui_style(
        mode_text, dx, dy - 2, 32, rl.WHITE,
        font=self._font_display,
        border_width=2.0,
        shadow_offset=4.0,
        align="center_bottom",
      )

      if self._gps_has_fix():
        draw_text_ui_style(
          "GPS", dx, dy - 45, 30, rl.GREEN,
          font=self._font_display,
          border_width=2.0,
          shadow_offset=4.0,
          align="center_bottom",
        )
      else:
        # 车机自带 GPS 没定位时，若手机把定位发上来了就显示蓝 "GPS"
        # （C3 有定位则上面那颗绿字优先，这里不会被画，见 carrot_gps_badge.py）
        draw_phone_gps_badge(dx, dy - 45, 30, self._font_display, draw_text_ui_style)

    # gap number
    gap = self._get_cruise_gap()
    draw_text_ui_style(
      str(gap), bx + 220, by + 77, 40, rl.WHITE,
      font=self._font_display,
      border_width=2.0,
      shadow_offset=4.0,
      align="center_bottom",
    )

    # gap bars
    dx = bx + 270
    dy = by + 185
    ddy = 80.0 / 4.0
    for i in range(max(0, min(gap, 4))):
      self._draw_round_box(
        dx,
        dy - ddy * (i + 1) + 2,
        70,
        ddy - 2,
        COLORS.GREEN_210,
        line_color=rl.WHITE,
        roundness=0.12,
        segments=4,
        line_thickness=2,
      )

    # gear
    gear = self._get_gear_text()
    gx = bx + 305
    gy = by + 60

    self._draw_round_box(
      gx - 35, gy - 70, 70, 80,
      COLORS.GREEN_210,
      line_color=rl.WHITE,
      roundness=0.20,
      segments=8,
      line_thickness=3,
    )

    draw_text_ui_style(
      gear, gx, gy + 5, 70, rl.WHITE,
      font=self._font_display,
      border_width=2.0,
      shadow_offset=4.0,
      align="center_bottom",
    )

    # active carrot
    active_carrot = self._get_active_carrot()
    dx = bx + 200
    dy = by + 175

    # 左半格：单字符徽标（N/M）；右半格：外挂客户端数量。
    # 两格各 50px，合计 110px，与原来的 3 字符宽度一致（与 cpv9-dev 布局对齐）。
    if active_carrot >= 2:
      self._draw_round_box(
        dx - 55, dy - 38, 50, 48,
        rl.GREEN,
        line_color=rl.WHITE,
        roundness=0.25,
        segments=8,
        line_thickness=2,
      )
      draw_text_ui_style(
        "N", dx - 30, dy, 40, rl.WHITE,
        font=self._font_display,
        border_width=2.0,
        shadow_offset=4.0,
        align="center_bottom",
      )
    elif active_carrot >= 1:
      self._draw_round_box(
        dx - 55, dy - 38, 50, 48,
        COLORS.BLUE_210,
        line_color=rl.WHITE,
        roundness=0.25,
        segments=8,
        line_thickness=2,
      )
      draw_text_ui_style(
        "M", dx - 30, dy, 40, rl.WHITE,
        font=self._font_display,
        border_width=2.0,
        shadow_offset=4.0,
        align="center_bottom",
      )

    # amapnavi 外挂客户端数量（源端 N/M 徽标右侧的 E 徽标）
    draw_ext_state_badge(ext_state_from(ui_state.sm), dx, dy, font=self._font_display)

    if self._get_nav_path_vertex_count() > 1:
      draw_text_ui_style(
        "导航", dx, dy - 45, 30, rl.WHITE,
        font=self._font_display,
        border_width=2.0,
        shadow_offset=4.0,
        align="center_bottom",
      )

  def _draw_carrot_speed_limit_box(self, bx: int, by: int, speed_limit_info: tuple[int, int, int]):
    x_spd_limit, x_sign_type, road_limit_speed = speed_limit_info

    dx = bx + 75
    dy = by + 175

    disp_speed = 0
    limit_color = COLORS.GREEN_210
    label = "限速"

    if x_spd_limit > 0 and x_sign_type != 22:
      disp_speed = int(x_spd_limit if ui_state.is_metric else (x_spd_limit * KM_TO_MILE + 0.5))
      label = "摄像头"
      if self._blink_timer <= 8:
        limit_color = COLORS.RED_210
      else:
        limit_color = COLORS.YELLOW_210
    else:
      disp_speed = int(road_limit_speed if ui_state.is_metric else (road_limit_speed * KM_TO_MILE + 0.5))
      if self.speed > disp_speed + 2:
        limit_color = COLORS.RED_210
      else:
        limit_color = COLORS.WHITE_210

    draw_text_ui_style(
      label, dx, dy - 45, 30, rl.WHITE,
      font=self._font_display,
      border_width=2.0,
      shadow_offset=4.0,
      align="center_bottom",
    )

    self._draw_round_box(
      dx - 55, dy - 38, 110, 48,
      limit_color,
      line_color=rl.WHITE,
      roundness=0.25,
      segments=8,
      line_thickness=2,
    )

    draw_text_ui_style(
      str(disp_speed), dx, dy, 40, rl.WHITE,
      font=self._font_display,
      border_width=2.0,
      shadow_offset=4.0,
      align="center_bottom",
    )

  def _draw_carrot_main_background(self, bx: int, by: int, speed_limit_info: tuple[int, int, int]):
    x_spd_limit, x_sign_type, _ = speed_limit_info
    cam_detected = x_spd_limit > 0 and x_sign_type not in (22, 4)

    stroke_color = rl.WHITE
    if cam_detected and self._blink_timer > 8:
      bg_color = COLORS.RED_180
    else:
      bg_color = COLORS.BLACK_90

    if self._show_device_state > 0:
      self._draw_round_box(
        bx - 120, by - 270, 475, 495,
        bg_color,
        line_color=stroke_color,
        roundness=30.0 / 495.0,
        segments=12,
        line_thickness=2,
      )
    else:
      self._draw_round_box(
        bx - 120, by - 130, 475, 355,
        bg_color,
        line_color=stroke_color,
        roundness=30.0 / 355.0,
        segments=12,
        line_thickness=2,
      )

  def _draw_carrot_device_state(self, bx: int, by: int):
    if self._show_device_state <= 0:
      return

    dx = bx - 35
    dy = by - 200
    ok_color = COLORS.GREEN_190

    # CPU
    cpu_fill = COLORS.RED_SOLID if (self._cpu_temp > 80 and self._blink_timer <= 8) else ok_color
    self._draw_round_box(dx - 65, dy - 38, 130, 90, cpu_fill, line_color=rl.WHITE, roundness=0.16, segments=8, line_thickness=2)
    draw_text_ui_style("CPU", dx, dy - 5, 25, rl.WHITE, font=self._font_display, border_width=1.0, shadow_offset=4.0, align="center_bottom")
    draw_text_ui_style(self._cpu_temp_text, dx, dy + 40, 40, rl.WHITE, font=self._font_display, border_width=1.0, shadow_offset=4.0, align="center_bottom")

    # MEM
    dx2 = dx + 150
    mem_fill = COLORS.RED_SOLID if (self._memory_usage > 85 and self._blink_timer <= 8) else ok_color
    self._draw_round_box(dx2 - 65, dy - 38, 130, 90, mem_fill, line_color=rl.WHITE, roundness=0.16, segments=8, line_thickness=2)
    draw_text_ui_style("MEM", dx2, dy - 5, 25, rl.WHITE, font=self._font_display, border_width=1.0, shadow_offset=4.0, align="center_bottom")
    draw_text_ui_style(self._memory_usage_text, dx2, dy + 40, 40, rl.WHITE, font=self._font_display, border_width=1.0, shadow_offset=4.0, align="center_bottom")

    # DISK / VOLT
    dx3 = dx2 + 150
    self._draw_round_box(dx3 - 65, dy - 38, 130, 90, ok_color, line_color=rl.WHITE, roundness=0.16, segments=8, line_thickness=2)

    if self._disp_timer < 32:
      draw_text_ui_style("DISK", dx3, dy - 5, 25, rl.WHITE, font=self._font_display, border_width=1.0, shadow_offset=4.0, align="center_bottom")
      draw_text_ui_style(self._disk_usage_text, dx3, dy + 40, 40, rl.WHITE, font=self._font_display, border_width=1.0, shadow_offset=4.0, align="center_bottom")
    else:
      draw_text_ui_style("VOLT", dx3, dy - 5, 25, rl.WHITE, font=self._font_display, border_width=1.0, shadow_offset=4.0, align="center_bottom")
      draw_text_ui_style(self._voltage_text, dx3, dy + 40, 40, rl.WHITE, font=self._font_display, border_width=1.0, shadow_offset=4.0, align="center_bottom")

  def _draw_date_time(self, rect: rl.Rectangle) -> None:
    show_datetime = self._show_date_time
    if show_datetime <= 0:
      return

    self._refresh_date_time_text(time.localtime())

    x = int(rect.x + 170)
    y = int(rect.y + 120)

    if show_datetime in (1, 2):
      draw_text_ui_style(
        self._date_time_text, x, y, 100, rl.WHITE,
        font=self._font_display,
        border_width=3.0,
        shadow_offset=8.0,
        align="center_bottom",
      )

    if show_datetime in (1, 3):
      draw_text_ui_style(
        self._date_text, x, y + 70, 60, rl.WHITE,
        font=self._font_display,
        border_width=3.0,
        shadow_offset=8.0,
        align="center_bottom",
      )

  def _refresh_date_time_text(self, now: time.struct_time) -> None:
    minute_key = (now.tm_year, now.tm_yday, now.tm_hour, now.tm_min, now.tm_isdst)
    if minute_key == self._date_time_minute_key:
      return

    weekday = tr(WEEKDAYS[(now.tm_wday + 1) % 7])
    self._date_time_text = time.strftime("%H:%M", now)
    self._date_text = f"{time.strftime('%m-%d', now)}({weekday})"
    self._date_time_minute_key = minute_key

  def _get_tpms_color(self, tpms: float) -> rl.Color:
    if tpms < 5 or tpms > 60:
      return COLORS.WHITE_220
    if tpms < 31:
      return COLORS.TPMS_LOW
    return COLORS.WHITE_220

  def _get_tpms_text(self, tpms: float) -> str:
    if tpms < 5 or tpms > 60:
      return '  -'
    return f'{round(tpms):.0f}'

  def _draw_tpms(self, rect: rl.Rectangle) -> None:
    if self._show_tpms not in (1, 2, 3):
      return

    try:
      tpms = ui_state.sm['carState'].tpms
      fl = float(tpms.fl)
      fr = float(tpms.fr)
      rl_v = float(tpms.rl)
      rr = float(tpms.rr)
    except Exception:
      return

    bx = rect.x + rect.width - 125
    dw = 80

    if self._show_tpms in (1, 3):
      self._draw_tpms_values(bx, rect.y + 130, dw, fl, fr, rl_v, rr)
    if self._show_tpms in (2, 3):
      self._draw_tpms_values(bx, rect.y + rect.height - 125, dw, fl, fr, rl_v, rr)

  def _draw_tpms_values(
    self, bx: float, by: float, dw: float,
    fl: float, fr: float, rl_v: float, rr: float,
  ) -> None:
    draw_text_ui_style(
      self._get_tpms_text(fl), bx - dw, by - 55, 40, self._get_tpms_color(fl),
      font=self._font_display, border_width=1.0, shadow_offset=4.0, align='center_bottom',
    )
    draw_text_ui_style(
      self._get_tpms_text(fr), bx + dw, by - 55, 40, self._get_tpms_color(fr),
      font=self._font_display, border_width=1.0, shadow_offset=4.0, align='center_bottom',
    )
    draw_text_ui_style(
      self._get_tpms_text(rl_v), bx - dw, by + 70, 40, self._get_tpms_color(rl_v),
      font=self._font_display, border_width=1.0, shadow_offset=4.0, align='center_bottom',
    )
    draw_text_ui_style(
      self._get_tpms_text(rr), bx + dw, by + 70, 40, self._get_tpms_color(rr),
      font=self._font_display, border_width=1.0, shadow_offset=4.0, align='center_bottom',
    )

  def _get_turn_info_hud_data(self) -> dict:
    try:
      cm = ui_state.sm["carrotMan"]
    except Exception:
      return {
        "active_carrot": 0,
        "x_turn_info": 0,
        "x_dist_to_turn": 0,
        "n_go_pos_dist": 0,
        "n_go_pos_time": 0,
        "atc_type": "",
        "sdi_descr": "",
        "road_name": "",
        "tbt_main_text": "",
      }

    try:
      active_carrot = int(cm.activeCarrot)
    except Exception:
      active_carrot = 0

    try:
      x_turn_info = int(cm.xTurnInfo)
    except Exception:
      x_turn_info = 0

    try:
      x_dist_to_turn = int(cm.xDistToTurn)
    except Exception:
      x_dist_to_turn = 0

    try:
      n_go_pos_dist = int(cm.nGoPosDist)
    except Exception:
      n_go_pos_dist = 0

    try:
      n_go_pos_time = int(cm.nGoPosTime)
    except Exception:
      n_go_pos_time = 0

    try:
      atc_type = str(cm.atcType or "")
    except Exception:
      atc_type = ""

    try:
      sdi_descr = str(cm.szSdiDescr or "")
    except Exception:
      sdi_descr = ""

    try:
      road_name = str(cm.szPosRoadName or "")
    except Exception:
      road_name = ""

    try:
      tbt_main_text = str(cm.szTBTMainText or "")
    except Exception:
      tbt_main_text = ""

    return {
      "active_carrot": active_carrot,
      "x_turn_info": x_turn_info,
      "x_dist_to_turn": x_dist_to_turn,
      "n_go_pos_dist": n_go_pos_dist,
      "n_go_pos_time": n_go_pos_time,
      "atc_type": atc_type,
      "sdi_descr": sdi_descr,
      "road_name": road_name,
      "tbt_main_text": tbt_main_text,
    }

  def _format_turn_distance_text(self, dist_m: int) -> str:
    if dist_m <= 0:
      return ""

    if ui_state.is_metric:
      if dist_m < 1000:
        return f"{dist_m} m"
      return f"{dist_m / 1000.0:.1f} km"
    else:
      if dist_m < 1609:
        return f"{int(dist_m * 3.28084)} ft"
      return f"{dist_m / 1609.344:.1f} mi"

  def _format_eta_text(self, remain_sec: int) -> str:
    if remain_sec <= 0:
      return ""

    # Arrival time is wall-clock based; monotonic time cannot be converted to local time.
    eta_tm = time.localtime(time.time() + remain_sec)  # noqa: TID251
    remain_min = remain_sec / 60.0
    return f"{tr('Arrive')}: {remain_min:.1f}{tr('min')}({eta_tm.tm_hour:02d}:{eta_tm.tm_min:02d})"

  def _format_go_pos_distance_text(self, dist_m: int) -> str:
    if dist_m <= 0:
      return ""

    if ui_state.is_metric:
      return f"{dist_m / 1000.0:.1f}km"
    else:
      return f"{dist_m / 1000.0 * KM_TO_MILE:.1f}mile"

  def _draw_text_left_bottom(self, text: str, x: float, y: float, size: int, color, font=None, border_width: float = 2.0, shadow_offset: float = 4.0):
    if not text:
      return

    draw_text_ui_style(
      text, x, y, size, color,
      font=font or self._font_display,
      border_width=border_width,
      shadow_offset=shadow_offset,
      align="left_bottom",
    )

  def _measure_turn_text(self, text: str, size: int, font=None) -> rl.Vector2:
    # 绘制时 draw_text_ui_style 会先把字体换成"补字字体"，测宽必须用同一支字体，
    # 否则中文 SDI 用缺字体的宽度算绿条，字会顶出长条。
    font = font if font is not None else self._font_bold
    font = font_with_glyphs(font_fallback(font, text), text)
    return measure_text_cached(font, text, size)

  def _draw_turn_icon(self, turn_info: int, bx: int, by: int, icon_size: int = 140):
    if turn_info == 1:
      self._draw_texture_rect(self._ic_turn_l, bx - icon_size / 2, by - icon_size / 2, icon_size, icon_size)
    elif turn_info == 2:
      self._draw_texture_rect(self._ic_turn_r, bx - icon_size / 2, by - icon_size / 2, icon_size, icon_size)
    elif turn_info == 3:
      self._draw_texture_rect(self._ic_lane_change_l, bx - icon_size / 2, by - icon_size / 2, icon_size, icon_size)
    elif turn_info == 4:
      self._draw_texture_rect(self._ic_lane_change_r, bx - icon_size / 2, by - icon_size / 2, icon_size, icon_size)
    elif turn_info == 7:
      self._draw_texture_rect(self._ic_turn_u, bx - icon_size / 2, by - icon_size / 2, icon_size, icon_size)
    elif turn_info == 6:
      draw_text_ui_style(
        "TG", bx, by + 20, 35, rl.WHITE,
        font=self._font_display,
        border_width=2.0,
        shadow_offset=4.0,
        align="center_bottom",
      )
    elif turn_info == 8:
      draw_text_ui_style(
        tr("Destination"), bx, by + 20, 35, rl.WHITE,
        font=self._font_display,
        border_width=2.0,
        shadow_offset=4.0,
        align="center_bottom",
      )
    else:
      draw_text_ui_style(
        f"{tr('Decel')}:{turn_info}", bx, by + 20, 35, rl.WHITE,
        font=self._font_display,
        border_width=2.0,
        shadow_offset=4.0,
        align="center_bottom",
      )

  def _get_lane_info_hud_data(self) -> dict | None:
    try:
      sm = ui_state.sm
      navi = sm["carrotNavi"]
      if not bool(navi.connected):
        return None
      lane = navi.laneCurrent
      if not bool(lane.meta.present) or not bool(lane.visible):
        return None
      # Item timestamps need not advance for on-change delivery. Check the
      # publisher heartbeat instead, and honor explicit clears/disconnects.
      recv_time = float(sm.recv_time["carrotNavi"])
      age = time.monotonic() - recv_time
      if not math.isfinite(recv_time) or recv_time <= 0 or not 0 <= age <= 5.0:
        return None
      if hasattr(sm, "valid") and not sm.valid.get("carrotNavi", False):
        return None

      count = int(lane.count)
      if not 1 <= count <= 16 or any(len(values) > count for values in (lane.turnInfo, lane.available, lane.etcInfo)):
        return None
      turn_info = [int(v) for v in lane.turnInfo]
      available = [int(v) for v in lane.available]
      etc_info = [int(v) for v in lane.etcInfo]
    except Exception:
      return None

    return {
      "count": count,
      "turn_info": turn_info,
      "available": available,
      "etc_info": etc_info,
    }

  def _draw_lane_arrow(self, turn_code: int | None, cx: float, cy: float, size: float, color: rl.Color) -> None:
    # TMAP laneTurnInfo flags, not nTBTTurnType maneuver codes:
    # https://tmapapi.tmapmobility.com/main.html#androidEDCSDK/docs/androidDoc.RGData_laneInfo
    half = size * 0.34
    stroke = max(2.5, size * 0.10)
    head = max(5.0, size * 0.24)
    if turn_code is None or not 0 < turn_code <= 0x3f:
      rl.draw_line_ex(rl.Vector2(cx - half * 0.55, cy), rl.Vector2(cx + half * 0.55, cy), stroke, color)
      return

    paths = (
      (0x01, ((.45, 1), (.45, -.45), (-.45, -.45), (-.45, .55))),  # U-turn
      (0x02, ((0, 1), (0, -.15), (-1, -.15))),  # Left turn
      (0x04, ((0, 1), (0, 0), (-1, -1))),  # Toward left
      (0x08, ((0, 1), (0, -1))),  # Straight
      (0x10, ((0, 1), (0, 0), (1, -1))),  # Toward right
      (0x20, ((0, 1), (0, -.15), (1, -.15))),  # Right turn
    )
    for bit, points in paths:
      if not turn_code & bit:
        continue
      vertices = [rl.Vector2(cx + x * half, cy + y * half) for x, y in points]
      previous, tip = vertices[-2:]
      dx, dy = tip.x - previous.x, tip.y - previous.y
      length = math.hypot(dx, dy)
      ux, uy = dx / length, dy / length
      base = rl.Vector2(tip.x - ux * head, tip.y - uy * head)
      vertices[-1] = base
      for a, b in zip(vertices, vertices[1:]):
        rl.draw_line_ex(a, b, stroke, color)
      # Counter-clockwise in screen coordinates, including the down-facing U-turn.
      rl.draw_triangle(tip,
                       rl.Vector2(base.x + uy * head * .55, base.y - ux * head * .55),
                       rl.Vector2(base.x - uy * head * .55, base.y + ux * head * .55), color)

  def _draw_lane_info_hud(self, rect: rl.Rectangle) -> None:
    if rect.width < 1200:
      return

    lane_info = self._get_lane_info_hud_data()
    if lane_info is None:
      return

    tbt_info = self._get_turn_info_hud_data()
    tbt_visible = tbt_info["n_go_pos_dist"] > 0 and tbt_info["n_go_pos_time"] > 0

    panel_w = min(790, rect.width - 515)
    panel_h = 104
    panel_x = int(rect.x + rect.width - panel_w - 10)
    # Reserve the lower HUD/TPMS band even when no TBT card is visible.
    lower_top = rect.y + rect.height - (310 if tbt_visible else 230)
    panel_y = int(lower_top - 12 - panel_h)
    if panel_y < rect.y + UI_CONFIG.header_height:
      return

    self._draw_round_box(
      panel_x,
      panel_y,
      panel_w,
      panel_h,
      rl.Color(0, 0, 0, 120),
      line_color=rl.WHITE,
      roundness=20.0 / panel_h,
      segments=10,
      line_thickness=2,
    )

    count = lane_info["count"]
    turn_info = lane_info["turn_info"]
    available = lane_info["available"]
    etc_info = lane_info["etc_info"]

    lanes_area_x = panel_x + 16
    lanes_area_w = panel_w - 150
    gap = 8.0
    cell_w = min(68.0, (lanes_area_w - gap * (count - 1)) / count)
    cell_h = 78.0
    total_w = cell_w * count + gap * (count - 1)
    start_x = lanes_area_x + (lanes_area_w - total_w) * 0.5
    cell_y = panel_y + (panel_h - cell_h) * 0.5

    for idx in range(count):
      avail_val = available[idx] if idx < len(available) else 0
      turn_code = turn_info[idx] if idx < len(turn_info) else None
      etc_val = etc_info[idx] if idx < len(etc_info) else 0
      # Availability carries direction bits; recommendation is a separate flag.
      is_available = (turn_code is not None and 0 < turn_code <= 0x3f and
                      0 < avail_val <= 0x3f and not avail_val & ~turn_code)
      if is_available and 0 <= etc_val <= 0xff and etc_val & 0x80:
        fill = rl.Color(125, 225, 145, 195)  # Recommended lane
        outline = rl.Color(90, 230, 120, 240)
        arrow_color = rl.WHITE
      elif is_available:
        fill = rl.Color(95, 185, 255, 185)  # Available lane
        outline = rl.Color(135, 210, 255, 240)
        arrow_color = rl.WHITE
      else:
        fill = rl.Color(105, 112, 125, 165)  # Unavailable or unknown
        outline = rl.Color(150, 158, 170, 200)
        arrow_color = rl.Color(210, 215, 225, 180)

      cell_x = start_x + idx * (cell_w + gap)
      self._draw_round_box(
        cell_x,
        cell_y,
        cell_w,
        cell_h,
        fill,
        line_color=outline,
        roundness=12.0 / cell_h,
        segments=8,
        line_thickness=2,
      )

      if turn_code is None:
        arrow_color = rl.Color(arrow_color.r, arrow_color.g, arrow_color.b, min(arrow_color.a, 140))
      self._draw_lane_arrow(turn_code, cell_x + cell_w * 0.5, cell_y + cell_h * 0.5, min(cell_w, cell_h) * 0.65, arrow_color)

    # currentLane is copied without a documented index base. Do not guess an
    # ego-lane highlight or turn a route recommendation into vehicle localization.
    lane_num_text = f"-/{count}"
    draw_text_ui_style(
      lane_num_text,
      panel_x + panel_w - 74,
      panel_y + panel_h * 0.5 + 22,
      42,
      rl.WHITE,
      font=self._font_display,
      border_width=2.0,
      shadow_offset=4.0,
      align="center_bottom",
    )

  def _draw_turn_info_hud(self, rect: rl.Rectangle):
    if rect.width < 1200:
      return

    info = self._get_turn_info_hud_data()
    n_go_pos_dist = info["n_go_pos_dist"]
    n_go_pos_time = info["n_go_pos_time"]
    x_turn_info = info["x_turn_info"]
    x_dist_to_turn = info["x_dist_to_turn"]
    has_goal = n_go_pos_dist > 0 and n_go_pos_time > 0

    if not has_goal and x_turn_info <= 0:
      return

    # 垂直基准 tbt_y 不变；以下每个文字都用"底边"定位（_draw_text_left_bottom），
    # 标题贴框顶、右侧三行从标题下方依次往下排，彼此以及与绿块都不会叠在一起。
    box_w = 790 if has_goal else 360
    tbt_x = int(rect.x + rect.width - box_w - 10)
    tbt_y = int(rect.y + rect.height - 250) - 20

    frame_x = tbt_x
    frame_y = tbt_y - 66
    frame_w = box_w
    frame_h = 306

    self._draw_round_box(
      frame_x,
      frame_y,
      frame_w,
      frame_h,
      rl.Color(0, 0, 0, 120),
      line_color=rl.WHITE,
      roundness=30.0 / 306.0,
      segments=12,
      line_thickness=2,
    )

    # 标题（路名/TBT 主文本）：底边压在 tbt_y-12，整体落在绿色大框上沿（tbt_y-5）之上，
    # 中文补字字体更高一倍也不会被绿块盖住。
    if info["tbt_main_text"]:
      self._draw_text_left_bottom(
        info["tbt_main_text"], tbt_x + 20, tbt_y - 15, 40, rl.WHITE,
        font=self._font_display, border_width=2.0, shadow_offset=4.0,
      )

    if x_turn_info > 0:
      bx = tbt_x + 100
      by = tbt_y + 85
      atc_type = info["atc_type"]
      atc_active_type = bool(atc_type and atc_type not in ("none", "none prepare"))

      if atc_active_type:
        fill_color = rl.Color(0, 255, 0, 100) if "prepare" in atc_type else rl.GREEN
        self._draw_round_box(
          bx - 80, by - 90, 160, 230,
          fill_color,
          line_color=rl.BLACK,
          roundness=15.0 / 230.0,
          segments=8,
          line_thickness=1,
        )

      self._draw_turn_icon(x_turn_info, bx, by, 140)

      dist_text = self._format_turn_distance_text(x_dist_to_turn)
      if dist_text:
        draw_text_ui_style(
          dist_text,
          bx, by + 120, 40, rl.WHITE,
          font=self._font_bold,
          border_width=2.0,
          shadow_offset=4.0,
          align="center_bottom",
        )

      if not has_goal:
        if atc_active_type:
          if "canceled" in atc_type:
            atc_label, atc_color = "ATC 취소", rl.YELLOW
          elif "prepare" in atc_type:
            atc_label, atc_color = "ATC 준비", rl.Color(180, 255, 180, 255)
          else:
            atc_label, atc_color = "ATC 작동", rl.GREEN
        else:
          atc_label, atc_color = "V-NAVI", COLORS.VEHICLE_NAVI_LAVENDER
        self._draw_text_left_bottom(
          atc_label, tbt_x + 195, tbt_y + 100, 34, atc_color,
          font=self._font_bold, border_width=2.0, shadow_offset=4.0,
        )

    # 右侧三行（到达时间 / 剩余距离 / 监控·测速提示）整体上移：从 tbt_y+80 起按实测
    # 字高往下排，行间留 12~14px，最后一行还被框底兜住，不会顶出框外。
    eta_text = self._format_eta_text(n_go_pos_time)
    go_dist_text = self._format_go_pos_distance_text(n_go_pos_dist)
    eta_h = int(self._measure_turn_text(eta_text, 50).y) if eta_text else 0
    dist_h = int(self._measure_turn_text(go_dist_text, 50).y) if go_dist_text else 0
    eta_bottom = tbt_y + 80
    dist_bottom = eta_bottom + (eta_h + 12 if eta_text else 0)
    label_y = min(dist_bottom + (dist_h + 14 if go_dist_text else 0), frame_y + frame_h - 34)

    if not has_goal:
      return

    if info["sdi_descr"]:
      label_x = tbt_x + 200
      size = self._measure_turn_text(info["sdi_descr"], 40, font=self._font_display)
      bar_pad = 8
      bar_h = max(48, int(size.y) + bar_pad * 2)
      # 绿条与文字共用同一条底边（文字底边 = label_y + 6），上下各留 bar_pad，
      # 这样"Speed camera / 交通监控"这类字样始终落在长条内部。
      self._draw_round_box(
        label_x - 10,
        label_y + 6 - int(size.y) - bar_pad,
        int(size.x) + 20,
        bar_h,
        rl.GREEN,
        roundness=10.0 / bar_h,
        segments=8,
        line_thickness=0,
      )
      self._draw_text_left_bottom(
        info["sdi_descr"], label_x, label_y, 40, rl.WHITE,
        font=self._font_display, border_width=1.5, shadow_offset=3.0,
      )
    elif info["road_name"]:
      self._draw_text_left_bottom(
        info["road_name"], tbt_x + 200, label_y, 40, rl.WHITE,
        font=self._font_display, border_width=1.5, shadow_offset=3.0,
      )

    if eta_text:
      self._draw_text_left_bottom(
        eta_text, tbt_x + 190, eta_bottom, 50, rl.WHITE,
        font=self._font_bold, border_width=2.0, shadow_offset=4.0,
      )

    if go_dist_text:
      self._draw_text_left_bottom(
        go_dist_text, tbt_x + 310, dist_bottom, 50, rl.WHITE,
        font=self._font_bold, border_width=2.0, shadow_offset=4.0,
      )

  def _draw_set_speed_carrot(self, rect: rl.Rectangle) -> None:

    # C drawHud anchor
    bx = int(rect.x + 140)
    by = int(rect.y + rect.height - 230)

    speed_limit_info = self._get_speed_limit_info()
    if instrument_mode() != MODERN:
      # 1 经典仪表：设备原有左下角仪表栏（背景框、速度面板、底行状态、框内限速牌），一行不改
      self._draw_carrot_main_background(bx, by, speed_limit_info)
      self._draw_carrot_traffic_light(bx, by)
      self._draw_carrot_speed_panel(bx, by)
      self._draw_carrot_lower_status(bx, by)
      self._draw_carrot_speed_limit_box(bx, by, speed_limit_info)
      self._draw_carrot_device_state(bx, by)
    # 2 现代仪表：官方 speed-block 与顶部状态行（含日期时间）全部由 ModernInstrument 绘制
    #   （见 modern_instrument.py），左下仪表框、上方三个绿色格子、经典日期时间一律不画。
    #   经典仪表的 ShowDateTime / ShowDeviceState 参数在本模式完全不参与绘制。
    #   信号灯、导航信息不属于仪表栏，两种模式照常绘制。

    self._draw_turn_info_hud(rect)
    self._draw_lane_info_hud(rect)


class PlotRenderer:
  PLOT_MAX = 400

  def __init__(self):
    self._plot_size = 0
    self._plot_index = 0
    self._plot_queue = [[0.0] * self.PLOT_MAX for _ in range(3)]
    self._plot_min = 0.0
    self._plot_max = 0.0
    self._plot_x = 350.0
    self._plot_width = 1000.0
    self._plot_y = 40.0
    self._plot_height = 300.0
    self._plot_dx = 2.0
    self._show_plot_mode_prev = -1
    self._ready = False
    self._title = ''

  def _clear(self):
    self._plot_size = 0
    self._plot_index = 0
    self._plot_min = 0.0
    self._plot_max = 0.0
    self._plot_queue = [[0.0] * self.PLOT_MAX for _ in range(3)]

  def _make_plot_data(self, sm, show_plot_mode: int):
    car_state = sm['carState']
    lp = sm['longitudinalPlan']
    car_control = sm['carControl']
    controls_state = sm['controlsState']

    a_ego = float(car_state.aEgo)
    v_ego = float(car_state.vEgo)

    accel = 0.0
    try:
      accel = float(lp.accels[0])
    except Exception:
      pass

    speeds_0 = 0.0
    try:
      speeds_0 = float(lp.speeds[0])
    except Exception:
      pass

    accel_out = 0.0
    try:
      accel_out = float(car_control.actuators.accel)
    except Exception:
      pass

    if show_plot_mode in (0, 1):
      return [a_ego, accel, accel_out], '1.Accel (Y:a_ego, G:a_target, O:a_out)'

    if show_plot_mode == 2:
      return [speeds_0, v_ego, a_ego], '2.Speed/Accel(Y:speed_0, G:v_ego, O:a_ego)'

    if show_plot_mode == 3:
      pos_32 = 0.0
      vel_32 = 0.0
      vel_0 = 0.0
      try:
        pos_32 = float(sm['modelV2'].position.x[32])
      except Exception:
        pass
      try:
        vel_32 = float(sm['modelV2'].velocity.x[32])
      except Exception:
        pass
      try:
        vel_0 = float(sm['modelV2'].velocity.x[0])
      except Exception:
        pass
      return [pos_32, vel_32, vel_0], '3.Model(Y:pos_32, G:vel_32, O:vel_0)'

    if show_plot_mode == 4:
      a_lead_k = 0.0
      v_rel = 0.0
      try:
        a_lead_k = float(sm['radarState'].leadOne.aLeadK)
      except Exception:
        pass
      try:
        v_rel = float(sm['radarState'].leadOne.vRel)
      except Exception:
        pass
      return [accel, a_lead_k, v_rel], '4.Lead(Y:accel, G:a_lead, O:v_rel)'

    if show_plot_mode == 5:
      a_lead = 0.0
      j_lead = 0.0
      try:
        a_lead = float(sm['radarState'].leadOne.aLead)
      except Exception:
        pass
      try:
        j_lead = float(sm['radarState'].leadOne.jLead)
      except Exception:
        pass
      return [a_ego, a_lead, j_lead], '5.Lead(Y:a_ego, G:a_lead, O:j_lead)'

    if show_plot_mode == 6:
      actual_lat_accel = 0.0
      desired_lat_accel = 0.0
      output = 0.0
      try:
        actual_lat_accel = float(controls_state.lateralControlState.torqueState.actualLateralAccel) * 10.0
      except Exception:
        pass
      try:
        desired_lat_accel = float(controls_state.lateralControlState.torqueState.desiredLateralAccel) * 10.0
      except Exception:
        pass
      try:
        output = float(controls_state.lateralControlState.torqueState.output) * 10.0
      except Exception:
        pass
      return [actual_lat_accel, desired_lat_accel, output], '6.Steer(Y:actual, G:desire, O:output)'

    if show_plot_mode == 7:
      actual_angle = float(car_state.steeringAngleDeg)
      target_angle = 0.0
      angle_offset = 0.0
      try:
        target_angle = float(car_control.actuators.steeringAngleDeg)
      except Exception:
        pass
      try:
        angle_offset = float(sm['liveParameters'].angleOffsetDeg) * 10.0
      except Exception:
        pass
      return [actual_angle, target_angle, angle_offset], '7.SteerA (Y:Actual, G:Target, O:Offset*10)'

    if show_plot_mode == 8:
      curvature = 0.0
      try:
        curvature = float(car_control.actuators.curvature) * 10000.0
      except Exception:
        pass
      return [curvature, curvature, curvature], '8.Curvature (*10000)'

    return [0.0, 0.0, 0.0], 'no data'

  def _update_plot_queue(self, plot_data):
    self._plot_index = (self._plot_index + 1) % self.PLOT_MAX

    for i in range(3):
      self._plot_queue[i][self._plot_index] = float(plot_data[i])

    if self._plot_size < self.PLOT_MAX:
      self._plot_size += 1

    self._plot_min = float('inf')
    self._plot_max = float('-inf')
    for i in range(3):
      values = self._plot_queue[i][:self._plot_size] if self._plot_size < self.PLOT_MAX else self._plot_queue[i]
      self._plot_min = min(self._plot_min, min(values))
      self._plot_max = max(self._plot_max, max(values))

    if self._plot_min == float('inf'):
      self._plot_min = -2.0
    if self._plot_max == float('-inf'):
      self._plot_max = 2.0

    if self._plot_min > -2.0:
      self._plot_min = -2.0
    if self._plot_max < 2.0:
      self._plot_max = 2.0

  def _draw_plotting(self, index: int, x_base: float, y_base: float, color, font):
    if self._plot_size <= 0:
      return

    plot_range = self._plot_max - self._plot_min
    plot_ratio = self._plot_height if plot_range < 1.0 else (self._plot_height / plot_range)

    prev = None
    latest_x = None
    latest_y = None
    latest_value = 0.0

    for i in range(self._plot_size):
      data = self._plot_queue[index][(self._plot_index - i + self.PLOT_MAX) % self.PLOT_MAX]
      plot_y = y_base + self._plot_height - (data - self._plot_min) * plot_ratio
      plot_x = x_base + (self._plot_size - i) * self._plot_dx

      pt = rl.Vector2(plot_x, plot_y)
      if prev is not None:
        rl.draw_line_ex(prev, pt, 3.0, color)
      else:
        latest_x = plot_x
        latest_y = plot_y
        latest_value = data
      prev = pt

    if latest_x is not None and latest_y is not None:
      draw_text_ui_style(
        f'{latest_value:.2f}', latest_x + 50, latest_y + (40 if index > 0 else 0), 40, color,
        font=font, border_width=2.0, shadow_offset=4.0, align='center_bottom',
      )

  def draw(self, rect: rl.Rectangle, font, show_plot_mode: int) -> None:
    self.update(show_plot_mode)
    self.paint(rect, font)

  def update(self, show_plot_mode: int) -> None:
    self._ready = False
    if show_plot_mode == 0:
      return
    try:
      if not ui_state.sm.alive['carState'] or not ui_state.sm.alive['longitudinalPlan']:
        return
    except Exception:
      return

    if show_plot_mode != self._show_plot_mode_prev:
      self._clear()
      self._show_plot_mode_prev = show_plot_mode

    try:
      plot_data, title = self._make_plot_data(ui_state.sm, show_plot_mode)
    except Exception:
      return

    self._update_plot_queue(plot_data)
    self._title = title
    self._ready = True

  def paint(self, rect: rl.Rectangle, font) -> None:
    if not self._ready or rect.width < 1200:
      return

    x_base = rect.x + self._plot_x
    y_base = rect.y + self._plot_y
    colors = [rl.YELLOW, rl.GREEN, rl.Color(255, 165, 0, 255)]

    for i in range(3):
      self._draw_plotting(i, x_base, y_base, colors[i], font)

    draw_text_ui_style(
      self._title, x_base + 400, y_base - 20, 25, rl.WHITE,
      font=font, border_width=2.0, shadow_offset=4.0, align='center_bottom',
    )
