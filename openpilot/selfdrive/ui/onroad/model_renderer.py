import math
import colorsys
import json
import os
import time
import numpy as np

from openpilot.selfdrive.ui.onroad.path_geometry import project_path, sample_path
from openpilot.selfdrive.ui.render_diagnostics import RenderDiagnostics
import pyray as rl
from openpilot.cereal import messaging, car, log
from dataclasses import dataclass, field
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.params import Params
from openpilot.selfdrive.locationd.calibrationd import HEIGHT_INIT
from openpilot.selfdrive.ui.amapnavi_overlay import draw_barriers_c3
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.radar_display import select_radar_display_points
from openpilot.selfdrive.ui.vision_status import blindspot_source_packet, blindspot_sources
from openpilot.selfdrive.ui.road_markings import (
  LANE_DASH_LENGTH_M as LANE_DASH_LENGTH_M, LANE_DASH_GAP_M as LANE_DASH_GAP_M,
  lane_dash_segments, project_lane_segments, project_blindspot_barrier, blindspot_barrier_quads,
)
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_draw import draw_text_ui_style
from openpilot.system.ui.lib.shader_polygon import draw_polygon, draw_polygon_solid, Gradient
from openpilot.system.ui.lib import native_draw, native_geometry, native_text
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.lib.overlay_cache import OverlayLayer, DisplayClock

CLIP_MARGIN = 500
MIN_DRAW_DISTANCE = 10.0
MAX_DRAW_DISTANCE = 100.0
CARROT_PARAM_REFRESH_INTERVAL = 1.0
# B 分支 SP 融合居中（Blendful）的青蓝色窄车道带参数
BLENDFUL_COLOR = (0, 200, 255)
BLENDFUL_ALPHA_MAX = 150  # 降低青蓝带亮度，原 255
BLENDFUL_INTENSITY_FULL = 0.35  # 介入强度满量程：融合居中带来的横向加速度 m/s²
BLENDFUL_ALPHA_BASE = 0.35  # 无介入时的基础亮度占比，介入越强越亮，上限仍为 150
BLENDFUL_HALF_WIDTH = 0.15  # m
BLENDFUL_LANE_WIDTH_CLIP = (2.8, 4.5)  # m

SP_STOCK_PATH_GRADIENT = Gradient(
  start=(0.0, 1.0),
  end=(0.0, 0.0),
  colors=[rl.Color(13, 248, 122, 102), rl.Color(114, 255, 92, 89), rl.Color(114, 255, 92, 0)],
  stops=[0.0, 0.5, 1.0],
)

LaneChangeState = log.LaneChangeState

THROTTLE_COLORS = [
  rl.Color(13, 248, 122, 102),   # HSLF(148/360, 0.94, 0.51, 0.4)
  rl.Color(114, 255, 92, 89),    # HSLF(112/360, 1.0, 0.68, 0.35)
  rl.Color(114, 255, 92, 0),     # HSLF(112/360, 1.0, 0.68, 0.0)
]

NO_THROTTLE_COLORS = [
  rl.Color(242, 242, 242, 102), # HSLF(148/360, 0.0, 0.95, 0.4)
  rl.Color(242, 242, 242, 89),  # HSLF(112/360, 0.0, 0.95, 0.35)
  rl.Color(242, 242, 242, 0),   # HSLF(112/360, 0.0, 0.95, 0.0)
]


@dataclass
class ModelPoints:
  raw_points: np.ndarray = field(default_factory=lambda: np.empty((0, 3), dtype=np.float32))
  projected_points: np.ndarray = field(default_factory=lambda: np.empty((0, 2), dtype=np.float32))


@dataclass
class LeadVehicle:
  glow: list[float] = field(default_factory=list)
  chevron: list[float] = field(default_factory=list)
  fill_alpha: int = 0

@dataclass
class RadarLeadInfo:
  x: float = 0.0
  y: float = 0.0
  ax: float = 0.0
  ay: float = 0.0
  d_rel: float = 0.0
  y_rel: float = 0.0
  v_rel: float = 0.0
  v_lat: float = 0.0
  v_sum: float = 0.0
  radar: bool = False
  model_prob: float = 0.0
  has_future_point: bool = False




class ModelRenderer(Widget):
  def __init__(self):
    super().__init__()
    self._overlay = OverlayLayer(0)
    self._overlay_state = None
    self._display_clock = DisplayClock()
    self._model_frame = -1
    self._params_frame = -1
    self._longitudinal_control = False
    self._experimental_mode = False
    self._blend_filter = FirstOrderFilter(1.0, 0.25, 1 / gui_app.target_fps)
    self._sp_width_filter = FirstOrderFilter(0.9, 0.1, 1 / gui_app.target_fps)
    self._sp_grad_accel = np.zeros(20, dtype=np.float32)
    self._blendful_alpha = FirstOrderFilter(0.0, 0.3, 1 / gui_app.target_fps)
    self._blendful_intensity = FirstOrderFilter(0.0, 0.5, 1 / gui_app.target_fps)
    self._blendful_state = None
    self._blendful_state_ts = 0.0
    self._prev_allow_throttle = True
    self._lane_line_probs = np.zeros(4, dtype=np.float32)
    self._road_edge_stds = np.zeros(2, dtype=np.float32)
    self._lead_vehicles = [LeadVehicle(), LeadVehicle()]
    self._path_offset_z = HEIGHT_INIT[0]

    # Initialize ModelPoints objects
    self._path = ModelPoints()
    self._lane_lines = [ModelPoints() for _ in range(4)]
    self._road_edges = [ModelPoints() for _ in range(2)]
    self._acceleration_x = np.empty((0,), dtype=np.float32)

    # Transform matrix (3x3 for car space to screen space)
    self._car_space_transform = np.zeros((3, 3), dtype=np.float32)
    self._transform_dirty = True
    self._clip_region = None

    self._exp_gradient = Gradient(
      start=(0.0, 1.0),  # Bottom of path
      end=(0.0, 0.0),  # Top of path
      colors=[],
      stops=[],
    )

    # Get longitudinal control setting from car parameters
    if car_params := Params().get("CarParams"):
      cp = messaging.log_from_bytes(car_params, car.CarParams)
      self._longitudinal_control = cp.openpilotLongitudinalControl

    self._font_display: rl.Font = gui_app.font(FontWeight.DISPLAY)
    self._init_carrot()
    self._render_diagnostics = RenderDiagnostics('uiModel')

    # 停车状态计数 (移植自旧版 0.9.9 FrogPilot/Carrot 的 drawStoppedTimer)

  def set_transform(self, transform: np.ndarray):
    self._car_space_transform = transform.astype(np.float32)
    self._transform_dirty = True

  def _render(self, rect: rl.Rectangle):
    state = self._overlay_state
    self._overlay.draw(rect, self._paint, state.key if state else None,
                       enabled=state is not None and state.enabled, urgent=state is not None and state.urgent)

  def _paint(self, rect: rl.Rectangle):
    self._display_clock.tick()
    sm = ui_state.sm

    # Check if data is up-to-date
    if (sm.recv_frame["liveCalibration"] < ui_state.started_frame or
        sm.recv_frame["modelV2"] < ui_state.started_frame):
      return

    # Set up clipping region
    self._clip_region = rl.Rectangle(
      rect.x - CLIP_MARGIN, rect.y - CLIP_MARGIN, rect.width + 2 * CLIP_MARGIN, rect.height + 2 * CLIP_MARGIN
    )

    # Update state
    self._experimental_mode = sm['selfdriveState'].experimentalMode

    live_calib = sm['liveCalibration']
    self._path_offset_z = live_calib.height[0] if live_calib.height else HEIGHT_INIT[0]

    if sm.recv_frame['carParams'] != self._params_frame:
      self._params_frame = sm.recv_frame['carParams']
      self._longitudinal_control = sm['carParams'].openpilotLongitudinalControl

    model = sm['modelV2']
    if sm.recv_frame['modelV2'] != self._model_frame:
      self._model_frame = sm.recv_frame['modelV2']
      self._update_raw_points(model)

    if self._path.raw_points.shape[0] == 0:
      return

    # The Carrot renderers below rebuild all projected geometry they consume.
    # The legacy _update_model/_update_leads results only feed the disabled draw
    # calls, and _draw_path_carrot immediately replaces path.projected_points.
    self._transform_dirty = False

    # Legacy renderers are intentionally disabled. Restore their update pipeline
    # together with these draw calls if they are ever enabled again.
    # self._draw_lane_lines()
    # self._draw_path(sm)
    # self._draw_lead_indicator()
    self._draw_carrot_overlays(sm)
    from openpilot.selfdrive.ui.stop_object import draw_stop_object
    draw_stop_object(self, sm, started_frame=ui_state.started_frame)

  def _read_blendful_state(self) -> tuple[float, float, float, float, float]:
    """读取模型进程低频写入的融合居中状态：trust, corr, l_prob, r_prob, lane_width。"""
    now = time.monotonic()
    if now - getattr(self, "_blendful_state_ts", 0.0) >= 0.15:
      self._blendful_state_ts = now
      trust = curv = l_prob = r_prob = lane_width = 0.0
      try:
        with open("/data/carrot_state/blendful_state", "r", encoding="utf-8") as f:
          parts = f.read().strip().split(",")
        if len(parts) >= 2:
          trust, curv = float(parts[0]), float(parts[1])
        if len(parts) >= 5:
          l_prob, r_prob, lane_width = float(parts[2]), float(parts[3]), float(parts[4])
      except (OSError, ValueError):
        pass
      self._blendful_state = (trust, curv, l_prob, r_prob, lane_width)
    return getattr(self, "_blendful_state", (0.0, 0.0, 0.0, 0.0, 0.0))

  def _draw_blendful_lane_carrot(self, sm) -> None:
    """移植 B 分支 sunnypilot/onroad/blendful.py：融合居中介入时的青蓝色窄车道带。

    纯色带，无渐变色标与加速度索引，且最大距离固定，不会在广角下底部缺失或在长焦下往前闪动。
    """
    trust, curv, l_prob, r_prob, lane_width = self._read_blendful_state()
    v_ego = max(float(sm['carState'].vEgo), 0.0) if sm.valid['carState'] else 0.0
    raw_intensity = float(np.clip(abs(curv) * v_ego ** 2 / BLENDFUL_INTENSITY_FULL, 0.0, 1.0))
    intensity = self._blendful_intensity.update(raw_intensity)
    alpha = self._blendful_alpha.update(float(trust > 0.0 and l_prob + r_prob > 0.0))
    if (alpha < 0.01 or trust <= 0.05 or l_prob + r_prob <= 0.0 or
        not sm.valid['selfdriveState'] or not sm['selfdriveState'].enabled):
      return

    left = self._lane_lines[1].raw_points
    right = self._lane_lines[2].raw_points
    stds = list(sm['modelV2'].laneLineStds)
    if left.shape[0] == 0 or right.shape != left.shape or len(stds) < 3:
      return

    # 与 B 分支 blendful.py 逐式一致：按左右车道线方差加权求融合居中线
    half_width = (np.clip(right[:, 1] - left[:, 1], *BLENDFUL_LANE_WIDTH_CLIP) / 2
                  if l_prob * r_prob > 0.5 else lane_width / 2)
    l_var = stds[1] ** 2 / max(l_prob, 1e-4)
    r_var = stds[2] ** 2 / max(r_prob, 1e-4)
    center = left.copy()
    center[:, 1] = (r_var * (left[:, 1] + half_width) + l_var * (right[:, 1] - half_width)) / (l_var + r_var)

    # 车道线 X_IDXS 从 0m 起且近端密集（0/0.1875/0.75/1.69m），广角下必然延伸出屏幕底边
    max_distance = float(np.clip(center[-1, 0], MIN_DRAW_DISTANCE, MAX_DRAW_DISTANCE))
    max_idx = self._get_path_length_idx(center[:, 0], max_distance)
    points = self._map_line_to_polygon(center, BLENDFUL_HALF_WIDTH, 0.0, max_idx, max_distance)
    if points.size:
      a = int(np.clip(trust, 0.2, 1.0) * BLENDFUL_ALPHA_MAX * alpha *
              (BLENDFUL_ALPHA_BASE + (1.0 - BLENDFUL_ALPHA_BASE) * intensity))
      draw_polygon(self._rect, points, rl.Color(*BLENDFUL_COLOR, a))

  def _draw_blendful_indicator(self, sm) -> None:
    trust, curv, _l_prob, _r_prob, _lane_width = self._read_blendful_state()
    if trust <= 0.05 or abs(curv) <= 1e-4:
      return
    alpha = int(np.clip(60 + trust * 180, 60, 190))
    tex = getattr(self, "_blendful_icon", None)
    if tex is None:
      tex = gui_app.texture("images/blendful_icon.png", 56, 64)
      self._blendful_icon = tex
    rect = self._rect
    bx = rect.x + 140
    by = rect.y + rect.height - 230
    # 与 hud_renderer._draw_carrot_main_background 的仪表大框对齐：
    # 靠左对齐，距大框左边框 12px；置于大框上沿上方 12px
    try:
      with open("/data/params/d/ShowDeviceState", encoding="utf-8") as f:
        show_dev = int(f.read().strip())
    except (OSError, ValueError):
      show_dev = 0
    box_top = by - (270 if show_dev > 0 else 130)
    x = bx - 120 + 12
    y = box_top - 12 - 64
    rl.draw_texture(tex, int(x), int(y), rl.Color(255, 255, 255, alpha))

  def _draw_carrot_overlays(self, sm) -> None:
    timing = self._render_diagnostics
    timing.start()
    timing.call('path', self._draw_path_carrot, sm)
    timing.call('lanes', self._draw_lane_lines_carrot, sm)
    timing.call('blendful_lane', self._draw_blendful_lane_carrot, sm)
    timing.call('blindspot', self._draw_blind_spot_carrot, sm)
    timing.call('radar', self._draw_radar_info_carrot, sm)
    # 青蓝色窄带已表达融合居中介入，去掉左上角独立图标
    # timing.call('blendful', self._draw_blendful_indicator, sm)
    # 停车状态计数 + 驾驶数据面板（移植自旧版 0.9.9 / Qt DriveStatsPanel）
    # 驾驶数据面板不在行驶界面绘制：
    # 正相的驾驶数据面板在待机主页 home.py 中，
    # 行驶界面再绘制会遮挤视野。
    # self._draw_drive_stats_panel_carrot()
    timing.finish()

  def _update_raw_points(self, model):
    """Update raw 3D points from model data"""
    self._path.raw_points = np.array([model.position.x, model.position.y, model.position.z], dtype=np.float32).T

    for i, lane_line in enumerate(model.laneLines):
      self._lane_lines[i].raw_points = np.array([lane_line.x, lane_line.y, lane_line.z], dtype=np.float32).T

    for i, road_edge in enumerate(model.roadEdges):
      self._road_edges[i].raw_points = np.array([road_edge.x, road_edge.y, road_edge.z], dtype=np.float32).T

    self._lane_line_probs = np.array(model.laneLineProbs, dtype=np.float32)
    self._road_edge_stds = np.array(model.roadEdgeStds, dtype=np.float32)
    self._acceleration_x = np.array(model.acceleration.x, dtype=np.float32)

  def _update_leads(self, radar_state, path_x_array):
    """Update positions of lead vehicles"""
    self._lead_vehicles = [LeadVehicle(), LeadVehicle()]
    leads = [radar_state.leadOne, radar_state.leadTwo]

    for i, lead_data in enumerate(leads):
      if lead_data and lead_data.status:
        d_rel, y_rel, v_rel = lead_data.dRel, lead_data.yRel, lead_data.vRel
        idx = self._get_path_length_idx(path_x_array, d_rel)

        # Get z-coordinate from path at the lead vehicle position
        z = self._path.raw_points[idx, 2] if idx < len(self._path.raw_points) else 0.0
        point = self._map_to_screen(d_rel, -y_rel, z + self._path_offset_z)
        if point:
          self._lead_vehicles[i] = self._update_lead_vehicle(d_rel, v_rel, point, self._rect)

  def _update_model(self, lead, path_x_array):
    """Update model visualization data based on model message"""
    max_distance = np.clip(path_x_array[-1], MIN_DRAW_DISTANCE, MAX_DRAW_DISTANCE)
    max_idx = self._get_path_length_idx(self._lane_lines[0].raw_points[:, 0], max_distance)

    # Update lane lines using raw points
    for i, lane_line in enumerate(self._lane_lines):
      lane_line.projected_points = self._map_line_to_polygon(
        lane_line.raw_points, 0.025 * self._lane_line_probs[i], 0.0, max_idx, max_distance
      )

    # Update road edges using raw points
    for road_edge in self._road_edges:
      road_edge.projected_points = self._map_line_to_polygon(road_edge.raw_points, 0.025, 0.0, max_idx, max_distance)

    # Update path using raw points
    if lead and lead.status:
      lead_d = lead.dRel * 2.0
      max_distance = np.clip(lead_d - min(lead_d * 0.35, 10.0), 0.0, max_distance)

    max_idx = self._get_path_length_idx(path_x_array, max_distance)
    self._path.projected_points = self._map_line_to_polygon(
      self._path.raw_points, 0.9, self._path_offset_z, max_idx, max_distance, allow_invert=False
    )

    self._update_experimental_gradient()

  def _update_experimental_gradient(self):
    """Pre-calculate experimental mode gradient colors"""
    if not self._experimental_mode:
      return

    max_len = min(len(self._path.projected_points) // 2, len(self._acceleration_x))

    segment_colors = []
    gradient_stops = []

    i = 0
    while i < max_len:
      # Some points (screen space) are out of frame (rect space)
      track_y = self._path.projected_points[i][1]
      if track_y < self._rect.y or track_y > (self._rect.y + self._rect.height):
        i += 1
        continue

      # Calculate color based on acceleration (0 is bottom, 1 is top)
      lin_grad_point = 1 - (track_y - self._rect.y) / self._rect.height

      # speed up: 120, slow down: 0
      path_hue = np.clip(60 + self._acceleration_x[i] * 35, 0, 120)

      saturation = min(abs(self._acceleration_x[i] * 1.5), 1)
      lightness = np.interp(saturation, [0.0, 1.0], [0.95, 0.62])
      alpha = np.interp(lin_grad_point, [0.75 / 2.0, 0.75], [0.4, 0.0])

      # Use HSL to RGB conversion
      color = self._hsla_to_color(path_hue / 360.0, saturation, lightness, alpha)

      gradient_stops.append(lin_grad_point)
      segment_colors.append(color)

      # Skip a point, unless next is last
      i += 1 + (1 if (i + 2) < max_len else 0)

    # Store the gradient in the path object
    self._exp_gradient = Gradient(
      start=(0.0, 1.0),  # Bottom of path
      end=(0.0, 0.0),  # Top of path
      colors=segment_colors,
      stops=gradient_stops,
    )

  def _update_lead_vehicle(self, d_rel, v_rel, point, rect):
    speed_buff, lead_buff = 10.0, 40.0

    # Calculate fill alpha
    fill_alpha = 0
    if d_rel < lead_buff:
      fill_alpha = 255 * (1.0 - (d_rel / lead_buff))
      if v_rel < 0:
        fill_alpha += 255 * (-1 * (v_rel / speed_buff))
      fill_alpha = min(fill_alpha, 255)

    # Calculate size and position
    sz = np.clip((25 * 30) / (d_rel / 3 + 30), 15.0, 30.0) * 2.35
    x = np.clip(point[0], 0.0, rect.width - sz / 2)
    y = min(point[1], rect.height - sz * 0.6)

    g_xo = sz / 5
    g_yo = sz / 10

    glow = [(x + (sz * 1.35) + g_xo, y + sz + g_yo), (x, y - g_yo), (x - (sz * 1.35) - g_xo, y + sz + g_yo)]
    chevron = [(x + (sz * 1.25), y + sz), (x, y), (x - (sz * 1.25), y + sz)]

    return LeadVehicle(glow=glow, chevron=chevron, fill_alpha=int(fill_alpha))

  def _draw_lane_lines(self):
    """Draw lane lines and road edges"""
    for i, lane_line in enumerate(self._lane_lines):
      if lane_line.projected_points.size == 0:
        continue

      alpha = np.clip(self._lane_line_probs[i], 0.0, 0.7)
      color = rl.Color(255, 255, 255, int(alpha * 255))
      draw_polygon(self._rect, lane_line.projected_points, color)

    for i, road_edge in enumerate(self._road_edges):
      if road_edge.projected_points.size == 0:
        continue

      alpha = np.clip(1.0 - self._road_edge_stds[i], 0.0, 1.0)
      color = rl.Color(255, 0, 0, int(alpha * 255))
      draw_polygon(self._rect, road_edge.projected_points, color)

  def _draw_path(self, sm):
    """Draw path with dynamic coloring based on mode and throttle state."""
    if not self._path.projected_points.size:
      return

    allow_throttle = sm['longitudinalPlan'].allowThrottle or not self._longitudinal_control
    self._blend_filter.update(int(allow_throttle))

    if self._experimental_mode:
      # Draw with acceleration coloring
      if len(self._exp_gradient.colors) > 1:
        draw_polygon(self._rect, self._path.projected_points, gradient=self._exp_gradient)
      else:
        draw_polygon(self._rect, self._path.projected_points, rl.Color(255, 255, 255, 30))
    else:
      # Blend throttle/no throttle colors based on transition
      blend_factor = round(self._blend_filter.x * 100) / 100
      blended_colors = self._blend_colors(NO_THROTTLE_COLORS, THROTTLE_COLORS, blend_factor)
      gradient = Gradient(
        start=(0.0, 1.0),  # Bottom of path
        end=(0.0, 0.0),  # Top of path
        colors=blended_colors,
        stops=[0.0, 0.5, 1.0],
      )
      draw_polygon(self._rect, self._path.projected_points, gradient=gradient)

  def _draw_lead_indicator(self):
    # Draw lead vehicles if available
    for lead in self._lead_vehicles:
      if not lead.glow or not lead.chevron:
        continue

      rl.draw_triangle_fan(lead.glow, len(lead.glow), rl.Color(218, 202, 37, 255))
      rl.draw_triangle_fan(lead.chevron, len(lead.chevron), rl.Color(201, 34, 49, lead.fill_alpha))

  @staticmethod
  def _get_path_length_idx(pos_x_array: np.ndarray, path_distance: float) -> int:
    """Get the index corresponding to the given path distance"""
    if len(pos_x_array) == 0:
      return 0
    indices = np.where(pos_x_array <= path_distance)[0]
    return indices[-1] if indices.size > 0 else 0

  def _map_to_screen(self, in_x, in_y, in_z):
    """Project a point in car space to screen space"""
    input_pt = np.array([in_x, in_y, in_z])
    pt = self._car_space_transform @ input_pt

    if abs(pt[2]) < 1e-6:
      return None

    x, y = pt[0] / pt[2], pt[1] / pt[2]

    clip = self._clip_region
    if not (clip.x <= x <= clip.x + clip.width and clip.y <= y <= clip.y + clip.height):
      return None

    return (x, y)

  def _map_line_to_polygon(self, line: np.ndarray, y_off: float, z_off: float, max_idx: int, max_distance: float, allow_invert: bool = True, y_shift: float = 0.0, start_idx: int = 0) -> np.ndarray:
    return native_geometry.project_ribbon(line, y_off, z_off, max_idx, self._car_space_transform,
                                          self._clip_region, allow_invert, max_distance, y_shift, start_idx)

  @staticmethod
  def _hsla_to_color(h, s, l, a):
    rgb = colorsys.hls_to_rgb(h, l, s)
    return rl.Color(
      int(rgb[0] * 255),
      int(rgb[1] * 255),
      int(rgb[2] * 255),
      int(a * 255)
    )

  @staticmethod
  def _blend_colors(begin_colors, end_colors, t):
    if t >= 1.0:
      return end_colors
    if t <= 0.0:
      return begin_colors

    inv_t = 1.0 - t
    return [rl.Color(
      int(inv_t * start.r + t * end.r),
      int(inv_t * start.g + t * end.g),
      int(inv_t * start.b + t * end.b),
      int(inv_t * start.a + t * end.a)
    ) for start, end in zip(begin_colors, end_colors, strict=True)]


  def _init_carrot(self):
    self._carrot_params_next_refresh_time = 0.0
    self._carrot_show_lane_info = 1
    self._carrot_show_radar_info = 0
    self._carrot_radar_lat_factor = 0.5

    self._carrot_show_path_mode_normal = 13
    self._carrot_show_path_color_normal = 14
    self._carrot_show_path_mode_lane = 13
    self._carrot_show_path_color_lane = 14
    self._carrot_show_path_color_cruise_off = 14

    self._carrot_show_path_mode = 13
    self._carrot_show_path_color = 14
    self._carrot_show_path_width = 1.0
    # 原版（非彩虹）路径宽度参数（cm；100 = 原版系数 1.0），由 _refresh_carrot_params 读文件刷新
    self._carrot_path_width = 100
    self._carrot_active_lane_line = False
    self._carrot_long_active = False
    self._carrot_use_lane_line_speed_apply = 0
    self._carrot_tire_trajectory = 0
    self._carrot_rainbow_enabled = 0
    self._carrot_rainbow_speed = 28
    self._carrot_rainbow_breath = 24
    self._carrot_rainbow_width = 100
    self._carrot_rainbow_bright = 255
    self._rainbow_phase = 0.0
    self._rainbow_base_t = 0.0
    self._rainbow_base_rate = 0.0
    self._rainbow_base_phase = 0.0
    # 平滑状态：抑制前车/红绿灯停车时路径长度剧变引起的闪烁
    self._rb_sm_t = 0.0
    self._rb_tlo = None
    self._rb_thi = None
    self._rb_maxdraw = None
    self._rb_maxdist = None

    self._carrot_path_draw_seq = 0.0
    self._carrot_path_draw_seq2 = -1
    self._carrot_pos_t = 0.0

    self._carrot_path_x = 0
    self._carrot_path_y = 0
    self._carrot_path_width_px = 120
    self._carrot_path_fx = 0.0
    self._carrot_path_fy = 0.0
    self._carrot_path_fwidth = 120.0
    self._carrot_path_alpha = 0.85

    self._carrot_radar_track_id = -1
    self._carrot_lead_status = False
    self._carrot_radar_dist = 0.0
    self._carrot_vision_dist = 0.0
    self._carrot_x_state = 0
    self._carrot_traffic_state = 0
    self._carrot_v_ego = 0.0
    self._carrot_brake_hold_active = False
    self._carrot_soft_hold_active = 0
    self._carrot_carrot_cruise = 0
    self._carrot_t_follow = 0.0
    self._carrot_tf_distance = 0.0
    self._carrot_tf_left = None
    self._carrot_tf_right = None

    self._carrot_lead_two_status = 0
    self._carrot_lead_two_xl = 0.0
    self._carrot_lead_two_xr = 0.0
    self._carrot_lead_two_y = 0.0

    self._carrot_colors = [
      rl.Color(255, 0, 0, 120),
      rl.Color(255, 153, 0, 120),
      rl.Color(218, 202, 37, 120),
      rl.Color(0, 153, 0, 120),
      rl.Color(0, 0, 255, 120),
      rl.Color(0, 0, 128, 120),
      rl.Color(0x8b, 0, 0xff, 120),
      rl.Color(218, 111, 37, 120),
      rl.Color(255, 255, 255, 120),
      rl.Color(0, 0, 0, 120),
    ]

    # ===== 38 色板（移植自旧版 Qt carrot.cc::ui_box_colors，色号语义完全一致）=====
    # 老版 0~35 是「前车框颜色」已上线的色号，36 为 2026-09-23 追加的「冰蓝」
    # （冷色低刺激，夜间/隧道里比红金更耐看），37 为 2026-10-17 追加的「少女粉」。
    # ⚠️ 色号只能「末尾追加」，绝不能插入/重排 —— 插入会让用户已设置的颜色整体错位。
    # 本板供盲区护栏 + 雷达前车框 + 视觉前车框 三个颜色参数共用；取色一律 % 38。
    # 本板仅供盲区护栏颜色参数使用；取色一律 % 37。
    self._carrot_colors37 = [
      rl.Color(255, 255, 255, 255),   #  0 白
      rl.Color(255, 0, 0, 255),       #  1 红       ← 老版盲区默认(有车)
      rl.Color(255, 175, 3, 255),     #  2 橙       ← 老版雷达前车框默认
      rl.Color(218, 202, 37, 255),    #  3 黄
      rl.Color(0, 203, 0, 255),       #  4 绿
      rl.Color(0, 255, 255, 255),     #  5 青
      rl.Color(0, 0, 255, 255),       #  6 蓝       ← 老版视觉前车框默认
      rl.Color(128, 0, 128, 255),     #  7 紫
      rl.Color(139, 0, 0, 255),       #  8 深红
      rl.Color(255, 80, 80, 255),     #  9 亮红
      rl.Color(255, 105, 180, 255),   # 10 粉红
      rl.Color(255, 20, 147, 255),    # 11 玫红
      rl.Color(255, 127, 80, 255),    # 12 珊瑚
      rl.Color(255, 140, 0, 255),     # 13 深橙
      rl.Color(255, 215, 0, 255),     # 14 金       ← 老版盲区变道预警默认
      rl.Color(255, 255, 102, 255),   # 15 浅黄
      rl.Color(245, 245, 220, 255),   # 16 米色
      rl.Color(189, 183, 107, 255),   # 17 卡其
      rl.Color(107, 142, 35, 255),    # 18 橄榄
      rl.Color(154, 205, 50, 255),    # 19 黄绿
      rl.Color(124, 252, 0, 255),     # 20 草绿
      rl.Color(0, 100, 0, 255),       # 21 深绿
      rl.Color(152, 255, 152, 255),   # 22 薄荷
      rl.Color(0, 250, 154, 255),     # 23 春绿
      rl.Color(127, 255, 212, 255),   # 24 碧绿
      rl.Color(0, 206, 209, 255),     # 25 青绿
      rl.Color(135, 206, 235, 255),   # 26 天蓝
      rl.Color(0, 191, 255, 255),     # 27 亮天蓝
      rl.Color(70, 130, 180, 255),    # 28 钢蓝
      rl.Color(25, 25, 112, 255),     # 29 藏青
      rl.Color(75, 0, 130, 255),      # 30 靛蓝
      rl.Color(238, 130, 238, 255),   # 31 紫罗兰
      rl.Color(255, 0, 255, 255),     # 32 洋红
      rl.Color(230, 230, 250, 255),   # 33 薰衣草
      rl.Color(192, 192, 192, 255),   # 34 银灰
      rl.Color(105, 105, 105, 255),   # 35 深灰
      rl.Color(165, 242, 243, 255),   # 36 冰蓝 ★ 盲区护栏默认
      rl.Color(255, 182, 193, 255),   # 37 少女粉 ★ 追加(2026-10-17): 柔和粉红
    ]

    # 与 _carrot_colors37 一一对应的中文名（UI 提示与本表必须一致）
    self._carrot_colors37_names = [
      "白", "红", "橙", "黄", "绿", "青", "蓝", "紫", "深红", "亮红",
      "粉红", "玫红", "珊瑚", "深橙", "金", "浅黄", "米色", "卡其", "橄榄", "黄绿",
      "草绿", "深绿", "薄荷", "春绿", "碧绿", "青绿", "天蓝", "亮天蓝", "钢蓝", "藏青",
      "靛蓝", "紫罗兰", "洋红", "薰衣草", "银灰", "深灰", "冰蓝", "少女粉",
    ]

    # 默认颜色（与旧版 Qt carrot.cc 原始默认值一致）：
    #   盲区护栏 = 36 冰蓝（老版 UIBsdColor 默认 1 红；2026-10-17 按要求改冰蓝）
    #   雷达前车框 = 2 橙（老版 UIRadarLeadBoxColor 默认 2）
    #   视觉前车框 = 6 蓝（老版 UIVisionLeadBoxColor 默认 6）
    self._carrot_blind_spot_barrier_color = 36
    self._carrot_radar_lead_color = 2
    self._carrot_visual_lead_color = 37

    # ===== 驾驶数据面板 =====
    self._carrot_drive_total_distance = 0.0   # 行驶里程 (m)
    self._carrot_drive_op_distance = 0.0      # OP 控制里程 (m)
    self._carrot_drive_max_speed = 0.0        # 最高车速 (m/s)
    self._carrot_drive_takeover_count = 0      # 手动接管次数
    self._carrot_drive_lane_change_count = 0   # 车道变更次数
    self._carrot_drive_hard_brake_count = 0    # 急刹次数
    self._carrot_drive_start_time = 0.0        # 本次行程开始时刻 (time.monotonic)
    self._carrot_drive_op_start_time = 0.0     # OP 控制段开始时刻
    self._carrot_drive_op_total_time = 0.0     # OP 累计控制时长 (s)
    self._carrot_drive_moving_time = 0.0       # 行驶时长（车速>0.1 累计, s）
    self._carrot_drive_was_engaged = False     # 上一帧是否 engaged
    self._carrot_drive_was_override = False    # 上一帧是否 override（防重复计接管）
    self._carrot_drive_blinker_active = False  # 上一帧转向灯状态（车道变更计数）
    self._carrot_drive_hard_braking = False    # 当前是否处于急刹滞回区间
    self._carrot_drive_last_update = 0.0       # 上一帧采集时刻（算真实 dt）
    self._carrot_stats_data = None             # 面板数据缓存（json 解析结果）
    self._carrot_stats_mtime = 0.0             # 上次读 json 的 mtime（避免每帧读盘）
    self._carrot_stats_sys = {}                # 系统状态缓存（CPU/内存/存储/运行时间）
    self._carrot_stats_sys_time = 0.0          # 上次刷系统状态的时刻

    self._carrot_lane_barrier_vertices = [
      np.empty((0, 2), dtype=np.float32),
      np.empty((0, 2), dtype=np.float32),
    ]


  def _refresh_carrot_params(self, now: float):
    if now < self._carrot_params_next_refresh_time:
      return

    self._carrot_show_lane_info = ui_state.params.get_int("ShowLaneInfo")
    self._carrot_show_radar_info = ui_state.params.get_int("ShowRadarInfo")
    self._carrot_radar_lat_factor = 0.5

    self._carrot_show_path_mode_normal = ui_state.params.get_int("ShowPathMode")
    self._carrot_show_path_color_normal = ui_state.params.get_int("ShowPathColor")
    self._carrot_show_path_mode_lane = ui_state.params.get_int("ShowPathModeLane")
    self._carrot_show_path_color_lane = ui_state.params.get_int("ShowPathColorLane")
    self._carrot_show_path_color_cruise_off = ui_state.params.get_int("ShowPathColorCruiseOff")
    self._carrot_tire_trajectory = ui_state.params.get_int("CarrotTireTrajectory")
    self._carrot_rainbow_enabled = int(ui_state.params.get_int("CarrotRainbowEnabled") or 1) or 1
    self._carrot_rainbow_speed = int(ui_state.params.get_int("CarrotRainbowSpeed") or 28)
    self._carrot_rainbow_breath = int(ui_state.params.get_int("CarrotRainbowBreath") or 24)
    self._carrot_rainbow_width = self._read_rainbow_cfg("rainbow_width", 100, 50, 200)
    self._carrot_rainbow_bright = self._read_rainbow_cfg("rainbow_bright", 255, 1, 255)
    # 原版（非彩虹）路径宽度：/data/carrot_state/path_width（cm），100 = 原版 1.0 系数。
    # 作用于 0/1~8/9~12/13~15 所有非彩虹路径（共用 _path.projected_points）；彩虹分支自带 wfac，不受此项影响。
    self._carrot_path_width = self._read_rainbow_cfg("path_width", 100, 50, 200)
    self._carrot_show_path_width = max(0.5, min(2.0, self._carrot_path_width / 100.0))
    # 盲区护栏颜色仍走38 色板 (默认 36 冰蓝)
    self._carrot_blind_spot_barrier_color = int(ui_state.params.get_int("BlindSpotBarrierColor") or 36)
    self._carrot_radar_lead_color = int(ui_state.params.get_int("RadarLeadColor") or 2)
    self._carrot_visual_lead_color = 37  # hardcoded VISION_LEAD_PINK=37, no UI param
    self._carrot_params_next_refresh_time = now + CARROT_PARAM_REFRESH_INTERVAL


  @staticmethod
  def _read_rainbow_cfg(name: str, default: int, lo: int, hi: int) -> int:
    try:
      with open("/data/carrot_state/" + name, "rb") as f:
        return int(max(lo, min(hi, int(f.read().strip() or default))))
    except (OSError, ValueError):
      return default

  def _carrot_interp(self, x: float, xp, fp) -> float:
    return float(np.interp(x, xp, fp))


  def _draw_polygon_outline_carrot(self, points: np.ndarray, color: rl.Color, thickness: float):
    if points.shape[0] < 2:
      return
    if native_draw.try_outline(rl, points, color, thickness):
      return
    for i in range(points.shape[0] - 1):
      rl.draw_line_ex(
        rl.Vector2(float(points[i][0]), float(points[i][1])),
        rl.Vector2(float(points[i + 1][0]), float(points[i + 1][1])),
        thickness,
        color,
      )
    rl.draw_line_ex(
      rl.Vector2(float(points[-1][0]), float(points[-1][1])),
      rl.Vector2(float(points[0][0]), float(points[0][1])),
      thickness,
      color,
    )


  def _polygon_signed_area_carrot(self, pts: np.ndarray) -> float:
    if pts.shape[0] < 3:
      return 0.0
    x = pts[:, 0]
    y = pts[:, 1]
    return 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))


  def _is_point_in_triangle_carrot(self, p, a, b, c) -> bool:
    px, py = float(p[0]), float(p[1])
    ax, ay = float(a[0]), float(a[1])
    bx, by = float(b[0]), float(b[1])
    cx, cy = float(c[0]), float(c[1])

    v0x, v0y = cx - ax, cy - ay
    v1x, v1y = bx - ax, by - ay
    v2x, v2y = px - ax, py - ay

    dot00 = v0x * v0x + v0y * v0y
    dot01 = v0x * v1x + v0y * v1y
    dot02 = v0x * v2x + v0y * v2y
    dot11 = v1x * v1x + v1y * v1y
    dot12 = v1x * v2x + v1y * v2y

    denom = dot00 * dot11 - dot01 * dot01
    if abs(denom) < 1e-9:
      return False

    inv = 1.0 / denom
    u = (dot11 * dot02 - dot01 * dot12) * inv
    v = (dot00 * dot12 - dot01 * dot02) * inv
    return u >= -1e-6 and v >= -1e-6 and (u + v) <= 1.0 + 1e-6


  def _triangulate_polygon_carrot(self, pts: np.ndarray):
    n = pts.shape[0]
    if n < 3:
      return []
    if n == 3:
      return [(pts[0], pts[1], pts[2])]

    work = pts.copy()
    if self._polygon_signed_area_carrot(work) < 0.0:
      work = work[::-1].copy()

    indices = list(range(len(work)))
    tris = []
    guard = 0
    while len(indices) > 3 and guard < 512:
      guard += 1
      ear_found = False
      m = len(indices)
      for k in range(m):
        i0 = indices[(k - 1) % m]
        i1 = indices[k]
        i2 = indices[(k + 1) % m]
        a = work[i0]
        b = work[i1]
        c = work[i2]

        cross = (float(b[0] - a[0]) * float(c[1] - a[1]) -
                 float(b[1] - a[1]) * float(c[0] - a[0]))
        if cross <= 1e-6:
          continue

        inside = False
        for j in indices:
          if j in (i0, i1, i2):
            continue
          if self._is_point_in_triangle_carrot(work[j], a, b, c):
            inside = True
            break
        if inside:
          continue

        tris.append((a.copy(), b.copy(), c.copy()))
        del indices[k]
        ear_found = True
        break

      if not ear_found:
        return []

    if len(indices) == 3:
      tris.append((work[indices[0]].copy(), work[indices[1]].copy(), work[indices[2]].copy()))
    return tris


  def _draw_quad_fill_carrot(self, p0, p1, p2, p3, color: rl.Color):
    pts = np.array([p0, p1, p2, p3], dtype=np.float32)
    draw_polygon_solid(pts, color)

  def _draw_two_quads_from_6pts_carrot(self, x, y, fill_color: rl.Color, brake_valid: bool, color_idx: int):
    pts = np.array(list(zip(x, y)), dtype=np.float32)
    if pts.shape[0] != 6:
      return

    left_pts = np.array([pts[0], pts[1], pts[2], pts[5]], dtype=np.float32)
    right_pts = np.array([pts[5], pts[2], pts[3], pts[4]], dtype=np.float32)

    draw_polygon_solid(left_pts, fill_color)
    draw_polygon_solid(right_pts, fill_color)

    if color_idx >= 10 or brake_valid:
      self._draw_polygon_outline_carrot(
        pts,
        rl.Color(255, 0, 0, 255) if brake_valid else rl.Color(255, 255, 255, 255),
        2.0,
      )

  def _draw_polygon_from_xy_carrot(self, xs, ys, fill_color: rl.Color, brake_valid: bool, color_idx: int):
    pts = np.column_stack((xs, ys)).astype(np.float32, copy=False)
    self._draw_polygon_points_carrot(pts, fill_color, brake_valid, color_idx)


  def _draw_polygon_points_carrot(self, pts: np.ndarray, fill_color: rl.Color, brake_valid: bool, color_idx: int):
    pts = np.asarray(pts, dtype=np.float32)

    if pts.shape[0] >= 2:
      keep = [0]
      for i in range(1, pts.shape[0]):
        if abs(float(pts[i][0] - pts[keep[-1]][0])) > 1e-3 or abs(float(pts[i][1] - pts[keep[-1]][1])) > 1e-3:
          keep.append(i)
      pts = pts[keep]

    if pts.shape[0] >= 3:
      if abs(float(pts[0][0] - pts[-1][0])) < 1e-3 and abs(float(pts[0][1] - pts[-1][1])) < 1e-3:
        pts = pts[:-1]

    if pts.shape[0] < 3:
      return

    draw_polygon_solid(pts, fill_color)

    if color_idx >= 10 or brake_valid:
      self._draw_polygon_outline_carrot(
        pts,
        rl.Color(255, 0, 0, 255) if brake_valid else rl.Color(255, 255, 255, 255),
        2.0,
      )

  def _draw_line_segment_carrot(self, p0, p1, color: rl.Color, thickness: float):
    rl.draw_line_ex(
      rl.Vector2(float(p0[0]), float(p0[1])),
      rl.Vector2(float(p1[0]), float(p1[1])),
      thickness,
      color,
    )


  def _draw_rect_fill_outline_carrot(self, x, y, w, h, fill_color: rl.Color, stroke_color: rl.Color, stroke_width: float):
    rect = rl.Rectangle(float(x), float(y), float(w), float(h))
    rl.draw_rectangle_rounded(rect, 0.15, 12, fill_color)
    if stroke_width > 0.0:
      rl.draw_rectangle_rounded_lines_ex(rect, 0.15, 12, stroke_width, stroke_color)


  def _draw_text_box_carrot(self, x: int, y: int, text: str, font_size: int, box_color: rl.Color):
    w = max(40, int(len(text) * font_size * 0.8))
    h = 42
    self._draw_rect_fill_outline_carrot(x - w / 2, y - 20, w, h, box_color, box_color, 0.0)
    draw_text_ui_style(
      text,
      x,
      y,
      font_size,
      rl.Color(255, 255, 255, 255),
      font=self._font_display,
      align="center",
      y_offset=0.0,
      border_width=3.0,
      shadow_offset=8.0,
    )


  def _update_path_end_carrot(self, sm):
    if self._path.raw_points.shape[0] == 0:
      return

    line = self._path.raw_points
    model = sm['modelV2']
    radar_state = sm['radarState'] if sm.valid['radarState'] else None
    lead_one = radar_state.leadOne if radar_state is not None else None
    lead_two = radar_state.leadTwo if radar_state is not None else None
    lp = sm['longitudinalPlan']
    selfdrive_state = sm['selfdriveState']
    car_state = sm['carState']

    self._carrot_v_ego = car_state.vEgo
    self._carrot_brake_hold_active = car_state.brakeHoldActive
    self._carrot_soft_hold_active = car_state.softHoldActive
    self._carrot_carrot_cruise = car_state.carrotCruise
    self._carrot_long_active = selfdrive_state.enabled
    self._carrot_x_state = lp.xState
    self._carrot_traffic_state = lp.trafficState

    max_distance = np.clip(line[-1, 0], MIN_DRAW_DISTANCE, MAX_DRAW_DISTANCE)
    idx = self._get_path_length_idx(line[:, 0], max_distance)
    y = float(line[idx, 1])
    z = float(line[idx, 2])

    if len(model.leadsV3) > 0 and model.leadsV3[0].prob > 0.5:
      self._carrot_vision_dist = model.leadsV3[0].x[0] - 1.52
    else:
      self._carrot_vision_dist = 0.0

    self._carrot_lead_status = False
    self._carrot_radar_track_id = -1
    self._carrot_radar_dist = 0.0

    if lead_one is not None and lead_one.status:
      lead_idx = self._get_path_length_idx(line[:, 0], lead_one.dRel)
      z = float(line[lead_idx, 2])
      max_distance = float(lead_one.dRel)
      y = float(-lead_one.yRel)
      self._carrot_radar_track_id = int(lead_one.radarTrackId)
      self._carrot_radar_dist = float(lead_one.dRel) if lead_one.radar else 0.0
      self._carrot_lead_status = True

    left_pt = self._map_to_screen(max_distance, y - 1.2, z + 1.22)
    right_pt = self._map_to_screen(max_distance, y + 1.2, z + 1.22)
    if left_pt is not None and right_pt is not None:
      lex, ley = left_pt
      rex, rey = right_pt
      path_width = rex - lex
      path_x = (lex + rex) / 2.0
      path_y = (ley + rey) / 2.0

      path_x = float(np.clip(path_x, 350.0, self._rect.width - 350.0))
      path_y = float(np.clip(path_y, 200.0, self._rect.height - 80.0))

      alpha = self._display_clock.retention(self._carrot_path_alpha)
      self._carrot_path_fx = self._carrot_path_fx * alpha + path_x * (1.0 - alpha)
      self._carrot_path_fy = self._carrot_path_fy * alpha + path_y * (1.0 - alpha)

      if path_width < 120.0:
        path_width = 120.0
      elif path_width > 800.0:
        path_width = 800.0

      self._carrot_path_fwidth = self._carrot_path_fwidth * alpha + path_width * (1.0 - alpha)
      self._carrot_path_x = int(self._carrot_path_fx)
      self._carrot_path_y = int(self._carrot_path_fy)
      self._carrot_path_width_px = int(self._carrot_path_fwidth)

    self._carrot_t_follow = float(lp.tFollow)
    self._carrot_tf_distance = float(lp.desiredDistance)
    tf_idx = self._get_path_length_idx(line[:, 0], self._carrot_tf_distance)
    tf_y = float(line[tf_idx, 1])
    tf_z = float(line[tf_idx, 2])
    self._carrot_tf_left = self._map_to_screen(self._carrot_tf_distance, tf_y - 1.0, tf_z + 1.22)
    self._carrot_tf_right = self._map_to_screen(self._carrot_tf_distance, tf_y + 1.0, tf_z + 1.22)

    if lead_two is not None and lead_one is not None and lead_two.radar and lead_two.dRel > lead_one.dRel + 3.0:
      lead_two_idx = self._get_path_length_idx(line[:, 0], lead_two.dRel)
      z2 = float(line[lead_two_idx, 2])
      y2 = float(-lead_two.yRel)
      lead_two_left = self._map_to_screen(lead_two.dRel, y2 - 1.2, z2 + 1.22)
      lead_two_right = self._map_to_screen(lead_two.dRel, y2 + 1.2, z2 + 1.22)

      if lead_two_left is not None and lead_two_right is not None:
        if self._carrot_lead_two_status > 0:
          retain = self._display_clock.retention(0.8)
          self._carrot_lead_two_xl = self._carrot_lead_two_xl * retain + lead_two_left[0] * (1.0 - retain)
          self._carrot_lead_two_xr = self._carrot_lead_two_xr * retain + lead_two_right[0] * (1.0 - retain)
          self._carrot_lead_two_y = self._carrot_lead_two_y * retain + lead_two_left[1] * (1.0 - retain)
        else:
          self._carrot_lead_two_xl = lead_two_left[0]
          self._carrot_lead_two_xr = lead_two_right[0]
          self._carrot_lead_two_y = lead_two_left[1]

        src = int(lp.longitudinalPlanSource.raw)
        self._carrot_lead_two_status = 2 if src == 1 else 1
    else:
      self._carrot_lead_two_status = 0


  def _read_drive_stats_json(self):
    """读取 /data/drive_stats/drive_stats.json（按 mtime 缓存，避免每帧读盘）"""
    path = "/data/drive_stats/drive_stats.json"
    try:
      mtime = os.path.getmtime(path)
    except OSError:
      return None
    if mtime != self._carrot_stats_mtime:
      try:
        with open(path, encoding="utf-8") as f:
          self._carrot_stats_data = json.load(f)
        self._carrot_stats_mtime = mtime
      except Exception:
        return None
    return self._carrot_stats_data

  def _read_system_stats(self):
    """系统状态：CPU 温度 / 内存可用 / 存储剩余 / 运行时间（5 秒刷新一次）"""
    now = time.monotonic()
    if now - self._carrot_stats_sys_time < 5.0 and self._carrot_stats_sys:
      return self._carrot_stats_sys
    self._carrot_stats_sys_time = now
    out = {}

    def _read(p):
      try:
        with open(p) as f:
          return f.read().strip()
      except OSError:
        return ""

    # CPU 温度
    t = _read("/sys/class/thermal/thermal_zone0/temp")
    if t:
      try:
        out["cpu"] = f"{int(t) / 1000:.0f} °C"
      except ValueError:
        pass

    # 内存可用
    mem = _read("/proc/meminfo")
    mt = ma = 0.0
    for line in mem.split("\n"):
      parts = line.split()
      if len(parts) >= 2:
        if line.startswith("MemTotal:"):
          mt = float(parts[1])
        elif line.startswith("MemAvailable:"):
          ma = float(parts[1])
    if mt > 0:
      out["mem"] = f"{int(ma / mt * 100)} %"

    # 存储剩余（/data 分区）
    try:
      st = os.statvfs("/data")
      gb = st.f_bavail * st.f_frsize / 1024.0 / 1024.0 / 1024.0
      out["store"] = f"{gb:.1f} GB"
    except OSError:
      pass

    # 运行时间
    up = _read("/proc/uptime")
    if up:
      try:
        secs = float(up.split()[0])
        d = int(secs // 86400)
        secs -= d * 86400
        h = int(secs // 3600)
        secs -= h * 3600
        m = int(secs // 60)
        out["uptime"] = f"{d}天{h}时{m}分"
      except (ValueError, IndexError):
        pass

    if out:
      self._carrot_stats_sys = out
    return out

  def _draw_drive_stats_panel_carrot(self):
    """驾驶数据面板（移植自旧版 Qt DriveStatsPanel）

    布局（与旧版一致）：
      · 标题「驾驶数据」
      · 上排三张里程大卡：今日 / 本周 / 累计（km + 行程次数·时长）
      · 下排：左侧「最近 7 天里程 (km)」柱状图，右侧「系统状态」四宫格
    数据源：/data/drive_stats/drive_stats.json（由 selfdrive/carrot/drive_stats.py 采集）
    """
    data = self._read_drive_stats_json()
    if data is None:
      return

    W = self._rect.width
    H = self._rect.height

    # ---------- 布局常量（按 2160x1080 基准等比缩放） ----------
    panel_w = int(W * 0.46)
    panel_x = W - panel_w - int(W * 0.012)
    panel_y = int(H * 0.06)
    panel_h = int(H * 0.72)
    pad = int(panel_w * 0.028)
    gap = int(panel_h * 0.024)

    ORANGE = rl.Color(255, 154, 0, 255)
    WHITE = rl.Color(255, 255, 255, 255)
    GRAY = rl.Color(170, 170, 170, 255)
    LGRAY = rl.Color(204, 204, 204, 255)
    CARD = rl.Color(30, 30, 30, 235)
    HERO = rl.Color(22, 22, 22, 240)
    TILE = rl.Color(26, 26, 26, 240)
    PLOT_BG = rl.Color(42, 42, 42, 255)

    # 整体底板
    rl.draw_rectangle_rounded(
      rl.Rectangle(panel_x, panel_y, panel_w, panel_h), 0.03, 24, rl.Color(12, 12, 12, 210))
    rl.draw_rectangle_rounded_lines_ex(
      rl.Rectangle(panel_x, panel_y, panel_w, panel_h), 0.03, 24, 2, rl.Color(255, 255, 255, 40))

    fs_title = int(panel_w * 0.050)
    fs_card_title = int(panel_w * 0.026)
    fs_hero_name = int(panel_w * 0.030)
    fs_hero_km = int(panel_w * 0.070)
    fs_hero_unit = int(panel_w * 0.026)
    fs_hero_sub = int(panel_w * 0.021)
    fs_tile_k = int(panel_w * 0.023)
    fs_tile_v = int(panel_w * 0.034)
    fs_bar_v = int(panel_w * 0.019)
    fs_bar_d = int(panel_w * 0.019)

    # ---------- 标题：驾驶数据 ----------
    title_y = panel_y + pad + fs_title * 0.6
    draw_text_ui_style("驾驶数据", panel_x + pad, title_y, fs_title, WHITE, align="left", y_offset=0.0)

    top_y = title_y + fs_title * 0.7

    # ---------- 上排三张大卡 ----------
    hero_h = int(panel_h * 0.30)
    hero_gap = int(panel_w * 0.020)
    hero_w = (panel_w - pad * 2 - hero_gap * 2) // 3

    def _bucket(key):
      b = data.get(key) or {}
      km = float(b.get("km", 0.0) or 0.0)
      trips = int(b.get("trips", 0) or 0)
      mins = float(b.get("min", 0.0) or 0.0)
      return km, trips, mins

    metric = ui_state.is_metric
    for i, (name, key) in enumerate((("今日", "today"), ("本周", "week"), ("累计", "total"))):
      hx = panel_x + pad + i * (hero_w + hero_gap)
      rl.draw_rectangle_rounded(
        rl.Rectangle(hx, top_y, hero_w, hero_h), 0.06, 14, HERO)

      km, trips, mins = _bucket(key)
      km_disp = km if metric else km * 0.621371
      unit = "km" if metric else "mi"

      cy = top_y + int(hero_h * 0.18)
      draw_text_ui_style(name, hx + hero_w // 2, cy, fs_hero_name, GRAY, align="center", y_offset=0.0)
      cy += int(fs_hero_km * 0.92)
      draw_text_ui_style(f"{km_disp:.1f}", hx + hero_w // 2, cy, fs_hero_km, ORANGE, align="center", y_offset=0.0)
      cy += int(fs_hero_km * 0.62)
      draw_text_ui_style(unit, hx + hero_w // 2, cy, fs_hero_unit, ORANGE, align="center", y_offset=0.0)
      cy += int(fs_hero_unit * 1.5)
      draw_text_ui_style(
        f"行程 {trips} 次 · 时长 {mins:.0f} 分", hx + hero_w // 2, cy, fs_hero_sub, LGRAY,
        align="center", y_offset=0.0)

    # ---------- 下排：柱状图 + 系统状态 ----------
    bot_y = top_y + hero_h + gap
    bot_h = panel_y + panel_h - pad - bot_y
    sys_ratio = 0.40
    sys_w = int((panel_w - pad * 2 - int(panel_w * 0.020)) * sys_ratio)
    chart_w = panel_w - pad * 2 - int(panel_w * 0.020) - sys_w
    chart_x = panel_x + pad
    sys_x = chart_x + chart_w + int(panel_w * 0.020)

    # --- 卡片外框 ---
    rl.draw_rectangle_rounded(
      rl.Rectangle(chart_x, bot_y, chart_w, bot_h), 0.05, 16, CARD)
    rl.draw_rectangle_rounded(
      rl.Rectangle(sys_x, bot_y, sys_w, bot_h), 0.05, 16, CARD)

    card_title_y = bot_y + int(bot_h * 0.11)
    draw_text_ui_style("最近 7 天里程 (km)", chart_x + pad, card_title_y, fs_card_title, WHITE,
                       align="left", y_offset=0.0)
    draw_text_ui_style("系统状态", sys_x + pad, card_title_y, fs_card_title, WHITE,
                       align="left", y_offset=0.0)

    # --- 柱状图 ---
    daily = data.get("daily") or {}
    days = sorted(daily.keys())[-7:]
    plot_top = bot_y + int(bot_h * 0.26)
    plot_bot = bot_y + bot_h - int(bot_h * 0.16)
    plot_h = plot_bot - plot_top

    if not days:
      draw_text_ui_style("暂无数据", chart_x + chart_w // 2, (plot_top + plot_bot) // 2,
                         fs_bar_v, GRAY, align="center", y_offset=0.0)
    else:
      maxv = max([float(daily[d]) for d in days] + [0.0001])
      n = len(days)
      bgap = int(chart_w * 0.030)
      bw = max(6, (chart_w - pad * 2 - bgap * (n + 1)) // n)
      for i, d in enumerate(days):
        v = float(daily[d])
        bx = chart_x + pad + bgap + i * (bw + bgap)
        h = int(v / maxv * plot_h)
        if h < 3:
          h = 3
        # 背景柱
        rl.draw_rectangle_rounded(
          rl.Rectangle(bx, plot_top, bw, plot_h), 0.10, 6, PLOT_BG)
        # 数值柱
        rl.draw_rectangle_rounded(
          rl.Rectangle(bx, plot_bot - h, bw, h), 0.20, 6, ORANGE)
        # 数值
        draw_text_ui_style(f"{v:.1f}", bx + bw // 2, plot_bot - h - int(fs_bar_v * 0.7),
                           fs_bar_v, WHITE, align="center", y_offset=0.0)
        # 日期 MM/DD
        draw_text_ui_style(d[5:].replace("-", "/"), bx + bw // 2,
                           plot_bot + int(fs_bar_d * 0.8), fs_bar_d, GRAY,
                           align="center", y_offset=0.0)

    # --- 系统状态四宫格 ---
    sysd = self._read_system_stats()
    tile_gap = int(sys_w * 0.06)
    tile_pad = int(sys_w * 0.05)
    tw = (sys_w - pad - tile_gap) // 2
    th = (bot_h - int(bot_h * 0.26) - tile_pad * 2) // 2
    ty0 = bot_y + int(bot_h * 0.26)
    for i, (k, label) in enumerate((("cpu", "CPU 温度"), ("mem", "内存可用"),
                                    ("store", "存储剩余"), ("uptime", "运行时间"))):
      tx = sys_x + tile_pad + (i % 2) * (tw + tile_gap)
      ty = ty0 + (i // 2) * (th + tile_pad)
      rl.draw_rectangle_rounded(
        rl.Rectangle(tx, ty, tw, th), 0.09, 10, TILE)
      draw_text_ui_style(label, tx + tw // 2, ty + int(th * 0.30), fs_tile_k, GRAY,
                         align="center", y_offset=0.0)
      draw_text_ui_style(sysd.get(k, "--"), tx + tw // 2, ty + int(th * 0.68), fs_tile_v, ORANGE,
                         align="center", y_offset=0.0)

  def _draw_path_end_overlay_carrot(self):
    x = self._carrot_path_x
    y = self._carrot_path_y - 135
    disp_y = y + 195

    if self._carrot_soft_hold_active or self._carrot_brake_hold_active or self._carrot_carrot_cruise:
      text = "自动驻车已激活" if self._carrot_brake_hold_active else ("轻刹" if self._carrot_soft_hold_active else "胡萝卜巡航")
      draw_text_ui_style(text, x, disp_y, 50, rl.Color(255, 255, 255, 255), align="center", y_offset=0.0)
    else:
      draw_dist = False
      if self._carrot_long_active:
        if self._carrot_x_state in (3, 5):
          if self._carrot_v_ego < 1.0:
            text = "起飞失败" if self._carrot_traffic_state >= 1000 else "准备起飞"
            draw_text_ui_style(text, x, disp_y, 50, rl.Color(255, 255, 255, 255), align="center", y_offset=0.0)
          else:
            draw_text_ui_style("车辆减速中", x, disp_y, 50, rl.Color(255, 255, 255, 255), align="center", y_offset=0.0)
        elif self._carrot_x_state == 4:
          draw_text_ui_style("E2E驾驶中", x, disp_y, 50, rl.Color(255, 255, 255, 255), align="center", y_offset=0.0)
        elif self._carrot_x_state == 6:
          draw_text_ui_style("신호 감속 준비", x, disp_y, 50, rl.Color(255, 190, 80, 255), align="center", y_offset=0.0)
        elif self._carrot_x_state in (0, 1, 2):
          draw_dist = True
      else:
        draw_dist = True

      if draw_dist:
        w = 80
        text_color = rl.Color(255, 255, 255, 255) if self._carrot_x_state == 0 else (rl.Color(191, 191, 191, 255) if self._carrot_x_state == 1 else rl.Color(0, 203, 0, 255))
        if self._carrot_radar_dist > 0.0:
          dist_text = f"{self._carrot_radar_dist:.1f}"
          box_color = rl.Color(255, 0, 0, 255) if self._carrot_radar_track_id < 1 else rl.Color(255, 175, 3, 255)
          self._draw_text_box_carrot(x - w, disp_y, dist_text, 40, box_color)
          draw_text_ui_style(dist_text, x - w, disp_y, 40, text_color, align="center", y_offset=0.0)
        if self._carrot_vision_dist > 0.0:
          dist_text = f"{self._carrot_vision_dist:.1f}"
          self._draw_text_box_carrot(x + w, disp_y, dist_text, 40, self._carrot_colors37[self._carrot_visual_lead_color % 38])
          draw_text_ui_style(dist_text, x + w, disp_y, 40, text_color, align="center", y_offset=0.0)

    self._draw_tf_marker_carrot()

    if self._carrot_lead_status:
      rcolor = rl.Color(255, 0, 0, 255) if self._carrot_radar_track_id < 1 else rl.Color(255, 175, 3, 255)
      if self._carrot_lead_two_status > 0:
        radar_stroke = rl.Color(218, 111, 37, 255)
        path_width2 = int(self._carrot_lead_two_xr - self._carrot_lead_two_xl)
        fill_color = rl.Color(255, 0, 0, 50) if self._carrot_lead_two_status == 2 else rl.Color(0, 0, 0, 20)
        self._draw_rect_fill_outline_carrot(
          self._carrot_lead_two_xl - 10,
          self._carrot_lead_two_y - path_width2 * 0.8,
          path_width2 + 20,
          path_width2 * 0.8,
          fill_color,
          radar_stroke,
          3.0,
        )

      radar_stroke = rcolor if self._carrot_radar_track_id >= 0 else self._carrot_colors37[self._carrot_visual_lead_color % 38]
      self._draw_rect_fill_outline_carrot(
        self._carrot_path_x - self._carrot_path_width_px / 2 - 10,
        self._carrot_path_y - self._carrot_path_width_px * 0.8,
        self._carrot_path_width_px + 20,
        self._carrot_path_width_px * 0.8,
        rl.Color(0, 0, 0, 20),
        radar_stroke,
        3.0,
      )


  def _draw_tf_marker_carrot(self):
    if self._carrot_tf_distance > 0.0 and self._carrot_tf_left is not None and self._carrot_tf_right is not None:
      self._draw_line_segment_carrot(self._carrot_tf_left, self._carrot_tf_right, rl.Color(255, 255, 255, 255), 3.0)
      draw_text_ui_style(f"{self._carrot_tf_distance:.0f} m", int(self._carrot_tf_right[0]) + 10, int(self._carrot_tf_right[1]),
                         25, rl.Color(255, 255, 255, 255), align="left", y_offset=0.0)

  def _draw_lane_lines_carrot(self, sm):
    if self._carrot_show_lane_info < 1:
      return
    if not sm.valid['modelV2'] or not sm.valid['carState']:
      return

    car_state = sm['carState']
    lane_line_probs = self._lane_line_probs
    lane_line_visible = lane_line_probs > 0.3
    road_edge_stds = self._road_edge_stds
    lane_zero = self._lane_lines[0].raw_points

    if lane_zero.shape[0] == 0:
      return
    if self._carrot_show_lane_info == 1 and not np.any(lane_line_visible):
      return

    max_distance = float(np.clip(lane_zero[-1, 0], MIN_DRAW_DISTANCE, MAX_DRAW_DISTANCE))
    max_idx = self._get_path_length_idx(lane_zero[:, 0], max_distance)
    left_lane_line = car_state.leftLaneLine
    right_lane_line = car_state.rightLaneLine
    draw_double_left = left_lane_line % 10 == 4

    lane_vertices = []
    empty_vertices = np.empty((0, 2), dtype=np.float32)
    lane_vertices_double = empty_vertices

    for i, lane_line in enumerate(self._lane_lines):
      # The old path projected and submitted low-confidence lanes with alpha
      # zero. They cannot affect the framebuffer, so avoid both the projection
      # work and the draw call while preserving the > 0.3 visibility threshold.
      if not lane_line_visible[i]:
        lane_vertices.append([])
        continue

      lane_code = left_lane_line if i == 1 else right_lane_line if i == 2 else None
      line_width = 0.025
      if i == 1 and left_lane_line >= 20:
        line_width = 0.05
      # Negative means the vehicle has no lane-type classification. Keep the
      # high-confidence model geometry visible and use the legacy solid style.
      is_dashed = lane_code is not None and lane_code >= 0 and lane_code % 10 == 0
      if is_dashed:
        projected_segments = project_lane_segments(
          lane_dash_segments(lane_line.raw_points, max_distance), line_width, self._car_space_transform, self._clip_region,
        )
      else:
        pts = self._map_line_to_polygon(
          lane_line.raw_points, line_width, 0.0, max_idx, max_distance,
        )
        projected_segments = [pts] if pts.size != 0 else []
      lane_vertices.append(projected_segments)

      if i == 1 and draw_double_left:
        lane_vertices_double = self._map_line_to_polygon(
          lane_line.raw_points,
          line_width,
          0.0,
          max_idx,
          max_distance,
          True,
          -0.3,
        )

    for i in range(4):
      if not lane_vertices[i]:
        continue
      alpha = 220
      stroke = 0.0
      if i == 1:
        color = rl.Color(218, 202, 37, alpha) if left_lane_line >= 20 else rl.Color(255, 255, 255, alpha)
        stroke = 1.0 if left_lane_line >= 20 else 0.0
      elif i == 2:
        color = rl.Color(218, 202, 37, alpha) if right_lane_line >= 20 else rl.Color(255, 255, 255, alpha)
      else:
        color = rl.Color(255, 255, 255, alpha)

      for lane_segment_vertices in lane_vertices[i]:
        draw_polygon_solid(lane_segment_vertices, color)
        if stroke > 0.0:
          self._draw_polygon_outline_carrot(lane_segment_vertices, color, stroke)

      if i == 1 and draw_double_left and lane_vertices_double.size != 0:
        draw_polygon_solid(lane_vertices_double, color)
        if stroke > 0.0:
          self._draw_polygon_outline_carrot(lane_vertices_double, color, stroke)

    if self._carrot_show_lane_info > 1:
      max_idx_road_edge = self._get_path_length_idx(lane_zero[:, 0], 100.0)
      road_vertices = [
        self._map_line_to_polygon(road_edge.raw_points, 0.025, 0.0, max_idx_road_edge, 100.0)
        for road_edge in self._road_edges
      ]
      for i in range(2):
        if road_vertices[i].size == 0:
          continue
        temp_f = float(np.clip(road_edge_stds[i] / 2.0, 0.0, 1.0))
        color = rl.Color(int((1.0 - temp_f) * 255.0), 0, int(temp_f * 255.0), 255)
        draw_polygon_solid(road_vertices[i], color)



  def _build_blind_spot_barrier_carrot(self, model_position: np.ndarray, y_shift: float) -> np.ndarray:
    max_idx = self._get_path_length_idx(model_position[:, 0], 40.0)
    return project_blindspot_barrier(model_position[:max_idx + 1], y_shift, self._car_space_transform, self._clip_region)


  def _update_blind_spot_barriers_carrot(self, sm, update_left: bool = True, update_right: bool = True):
    if not sm.valid['modelV2']:
      self._carrot_lane_barrier_vertices[0] = np.empty((0, 2), dtype=np.float32)
      self._carrot_lane_barrier_vertices[1] = np.empty((0, 2), dtype=np.float32)
      return

    model_position = self._path.raw_points
    if model_position.shape[0] == 0:
      self._carrot_lane_barrier_vertices[0] = np.empty((0, 2), dtype=np.float32)
      self._carrot_lane_barrier_vertices[1] = np.empty((0, 2), dtype=np.float32)
      return

    if update_left:
      self._carrot_lane_barrier_vertices[0] = self._build_blind_spot_barrier_carrot(model_position, -1.7)
    if update_right:
      self._carrot_lane_barrier_vertices[1] = self._build_blind_spot_barrier_carrot(model_position, 1.7)

  def _draw_blind_spot_segments_carrot(self, points: np.ndarray, color: rl.Color):
    for quad in blindspot_barrier_quads(points):
      self._draw_polygon_points_carrot(quad, color, False, 10)


  @staticmethod
  def _blind_spot_draw_state_carrot(car_state, radar_state, meta) -> tuple[bool, bool, bool, bool]:
    left_blindspot = bool(car_state.leftBlindspot)
    right_blindspot = bool(car_state.rightBlindspot)

    lane_change_state = meta.laneChangeState
    lane_change_direction = str(meta.laneChangeDirection).lower()
    right_lane_change = lane_change_state == LaneChangeState.preLaneChange and "right" in lane_change_direction
    left_lane_change = lane_change_state == LaneChangeState.preLaneChange and "left" in lane_change_direction

    assist_distance = float(car_state.vEgo) * 3.0
    left_assist = (
      not left_blindspot and radar_state.leadLeft.status and
      float(radar_state.leadLeft.dRel) < assist_distance and left_lane_change
    )
    right_assist = (
      not right_blindspot and radar_state.leadRight.status and
      float(radar_state.leadRight.dRel) < assist_distance and right_lane_change
    )
    return left_blindspot, right_blindspot, left_assist, right_assist


  def _draw_blind_spot_carrot(self, sm) -> None:
    input_services = ("modelV2", "carState")
    if not all(sm.valid[service] for service in input_services):
      return

    car_state = sm['carState']
    meta = sm['modelV2'].meta
    if sm.valid["radarState"]:
      left_blindspot, right_blindspot, left_assist, right_assist = self._blind_spot_draw_state_carrot(
        car_state, sm["radarState"], meta,
      )
    else:
      left_blindspot = bool(car_state.leftBlindspot)
      right_blindspot = bool(car_state.rightBlindspot)
      left_assist = right_assist = False
    if not (left_blindspot or right_blindspot or left_assist or right_assist):
      return

    # 盲区监控护栏：37 色板（% 37），默认冰蓝(36)
    barrier_color = self._carrot_colors37[self._carrot_blind_spot_barrier_color % 37]
    oem_color = barrier_color
    vision_color = barrier_color
    combined_color = barrier_color
    assist_color = rl.Color(0, 204, 0, 150)
    source_packet = blindspot_source_packet(sm, time.monotonic_ns())
    self._update_blind_spot_barriers_carrot(
      sm,
      update_left=left_blindspot or left_assist,
      update_right=right_blindspot or right_assist,
    )

    if left_blindspot:
      left_oem, left_vision = blindspot_sources(car_state, "left", source_packet)
      color = combined_color if left_oem and left_vision else vision_color if left_vision else oem_color
      self._draw_blind_spot_segments_carrot(self._carrot_lane_barrier_vertices[0], color)
    elif left_assist:
      self._draw_blind_spot_segments_carrot(self._carrot_lane_barrier_vertices[0], assist_color)

    if right_blindspot:
      right_oem, right_vision = blindspot_sources(car_state, "right", source_packet)
      color = combined_color if right_oem and right_vision else vision_color if right_vision else oem_color
      self._draw_blind_spot_segments_carrot(self._carrot_lane_barrier_vertices[1], color)
    elif right_assist:
      self._draw_blind_spot_segments_carrot(self._carrot_lane_barrier_vertices[1], assist_color)


  def _draw_radar_info_carrot(self, sm):
    if self._carrot_show_radar_info <= 0:
      return
    if not sm.valid['radarState'] or not sm.valid['modelV2']:
      return

    radar_state = sm['radarState']
    model = sm['modelV2']
    if len(model.laneLines) < 3:
      return

    lane_line = model.laneLines[2]
    lane_x = np.array(lane_line.x, dtype=np.float32)
    lane_z = np.array(lane_line.z, dtype=np.float32)

    display_points = select_radar_display_points(sm, self._carrot_show_radar_info, started_frame=ui_state.started_frame)
    # 표시전용 배열은 제어 그룹을 대체한다. 오류/빈 상태에서는 예전 점을 남기지 않는다.
    lead_groups = ((display_points,) if display_points is not None else
                   (radar_state.leadsLeft, radar_state.leadsRight, radar_state.leadsCenter))
    for lead_group in lead_groups:
      for lead in lead_group:
        d_rel = float(lead.dRel)
        if d_rel <= 2.5:
          continue

        idx = self._get_path_length_idx(lane_x, d_rel)
        if idx >= len(lane_z):
          continue

        z = float(lane_z[idx]) - 0.61
        side = self._map_to_screen(d_rel, -float(lead.yRel), z)
        if side is None:
          continue

        x, y = side
        v = float(lead.vLeadK)
        v_lat = float(lead.vLat)
        y_rel = float(lead.yRel)
        radar = bool(lead.radar)
        model_prob = float(lead.modelProb)
        v_abs = math.sqrt(v * v + v_lat * v_lat)
        v_sum = v_abs if v >= 0.0 else -v_abs

        if v_abs > 3.0:
          t = self._carrot_radar_lat_factor
          a_d_rel = max(2.0, d_rel + v * t)
          a_y_rel = y_rel + v_lat * t
          a_side = self._map_to_screen(a_d_rel, -a_y_rel, z)

          line_color = rl.Color(0, 203, 0, 255) if v_sum > 0.0 else rl.Color(255, 0, 0, 255)
          if a_side is not None:
            self._draw_line_segment_carrot(side, a_side, line_color, 3.0)
            rl.draw_circle(int(a_side[0]), int(a_side[1]), 10.0, line_color)

          speed_text = f"{(v_sum * 3.6):.0f}" if ui_state.is_metric else f"{(v_sum * 2.2369363):.0f}"

          # 前车框颜色: 老版 carrot.cc 的 SCC 车型恒为红色
          #   (isLeadSCC() && radarColIdx == 2) ? COLOR_RED_ALPHA(200) : ...
          # 本机是雷达 SCC, 故不再区分视觉/雷达两路, 也移除了对应参数。
          idx = self._carrot_radar_lead_color if radar else self._carrot_visual_lead_color
          c = self._carrot_colors37[idx % 38]
          box_color = rl.Color(c.r, c.g, c.b, 255)

          self._draw_text_box_carrot(int(x), int(y), speed_text, 40, box_color)

          if self._carrot_show_radar_info >= 2:
            draw_text_ui_style(f"{y_rel:.1f}", int(x), int(y - 40), 30, rl.Color(255, 255, 255, 255), align="center", y_offset=0.0)
            draw_text_ui_style(f"{d_rel:.1f}", int(x), int(y + 30), 30, rl.Color(255, 255, 255, 255), align="center", y_offset=0.0)
        elif self._carrot_show_radar_info >= 3:
          draw_text_ui_style("*", int(x), int(y), 40, rl.Color(255, 255, 255, 255), align="center", y_offset=0.0)


  def _build_path_polygon_update_line_data2_carrot(self, line: np.ndarray, width_apply: float, z_off_start: float, z_off_end: float, max_idx: int, allow_invert: bool = True) -> np.ndarray:
    points = line[:max_idx + 1]
    points = points[points[:, 0] >= 0]
    return project_path(points, width_apply, z_off_start, z_off_end,
                        self._car_space_transform, self._clip_region, allow_invert)

  def _build_path_polygon_update_line_data_dist_carrot(self, line: np.ndarray, width_apply: float, z_off_start: float, z_off_end: float, max_dist: float, allow_invert: bool = True) -> np.ndarray:
    distances = []
    dist = 2.0
    while dist < max_dist:
      distances.append(dist)
      dist = dist + dist * 0.15
    distances.append(max_dist)
    return project_path(sample_path(line, distances), width_apply, z_off_start, z_off_end,
                        self._car_space_transform, self._clip_region, allow_invert)


  def _build_path_polygon_update_line_data_dist3_carrot(self, sm, line: np.ndarray, width_apply: float, z_off_start: float, z_off_end: float, max_dist: float, allow_invert: bool = True) -> np.ndarray:
    distances = []

    car_state = sm['carState']
    v_ego_kph = float(car_state.vEgoCluster * 3.6)

    dt = min(v_ego_kph * 0.01, 0.6 if self._carrot_show_path_mode >= 10 else 1.0)
    if v_ego_kph < 1.0:
      self._carrot_pos_t = 4.0
    elif dt < 0.2:
      dt = 0.2

    self._carrot_pos_t += dt * self._display_clock.frames
    if self._carrot_pos_t > 24.0:
      self._carrot_pos_t -= 24.0

    draw_t = [self._carrot_pos_t]

    def add_time_points(count: int, interval: float):
      for _ in range(count):
        t = draw_t[-1]
        draw_t.append(t + interval - 24.0 if t + interval > 24.0 else t + interval)

    if self._carrot_show_path_mode == 9:
      add_time_points(1, 3.0)
      add_time_points(1, 10.0)
      add_time_points(1, 3.0)
    elif self._carrot_show_path_mode == 10:
      add_time_points(7, 3.0)
    elif self._carrot_show_path_mode == 11:
      add_time_points(5, 3.0)
    elif self._carrot_show_path_mode == 12:
      n = int(np.clip(v_ego_kph * 0.058 - 0.5, 0, 7))
      add_time_points(n, 3.0)

    def dist_function(t: float, max_distance: float) -> float:
      dist = 3.0 * pow(1.2, t)
      return max_distance if dist >= max_distance else dist

    draw_t_idx = int(np.argmin(draw_t))
    exit_flag = False
    i = 0
    while i <= len(draw_t) and not exit_flag:
      t = draw_t[draw_t_idx]
      draw_t_idx = (draw_t_idx + 1) % len(draw_t)
      if t < 3.0:
        i += 1
        continue

      dist = dist_function(t, max_dist)
      if dist == max_dist:
        exit_flag = True

      for j in range(2, -1, -1):
        dist_j = dist_function(100.0, max_dist) if exit_flag else dist_function(t - j * 1.0, max_dist)
        distances.append(dist_j)

        if exit_flag:
          break

      i += 1

    # Animated path order intentionally permits inversions, as before.
    return project_path(sample_path(line, distances), width_apply, z_off_start, z_off_end,
                        self._car_space_transform, self._clip_region)


  def _make_path_data_carrot(self, sm) -> bool:
    if not sm.valid['modelV2'] or not sm.valid['carState']:
      return False

    self._carrot_active_lane_line = sm['controlsState'].activeLaneLine

    if self._carrot_active_lane_line and sm.valid['lateralPlan']:
      model_position = np.array([
        sm['lateralPlan'].position.x,
        sm['lateralPlan'].position.y,
        sm['lateralPlan'].position.z,
      ], dtype=np.float32).T
    else:
      model_position = self._path.raw_points

    if model_position.shape[0] == 0:
      return False

    max_distance = np.clip(model_position[-1, 0], MIN_DRAW_DISTANCE, MAX_DRAW_DISTANCE)
    max_distance -= 2.0

    max_idx = self._get_path_length_idx(model_position[:, 0], max_distance)
    self._carrot_long_active = sm['selfdriveState'].enabled

    if self._carrot_active_lane_line:
      self._carrot_show_path_mode = self._carrot_show_path_mode_lane
      self._carrot_show_path_color = self._carrot_show_path_color_lane
    else:
      self._carrot_show_path_mode = self._carrot_show_path_mode_normal
      self._carrot_show_path_color = self._carrot_show_path_color_normal

    if not self._carrot_long_active:
      self._carrot_show_path_color = self._carrot_show_path_color_cruise_off

    wfac = self._carrot_show_path_width
    if self._carrot_rainbow_enabled == 3:
      # SP路径：横向激活时路径半宽 0.40 -> 0.9 平滑过渡（仅在模式3生效）
      sp_half_width = self._sp_width_filter.update(0.9 if self._carrot_long_active else 0.40)
      wfac *= max(0.25, min(1.0, sp_half_width / 0.9))

    if self._carrot_show_path_mode == 0:
      self._path.projected_points = self._build_path_polygon_update_line_data2_carrot(model_position, wfac, 1.22, 1.22, max_idx)
    elif self._carrot_rainbow_enabled == 3:
      # SP 路径近端从 0.25m 密集采样：原 2.0m 起步在广角 zoom=2.0 下投影落出
      # clip_region 被裁，最近有效点回到屏幕内，导致屏幕底部缺失一块。
      distances = [0.25, 0.4, 0.6, 0.9, 1.25, 1.6, 2.0]
      dist = 2.0
      while dist < max_distance:
        dist = dist + dist * 0.15
        distances.append(dist)
      distances.append(max_distance)
      distances = [d for d in distances if d <= max_distance]
      self._path.projected_points = project_path(
        sample_path(model_position, distances), wfac, 1.22, 1.22,
        self._car_space_transform, self._clip_region, False)
    elif self._carrot_show_path_mode < 9 or self._carrot_show_path_mode in (13, 14, 15):
      self._path.projected_points = self._build_path_polygon_update_line_data_dist_carrot(model_position, wfac, 1.22, 1.22, max_distance, False)
    else:
      self._path.projected_points = self._build_path_polygon_update_line_data_dist3_carrot(sm, model_position, wfac, 1.22, 1.22, max_distance, False)

    return self._path.projected_points.size != 0


  def _draw_special_modes_carrot(self, mode: int, color_idx: int, brake_valid: bool):
    track_vertices = self._path.projected_points
    track_vertices_len = len(track_vertices)
    if track_vertices_len < 4:
      return

    g = 0.05
    gc = 0.4
    if mode == 13:
      g = 0.2
      gc = 0.10
    elif mode == 14:
      g = 0.45
      gc = 0.05
    elif mode == 15:
      gc = g

    glen = track_vertices_len // 2 - 1
    if glen <= 0:
      return

    xp = [[0.0] * (glen * 2) for _ in range(3)]
    yp = [[0.0] * (glen * 2) for _ in range(3)]

    for i in range(glen):
      e = track_vertices_len - i - 1
      ge = glen * 2 - 1 - i
      x1 = float(track_vertices[i][0])
      y1 = float(track_vertices[i][1])
      x2 = float(track_vertices[e][0])
      y2 = float(track_vertices[e][1])

      xp[0][i] = x1
      yp[0][i] = y1
      xp[0][ge] = x1 + (x2 - x1) * g
      yp[0][ge] = y1 + (y2 - y1) * g

      xp[1][i] = x1 + (x2 - x1) * (0.5 - gc)
      yp[1][i] = y1 + (y2 - y1) * (0.5 - gc)
      xp[1][ge] = x1 + (x2 - x1) * (0.5 + gc)
      yp[1][ge] = y1 + (y2 - y1) * (0.5 + gc)

      xp[2][i] = x1 + (x2 - x1) * (1.0 - g)
      yp[2][i] = y1 + (y2 - y1) * (1.0 - g)
      xp[2][ge] = x2
      yp[2][ge] = y2

    if mode in (13, 14):
      self._draw_polygon_from_xy_carrot(xp[0], yp[0], self._carrot_colors[color_idx % 10], brake_valid, color_idx)
    if mode in (13, 15):
      self._draw_polygon_from_xy_carrot(xp[1], yp[1], self._carrot_colors[color_idx % 10], brake_valid, color_idx)
    if mode in (13, 14):
      self._draw_polygon_from_xy_carrot(xp[2], yp[2], self._carrot_colors[color_idx % 10], brake_valid, color_idx)


  @staticmethod
  def _hsv_to_rgb(h, s, v):
    """标准 HSV->RGB，h in [0,1)。满饱和满亮得到鲜艳纯色（照搬参考文件）。"""
    i = int(h * 6.0) % 6
    f = h * 6.0 - int(h * 6.0)
    p = v * (1.0 - s)
    q = v * (1.0 - f * s)
    t = v * (1.0 - (1.0 - f) * s)
    if i == 0:
      rgb = (v, t, p)
    elif i == 1:
      rgb = (q, v, p)
    elif i == 2:
      rgb = (p, v, t)
    elif i == 3:
      rgb = (p, q, v)
    elif i == 4:
      rgb = (t, p, v)
    else:
      rgb = (v, p, q)
    return (int(rgb[0] * 255), int(rgb[1] * 255), int(rgb[2] * 255))

  def _rainbow_edge_colors(self, sm):
    """彩虹边缘呼吸灯的颜色：沿用原轮胎轨迹的车道偏离语义（只读 modelV2）。"""
    green = rl.Color(0, 200, 0, 255)
    none = ((green, 255), (green, 255))
    if not sm.valid['modelV2']:
      return none
    model = sm['modelV2']
    lane_lines, probs = model.laneLines, model.laneLineProbs
    if len(lane_lines) < 3 or len(probs) < 3:
      return none
    left_y, right_y = lane_lines[1].y, lane_lines[2].y
    if len(left_y) == 0 or len(right_y) == 0:
      return none

    left_m = -float(left_y[0])
    right_m = float(right_y[0])
    if probs[1] < 0.3 and probs[2] > 0.3:
      left_m = 3.0 - right_m
    elif probs[2] < 0.3 and probs[1] > 0.3:
      right_m = 3.0 - left_m
    total = left_m + right_m
    if total < 0.5:
      total = 3.0

    drift = (right_m - left_m) / 2.0
    limit = max(0.1, total / 2.0 - 0.9)
    danger = abs(drift) / limit

    warn = abs(drift) >= 0.5
    pulse = warn and (int(rl.get_time() * 1000) % 800 < 400)
    if warn:
      side = rl.Color(255, 0, 0, 255) if pulse else rl.Color(255, 100, 0, 220)
      cl = (side, side.a) if drift > 0.0 else (green, 255)
      cr = (side, side.a) if drift < 0.0 else (green, 255)
    elif drift > 0.02:
      g = self._tire_grad_color(danger, 255)
      cl, cr = (rl.Color(g.r, g.g, g.b, g.a), g.a), (green, 255)
    elif drift < -0.02:
      g = self._tire_grad_color(danger, 255)
      cl, cr = (green, 255), (rl.Color(g.r, g.g, g.b, g.a), g.a)
    else:
      cl = cr = (green, 255)
    return (cl, cr)

  def _draw_rainbow_gradient_carrot(self, sm, color_idx: int, brake_valid: bool):
    """彩虹路径 + 边缘淡淡呼吸辉光。

    ── 彩虹毯 ──
    照搬参考文件的画法（span=0.8、alpha=255、Gradient((0,1)->(0,0))），
    但 stops 必须映射到「路径在屏幕上实际占用的 t 区间」。
    原因：路径从车头(x=0)投影，近端常落在屏幕中部而非底部
    （探针实测 y=553~831，而屏幕是 0~1080），
    若 stops 按整屏 0~1 铺，屏幕上只显示 0.27 段色相 ⇒ 看起来像单色、色带也短。
    实测 shader: t = (frag_y - rect.y) / rect.height, frag_y = 屏幕高 - y。

    色相方向：近端(屏幕下方) 赤 → 远端(屏幕上方) 紫，即 赤橙黄绿青蓝紫。
    相位递增 ⇒ 同色自远向近推移 ⇒ 向后（朝本车）流动。

    ── 边缘辉光 ──
    三层同心叠加（内窄亮、外宽淡），alpha 累加形成径向渐变。
    完全重叠无缝隙 ⇒ 平滑光晕，不会出现竖条。
    颜色沿用原轮胎轨迹的车道偏离语义。
    """
    pts = self._path.projected_points
    if pts.shape[0] < 4:
      return

    k = len(pts) // 2
    if k < 2:
      return

    # ── 相位推进（按墙钟绝对时间，消除卡顿/跳变）──
    # 旧写法是「累加」：dt = now - last，且 dt 被截到 0.10。
    #   · 卡帧 >100ms 时丢失的部分永久不补 ⇒ 颜色顿一下再走，节奏不均
    #   · 相位只在 OverlayLayer 重绘时推进 ⇒ 重绘那刻一次跳掉一整段，看起来「跳格」
    # 改成「绝对时间函数」后相位连续：phase = base - (now - t0) * rate。
    #   帧率高低只影响采样密度，不会产生累积误差或跳变 ⇒ 平滑丝滑。
    now_t = rl.get_time()
    _spd = max(1.0, float(self._carrot_rainbow_speed))
    # 非线性映射（线性时 10~60 仅约 6 倍差、步进感知不出，用户反馈「调节没用」）：
    # 10 → 0.0125（~80s/圈），28 → 0.065（~15.4s/圈 = 默认观感），
    # 60 → 0.220（~4.5s/圈），两端差约 17 倍，调到两端一眼可见。
    rate = 0.065 * (_spd / 28.0) ** 1.6

    # rate / 时间基准变化时重建锚点，避免相位突跳
    if (self._rainbow_base_t <= 0.0 or
            abs(rate - self._rainbow_base_rate) > 1e-9 or
            now_t < self._rainbow_base_t):
      self._rainbow_base_t = now_t
      self._rainbow_base_rate = rate
      self._rainbow_base_phase = self._rainbow_phase

    # ★ 方向：递减 ⇒ 同一色相自远端(屏幕上)向近端(车头/屏幕下)推移 = 向后流。
    elapsed = max(0.0, now_t - self._rainbow_base_t)
    phase = (self._rainbow_base_phase - elapsed * rate) % 1.0
    self._rainbow_phase = phase

    # 平滑系数（按真实帧间隔，帧率变化时平滑强度一致）
    _dt_sm = now_t - self._rb_sm_t if self._rb_sm_t > 0.0 else 0.05
    self._rb_sm_t = now_t
    _dt_sm = max(1e-3, min(0.5, _dt_sm))
    sm_alpha = 1.0 - math.exp(-_dt_sm / 0.25)

    bright = max(0.02, min(1.0, self._carrot_rainbow_bright / 255.0))
    # 彩虹宽度独立于原路径宽度：用同一套采样/投影，仅替换宽度系数。
    raw = self._path.raw_points
    # 彩虹宽度系数（提到 if 外：下面的辉光段也要用它换算真实半宽）
    wfac = max(0.5, min(2.0, self._carrot_rainbow_width / 100.0))
    if raw.shape[0] >= 5:
      # 路径末端距离逐帧跳变（前车/停车）⇒ 平滑后再截断
      _md = float(np.clip(raw[-1, 0], MIN_DRAW_DISTANCE, MAX_DRAW_DISTANCE))
      if self._rb_maxdraw is None:
        self._rb_maxdraw = _md
      else:
        self._rb_maxdraw += sm_alpha * (_md - self._rb_maxdraw)
      max_draw = float(np.clip(self._rb_maxdraw, MIN_DRAW_DISTANCE, MAX_DRAW_DISTANCE))
      rp = self._build_path_polygon_update_line_data_dist_carrot(
        raw, wfac, 1.22, 1.22, max_draw, False)
      if rp.shape[0] >= 4:
        pts = rp
        # ★ 必须重算 k：下面用 k 算近端/远端索引，用旧 k 会索引错位，
        #   导致近端延伸算错 → t 区间错 → 色块分布异常。
        k = len(pts) // 2

    rect_y = float(self._rect.y)
    rect_h = max(1.0, float(self._rect.height))
    scr_h = float(rl.get_screen_height()) or rect_h
    y_bot = rect_y + rect_h

    # ── ① 近端顶点延伸到屏幕底部（广角下路径近端被推到屏幕中部，下方留空）──
    #   project_ribbon 输出 [L0..Lk-1, Rk-1..R0]：
    #     pts[0] 与 pts[2k-1] 是同一条端线；pts[k-1] 与 pts[k] 是另一条端线。
    #   屏幕下方 = y 值大的那一端 = 路径近端（车头侧）。
    pts = np.array(pts, dtype=np.float32, copy=True)
    if float(pts[0, 1]) >= float(pts[1, 1]):
      # 近端在索引 0 那一侧
      near_a, near_b, nxt_a, nxt_b = 0, 2 * k - 1, 1, 2 * k - 2
    else:
      # 近端在索引 k-1 那一侧
      near_a, near_b, nxt_a, nxt_b = k - 1, k, k - 2, k + 1

    y_near_raw = max(float(pts[near_a, 1]), float(pts[near_b, 1]))
    if y_bot - y_near_raw > 2.0:
      for me, nxt in ((near_a, nxt_a), (near_b, nxt_b)):
        if not (0 <= nxt < len(pts)):
          continue
        x0, y0 = float(pts[me, 0]), float(pts[me, 1])
        x1, y1 = float(pts[nxt, 0]), float(pts[nxt, 1])
        dy = y0 - y1
        if dy <= 0.5:
          continue
        # 沿 (x0,y0)->(x1,y1) 的反方向外推到屏幕底部
        scale = (y_bot - y0) / dy
        pts[me, 0] = x0 + (x0 - x1) * scale
        pts[me, 1] = y_bot

    # ── ② 算路径实际占用的 t 区间（shader 坐标：左下原点）──
    ys = pts[:, 1]
    y_near = float(np.max(ys))          # 屏幕下方（近端，数值大）
    y_far = float(np.min(ys))           # 屏幕上方（远端，数值小）
    y_near = min(y_near, y_bot)
    y_far = max(y_far, rect_y)

    def to_t(y_screen):
      frag = scr_h - y_screen           # 转 shader 左下原点
      return (frag - rect_y) / rect_h   # 与 Gradient((0,1)->(0,0)) 一致

    t_near = to_t(y_near)
    t_far = to_t(y_far)
    _raw_lo, _raw_hi = min(t_near, t_far), max(t_near, t_far)

    # ★ 闪烁主因 A：原来区间退化时直接跳成 0~1 全屏（停车必触发）。
    #   改为沿用上一帧平滑值 —— 画面保持不变，不会猛地一变。
    if _raw_hi - _raw_lo < 0.02:
      if self._rb_tlo is None:
        _raw_lo, _raw_hi = 0.15, 0.85
      else:
        _raw_lo, _raw_hi = self._rb_tlo, self._rb_thi

    # ★ 闪烁主因 B：路径长度逐帧剧变 ⇒ 平滑，避免 stops 整体缩放抖动
    if self._rb_tlo is None:
      self._rb_tlo, self._rb_thi = _raw_lo, _raw_hi
    else:
      self._rb_tlo += sm_alpha * (_raw_lo - self._rb_tlo)
      self._rb_thi += sm_alpha * (_raw_hi - self._rb_thi)

    t_lo = max(0.0, min(1.0, self._rb_tlo))
    t_hi = max(0.0, min(1.0, self._rb_thi))

    # 保底宽度，避免色标挤成一点；基于平滑后的中心扩展 ⇒ 连续不跳
    _MIN_T_W = 0.10
    if t_hi - t_lo < _MIN_T_W:
      _c = 0.5 * (t_lo + t_hi)
      t_lo = max(0.0, _c - 0.5 * _MIN_T_W)
      t_hi = min(1.0, _c + 0.5 * _MIN_T_W)

    # ── ③ 边缘呼吸辉光（每侧只投影 1 次）──
    # 【为什么不用纯屏幕空间外扩】pts 近端顶点曾被「延伸到屏幕底部」而做过 x 外推，
    #   近端点 x 可能被推出屏幕、左右关系翻转 ⇒ 用首尾 x 算半宽会符号翻转，
    #   左侧多边形自交被剔除（实测左侧辉光消失）。
    # 【本版】每侧只投影 1 次得到「从彩虹边缘一直到最外缘」的整条带
    #   （走 project_ribbon，透视正确、绝不颠倒），再在屏幕空间按层截取不同长度：
    #   每层内缘都固定在彩虹边缘（无缝、不内渗），外缘逐层外扩 ⇒ 内亮外淡的光晕。
    #   ⇒ 投影次数 20 → 2，几何与原来一一对应，左右都稳。
    # 【绑定】基准用 wfac（= 彩虹路径宽度参数）⇒ 彩虹缩小/扩大时辉光始终贴边，
    #   不会「彩虹变窄、呼吸灯空着在」。
    HALF_UNIT = 0.90667          # 投影 y_off = 0.90667 * width
    # 辉光采样用的原始路径与截断距离（曾随区块替换一起丢失，导致 NameError 崩 UI）
    path = self._path.raw_points

    # ★ 闪烁主因 C-1：原来直接把 max_dist 换成前车距离（40 -> dRel 突跳），
    #   前车出现/消失辉光长度立刻变；停车时 dRel 抖动 ⇒ 末端来回闪。
    #   改为：目标值下限 10m（不塌缩）+ 更慢的时间常数 0.60s 吸收抖动。
    _glow_target = 40.0
    rs_glow = sm['radarState'] if sm.valid['radarState'] else None
    if rs_glow is not None and rs_glow.leadOne.status:
      d_rel_glow = float(rs_glow.leadOne.dRel)
      if d_rel_glow > 3.0:
        _glow_target = max(10.0, min(40.0, d_rel_glow))
    if self._rb_maxdist is None:
      self._rb_maxdist = _glow_target
    else:
      _a_glow = 1.0 - math.exp(-_dt_sm / 0.60)
      self._rb_maxdist += _a_glow * (_glow_target - self._rb_maxdist)
    max_dist = self._rb_maxdist

    max_idx = self._get_path_length_idx(path[:, 0], max_dist) if path.shape[0] else 0
    # ★ 闪烁主因 C-2：门槛不满足会让整段辉光突然不画（亮/灭闪）。
    #   永远给最小长度，长度变化交给上面的平滑承担。
    if path.shape[0] >= 5:
      max_idx = max(3, min(max_idx, path.shape[0] - 1))

    k2 = len(pts) // 2
    if k2 >= 2 and path.shape[0] >= 5 and max_idx >= 3:
      period = max(0.5, self._carrot_rainbow_breath / 10.0)
      wave = 0.5 + 0.5 * math.sin(2.0 * math.pi * rl.get_time() / period)
      breath = 0.35 + 0.65 * wave          # 0.35~1.0，暗时也留一点余光

      # 10 层细密柔光：半宽 0.025->0.125（已按用户要求收窄一半），每层 alpha 14。
      # 层数足够密、单层足够淡 ⇒ 连续淡光晕，不会出现硬边竖条（原始参数，勿减层）。
      # 所有层中心都在 ±edge（同心叠加，alpha 累加形成径向衰减）。
      layers = tuple((0.025 + 0.0111 * i, 14) for i in range(10))
      # 基准宽度绑定彩虹路径：wfac = rainbow_width/100，HALF_UNIT 由投影公式得出
      # （y_off = 0.90667 * width）⇒ 彩虹缩窄/加宽时辉光整体贴边跟随。
      edge = HALF_UNIT * wfac
      (cl, ca_l), (cr, ca_r) = self._rainbow_edge_colors(sm)
      for sgn, (col, ca) in ((-1.0, (cl, ca_l)), (1.0, (cr, ca_r))):
        for band_half, a0 in layers:
          ai = int(min(255.0, a0 * breath * (ca / 255.0) * bright))
          if ai < 3:
            continue
          seg = self._map_line_to_polygon(path, band_half, 1.22, max_idx,
                                          max_dist, True, sgn * edge)
          if seg.size == 0:
            continue
          grad = Gradient(
            start=(0.0, 1.0),
            end=(0.0, 0.0),
            colors=[rl.Color(col.r, col.g, col.b, ai),
                    rl.Color(col.r, col.g, col.b, 0)],
            stops=[0.0, 1.0],
          )
          draw_polygon(self._rect, seg, gradient=grad)

    # ── ④ 彩虹毯：色相铺满实际可见段 ──
    # span 是「整条路径跨过的色相圈数」：0.8 ⇒ 约 5.6 种颜色；0.4 ⇒ 约 2.8 种，
    # 单色块长度正好翻倍（用户要求加长两倍）。色标仍 20 个，色相步长更小 ⇒ 更柔和。
    # n 必须 <= 20：shader_polygon.MAX_GRADIENT_COLORS = 20（超出会被截断丢色）。
    span = 0.4
    n = 20
    colors, stops = [], []
    for i in range(n):
      f = i / (n - 1)
      # f=0 落在 t_lo(屏幕上方/远端) → 紫；f=1 落在 t_hi(下方/近端) → 赤
      h = (phase + (1.0 - f) * span) % 1.0
      r, g, b = self._hsv_to_rgb(h, 1.0, 1.0)
      colors.append(rl.Color(r, g, b, int(255 * bright)))
      stops.append(t_lo + f * (t_hi - t_lo))     # 单调递增
    grad = Gradient(
      start=(0.0, 1.0),
      end=(0.0, 0.0),
      colors=colors,
      stops=stops,
    )
    draw_polygon(self._rect, pts, gradient=grad)

  def _draw_complex_path_carrot(self, color_idx: int, brake_valid: bool):
    track_vertices = self._path.projected_points
    track_vertices_len = len(track_vertices)
    if track_vertices_len < 6:
      return

    color_n = 0
    for i in range(0, track_vertices_len // 2 - 1, 3):
      e = track_vertices_len - i - 1
      x = [0.0] * 6
      y = [0.0] * 6
      x[0] = float(track_vertices[i][0]); y[0] = float(track_vertices[i][1])
      x[1] = float(track_vertices[i + 1][0]); y[1] = float(track_vertices[i + 1][1])
      x[2] = (float(track_vertices[i + 2][0]) + float(track_vertices[e - 2][0])) / 2.0
      y[2] = (float(track_vertices[i + 2][1]) + float(track_vertices[e - 2][1])) / 2.0
      x[3] = float(track_vertices[e - 1][0]); y[3] = float(track_vertices[e - 1][1])
      x[4] = float(track_vertices[e][0]); y[4] = float(track_vertices[e][1])
      x[5] = (x[1] + x[3]) / 2.0; y[5] = (y[1] + y[3]) / 2.0
      self._draw_two_quads_from_6pts_carrot(x, y, self._carrot_colors[color_idx % 10], brake_valid, color_idx)
      color_n += 1
      if color_n > 6:
        color_n = 0


  def _draw_mode1_to_6_carrot(self, path_draw_seq: float, path_draw_seq2: int, mode: int, color_idx: int, brake_valid: bool):
    track_vertices = self._path.projected_points
    track_vertices_len = len(track_vertices)

    color_n = 0
    for i in range(0, track_vertices_len // 2 - 4, 2):
      x = [0.0] * 4
      y = [0.0] * 4
      x[0] = float(track_vertices[i][0]); y[0] = float(track_vertices[i][1])
      x[1] = float(track_vertices[i + 2][0]); y[1] = float(track_vertices[i + 2][1])
      x[2] = float(track_vertices[track_vertices_len - i - 3][0]); y[2] = float(track_vertices[track_vertices_len - i - 3][1])
      x[3] = float(track_vertices[track_vertices_len - i - 1][0]); y[3] = float(track_vertices[track_vertices_len - i - 1][1])

      draw_seg = (
        int(path_draw_seq) == i // 2 or
        int(path_draw_seq) == i // 2 - 2 or
        path_draw_seq2 == i // 2 or
        path_draw_seq2 == i // 2 - 2
      )
      if track_vertices_len // 2 < 8 or mode in (5, 6):
        draw_seg = True

      if draw_seg:
        idx = color_n if mode in (2, 6) else color_idx % 10
        self._draw_polygon_from_xy_carrot(x, y, self._carrot_colors[idx], brake_valid, color_idx)

      if i > 1:
        color_n += 1
        if color_n > 6:
          color_n = 0


  def _draw_mode3_to_8_carrot(self, path_draw_seq: float, path_draw_seq2: int, mode: int, color_idx: int, brake_valid: bool):
    track_vertices = self._path.projected_points
    track_vertices_len = len(track_vertices)

    color_n = 0
    for i in range(0, track_vertices_len // 2 - 4, 2):
      x = [0.0] * 6
      y = [0.0] * 6
      x[0] = float(track_vertices[i][0]); y[0] = float(track_vertices[i][1])
      x[1] = float(track_vertices[i + 2][0]); y[1] = float(track_vertices[i + 2][1])
      x[2] = (float(track_vertices[i + 4][0]) + float(track_vertices[track_vertices_len - i - 5][0])) / 2.0
      y[2] = (float(track_vertices[i + 4][1]) + float(track_vertices[track_vertices_len - i - 5][1])) / 2.0
      x[3] = float(track_vertices[track_vertices_len - i - 3][0]); y[3] = float(track_vertices[track_vertices_len - i - 3][1])
      x[4] = float(track_vertices[track_vertices_len - i - 1][0]); y[4] = float(track_vertices[track_vertices_len - i - 1][1])
      x[5] = (x[1] + x[3]) / 2.0; y[5] = (y[1] + y[3]) / 2.0

      draw_seg = (
        int(path_draw_seq) == i // 2 or
        int(path_draw_seq) == i // 2 - 2 or
        path_draw_seq2 == i // 2 or
        path_draw_seq2 == i // 2 - 2
      )
      if track_vertices_len // 2 < 8 or mode in (7, 8):
        draw_seg = True

      if draw_seg:
        idx = color_n if mode in (4, 8) else color_idx % 10
        self._draw_two_quads_from_6pts_carrot(x, y, self._carrot_colors[idx], brake_valid, color_idx)

      if i > 1:
        color_n += 1
        if color_n > 6:
          color_n = 0


  def _draw_animated_path_carrot(self, sm, mode: int, color_idx: int, brake_valid: bool):
    track_vertices = self._path.projected_points
    track_vertices_len = len(track_vertices)
    if track_vertices_len < 8:
      return

    car_state = sm['carState']
    accel = float(car_state.aEgo)
    v_ego_kph = float(car_state.vEgo * 3.6)

    seq = max(0.3, v_ego_kph / 100.0) * self._display_clock.frames
    forward = True
    if accel < -1.0:
      forward = False
    if accel > -0.5:
      forward = True

    max_seq = min(track_vertices_len // 4 + 3, 16)

    if forward:
      self._carrot_path_draw_seq += seq
      if self._carrot_path_draw_seq > max_seq:
        self._carrot_path_draw_seq = self._carrot_path_draw_seq2 if self._carrot_path_draw_seq2 >= 0 else 0.0
    else:
      self._carrot_path_draw_seq -= seq
      if self._carrot_path_draw_seq < 0.0:
        self._carrot_path_draw_seq = self._carrot_path_draw_seq2 if self._carrot_path_draw_seq2 >= 0 else float(max_seq)

    self._carrot_path_draw_seq2 = ((int(self._carrot_path_draw_seq) - max_seq // 2 + max_seq) % max_seq) if max_seq > 15 else -5

    if mode in (1, 2, 5, 6):
      self._draw_mode1_to_6_carrot(self._carrot_path_draw_seq, self._carrot_path_draw_seq2, mode, color_idx, brake_valid)
    else:
      self._draw_mode3_to_8_carrot(self._carrot_path_draw_seq, self._carrot_path_draw_seq2, mode, color_idx, brake_valid)


  def _draw_sp_path_carrot(self, sm, color_idx: int, brake_valid: bool):
    """SP 原版路径动画（不含彩虹）：纵向控制时按加速度变色渐变，否则静态绿渐变。"""
    pts = self._path.projected_points
    if pts.size == 0:
      return

    if not self._longitudinal_control:
      draw_polygon(self._rect, pts, gradient=SP_STOCK_PATH_GRADIENT)
      return

    # 固定 20 段屏幕 y 采样：色标不随路径顶点数 / 广角长焦裁剪跳变（消除往前闪动）
    # 加速度序列也按模型固定长度取样并做 0.3s 平滑，避免逐帧噪声导致色带抖动。
    accel = self._acceleration_x
    n = 20
    if len(accel) == 0:
      draw_polygon(self._rect, pts, rl.Color(255, 255, 255, 30))
      return
    if len(self._sp_grad_accel) != n:
      self._sp_grad_accel = np.zeros(n, dtype=np.float32)
    sm_alpha = 1.0 - math.exp(-1.0 / (gui_app.target_fps * 0.3))
    segment_colors, gradient_stops = [], []
    for k in range(n):
      lin_grad_point = 0.75 * k / (n - 1)
      idx = int(round((len(accel) - 1) * k / (n - 1)))
      target_a = float(accel[idx])
      self._sp_grad_accel[k] += sm_alpha * (target_a - self._sp_grad_accel[k])
      a = float(self._sp_grad_accel[k])
      path_hue = np.clip(60 + a * 35, 0, 120)
      saturation = min(abs(a * 1.5), 1)
      lightness = np.interp(saturation, [0.0, 1.0], [0.95, 0.62])
      alpha = np.interp(lin_grad_point, [0.75 / 2.0, 0.75], [0.4, 0.0])
      segment_colors.append(self._hsla_to_color(path_hue / 360.0, saturation, lightness, alpha))
      gradient_stops.append(lin_grad_point)
    draw_polygon(self._rect, pts, gradient=Gradient(
      start=(0.0, 1.0), end=(0.0, 0.0), colors=segment_colors, stops=gradient_stops))

  def _draw_path_carrot(self, sm):
    self._refresh_carrot_params(rl.get_time())
    if not self._render_diagnostics.call('path_geometry', self._make_path_data_carrot, sm):
      return

    self._update_path_end_carrot(sm)

    car_state = sm['carState']
    temp = int(car_state.useLaneLineSpeed)
    if temp != self._carrot_use_lane_line_speed_apply:
      self._carrot_use_lane_line_speed_apply = temp

    brake_valid = car_state.brakeLights
    radar_state = sm['radarState'] if sm.valid['radarState'] else None
    lead_one = radar_state.leadOne if radar_state is not None else None
    lp = sm['longitudinalPlan']
    accel = lp.accels[0] if len(lp.accels) > 0 else 0.0

    show_path_color = self._carrot_show_path_color
    if show_path_color >= 20:
      if self._carrot_long_active:
        show_path_color = 13
        if lead_one is not None and lead_one.status:
          if abs(accel) < 0.5:
            show_path_color = 12
          elif accel >= 0.5:
            show_path_color = 11
          else:
            show_path_color = 10
      else:
        show_path_color = 19

    show_path_mode = self._carrot_show_path_mode

    if self._carrot_rainbow_enabled == 3:
      self._draw_sp_path_carrot(sm, show_path_color, brake_valid)
    elif show_path_mode == 0:
      draw_polygon_solid(self._path.projected_points, self._carrot_colors[show_path_color % 10])
      if show_path_color >= 10 or brake_valid:
        self._draw_polygon_outline_carrot(
          self._path.projected_points,
          rl.Color(255, 0, 0, 255) if brake_valid else rl.Color(255, 255, 255, 255),
          2.0,
        )
    elif self._carrot_rainbow_enabled == 2:
      self._draw_rainbow_gradient_carrot(sm, show_path_color, brake_valid)
    elif 13 <= show_path_mode <= 15:
      self._draw_special_modes_carrot(show_path_mode, show_path_color, brake_valid)
    elif show_path_mode >= 9:
      self._draw_complex_path_carrot(show_path_color, brake_valid)
    else:
      self._draw_animated_path_carrot(sm, show_path_mode, show_path_color, brake_valid)

    self._render_diagnostics.call('path_labels', self._draw_path_end_overlay_carrot)
    self._render_diagnostics.call('tire', self._draw_tire_trajectory_carrot, sm)


  @staticmethod
  def _tire_grad_color(d: float, a: int) -> rl.Color:
    # danger 0(중앙)->1(차선밟음): 초록 -> 노랑 -> 빨강 멀티스톱
    d = max(0.0, min(1.5, d))
    if d <= 0.10:
      r, g = 0.0, 200.0
    elif d <= 0.60:
      f = (d - 0.10) / 0.50
      r, g = f * 255.0, 200.0
    elif d <= 1.00:
      f = (d - 0.60) / 0.40
      r, g = 255.0, 200.0 - f * 200.0
    else:
      r, g = 255.0, 0.0
    return rl.Color(int(r), int(g), 0, a)

  def _draw_tire_trajectory_carrot(self, sm):
    """타이어 궤적: 모델 예측 경로 위에 차폭(±0.9m) 타이어 트랙을 그라데이션 밴드로 그리고,
    차선 중앙 대비 편차(danger_ratio)에 따라 초록->빨강으로 색을 바꾼다. 이탈 임박 시 펄스.
    하단에 L/R/C 방향 + 편차(m) 표시. CarrotTireTrajectory 토글로만 노출된다."""
    if self._carrot_tire_trajectory <= 0:
      return
    if not sm.valid['modelV2']:
      return

    model = sm['modelV2']
    lane_lines = model.laneLines
    probs = model.laneLineProbs
    if len(lane_lines) < 3 or len(probs) < 3:
      return

    left_y, right_y = lane_lines[1].y, lane_lines[2].y
    if len(left_y) == 0 or len(right_y) == 0:
      return

    # 차량 중심에서 좌/우 차선까지 거리(m).
    # ★ laneLines 의 y 는 **오른쪽이 양수** (roadEdges 로 독립 검증:
    #   좌로연 y=-4.7 / 우로연 y=+4.6, 차이 부호 100% 일치, 238739 프레임).
    #   laneLines[1]=좌측차선(음수), laneLines[2]=우측차선(양수).
    #   따라서 좌측거리 = -left_y, 우측거리 = +right_y.
    #   (기존 코드는 좌정(+Y=좌측) 가정으로 두 부호를 반대로 쓰고 있었음
    #    → total 이 항상 3.0 fallback 이 되고, L/R 표시가 반대로 나오는 버그)
    left_m = -float(left_y[0])
    right_m = float(right_y[0])
    # 한쪽 차선 인식이 약하면 기본 차선폭(3.0m)으로 반대쪽 추정.
    if probs[1] < 0.3 and probs[2] > 0.3:
      left_m = 3.0 - right_m
    elif probs[2] < 0.3 and probs[1] > 0.3:
      right_m = 3.0 - left_m
    total = left_m + right_m
    if total < 0.5:
      total = 3.0

    # drift>0 => 차량이 좌측 차선쪽으로 치우침(좌측 타이어가 좌측 차선에 근접).
    drift = (right_m - left_m) / 2.0
    limit = max(0.1, total / 2.0 - 0.9)   # 타이어(차폭 절반 0.9m)가 차선을 밟는 지점을 1.0
    danger = abs(drift) / limit

    if drift > 0.02:
      dir_label = "左"
    elif drift < -0.02:
      dir_label = "右"
    else:
      dir_label = "中"
    dist_str = f"{abs(drift):.2f}"

    # 모델 예측 주행경로. 선행차가 있으면 그 거리까지만, 없으면 최대 40m.
    path = self._path.raw_points
    if path.shape[0] < 5:
      return
    max_dist = 40.0
    radar_state = sm['radarState'] if sm.valid['radarState'] else None
    if radar_state is not None and radar_state.leadOne.status:
      d_rel = float(radar_state.leadOne.dRel)
      if 3.0 < d_rel < max_dist:
        max_dist = d_rel
    max_idx = self._get_path_length_idx(path[:, 0], max_dist)
    if max_idx < 5:
      return

    # 색상: 치우친 쪽 = danger 그라데이션, 반대쪽 = 초록. 심한 이탈 시 좌/우 밴드 펄스.
    green = rl.Color(0, 200, 0, 255)
    warn = abs(drift) >= 0.5
    pulse = warn and (int(rl.get_time() * 1000) % 800 < 400)
    if warn:
      side = rl.Color(255, 0, 0, 255) if pulse else rl.Color(255, 100, 0, 220)
      color_left = side if drift > 0.0 else green
      color_right = side if drift < 0.0 else green
    elif drift > 0.02:
      color_left, color_right = self._tire_grad_color(danger, 255), green
    elif drift < -0.02:
      color_left, color_right = green, self._tire_grad_color(danger, 255)
    else:
      color_left = color_right = green

    # 타이어 트랙 밴드: 경로중심 ±0.9m 위치에 얇은 리본. 원근투영으로 폭은 자동 축소.
    # model +Y = RIGHT (same axis as laneLines): left band = -0.9, right band = +0.9. The old sign here painted the wrong side.
    # 轮胎轨迹跟随「原版路径的宽度」系数（path_width/100，50~200cm→0.5~2.0）：
    # 轨迹位置 ±0.9m 与带宽 0.075m 同比例缩放；默认 100cm=1.0 时与原版完全一致。
    twfac = self._carrot_show_path_width
    band_half = 0.075 * twfac  # 총 폭 0.15m (실제 타이어 접지폭 근사)
    # 彩虹模式：两条轨迹带已由「彩虹边缘呼吸灯」替代，保留底部偏差标签
    for y_shift, col in (() if self._carrot_rainbow_enabled == 2
                         else ((-0.9 * twfac, color_left), (0.9 * twfac, color_right))):
      ribbon = self._map_line_to_polygon(path, band_half, 1.22, max_idx, max_dist, True, y_shift)
      if ribbon.size == 0:
        continue
      grad = Gradient(
        start=(0.0, 1.0),  # 경로 하단(차량 근처)
        end=(0.0, 0.0),    # 경로 상단(원거리)
        colors=[rl.Color(col.r, col.g, col.b, col.a), rl.Color(col.r, col.g, col.b, 0)],
        stops=[0.0, 1.0],
      )
      draw_polygon(self._rect, ribbon, gradient=grad)

    # 하단 L/R/C + 편차(m) 텍스트 (경로 시작점 부근에 투영).
    if danger < 1.5:
      # ★ 투영점이 **화면(rect) 안**에 있어야 실제로 보인다.
      #   함정: _map_to_screen 의 경계 검사는 CLIP_MARGIN(500px) 만큼 확장된 clip 기준이라
      #   화면 밖으로 최대 500px 까지 좌표를 그대로 돌려준다(None 이 아님).
      #   ⇒ None 여부만 보고 판단하면 "화면 밖에 그려놓고 안 보이는" 상태가 된다.
      #   (장초점 ROAD zoom1.1 에서 3m/1.5m/0.8m 투영이 전부 y=1711~4984 로 나와 실제로 사라졌음)
      #   또한 이전 판의 폴백 좌표를 self._clip_region 으로 계산해 y≈1540(화면 높이 1080)에
      #   찍혀 화면 밖이었던 것도 함께 수정: 화면 rect 기준으로 계산한다.
      in_y = float(path[0, 1])
      in_z = float(path[0, 2]) + self._path_offset_z
      view = self._rect

      base = None
      for cand_x in (3.0, 1.5, 0.8):
        pt = self._map_to_screen(cand_x, in_y, in_z)
        if (pt is not None and view.x <= pt[0] <= view.x + view.width
            and view.y <= pt[1] <= view.y + view.height):
          base = pt
          break
      if base is None:
        # 화면 안으로 들어오는 투영점이 없으면(장초점·광각 공통) 화면 하단 중앙에 고정.
        base = (view.x + view.width / 2.0, view.y + view.height - 80.0)
      tx, ty = base
      # 글자 전체(위 54호 + 아래 40호)가 화면 안에 남도록 y 클램프.
      ty = min(max(ty, view.y + 100.0), view.y + view.height - 60.0)
      white = rl.Color(255, 255, 255, 255)
      # 字号：dir 54 / dist 40（原 72/52 的 75%）。40 与本屏"前车距离"标签同号，视觉统一。
      # 两个中心点以原视觉中心(ty-24)为基准按 0.75 缩放，块中心不变、行间距同比。
      # 描边/阴影同比(3.0->2.5, 8.0->6.0)。
      draw_text_ui_style(dir_label, tx, ty - 48.0, 54, white, font=self._font_display, align="center", y_offset=0.0,
                         border_width=2.5, shadow_offset=6.0)
      draw_text_ui_style(dist_str, tx, ty + 7.5, 40, white, font=self._font_display, align="center", y_offset=0.0,
                         border_width=2.5, shadow_offset=6.0)
