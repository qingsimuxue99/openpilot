import json
import os
import platform
import numpy as np
import pyray as rl

from msgq.visionipc import VisionIpcClient, VisionStreamType, VisionBuf
from openpilot.common.swaglog import cloudlog
from openpilot.system.hardware import TICI
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.egl import init_egl, create_egl_image, destroy_egl_image, bind_egl_image_to_texture, EGLImage
from openpilot.system.ui.widgets import Widget
from openpilot.selfdrive.ui.ui_state import ui_state

CONNECTION_RETRY_INTERVAL = 0.2  # seconds between connection attempts

# ---- 画面增强旋钮（纯显示层）----
#
# 默认参数由数值扫描选定，通过四项硬门槛：白天中调不被抬亮（不发灰）、
# 夜间暗部有级差（不压成纯黑）、全范围不溢出、灰阶与彩色输入均严格单调。
#
# 广角流的显示 zoom 是 2.0（裁中心区放大两倍），边缘被双线性插值糊得更厉害，
# 所以锐化强度给到长焦的近两倍；长焦 zoom 只有 1.1，锐化过强会出现振铃。
#
# 实时调参：改 /data/carrot_state/cam_enhance.json 后约 1 秒生效，无需重启 UI。
#   {"sharp": 1.6, "contrast": 1.12, "dark_gamma": 0.55, "saturation": 1.10}
# 删掉该文件即回到内置默认值。
CAM_TUNE_PATH = "/data/carrot_state/cam_enhance.json"

# (锐化强度, 对比度, 暗部 gamma, 饱和度)
_DEFAULT_TUNE_ROAD = (0.90, 1.12, 0.55, 1.10)
_DEFAULT_TUNE_WIDE = (1.60, 1.12, 0.55, 1.10)

VERSION = """
#version 300 es
precision mediump float;
"""
if platform.system() == "Darwin":
  VERSION = """
    #version 330 core
  """


VERTEX_SHADER = VERSION + """
in vec3 vertexPosition;
in vec2 vertexTexCoord;
in vec3 vertexNormal;
in vec4 vertexColor;
uniform mat4 mvp;
out vec2 fragTexCoord;
out vec4 fragColor;
void main() {
  fragTexCoord = vertexTexCoord;
  fragColor = vertexColor;
  gl_Position = mvp * vec4(vertexPosition, 1.0);
}
"""

# ---- 画面显示增强（纯 UI 显示层，不参与采集/编码/modeld 输入）----
#
# c3 上这块画面走的是一条 EGL 外部纹理 + 片元着色器的零拷贝路径，上游着色器
# 全部处理只有一行 pow(color.rgb, 1/1.28)。那一行把中间调整体抬亮，黑位抬高、
# 对比度被压塌，所以看起来灰白发雾。此外广角流的显示 zoom 是 2.0（裁中心区
# 放大两倍），双线性插值会把边缘进一步糊开。
#
# 这里做三件事，全部发生在 GPU 上、只影响屏幕像素：
#   1 亮度自适应锐化：只对亮度做 unsharp，色度平面不动（避免放大彩色噪点）；
#     暗区按比例衰减，夜间不会把噪点锐成雪花颗粒。
#   2 亮度曲线 tonemap：暗部用较小 gamma 提亮保住夜景层次，随亮度平滑回到
#     1.0，白天不抬亮中调。只对亮度走曲线再等比恢复颜色，比逐通道 gamma
#     更保色相，且数学上严格单调（逐通道会压出假灰带）。
#   3 轻微提饱和：雾感有一部分来自低饱和。
#
# 参数通过 uniform uTune 从 Python 侧下发，按流区分（广角放大 2 倍需要更强锐化，
# 长焦只需要轻锐化）。uniform 未下发时全部退化为直通，画面至少等于上游原版。
_TUNE_GLSL_DECL = """
    uniform vec2 uTexel;      // 一个纹理像素的 uv 步长（锐化采样偏移）
    uniform vec4 uTune;       // x 锐化强度, y 对比度, z 暗部 gamma, w 饱和度
    const vec3 LUMA = vec3(0.299, 0.587, 0.114);

    // 暗区锐化保留比例：夜间暗部噪点主导，满强度锐化会把噪点锐成颗粒
    const float SHARP_FLOOR = 0.25;

    // 色调曲线作用的亮度上限，超过就完全直通（白天中高调不吃 gamma）
    const float TONE_KNEE = 0.30;

    vec3 cam_enhance(vec3 src, vec2 uv, float texX, float texY) {
      // uniform 未下发（全 0）时退化为直通，绝不把画面压灰压黑
      float sharpAmt = uTune.x;
      float contrast = uTune.y > 0.001 ? uTune.y : 1.0;
      float darkGamma = uTune.z > 0.001 ? uTune.z : 1.0;
      float sat = uTune.w > 0.001 ? uTune.w : 1.0;

      float lumBase = dot(src, LUMA);

      // ---- 1 亮度锐化 ----
      vec3 avg = 0.25 * (
        texture(texture0, uv + vec2(texX, 0.0)).rgb +
        texture(texture0, uv - vec2(texX, 0.0)).rgb +
        texture(texture0, uv + vec2(0.0, texY)).rgb +
        texture(texture0, uv - vec2(0.0, texY)).rgb);
      float dLum = lumBase - dot(avg, LUMA);
      float w = smoothstep(0.05, 0.30, lumBase);
      vec3 rgb = clamp(src + dLum * (sharpAmt * mix(SHARP_FLOOR, 1.0, w)), 0.0, 1.0);

      // ---- 2 亮度曲线 tonemap（highp 防暗部色带）----
      highp float lum = dot(rgb, LUMA);
      highp float lc = max(lum, 0.004);
      highp float g = darkGamma + (1.0 - darkGamma) * smoothstep(0.0, TONE_KNEE, lc);
      highp float lum2 = pow(lc, g);
      rgb = clamp(rgb * clamp(lum2 / lc, 0.0, 8.0), 0.0, 1.0);

      // limited range 拉回 full range
      rgb = clamp((rgb - 0.5) * contrast + 0.5, 0.0, 1.0);

      // ---- 3 轻微提饱和 ----
      float l3 = dot(rgb, LUMA);
      return clamp(l3 + (rgb - l3) * sat, 0.0, 1.0);
    }
"""

# Choose fragment shader based on platform capabilities
if TICI:
  FRAME_FRAGMENT_SHADER = """
    #version 300 es
    #extension GL_OES_EGL_image_external_essl3 : enable
    precision mediump float;
    in vec2 fragTexCoord;
    uniform samplerExternalOES texture0;
    out vec4 fragColor;
""" + _TUNE_GLSL_DECL + """
    void main() {
      vec3 src = texture(texture0, fragTexCoord).rgb;
      fragColor = vec4(cam_enhance(src, fragTexCoord, uTexel.x, uTexel.y), 1.0);
    }
    """
else:
  # 非 TICI（本机 PC 预览）保持上游原样，不引入额外变量
  FRAME_FRAGMENT_SHADER = VERSION + """
    in vec2 fragTexCoord;
    uniform sampler2D texture0;
    uniform sampler2D texture1;
    out vec4 fragColor;
    void main() {
      float y = texture(texture0, fragTexCoord).r;
      vec2 uv = texture(texture1, fragTexCoord).ra - 0.5;
      fragColor = vec4(y + 1.402*uv.y, y - 0.344*uv.x - 0.714*uv.y, y + 1.772*uv.x, 1.0);
    }
    """

# 上游原版着色器，仅作兜底：万一增强着色器在 GPU 上编译失败，raylib 会静默
# 退回默认着色器，而默认着色器采不了外部纹理（黑屏）。检测到这种情况就换回它。
FRAME_FRAGMENT_SHADER_UPSTREAM = """
    #version 300 es
    #extension GL_OES_EGL_image_external_essl3 : enable
    precision mediump float;
    in vec2 fragTexCoord;
    uniform samplerExternalOES texture0;
    out vec4 fragColor;
    void main() {
      vec4 color = texture(texture0, fragTexCoord);
      fragColor = vec4(pow(color.rgb, vec3(1.0/1.28)), color.a);
    }
    """


class CameraView(Widget):
  def __init__(self, name: str, stream_type: VisionStreamType):
    super().__init__()
    self._name = name
    # Primary stream
    self.client = VisionIpcClient(name, stream_type, conflate=True)
    self._stream_type = stream_type
    self.available_streams: list[VisionStreamType] = []

    # Target stream for switching
    self._target_client: VisionIpcClient | None = None
    self._target_stream_type: VisionStreamType | None = None
    self._switching: bool = False

    self._texture_needs_update = True
    self.last_connection_attempt: float = 0.0
    self.shader = rl.load_shader_from_memory(VERTEX_SHADER, FRAME_FRAGMENT_SHADER)
    self._texture1_loc: int = rl.get_shader_location(self.shader, "texture1") if not TICI else -1

    # 画面增强的 uniform 位置（只有 TICI 的着色器带这些变量，非 TICI 会取到 -1）
    self._texel_loc: int = rl.get_shader_location(self.shader, "uTexel")
    self._tune_loc: int = rl.get_shader_location(self.shader, "uTune")
    self._texel_applied: tuple[float, float] | None = None
    self._tune_override: tuple[float, float, float, float] | None = None
    self._tune_mtime: float = -1.0
    self._tune_next_check: float = 0.0

    self.frame: VisionBuf | None = None
    self.texture_y: rl.Texture | None = None
    self.texture_uv: rl.Texture | None = None

    # EGL resources
    self.egl_images: dict[int, EGLImage] = {}
    self.egl_texture: rl.Texture | None = None

    self._placeholder_color: rl.Color | None = None

    # Initialize EGL for zero-copy rendering on TICI
    if TICI:
      if not init_egl():
        raise RuntimeError("Failed to initialize EGL")

      # Create a 1x1 pixel placeholder texture for EGL image binding
      temp_image = rl.gen_image_color(1, 1, rl.BLACK)
      self.egl_texture = rl.load_texture_from_image(temp_image)
      rl.unload_image(temp_image)

    ui_state.add_offroad_transition_callback(self._offroad_transition)

    # 增强着色器没编译成功时（uTune 取不到位置即说明跑的是 raylib 默认着色器），
    # 立刻换回上游原版，避免外部纹理采样失败导致黑屏。
    if TICI and self._tune_loc < 0:
      cloudlog.error("[CAMTUNE] 增强着色器未编译成功，回退上游原版着色器")
      self.shader = rl.load_shader_from_memory(VERTEX_SHADER, FRAME_FRAGMENT_SHADER_UPSTREAM)
      self._texture1_loc = -1
      self._texel_loc = -1
      self._tune_loc = -2  # -2 表示已回退，不再重试

  def _offroad_transition(self):
    # Reconnect if not first time going onroad
    if ui_state.is_onroad() and self.frame is not None:
      # Prevent old frames from showing when going onroad. Qt has a separate thread
      # which drains the VisionIpcClient SubSocket for us. Re-connecting is not enough
      # and only clears internal buffers, not the message queue.
      self.frame = None
      self.available_streams.clear()
      if self.client:
        del self.client
      self.client = VisionIpcClient(self._name, self._stream_type, conflate=True)

  def _set_placeholder_color(self, color: rl.Color):
    """Set a placeholder color to be drawn when no frame is available."""
    self._placeholder_color = color

  def switch_stream(self, stream_type: VisionStreamType) -> None:
    if self._stream_type == stream_type:
      return

    if self._switching and self._target_stream_type == stream_type:
      return

    cloudlog.debug(f'Preparing switch from {self._stream_type} to {stream_type}')

    if self._target_client:
      del self._target_client

    self._target_stream_type = stream_type
    self._target_client = VisionIpcClient(self._name, stream_type, conflate=True)
    self._switching = True

  @property
  def stream_type(self) -> VisionStreamType:
    return self._stream_type

  def close(self) -> None:
    self._clear_textures()

    # Clean up EGL texture
    if TICI and self.egl_texture:
      rl.unload_texture(self.egl_texture)
      self.egl_texture = None

    # Clean up shader
    if self.shader and self.shader.id:
      rl.unload_shader(self.shader)

    self.frame = None
    self.available_streams.clear()
    self.client = None

  def __del__(self):
    self.close()

  def _calc_frame_matrix(self, rect: rl.Rectangle) -> np.ndarray:
    if not self.frame:
      return np.eye(3)

    # Calculate aspect ratios
    widget_aspect_ratio = rect.width / rect.height
    frame_aspect_ratio = self.frame.width / self.frame.height

    # Calculate scaling factors to maintain aspect ratio
    zx = min(frame_aspect_ratio / widget_aspect_ratio, 1.0)
    zy = min(widget_aspect_ratio / frame_aspect_ratio, 1.0)

    return np.array([
      [zx, 0.0, 0.0],
      [0.0, zy, 0.0],
      [0.0, 0.0, 1.0]
    ])

  def _render(self, rect: rl.Rectangle):
    if self._switching:
      self._handle_switch()

    if not self._ensure_connection():
      self._draw_placeholder(rect)
      return

    # Try to get a new buffer without blocking
    buffer = self.client.recv(timeout_ms=0)
    if buffer:
      self._texture_needs_update = True
      self.frame = buffer
    elif not self.client.is_connected():
      # ensure we clear the displayed frame when the connection is lost
      self.frame = None

    # 下发画面增强参数（锐化步长 + 色调/锐化强度）
    self._apply_enhance_params()

    if not self.frame:
      self._draw_placeholder(rect)
      return

    transform = self._calc_frame_matrix(rect)
    src_rect = rl.Rectangle(0, 0, float(self.frame.width), float(self.frame.height))
    # Flip driver camera horizontally
    if self._stream_type == VisionStreamType.VISION_STREAM_DRIVER:
      src_rect.width = -src_rect.width

    # Calculate scale
    scale_x = rect.width * transform[0, 0]  # zx
    scale_y = rect.height * transform[1, 1]  # zy

    # Calculate base position (centered)
    x_offset = rect.x + (rect.width - scale_x) / 2
    y_offset = rect.y + (rect.height - scale_y) / 2

    x_offset += transform[0, 2] * rect.width / 2
    y_offset += transform[1, 2] * rect.height / 2

    dst_rect = rl.Rectangle(x_offset, y_offset, scale_x, scale_y)

    # Render with appropriate method
    if TICI:
      self._render_egl(src_rect, dst_rect)
    else:
      self._render_textures(src_rect, dst_rect)

  def _draw_placeholder(self, rect: rl.Rectangle):
    if self._placeholder_color:
      rl.draw_rectangle_rec(rect, self._placeholder_color)

  # ---------- 画面增强（纯显示层）----------
  def _apply_enhance_params(self) -> None:
    """把锐化步长和色调参数下发到着色器。任一步失败都不影响画面正常上屏。"""
    if self.frame is None:
      return

    # 锐化采样偏移 = 一个纹理像素的 uv 步长。切换广角/长焦时分辨率可能不同，
    # 按当前帧重算，值没变就不重复下发。
    if self._texel_loc >= 0:
      texel = (1.0 / max(1, self.frame.width), 1.0 / max(1, self.frame.height))
      if texel != self._texel_applied:
        try:
          rl.set_shader_value(self.shader, self._texel_loc, rl.Vector2(*texel),
                              rl.ShaderUniformDataType.SHADER_UNIFORM_VEC2)
          self._texel_applied = texel
        except Exception:
          self._texel_loc = -1

    if self._tune_loc >= 0:
      sharp, contrast, dark_gamma, saturation = self._current_tune()
      try:
        rl.set_shader_value(self.shader, self._tune_loc,
                            rl.Vector4(sharp, contrast, dark_gamma, saturation),
                            rl.ShaderUniformDataType.SHADER_UNIFORM_VEC4)
      except Exception:
        # 下发失败就彻底停用增强，宁可回到上游原版画面也不要全屏异常
        self._tune_loc = -1

  def _current_tune(self) -> tuple[float, float, float, float]:
    self._refresh_tune_file()
    if self._tune_override is not None:
      return self._tune_override
    if self._stream_type == VisionStreamType.VISION_STREAM_WIDE_ROAD:
      return _DEFAULT_TUNE_WIDE
    return _DEFAULT_TUNE_ROAD

  def _refresh_tune_file(self) -> None:
    """每秒最多检查一次调参文件；只在文件真的变过时才重新解析。"""
    now = rl.get_time()
    if now < self._tune_next_check:
      return
    self._tune_next_check = now + 1.0

    try:
      mtime = os.stat(CAM_TUNE_PATH).st_mtime
    except OSError:
      # 文件不存在 = 用内置默认参数
      self._tune_override = None
      self._tune_mtime = -1.0
      return

    if mtime == self._tune_mtime:
      return
    self._tune_mtime = mtime

    try:
      with open(CAM_TUNE_PATH) as f:
        cfg = json.load(f)
      tune = (
        float(cfg.get("sharp", 1.0)),
        float(cfg.get("contrast", 1.12)),
        float(cfg.get("dark_gamma", 0.55)),
        float(cfg.get("saturation", 1.10)),
      )
    except Exception as e:
      cloudlog.warning(f"[CAMTUNE] 调参文件解析失败，用内置默认值: {e}")
      self._tune_override = None
      return

    # 夹到安全范围，避免手写数值把画面搞成全黑或过曝
    tune = (
      min(max(tune[0], 0.0), 3.0),      # 锐化
      min(max(tune[1], 0.90), 1.40),    # 对比度
      min(max(tune[2], 0.35), 1.00),    # 暗部 gamma
      min(max(tune[3], 0.80), 1.60),    # 饱和度
    )
    self._tune_override = tune
    cloudlog.info(f"[CAMTUNE] 生效参数 sharp={tune[0]:.2f} contrast={tune[1]:.2f} "
                  f"dark_gamma={tune[2]:.2f} saturation={tune[3]:.2f}")

  def _render_egl(self, src_rect: rl.Rectangle, dst_rect: rl.Rectangle) -> None:
    """Render using EGL for direct buffer access"""
    if self.frame is None or self.egl_texture is None:
      return

    idx = self.frame.idx
    egl_image = self.egl_images.get(idx)

    # Create EGL image if needed
    if egl_image is None:
      egl_image = create_egl_image(self.frame.width, self.frame.height, self.frame.stride, self.frame.fd, self.frame.uv_offset)
      if egl_image:
        self.egl_images[idx] = egl_image
      else:
        return

    # Update texture dimensions to match current frame
    self.egl_texture.width = self.frame.width
    self.egl_texture.height = self.frame.height

    # Bind the EGL image to our texture
    bind_egl_image_to_texture(self.egl_texture.id, egl_image)

    # Render with shader
    rl.begin_shader_mode(self.shader)
    rl.draw_texture_pro(self.egl_texture, src_rect, dst_rect, rl.Vector2(0, 0), 0.0, rl.WHITE)
    rl.end_shader_mode()

  def _render_textures(self, src_rect: rl.Rectangle, dst_rect: rl.Rectangle) -> None:
    """Render using texture copies"""
    if not self.texture_y or not self.texture_uv or self.frame is None:
      return

    # Update textures with new frame data
    if self._texture_needs_update:
      y_data = self.frame.data[: self.frame.uv_offset]
      uv_data = self.frame.data[self.frame.uv_offset:]

      rl.update_texture(self.texture_y, rl.ffi.cast("void *", rl.ffi.from_buffer(y_data)))
      rl.update_texture(self.texture_uv, rl.ffi.cast("void *", rl.ffi.from_buffer(uv_data)))
      self._texture_needs_update = False

    # Render with shader
    rl.begin_shader_mode(self.shader)
    rl.set_shader_value_texture(self.shader, self._texture1_loc, self.texture_uv)
    rl.draw_texture_pro(self.texture_y, src_rect, dst_rect, rl.Vector2(0, 0), 0.0, rl.WHITE)
    rl.end_shader_mode()

  def _ensure_connection(self) -> bool:
    if not self.client.is_connected():
      self.frame = None
      self.available_streams.clear()

      # Throttle connection attempts
      current_time = rl.get_time()
      if current_time - self.last_connection_attempt < CONNECTION_RETRY_INTERVAL:
        return False
      self.last_connection_attempt = current_time

      if not self.client.connect(False) or not self.client.num_buffers:
        return False

      cloudlog.debug(f"Connected to {self._name} stream: {self._stream_type}, buffers: {self.client.num_buffers}")
      self._initialize_textures()
      self.available_streams = self.client.available_streams(self._name, block=False)

    return True

  def _handle_switch(self) -> None:
    """Check if target stream is ready and switch immediately."""
    if not self._target_client or not self._switching:
      return

    # Try to connect target if needed
    if not self._target_client.is_connected():
      if not self._target_client.connect(False) or not self._target_client.num_buffers:
        return

      cloudlog.debug(f"Target stream connected: {self._target_stream_type}")

    # Check if target has frames ready
    target_frame = self._target_client.recv(timeout_ms=0)
    if target_frame:
      self.frame = target_frame  # Update current frame to target frame
      self._complete_switch()

  def _complete_switch(self) -> None:
    """Instantly switch to target stream."""
    cloudlog.debug(f"Switching to {self._target_stream_type}")
    # Clean up current resources
    if self.client:
      del self.client

    # Switch to target
    self.client = self._target_client
    self._stream_type = self._target_stream_type
    self._texture_needs_update = True

    # Reset state
    self._target_client = None
    self._target_stream_type = None
    self._switching = False

    # Initialize textures for new stream
    self._initialize_textures()

  def _initialize_textures(self):
    self._clear_textures()
    if not TICI:
      self.texture_y = rl.load_texture_from_image(rl.Image(None, int(self.client.stride),
        int(self.client.height), 1, rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_GRAYSCALE))
      self.texture_uv = rl.load_texture_from_image(rl.Image(None, int(self.client.stride // 2),
        int(self.client.height // 2), 1, rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_GRAY_ALPHA))

  def _clear_textures(self):
    if self.texture_y and self.texture_y.id:
      rl.unload_texture(self.texture_y)
      self.texture_y = None

    if self.texture_uv and self.texture_uv.id:
      rl.unload_texture(self.texture_uv)
      self.texture_uv = None

    # Clean up EGL resources
    if TICI:
      for data in self.egl_images.values():
        destroy_egl_image(data)
      self.egl_images = {}


if __name__ == "__main__":
  gui_app.init_window("camera view")
  road = CameraView("camerad", VisionStreamType.VISION_STREAM_ROAD)
  for _ in gui_app.render():
    road.render(rl.Rectangle(0, 0, gui_app.width, gui_app.height))
