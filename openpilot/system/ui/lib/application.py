import atexit
import cffi
import ctypes
import math
import os
import queue
import re
import time
import signal
import sys
import struct
import pyray as rl
import threading
import platform
import subprocess
from contextlib import contextmanager
from collections.abc import Callable, Iterable
from collections import deque
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import NamedTuple, Optional
from importlib.resources import as_file
from openpilot.common.basedir import BASEDIR
from openpilot.common.swaglog import cloudlog


from openpilot.system.hardware import HARDWARE, PC
from openpilot.system.ui.lib.multilang import multilang
from openpilot.common.realtime import Ratekeeper
import datetime

#_DEFAULT_FPS = int(os.getenv("FPS", {'tizi': 20}.get(HARDWARE.get_device_type(), 60)))
_DEFAULT_FPS = 20 
FPS_LOG_INTERVAL = 5  # Seconds between logging FPS drops
FPS_DROP_THRESHOLD = 0.9  # FPS drop threshold for triggering a warning
FPS_CRITICAL_THRESHOLD = 0.5  # Critical threshold for triggering strict actions
MOUSE_THREAD_RATE = 140  # touch controller runs at 140Hz
MAX_TOUCH_SLOTS = 2
TOUCH_HISTORY_TIMEOUT = 3.0  # Seconds before touch points fade out

TOUCH_EVENT_DEVICE = "/dev/input/by-path/platform-894000.i2c-event"
EVENT_FORMAT = "llHHi"
EVENT_SIZE = struct.calcsize(EVENT_FORMAT)
EV_SYN, EV_KEY, EV_ABS = 0x00, 0x01, 0x03
SYN_REPORT = 0x00
BTN_TOUCH = 0x14a
ABS_MT_SLOT = 0x2f
ABS_MT_TRACKING_ID = 0x39

BIG_UI = os.getenv("BIG", "0") == "1"
ENABLE_VSYNC = os.getenv("ENABLE_VSYNC", "0") == "1"
SHOW_FPS = os.getenv("SHOW_FPS") == "1"
SHOW_TOUCHES = os.getenv("SHOW_TOUCHES") == "1"
STRICT_MODE = os.getenv("STRICT_MODE") == "1"
SCALE = float(os.getenv("SCALE", "1.0"))
GRID_SIZE = int(os.getenv("GRID", "0"))
PROFILE_RENDER = int(os.getenv("PROFILE_RENDER", "0"))
PROFILE_STATS = int(os.getenv("PROFILE_STATS", "100"))  # Number of functions to show in profile output
RECORD = os.getenv("RECORD") == "1"
RECORD_OUTPUT = str(Path(os.getenv("RECORD_OUTPUT", "output")).with_suffix(".mp4"))
RECORD_QUALITY = int(os.getenv("RECORD_QUALITY", "23"))  # Dynamic bitrate quality level (CRF); 0 is lossless (bigger size), max is 51, default is 23 for x264
RECORD_BITRATE = os.getenv("RECORD_BITRATE", "")  # Target bitrate e.g. "2000k" (overrides RECORD_QUALITY when set)
RECORD_SPEED = int(os.getenv("RECORD_SPEED", "1"))  # Speed multiplier
OFFSCREEN = os.getenv("OFFSCREEN") == "1"  # Disable FPS limiting for fast offline rendering

class _PBOReadback:
  """GPU 异步回读（双 PBO）：把「发起回读」和「取回像素」拆到相邻两帧。

  录屏要把 UI 渲染纹理缩放到 960x540 再读回 CPU 喂编码器。直接调
  load_image_from_texture 会在 UI 线程上同步等 GPU 把整帧 HUD 画完
  （实测 960x540 每帧 +17ms、1280x720 +32.5ms），帧时间忽长忽短，看着就是卡。

  绑定 GL_PIXEL_PACK_BUFFER 后 glReadPixels 立刻返回（DMA 在后台搬），
  下一帧 map 时才取数据，同步等待被摊进一个完整帧周期。
  代价：录制内容比画面晚一帧（约 0.1 秒），肉眼不可见。
  """

  _PACK_BUFFER = 0x88EB    # GL_PIXEL_PACK_BUFFER
  _STREAM_READ = 0x88E1    # GL_STREAM_READ
  _MAP_READ = 0x0001       # GL_MAP_READ_BIT
  _RGBA = 0x1908
  _UNSIGNED_BYTE = 0x1401
  _SLOTS = 3  # 三格轮转：留 2 次采集的余量，取回时像素必定已搬完

  def __init__(self, width: int, height: int):
    self.ok = False
    self.width, self.height = int(width), int(height)
    self.size = self.width * self.height * 4
    self._gl = None
    self._ids = []
    self._idx = 0
    self._filled = 0
    self._checked = False
    try:
      for name in ("libGLESv2.so.2", "libGLESv2.so"):
        try:
          self._gl = ctypes.CDLL(name)
          break
        except OSError:
          continue
      if self._gl is None:
        return
      g = self._gl
      g.glGenBuffers.argtypes = [ctypes.c_int32, ctypes.POINTER(ctypes.c_uint32)]
      g.glBindBuffer.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
      g.glBufferData.argtypes = [ctypes.c_uint32, ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint32]
      g.glReadPixels.argtypes = [ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32,
                                 ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
      g.glGetError.restype = ctypes.c_uint32
      g.glMapBufferRange.restype = ctypes.c_void_p
      g.glMapBufferRange.argtypes = [ctypes.c_uint32, ctypes.c_ssize_t, ctypes.c_ssize_t, ctypes.c_uint32]
      g.glUnmapBuffer.argtypes = [ctypes.c_uint32]
      g.glDeleteBuffers.argtypes = [ctypes.c_int32, ctypes.POINTER(ctypes.c_uint32)]
      ids = (ctypes.c_uint32 * self._SLOTS)()
      g.glGenBuffers(self._SLOTS, ids)
      if not all(ids[i] for i in range(self._SLOTS)):
        return
      self._ids = [int(ids[i]) for i in range(self._SLOTS)]
      for bid in self._ids:
        g.glBindBuffer(self._PACK_BUFFER, bid)
        g.glBufferData(self._PACK_BUFFER, self.size, None, self._STREAM_READ)
      g.glBindBuffer(self._PACK_BUFFER, 0)
      # 清掉此前累积的 GL 错误，避免首帧误判
      g.glGetError()
      self.ok = True
    except Exception:
      self.close()

  def grab(self, fbo_id: int):
    """把当前 FBO 像素投进 PBO（立即返回），同时返回 2 次采集之前那份已就绪的图像。

    为什么留 2 次采集的余量而不是 1 次：GPU 偶尔被 HUD 绘制拖住时，
    map 最长要等 36ms（实测），只隔一帧取回的话这段时间仍会顶在 UI 线程上。
    隔两次采集（每 2 个渲染帧抓一次 ⇒ 约 0.4 秒）后像素早已搬完，map 基本不阻塞。
    代价是录制内容晚约 0.4 秒，看不出来。
    """
    if not self.ok:
      return None
    g = self._gl
    out = None
    try:
      # 先取最旧那一格（已投递 2 次采集，DMA 必定完成）
      if self._filled >= self._SLOTS - 1:
        prev = self._ids[(self._idx + 1) % self._SLOTS]
        g.glBindBuffer(self._PACK_BUFFER, prev)
        ptr = g.glMapBufferRange(self._PACK_BUFFER, 0, self.size, self._MAP_READ)
        if ptr:
          out = ctypes.string_at(ptr, self.size)
          g.glUnmapBuffer(self._PACK_BUFFER)
        g.glBindBuffer(self._PACK_BUFFER, 0)
      cur = self._ids[self._idx]
      g.glBindBuffer(self._PACK_BUFFER, cur)
      rl.rl_enable_framebuffer(int(fbo_id))
      g.glReadPixels(0, 0, self.width, self.height, self._RGBA, self._UNSIGNED_BYTE, None)
      rl.rl_disable_framebuffer()
      g.glBindBuffer(self._PACK_BUFFER, 0)
      # 首帧自检：GL 报错说明这条路在当前驱动上不可用，直接自毁让调用方降级，
      # 免得出黑屏视频还不报错。
      if not self._checked:
        self._checked = True
        err = int(g.glGetError())
        if err:
          print("[REC] PBO 首帧 GL 错误 0x%x，降级同步回读" % err, file=sys.stderr, flush=True)
          self.close()
          return None
      self._idx = (self._idx + 1) % self._SLOTS
      self._filled += 1
    except Exception:
      try:
        g.glBindBuffer(self._PACK_BUFFER, 0)
      except Exception:
        pass
      self.close()
      return None
    return out

  def close(self) -> None:
    self.ok = False
    ids = getattr(self, "_ids", None)
    if ids and getattr(self, "_gl", None) is not None:
      try:
        arr = (ctypes.c_uint32 * len(ids))(*[ctypes.c_uint32(i) for i in ids])
        self._gl.glDeleteBuffers(len(ids), arr)
      except Exception:
        pass
    self._ids = []
    self._gl = None


GL_VERSION = """
#version 300 es
precision highp float;
"""
if platform.system() == "Darwin":
  GL_VERSION = """
    #version 330 core
  """

BURN_IN_MODE = "BURN_IN" in os.environ
BURN_IN_VERTEX_SHADER = GL_VERSION + """
in vec3 vertexPosition;
in vec2 vertexTexCoord;
uniform mat4 mvp;
out vec2 fragTexCoord;
void main() {
  fragTexCoord = vertexTexCoord;
  gl_Position = mvp * vec4(vertexPosition, 1.0);
}
"""
BURN_IN_FRAGMENT_SHADER = GL_VERSION + """
in vec2 fragTexCoord;
uniform sampler2D texture0;
out vec4 fragColor;
void main() {
  vec4 sampled = texture(texture0, fragTexCoord);
  float intensity = sampled.b;
  // Map blue intensity to green -> yellow -> red to highlight burn-in risk.
  vec3 start = vec3(0.0, 1.0, 0.0);
  vec3 middle = vec3(1.0, 1.0, 0.0);
  vec3 end = vec3(1.0, 0.0, 0.0);
  vec3 gradient = mix(start, middle, clamp(intensity * 2.0, 0.0, 1.0));
  gradient = mix(gradient, end, clamp((intensity - 0.5) * 2.0, 0.0, 1.0));
  fragColor = vec4(gradient, sampled.a);
}
"""

DEFAULT_TEXT_SIZE = 60
DEFAULT_TEXT_COLOR = rl.Color(255, 255, 255, int(255 * 0.9))

# Qt draws fonts accounting for ascent/descent differently, so compensate to match old styles
# The real scales for the fonts below range from 1.212 to 1.266
FONT_SCALE = 1.242 if BIG_UI else 1.16

ASSETS_DIR = Path(BASEDIR) / "openpilot" / "selfdrive" / "assets"
FONT_DIR = ASSETS_DIR.joinpath("fonts")
FONT_SOURCE_EXTS = (".ttf", ".otf")


class FontWeight(StrEnum):
  NORMAL = "Inter-Regular.fnt" if BIG_UI else "Inter-Medium.fnt"
  MEDIUM = "Inter-Medium.fnt"
  BOLD = "Inter-Bold.fnt"
  SEMI_BOLD = "Inter-SemiBold.fnt"
  PRETENDARD = "Pretendard-SemiBold.fnt"
  UNIFONT = "unifont.fnt"

  # Small UI fonts
  DISPLAY_REGULAR = "Inter-Regular.fnt"
  ROMAN = "Inter-Regular.fnt"
  #DISPLAY = "Inter-Bold.fnt"
  DISPLAY = "KaiGenGothicKR-Bold.fnt"


class TextAlignment(IntEnum):
  LEFT = 0
  CENTER = 1
  RIGHT = 2


class TextAlignmentVertical(IntEnum):
  TOP = 0
  MIDDLE = 1
  BOTTOM = 2


_KOREAN_TEXT_RE = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7a3]")


def font_fallback(font: rl.Font, text: str | bytes | None = None) -> rl.Font:
  """Keep locale fallback and also render Korean text in other locales."""
  if not gui_app.has_font(FontWeight.DISPLAY):
    return font
  if multilang.requires_unifont():
    return gui_app.font(FontWeight.DISPLAY)
  if isinstance(text, bytes):
    text = text.decode("utf-8", errors="replace")
  # Non-ASCII punctuation, Latin accents and emoji do not require a font change.
  if isinstance(text, str) and _KOREAN_TEXT_RE.search(text):
    return gui_app.font(FontWeight.DISPLAY)
  return font


# ---- CJK 补字字体 ------------------------------------------------------------
# 预生成的 .fnt 图集只含"翻译文件里出现过的字"（assets/fonts/process.py 按 .po
# 收集，中文只有 441 个汉字），App 下发的任意路名（梅、隧、溪、岚…）在图集里没有
# 字形，raylib 会画成 ?。这里在运行时按需从源字体补建一个"只含当前这批字"的字体，
# 绘制和测宽共用，保证任意中文都能显示、且排版一致。
# 源字体与 FontWeight.DISPLAY 同族，覆盖 CJK 基本区 20943 字。
_CJK_SOURCE_FONT = "KaiGenGothicKR-Bold.ttf"
_CJK_FONT_SIZE = 48          # 与 DISPLAY 图集一致（.fnt 里 size=-48），缩放行为才一致
_cjk_extra: dict = {"chars": set(), "font": None, "seeded": False}
_font_cmap_cache: dict = {}   # id(font) -> (font, cmap)，同时持有 font 引用防止 id 复用


def _font_cmap(font: rl.Font) -> set[int]:
  """某个字体实际含有的码点集合（每个字体只算一次）。"""
  key = id(font)
  entry = _font_cmap_cache.get(key)
  if entry is not None:
    return entry[1]
  try:
    cmap = {int(font.glyphs[i].value) for i in range(font.glyphCount)}
  except Exception:
    cmap = set()
  _font_cmap_cache[key] = (font, cmap)
  return cmap


def _cjk_seed_codepoints(max_high: int = 0xD8) -> set[int]:
  """GB2312 一级常用字（3755 个，0xD8 起是二级生僻字）。

  重建代价实测约 1 秒（图集要重排 3800+ 字形），所以一次就把常用字装满，
  不要为新增一两个字反复重建 —— 那会表现为画面每隔一会儿卡一下。
  全集 6763 字要 4096² 以上的图集，本机没验证过是否装得下，暂不默认使用。
  """
  seed = set()
  for high in range(0xB0, max_high):
    for low in range(0xA1, 0xFF):
      try:
        seed.add(ord(bytes((high, low)).decode("gb2312")))
      except UnicodeDecodeError:
        continue
  return seed


def _cjk_font_with(codepoints: set[int]) -> Optional[rl.Font]:
  """补字字体：ASCII + 常用汉字；真遇到生僻字才扩表重建。"""
  if not codepoints:
    return _cjk_extra["font"]
  if codepoints.issubset(_cjk_extra["chars"]):
    return _cjk_extra["font"]

  _cjk_extra["chars"].update(codepoints)
  if not _cjk_extra["seeded"]:
    _cjk_extra["chars"].update(_cjk_seed_codepoints())
    _cjk_extra["seeded"] = True

  # 先按常用字建大图集，装不下（显存/图集上限）再退回只含当前这批字的小图集。
  # raylib 装不下时不会抛异常，只给一个空纹理，所以每一档都要检查 texture.id。
  for attempt in (_cjk_extra["chars"], codepoints):
    chars = sorted(set(range(32, 127)) | attempt)
    started = time.monotonic()
    try:
      buf = rl.ffi.new("int[]", chars)
      font = rl.load_font_ex((FONT_DIR / _CJK_SOURCE_FONT).as_posix(), _CJK_FONT_SIZE,
                             rl.ffi.cast("int *", buf), len(chars))
    except Exception:
      cloudlog.exception("failed to build CJK fallback font")
      return None
    if int(font.texture.id) > 0:
      rl.gen_texture_mipmaps(font.texture)
      rl.set_texture_filter(font.texture, rl.TextureFilter.TEXTURE_FILTER_TRILINEAR)
      old = _cjk_extra["font"]
      _cjk_extra["font"] = font
      # 重建会释放旧图集，而 native 渲染器按字体地址缓存字形：地址被复用后会画出
      # 旧字形（表现为中文先正常、过一会儿又变成 ?），所以重建后必须清一次缓存。
      _font_cmap_cache.clear()
      try:
        from openpilot.system.ui.lib import native_text
        native_text.clear()
      except Exception:
        pass
      if old is not None:
        try:
          rl.unload_font(old)
        except Exception:
          pass
      cloudlog.info(f"CJK fallback built: chars={len(chars)} glyphs={int(font.glyphCount)} "
                    f"ms={(time.monotonic() - started) * 1000:.0f}")
      return font
    # 图集没上传成功时 raylib 仍返回 Font 结构，拿它画字只会得到空白/乱码。
    cloudlog.error(f"CJK fallback atlas failed: chars={len(chars)} font={_CJK_SOURCE_FONT}")
  # 全集装不下：记住这次失败，之后只用小集合，避免每帧都重试大图集。
  _cjk_extra["seeded"] = False
  return None


def font_with_glyphs(font: rl.Font, text) -> rl.Font:
  """字体里缺字时换成补字字体；不缺就原样返回（绝大多数调用走这条）。

  只被 rl.draw_text_ex / rl.measure_text_ex 的补丁调用时还不够：走 native 快速路径的
  绘制不经过这两个函数，所以那些调用方（如 draw_text_ui_style）必须自己先过一次。
  """
  if isinstance(text, bytes):
    try:
      text = text.decode("utf-8", errors="replace")
    except Exception:
      return font
  if not isinstance(text, str) or text.isascii():
    return font
  cmap = _font_cmap(font)
  codepoints = {ord(c) for c in text if ord(c) > 0x7F}
  if codepoints <= cmap:
    return font
  # 补字字体要能画"整串"，所以并入 text 的全部码点，而不是只并入缺的那几个 ——
  # 否则"梅汕高速"这种一部分字在基础字体里的串，剩下的字会变成 ?。
  return _cjk_font_with(codepoints) or font


class MousePos(NamedTuple):
  x: float
  y: float


class MousePosWithTime(NamedTuple):
  x: float
  y: float
  t: float


class MouseEvent(NamedTuple):
  pos: MousePos
  slot: int
  left_pressed: bool
  left_released: bool
  left_down: bool
  t: float


class MouseState:
  def __init__(self, scale: float = 1.0):
    self._scale = scale
    self._events: deque[MouseEvent] = deque(maxlen=MOUSE_THREAD_RATE)  # bound event list
    self._prev_mouse_event: list[MouseEvent | None] = [None] * MAX_TOUCH_SLOTS

    self._slot_active: list[bool] = [False] * MAX_TOUCH_SLOTS
    self._cur_slot = 0
    self._saw_mt = False

    self._rk = Ratekeeper(MOUSE_THREAD_RATE, print_delay_threshold=None)
    self._lock = threading.Lock()
    self._exit_event = threading.Event()
    self._thread = None

  def get_events(self) -> list[MouseEvent]:
    with self._lock:
      events = list(self._events)
      self._events.clear()
    return events

  def start(self):
    self._exit_event.clear()
    if self._thread is None or not self._thread.is_alive():
      self._thread = threading.Thread(target=self._run_thread, daemon=True)
      self._thread.start()

  def stop(self):
    self._exit_event.set()
    if self._thread is not None and self._thread.is_alive():
      self._thread.join()

  def _run_thread(self):
    touch_fd = self._open_touch_device()
    try:
      while not self._exit_event.is_set():
        rl.poll_input_events()
        if touch_fd is not None:
          self._read_touch_events(touch_fd)
        else:
          self._handle_mouse_event()
        self._rk.keep_time()
    finally:
      if touch_fd is not None:
        os.close(touch_fd)

  def _open_touch_device(self) -> int | None:
    if PC:
      return None
    try:
      return os.open(TOUCH_EVENT_DEVICE, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as e:
      cloudlog.warning(f"mouse: using raylib touch, can't open {TOUCH_EVENT_DEVICE}: {e}")
      return None

  def _read_touch_events(self, fd: int) -> None:
    try:
      data = os.read(fd, EVENT_SIZE * 64)
    except (BlockingIOError, OSError):
      return

    for off in range(0, len(data) - EVENT_SIZE + 1, EVENT_SIZE):
      _sec, _usec, etype, code, value = struct.unpack(EVENT_FORMAT, data[off:off + EVENT_SIZE])
      if etype == EV_ABS:
        if code == ABS_MT_SLOT:
          self._cur_slot = value
        elif code == ABS_MT_TRACKING_ID:
          self._saw_mt = True
          if 0 <= self._cur_slot < MAX_TOUCH_SLOTS:
            self._slot_active[self._cur_slot] = value != -1
      elif etype == EV_KEY and code == BTN_TOUCH and not self._saw_mt:
        self._slot_active[0] = value != 0
      elif etype == EV_SYN and code == SYN_REPORT:
        for slot in range(MAX_TOUCH_SLOTS):
          self._append_event(slot, self._slot_active[slot])

  def _handle_mouse_event(self):
    for slot in range(MAX_TOUCH_SLOTS):
      self._append_event(slot, rl.is_mouse_button_down(slot))

  def _append_event(self, slot: int, down: bool) -> None:
    prev = self._prev_mouse_event[slot]
    prev_down = prev.left_down if prev is not None else False
    pressed = down and not prev_down
    released = prev_down and not down

    if down:
      mouse_pos = rl.get_touch_position(slot)
      x = mouse_pos.x / self._scale if self._scale != 1.0 else mouse_pos.x
      y = mouse_pos.y / self._scale if self._scale != 1.0 else mouse_pos.y
      pos = MousePos(x, y)
    else:
      pos = prev.pos if prev is not None else MousePos(0.0, 0.0)

    ev = MouseEvent(pos, slot, pressed, released, down, time.monotonic())

    if prev is None or ev[:-1] != prev[:-1]:
      with self._lock:
        self._events.append(ev)
      self._prev_mouse_event[slot] = ev


def _make_framebuffer_reader():
  if PC:
    return rl.rl_get_active_framebuffer

  # The ES2 raylib build stubs rlGetActiveFramebuffer to zero. Allocate once;
  # the real ES2 binding query then needs no per-frame allocation or API lookup.
  ffi = cffi.FFI()
  ffi.cdef('void glGetIntegerv(unsigned int pname, int *data);')
  gles = ffi.dlopen('libGLESv2.so')
  binding = ffi.new('int *')

  def read_framebuffer():
    gles.glGetIntegerv(0x8CA6, binding)  # GL_FRAMEBUFFER_BINDING (ES2)
    return binding[0]

  return read_framebuffer


class GuiApplication:
  def __init__(self, width: int | None = None, height: int | None = None):
    # Capture the actual target after BeginDrawing: PLATFORM_COMMA binds its
    # internal rotated_fb even when screen recording is disabled.
    self.render_framebuffer = 0
    self._read_framebuffer = rl.rl_get_active_framebuffer
    self._set_log_callback()

    self._fonts: dict[FontWeight, rl.Font] = {}
    self._width = width if width is not None else GuiApplication._default_width()
    self._height = height if height is not None else GuiApplication._default_height()

    if PC and os.getenv("SCALE") is None:
      self._scale = self._calculate_auto_scale()
    else:
      self._scale = SCALE

    # Scale, then ensure dimensions are even
    self._scaled_width = int(self._width * self._scale)
    self._scaled_height = int(self._height * self._scale)
    self._scaled_width += self._scaled_width % 2
    self._scaled_height += self._scaled_height % 2

    self._render_texture: rl.RenderTexture | None = None
    self._burn_in_shader: rl.Shader | None = None
    self._ffmpeg_proc: subprocess.Popen | None = None
    self._ffmpeg_queue: queue.Queue | None = None
    self._ffmpeg_thread: threading.Thread | None = None
    self._ffmpeg_stop_event: threading.Event | None = None
    self._textures: dict[str, rl.Texture] = {}
    self._target_fps: int = _DEFAULT_FPS
    self._last_fps_log_time: float = time.monotonic()
    self._frame = 0
    self._window_close_requested = False
    self._nav_stack: list[object] = []
    self._nav_stack_ticks: list[Callable[[], None]] = []
    self._nav_stack_widgets_to_render = 1 if self.big_ui() else 2

    self._mouse = MouseState(self._scale)
    self._mouse_events: list[MouseEvent] = []
    self._last_mouse_event: MouseEvent = MouseEvent(MousePos(0, 0), 0, False, False, False, 0.0)

    self._should_render = True

    # Debug variables
    self._mouse_history: deque[MousePosWithTime] = deque(maxlen=MOUSE_THREAD_RATE)
    self._show_touches = SHOW_TOUCHES
    self._show_fps = SHOW_FPS
    self._grid_size = GRID_SIZE
    self._profile_render_frames = PROFILE_RENDER
    self._render_profiler = None
    self._render_profile_start_time = None

    self._record_enabled = False
    self._record_dir = Path("/data/media/0/videos")
    # PBO 异步回读器（None=尚未创建；_record_rb_broken=True 表示该机不可用，永久走同步路径）
    self._record_rb = None
    self._record_rb_broken = False
    self._rec_diag = deque(maxlen=4000)  # 录制期 (t, fps, 抓帧耗时) 采样
    self._rec_after = deque(maxlen=4000)  # 抓帧结束 -> end_drawing 结束耗时（含 blit+swap）
    self._t_after = None
    self._record_max_sec = 60
    self._record_t0 = 0.0
    self._record_every_n = 3
    self._record_frame_idx = 0
    # 硬件 H264 录屏（高通 Venus V4L2 编码器）：软件编码 2160x1080 实测吃 182% CPU，
    # 会把 UI 主线程压死；硬件编码每帧仅 ~1.7ms。硬件不可用时自动退回软件编码。
    self._hw_recorder = None
    self._record_tex = None
    # 启动录屏后跳过前面若干帧不做回读（让 UI 先稳下来，见 _start_hw_recording）
    self._record_warmup_frames = 0
    self._record_width = 1280
    self._record_height = 720

  def _new_record_path(self) -> Path:
    self._record_dir.mkdir(parents=True, exist_ok=True)
    name = datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + ".mp4"
    return self._record_dir / name

  def start_recording(self):
    if self._record_enabled:
      return

    self._ensure_render_texture_for_recording()
    if not self._render_texture:
      return

    # 优先硬件编码（高通 Venus）；不可用时自动落到软件编码路径
    if self._start_hw_recording():
      return

    out_path = self._new_record_path()
    self._init_ffmpeg(out_path)

    self._record_enabled = True
    self._record_t0 = time.monotonic()
    print(f"[REC] start -> {out_path}")

  def _start_hw_recording(self) -> bool:
    """启动硬件 H264 录屏：GPU 端缩放 -> 回读 -> Venus 硬编 -> 纯 Python mp4 封装。

    相比软件编码（libx264 编码 2160x1080 实测 182% CPU）硬件编码每帧仅 ~1.7ms，
    且回读前在 GPU 上缩放到 1440x720，回读数据量降 60%，UI 不再被拖死。
    """
    try:
      from openpilot.system.ui.lib.hw_recorder import VenusH264Recorder
    except Exception as e:
      print(f"[REC] hardware recorder import failed: {type(e).__name__} {e}")
      return False
    rec_w, rec_h = 960, 540
    # 调参开关：/tmp/rec_res 写 "640x360" 之类可临时改录制分辨率（改完录音即生效）
    try:
      _rc = open("/tmp/rec_res").read().strip()
      if "x" in _rc:
        _pw, _ph = _rc.split("x")[:2]
        rec_w, rec_h = int(_pw), int(_ph)
    except Exception:
      pass
    if self._scaled_width and self._scaled_width < rec_w:
      rec_w, rec_h = self._scaled_width, self._scaled_height
    try:
      out_path = self._new_record_path()
      rec = VenusH264Recorder(str(out_path), rec_w, rec_h, self._target_fps or _DEFAULT_FPS)
      # 每 2 个渲染帧抓一帧（20fps UI -> 10fps 真实画面）。
      # GPU->CPU 同步回读的实测成本与分辨率成正比（1280x720 约 +32.5ms/帧，
      # 960x540 约 +17ms/帧），隔帧抓能把每帧额外开销压到 ~+7ms。
      # 注意：recorder 内部会按 capture_every 自动修正 mp4 的时间戳步长，
      # 所以录制出来的视频是正常速度，不会快进（原版靠 ffmpeg -r 做这个补偿，
      # 硬件路径没有 ffmpeg，必须由 recorder 自己算）。
      self._record_every_n = 2
      # 调参开关：/tmp/rec_every 写 1~6 可临时改抽帧间隔
      try:
        _en = int(open("/tmp/rec_every").read().strip())
        if 1 <= _en <= 6:
          self._record_every_n = _en
      except Exception:
        pass
      rec.set_capture_rate(self._record_every_n)
      if not rec.start():
        return False
    except Exception as e:
      print(f"[REC] hardware recorder start failed: {type(e).__name__} {e}")
      return False
    self._hw_recorder = rec
    self._record_width, self._record_height = rec_w, rec_h
    self._record_enabled = True
    self._record_t0 = time.monotonic()
    # 刚点下按钮的那一两秒最难受：此时 GPU 刚画完一整帧 HUD，紧接着的回读
    # 会把管线彻底堵住（实测 FPS 一度掉到 6）。先跳过前面若干帧不做回读，
    # 让 UI 先把渲染节奏稳下来，之后再开始采集。
    # 行驶时 UI 只有 7~10fps，跳 30 帧等于开头 3~4 秒录不进去；
    # 12 帧（约 1.5 秒）足够让切 FBO 后的渲染节奏稳下来。
    self._record_warmup_frames = 12
    print(f"[REC] start (hardware {rec_w}x{rec_h}, every {self._record_every_n}) -> {out_path}")
    return True

  def _write_rec_diag(self, rec) -> None:
    """录制收尾时把帧率/回读耗时写进 /tmp/recdiag.log，便于事后判断卡顿是否消除。"""
    try:
      samples = list(self._rec_diag)
      self._rec_diag.clear()
      if not samples:
        return
      caps = [c * 1000.0 for _, _, c in samples if c > 0]
      fpss = [f for _, f, _ in samples if f > 0]
      drops = [1 for f in fpss if f < 15]
      lines = ["=== %s ===" % datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")]
      lines.append("抓帧样本 %d ｜ UI fps min/avg/max = %.0f/%.1f/%.0f ｜ 低于15fps %d 次" % (
        len(caps),
        min(fpss) if fpss else 0,
        (sum(fpss) / len(fpss)) if fpss else 0,
        max(fpss) if fpss else 0,
        len(drops)))
      if caps:
        caps_sorted = sorted(caps)
        lines.append("回读耗时 ms min/avg/p95/max = %.1f/%.1f/%.1f/%.1f" % (
          caps_sorted[0], sum(caps) / len(caps),
          caps_sorted[int(len(caps_sorted) * 0.95)] if len(caps_sorted) > 1 else caps_sorted[0],
          caps_sorted[-1]))
      after = [a * 1000.0 for a in self._rec_after]
      self._rec_after.clear()
      if after:
        after_sorted = sorted(after)
        lines.append("抓帧后到帧末 ms min/avg/p95/max = %.1f/%.1f/%.1f/%.1f" % (
          after_sorted[0], sum(after) / len(after),
          after_sorted[int(len(after_sorted) * 0.95)] if len(after_sorted) > 1 else after_sorted[0],
          after_sorted[-1]))
      try:
        _n = max(1, rec.encoded)
        lines.append("编码分段 ms/帧 np=%.1f 拷贝=%.1f 编码=%.1f 封装=%.1f ｜ 队列峰值=%d" % (
          rec.prof["np"] / _n * 1000.0, rec.prof["copy"] / _n * 1000.0,
          rec.prof["enc"] / _n * 1000.0, rec.prof["mp4"] / _n * 1000.0, rec.qmax))
        lines.append("编码 %d 帧 ｜ 丢弃 %d 帧 ｜ 回读方式 %s" % (
          rec.encoded, rec.dropped, "PBO 异步" if rec is not None and not self._record_rb_broken else "同步"))
      except Exception:
        pass
      with open("/tmp/recdiag.log", "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    except Exception as e:
      print(f"[REC] diag failed: {type(e).__name__} {e}", file=sys.stderr, flush=True)

  def _capture_record_frame(self, src_tex) -> bytes:
    """把 UI 渲染纹理缩放到录制分辨率并回读成 RGBA 字节（GPU 端缩放，回读量最小）

    方向说明：OpenGL 的纹理坐标原点在左下，而 raylib 的 draw_texture_pro 用
    负高度 src_rect 画进屏幕时会自动做一次垂直翻转（原版录屏就是靠这个 + ffmpeg
    的 vflip 两次翻转抵消）。这里我们要把纹理缩放到离屏录制纹理再回读，
    负高度会把画面上下颠倒（实测：左上角红色方块会跑到左下角）。
    所以这里用正高度，编码出来的画面方向与屏幕一致。
    """
    tw, th = self._record_width, self._record_height
    if self._record_tex is None:
      self._record_tex = rl.load_render_texture(tw, th)
      rl.set_texture_filter(self._record_tex.texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
    rl.begin_texture_mode(self._record_tex)
    rl.clear_background(rl.BLACK)
    src_rect = rl.Rectangle(0, 0, float(self._scaled_width), float(self._scaled_height))
    dst_rect = rl.Rectangle(0, 0, float(tw), float(th))
    rl.draw_texture_pro(src_tex.texture, src_rect, dst_rect, rl.Vector2(0, 0), 0.0, rl.WHITE)
    rl.end_texture_mode()

    # 首选异步：本帧发起回读、取上一帧结果，UI 线程不再等 GPU 画完。
    if self._record_rb is None and not self._record_rb_broken:
      self._record_rb = _PBOReadback(tw, th)
      if not self._record_rb.ok:
        print("[REC] PBO 不可用，回退同步回读", file=sys.stderr, flush=True)
        self._record_rb = None
        self._record_rb_broken = True
      else:
        print("[REC] 已启用 PBO 异步回读 %dx%d" % (tw, th), file=sys.stderr, flush=True)

    if self._record_rb is not None:
      frame = self._record_rb.grab(self._record_tex.id)
      if self._record_rb.ok:
        return frame
      # 运行中失败：永久降级，避免每帧反复报错
      self._record_rb = None
      self._record_rb_broken = True
      print("[REC] PBO 回读失败，改用同步回读", file=sys.stderr, flush=True)

    # 回退：同步回读（PBO 不可用时的旧行为）
    image = rl.load_image_from_texture(self._record_tex.texture)
    size = image.width * image.height * 4
    # bytearray 可写，便于后续零拷贝喂给 swscale（PyAV 的 from_numpy_buffer 要求可写缓冲）
    data = bytearray(rl.ffi.buffer(image.data, size))
    rl.unload_image(image)
    return data

  def stop_recording(self):
    if not self._record_enabled:
      return
    self._record_enabled = False
    if self._record_rb is not None:
      self._record_rb.close()
      self._record_rb = None
    if self._hw_recorder is not None:
      rec, self._hw_recorder = self._hw_recorder, None
      try:
        rec.stop()
      except Exception as e:
        print(f"[REC] hardware recorder stop failed: {type(e).__name__} {e}")
      self._record_every_n = 3
      self._record_warmup_frames = 0
      self._write_rec_diag(rec)
      print("[REC] stop (hardware)")
      return
    self.close_ffmpeg()  # application.py에 이미 있는 close_ffmpeg 그대로 사용
    print("[REC] stop")

  def toggle_recording(self):
    if self._record_enabled:
      self.stop_recording()
    else:
      self.start_recording()

  def is_recording(self) -> bool:
    return self._record_enabled

  def _warmup_screen_recorder(self) -> None:
    """后台线程预热硬件录屏：完整走一遍「打开 Venus -> 关闭」。

    不这么做的话，第一次点录制按钮时要在 UI 线程上等 V4L2 设备初始化
    （实测 open 要 30~150ms），表现为点击后卡一下。预热之后点击路径上
    只剩纯 C 的一次 open（已在后台线程里）。
    """
    def _work() -> None:
      try:
        # 延后 12 秒：开机时 encoderd 也要打开 /dev/video33（Venus 编码器），
        # 预热跟它撞在一起会让 encoderd 反复重试。等 openpilot 全部进程起来再预热。
        import time as _t_delay
        _t_delay.sleep(12)
        import threading as _th
        from openpilot.system.ui.lib.hw_recorder import VenusH264Recorder
        tmp = "/tmp/_warmup_tmp.mp4"
        rec = VenusH264Recorder(tmp, 320, 180, 5)
        rec.set_capture_rate(1)
        if rec.start():
          rec.wait_ready(8.0)
        rec.stop()
        # 等后台收尾把文件写完再删
        for _ in range(40):
          if rec._close_thread is None or not rec._close_thread.is_alive():
            break
          import time as _t
          _t.sleep(0.1)
        try:
          import os as _os
          _os.remove(tmp)
        except OSError:
          pass
      except Exception as e:
        print(f"[REC] warmup failed: {type(e).__name__} {e}")

    _th = __import__("threading")
    _th.Thread(target=_work, name="hw-rec-warmup", daemon=True).start()

  def _ensure_render_texture_for_recording(self):
    if self._render_texture is None:
      self._render_texture = rl.load_render_texture(self._width, self._height)
      rl.set_texture_filter(self._render_texture.texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)

  def _release_unused_render_texture(self):
    # 只在帧边界释放：widget 可能在纹理模式里停止录制。
    # 缩放 / 烧录可视化 / CLI 录制所需的 FBO 必须保留；
    # 正在录屏（_record_enabled）时同样保留 —— 录制结束的下一帧再释放。
    #
    # 诊断开关（2026-11-29）：/tmp/rec_fbo_force 存在时强制走离屏 FBO 路径，
    # 用于在不录制的条件下单独测量「FBO 路径本身」对帧率的影响。仅诊断用。
    _force_fbo = os.path.exists("/tmp/rec_fbo_force")
    if _force_fbo and self._render_texture is None:
      self._ensure_render_texture_for_recording()
    if self._render_texture is not None and not (_force_fbo or self._record_enabled or RECORD or BURN_IN_MODE or self._scale != 1.0):
      rl.unload_render_texture(self._render_texture)
      self._render_texture = None

  def _init_ffmpeg(self, out_path: Path):
    self.close_ffmpeg()

    # 내부 튜닝(원하면 여기만 조절)
    record_quality = 23          # CRF
    record_bitrate = ""          # e.g. "2000k" (원하면 사용)
    record_speed = 1             # 배속(출력 fps = 입력 fps * speed)
    preset = "ultrafast"

    fps = self._target_fps if self._target_fps > 0 else _DEFAULT_FPS
    # Frames reach ffmpeg only every `_record_every_n` render frames, so the
    # declared input rate must match that real capture rate; otherwise the
    # encoded video plays back exactly `_record_every_n` times too fast.
    capture_fps = fps / max(1, self._record_every_n)
    output_fps = fps * record_speed

    ffmpeg_args = [
      "ffmpeg",
      "-v", "warning",
      "-nostats",
      "-f", "rawvideo",
      "-pix_fmt", "rgba",
      "-s", f"{self._width}x{self._height}",
      "-r", f"{capture_fps:g}",
      "-i", "pipe:0",
      "-vf", "vflip,format=yuv420p",
      "-r", str(output_fps),
      "-c:v", "libx264",
      "-preset", preset,
      "-crf", str(record_quality),
    ]

    if record_bitrate:
      ffmpeg_args += ["-b:v", record_bitrate, "-maxrate", record_bitrate, "-bufsize", record_bitrate]

    ffmpeg_args += [
      "-y",
      "-f", "mp4",
      str(out_path),
    ]

    self._ffmpeg_proc = subprocess.Popen(ffmpeg_args, stdin=subprocess.PIPE)
    self._ffmpeg_queue = queue.Queue(maxsize=8) # 60 -> 8, 메모리 사용량 줄이기 위해 버퍼 크기 감소
    self._ffmpeg_stop_event = threading.Event()
    self._ffmpeg_thread = threading.Thread(target=self._ffmpeg_writer_thread, daemon=True)
    self._ffmpeg_thread.start()

  def close_ffmpeg(self):
    if self._ffmpeg_thread is not None:
      self._ffmpeg_stop_event.set()
      try:
        self._ffmpeg_queue.put(None, timeout=1.0)
      except Exception:
        pass
      self._ffmpeg_thread.join(timeout=30)

    if self._ffmpeg_proc is not None:
      try:
        if self._ffmpeg_proc.stdin:
          try:
            self._ffmpeg_proc.stdin.flush()
          except Exception:
            pass
          self._ffmpeg_proc.stdin.close()
        try:
          self._ffmpeg_proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
          self._ffmpeg_proc.terminate()
          self._ffmpeg_proc.wait()
      except Exception:
        try:
          self._ffmpeg_proc.kill()
        except Exception:
          pass

    self._ffmpeg_proc = None
    self._ffmpeg_queue = None
    self._ffmpeg_thread = None
    self._ffmpeg_stop_event = None  

  @property
  def frame(self):
    return self._frame

  def set_show_touches(self, show: bool):
    self._show_touches = show

  def set_show_fps(self, show: bool):
    self._show_fps = show

  @property
  def show_touches(self) -> bool:
    return self._show_touches

  @property
  def target_fps(self):
    return self._target_fps

  def request_close(self):
    self._window_close_requested = True

  def init_window(self, title: str, fps: int = _DEFAULT_FPS, font_weights: Iterable[FontWeight] | None = None):
    with self._startup_profile_context():
      self._closing = False
      def _close(sig, frame):
        self.close()
        sys.exit(0)
      for stop_signal in (signal.SIGINT, signal.SIGTERM, getattr(signal, 'SIGHUP', None)):
        if stop_signal is not None:
          signal.signal(stop_signal, _close)
      atexit.register(self.close)

      flags = rl.ConfigFlags.FLAG_MSAA_4X_HINT
      if ENABLE_VSYNC:
        flags |= rl.ConfigFlags.FLAG_VSYNC_HINT
      rl.set_config_flags(flags)

      rl.init_window(self._scaled_width, self._scaled_height, title)
      self._read_framebuffer = _make_framebuffer_reader()
      # [2026-12-22 禁用] 原为 self._warmup_screen_recorder()（开机后台预热 Venus 录屏）。
      # 设备 dmesg 实证：预热会在开机约 53s 用 320x180@5 打开一个 Venus 编码会话并立刻
      # 关闭（不送帧）；内核等固件响应 2s 超时 → msm_comm_kill_session → abort timed out
      # → SYS_ERROR received for core：整个 Venus 编码核被复位，主 encoderd /
      # carrot_vision_encoderd / 超级投屏 的会话全部变成 bad state 不再出帧，
      # 车机/网页 WebRTC 永久「连接中」。预热只省首次点录制的约 0.6s，代价不成比例。

      # FBO 按需创建（与当前 UI 一致）：不录屏时直画屏幕，只在缩放 / 烧录 /
      # CLI 录制或点了录像按钮（start_recording -> _ensure_render_texture_for_recording）
      # 时才建。常驻 FBO 会让 overlay_cache 拿到的 render_framebuffer 变化，
      # 实测导致整屏上下颠倒，所以这里绝不能改成常驻。
      needs_render_texture = self._scale != 1.0 or BURN_IN_MODE or RECORD
      if self._scale != 1.0:
        rl.set_mouse_scale(1 / self._scale, 1 / self._scale)
      if needs_render_texture:
        self._render_texture = rl.load_render_texture(self._scaled_width, self._scaled_height)
        rl.set_texture_filter(self._render_texture.texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)

      if RECORD:
        output_fps = fps * RECORD_SPEED
        ffmpeg_args = [
          'ffmpeg',
          '-v', 'warning',          # Reduce ffmpeg log spam
          '-nostats',               # Suppress encoding progress
          '-f', 'rawvideo',         # Input format
          '-pix_fmt', 'rgba',       # Input pixel format
          '-s', f'{self._scaled_width}x{self._scaled_height}',  # Input resolution
          '-r', str(fps),           # Input frame rate
          '-i', 'pipe:0',           # Input from stdin
          '-vf', 'vflip,format=yuv420p',  # Flip vertically and convert to yuv420p
          '-r', str(output_fps),    # Output frame rate (for speed multiplier)
          '-c:v', 'libx264',
          '-preset', 'veryfast',
          '-crf', str(RECORD_QUALITY)
        ]
        if RECORD_BITRATE:
          # NOTE: custom bitrate overrides crf setting
          ffmpeg_args += ['-b:v', RECORD_BITRATE, '-maxrate', RECORD_BITRATE, '-bufsize', RECORD_BITRATE]
        ffmpeg_args += [
          '-y',                     # Overwrite existing file
          '-f', 'mp4',              # Output format
          RECORD_OUTPUT,            # Output file path
        ]
        self._ffmpeg_proc = subprocess.Popen(ffmpeg_args, stdin=subprocess.PIPE)
        self._ffmpeg_queue = queue.Queue(maxsize=60)  # Buffer up to 60 frames
        self._ffmpeg_stop_event = threading.Event()
        self._ffmpeg_thread = threading.Thread(target=self._ffmpeg_writer_thread, daemon=True)
        self._ffmpeg_thread.start()

      # OFFSCREEN disables FPS limiting for fast offline rendering (e.g. clips)
      rl.set_target_fps(0 if OFFSCREEN else fps)

      self._target_fps = fps
      self._load_fonts(font_weights)
      self._patch_text_functions()
      self._patch_scissor_mode()
      if BURN_IN_MODE and self._burn_in_shader is None:
        self._burn_in_shader = rl.load_shader_from_memory(BURN_IN_VERTEX_SHADER, BURN_IN_FRAGMENT_SHADER)

      if not PC:
        self._mouse.start()

  @contextmanager
  def _startup_profile_context(self):
    if "PROFILE_STARTUP" not in os.environ:
      yield
      return

    import cProfile
    import io
    import pstats

    profiler = cProfile.Profile()
    start_time = time.monotonic()
    profiler.enable()

    # do the init
    yield

    profiler.disable()
    elapsed_ms = (time.monotonic() - start_time) * 1e3

    stats_stream = io.StringIO()
    pstats.Stats(profiler, stream=stats_stream).sort_stats("cumtime").print_stats(25)
    print("\n=== Startup profile ===")
    print(stats_stream.getvalue().rstrip())

    green = "\033[92m"
    reset = "\033[0m"
    print(f"{green}UI window ready in {elapsed_ms:.1f} ms{reset}")
    sys.exit(0)

  def _ffmpeg_writer_thread(self):
    """Background thread that writes frames to ffmpeg."""
    while True:
      try:
        data = self._ffmpeg_queue.get(timeout=1.0)
        if data is None:  # Sentinel to stop
          break
        self._ffmpeg_proc.stdin.write(data)
      except queue.Empty:
        if self._ffmpeg_stop_event.is_set():
          break
        continue
      except Exception:
        break

  def push_widget(self, widget: object):
    if widget in self._nav_stack:
      cloudlog.warning("Widget already in stack, cannot push again!")
      return

    # disable previous widget to prevent input processing
    if len(self._nav_stack) > 0:
      prev_widget = self._nav_stack[-1]
      # TODO: change these to touch_valid
      prev_widget.set_enabled(False)

    self._nav_stack.append(widget)
    widget.show_event()
    widget.set_enabled(True)

  def pop_widget(self, idx: int | None = None):
    # Pops widget instantly without animation
    if len(self._nav_stack) < 2:
      cloudlog.warning("At least one widget should remain on the stack, ignoring pop!")
      return

    idx_to_pop = len(self._nav_stack) - 1 if idx is None else idx
    if idx_to_pop <= 0 or idx_to_pop >= len(self._nav_stack):
      cloudlog.warning(f"Invalid index {idx_to_pop} to pop, ignoring!")
      return

    # only re-enable previous widget if popping top widget
    if idx_to_pop == len(self._nav_stack) - 1:
      prev_widget = self._nav_stack[idx_to_pop - 1]
      prev_widget.set_enabled(True)

    widget = self._nav_stack.pop(idx_to_pop)
    widget.hide_event()

  def pop_widgets_to(self, widget: object, callback: Callable[[], None] | None = None, instant: bool = False):
    # Pops middle widgets instantly without animation then dismisses top, animated out if NavWidget
    if widget not in self._nav_stack:
      cloudlog.warning("Widget not in stack, cannot pop to it!")
      return

    # Nothing to pop, ensure we still run callback
    top_widget = self._nav_stack[-1]
    if top_widget == widget:
      if callback:
        callback()
      return

    # instantly pop widgets in between, then dismiss top widget for animation
    while len(self._nav_stack) > 1 and self._nav_stack[-2] != widget:
      self.pop_widget(len(self._nav_stack) - 2)

    if not instant:
      top_widget.dismiss(callback)
    else:
      self.pop_widget()

  def get_active_widget(self):
    if len(self._nav_stack) > 0:
      return self._nav_stack[-1]
    return None

  def widget_in_stack(self, widget: object) -> bool:
    return widget in self._nav_stack

  def add_nav_stack_tick(self, tick_function: Callable[[], None]):
    if tick_function not in self._nav_stack_ticks:
      self._nav_stack_ticks.append(tick_function)

  def remove_nav_stack_tick(self, tick_function: Callable[[], None]):
    if tick_function in self._nav_stack_ticks:
      self._nav_stack_ticks.remove(tick_function)

  def set_should_render(self, should_render: bool):
    self._should_render = should_render

  def texture(self, asset_path: str, width: int | None = None, height: int | None = None,
              alpha_premultiply=False, keep_aspect_ratio=True, flip_x: bool = False) -> rl.Texture:
    if width is not None:
      width = round(width)
    if height is not None:
      height = round(height)

    cache_key = f"{asset_path}_{width}_{height}_{alpha_premultiply}_{keep_aspect_ratio}_{flip_x}"
    if cache_key in self._textures:
      return self._textures[cache_key]

    with as_file(ASSETS_DIR.joinpath(asset_path)) as fspath:
      image_obj = self._load_image_from_path(fspath.as_posix(), width, height, alpha_premultiply, keep_aspect_ratio, flip_x)
      texture_obj = self._load_texture_from_image(image_obj)

    # Set logical size so widget layout math stays at 1x coordinates
    if self._scale != 1.0 and width is not None and height is not None:
      texture_obj.width = width
      texture_obj.height = height

    self._textures[cache_key] = texture_obj
    return texture_obj

  def _load_image_from_path(self, image_path: str, width: int | None = None, height: int | None = None,
                            alpha_premultiply: bool = False, keep_aspect_ratio: bool = True, flip_x: bool = False) -> rl.Image:
    """Load and resize an image, storing it for later automatic unloading."""
    image = rl.load_image(image_path)

    if alpha_premultiply:
      rl.image_alpha_premultiply(image)

    # Scale up load size for sharper rendering, capped at source resolution
    if self._scale != 1.0 and width is not None and height is not None:
      width = min(int(width * self._scale), image.width)
      height = min(int(height * self._scale), image.height)

    if width is not None and height is not None:
      same_dimensions = image.width == width and image.height == height

      # Resize with aspect ratio preservation if requested
      if not same_dimensions:
        if keep_aspect_ratio:
          orig_width = image.width
          orig_height = image.height

          scale_width = width / orig_width
          scale_height = height / orig_height

          # Calculate new dimensions
          scale = min(scale_width, scale_height)
          new_width = int(orig_width * scale)
          new_height = int(orig_height * scale)

          rl.image_resize(image, new_width, new_height)
        else:
          rl.image_resize(image, width, height)
    else:
      assert keep_aspect_ratio, "Cannot resize without specifying width and height"

    if flip_x:
      rl.image_flip_horizontal(image)

    return image

  def _load_texture_from_image(self, image: rl.Image) -> rl.Texture:
    """Send image to GPU and unload original image."""
    texture = rl.load_texture_from_image(image)
    # Set texture filtering to smooth the result
    rl.set_texture_filter(texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
    # prevent artifacts from wrapping coordinates
    rl.set_texture_wrap(texture, rl.TextureWrap.TEXTURE_WRAP_CLAMP)

    rl.unload_image(image)
    return texture

  def close_ffmpeg(self):
    th = self._ffmpeg_thread
    q = self._ffmpeg_queue
    ev = self._ffmpeg_stop_event
    proc = self._ffmpeg_proc

    # 먼저 참조 끊기(재진입/중복 호출 방지)
    self._ffmpeg_thread = None
    self._ffmpeg_queue = None
    self._ffmpeg_stop_event = None
    self._ffmpeg_proc = None

    # thread stop
    try:
      if th is not None and ev is not None:
        ev.set()
      if th is not None and q is not None:
        try:
          q.put_nowait(None)
        except Exception:
          pass
        th.join(timeout=30)
    except Exception:
      pass

    # proc stop
    if proc is not None:
      try:
        stdin = proc.stdin
        if stdin is not None:
          try:
            # 이미 닫혔으면 flush 금지
            if not getattr(stdin, "closed", False):
              try:
                stdin.flush()
              except Exception:
                pass
              try:
                stdin.close()
              except Exception:
                pass
          except Exception:
            pass

        try:
          proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
          try:
            proc.terminate()
          except Exception:
            pass
          try:
            proc.wait(timeout=5)
          except Exception:
            pass
      except Exception:
        try:
          proc.kill()
        except Exception:
          pass

  def close(self):
    if getattr(self, '_closing', False) or not rl.is_window_ready():
      return
    self._closing = True

    # EGL imports are not owned by the window's GL context. Widget reference
    # cycles can keep their destructors from running before CloseWindow.
    from openpilot.system.ui.lib.egl import destroy_all_egl_images
    destroy_all_egl_images()

    for texture in self._textures.values():
      rl.unload_texture(texture)
    self._textures = {}

    from openpilot.system.ui.lib import native_text, text_measure
    native_text.clear()
    text_measure._cache.clear()

    for font in self._fonts.values():
      rl.unload_font(font)
    self._fonts = {}

    if self._render_texture is not None:
      rl.unload_render_texture(self._render_texture)
      self._render_texture = None
    if self._record_tex is not None:
      rl.unload_render_texture(self._record_tex)
      self._record_tex = None

    if self._burn_in_shader:
      rl.unload_shader(self._burn_in_shader)
      self._burn_in_shader = None

    if not PC:
      self._mouse.stop()

    self.close_ffmpeg()

    self.stop_recording()
    self.close_ffmpeg()
    rl.close_window()

  @property
  def mouse_events(self) -> list[MouseEvent]:
    return self._mouse_events

  @property
  def last_mouse_event(self) -> MouseEvent:
    return self._last_mouse_event

  def render(self):
    try:
      if self._profile_render_frames > 0:
        import cProfile
        self._render_profiler = cProfile.Profile()
        self._render_profile_start_time = time.monotonic()
        self._render_profiler.enable()

      while not (self._window_close_requested or rl.window_should_close()):
        if PC:
          # Thread is not used on PC, need to manually add mouse events
          self._mouse._handle_mouse_event()

        # Store all mouse events for the current frame
        self._mouse_events = self._mouse.get_events()
        if len(self._mouse_events) > 0:
          self._last_mouse_event = self._mouse_events[-1]

        # Skip rendering when screen is off
        if not self._should_render:
          if PC:
            rl.poll_input_events()
          time.sleep(1 / self._target_fps)
          yield False
          continue

        self._release_unused_render_texture()
        # Start/stop can happen during widget rendering. Pair begin/end with the
        # target selected at frame start, never a newly allocated recording one.
        render_texture = self._render_texture
        if render_texture:
          rl.begin_texture_mode(render_texture)
          self.render_framebuffer = render_texture.id
          rl.clear_background(rl.BLACK)
        else:
          rl.begin_drawing()
          self.render_framebuffer = self._read_framebuffer()
          rl.clear_background(rl.BLACK)

        if self._scale != 1.0:
          rl.rl_push_matrix()
          rl.rl_scalef(self._scale, self._scale, 1.0)

        # Allow a Widget to still run a function regardless of the stack depth
        for tick in self._nav_stack_ticks:
          tick()

        # Only render top widgets
        for widget in self._nav_stack[-self._nav_stack_widgets_to_render:]:
          widget.render(rl.Rectangle(0, 0, self.width, self.height))

        yield True

        # 调试截屏钩子：ssh comma@<ip> "touch /tmp/shoot" -> 存 /tmp/shot_<ms>.png
        # 必须放在 yield 之后、FBO 贴屏之前：这套 UI 是先渲染到 render_texture
        # 再整张贴到屏幕上，在 widget 绘制中途抓屏幕只会拿到全黑的空缓冲；
        # 读 FBO 纹理才是本帧完整画面（录屏走的也是这条路）。
        if os.path.exists("/tmp/shoot"):
          try:
            os.remove("/tmp/shoot")
            if render_texture is not None:
              _shot_img = rl.load_image_from_texture(render_texture.texture)
            else:
              _shot_img = rl.load_image_from_screen()
            _shot_path = f"/tmp/shot_{int(time.time() * 1000)}.png"
            rl.export_image(_shot_img, _shot_path)
            rl.unload_image(_shot_img)
            print("[SHOOT] saved", _shot_path, file=sys.stderr, flush=True)
          except Exception as _e:
            print("[SHOOT] failed", type(_e).__name__, _e, file=sys.stderr, flush=True)

        if self._scale != 1.0:
          rl.rl_pop_matrix()

        if render_texture:
          rl.end_texture_mode()
          # 硬件录屏：UI 纹理已在 GPU 上画完，先缩放到录制分辨率再回读，
          # 避免全分辨率回读 + 软件编码把渲染管线拖死。
          if self._hw_recorder is not None:
            self._record_frame_idx += 1
            # 刚启动录屏的前几帧不做回读：此时 GPU 管线还在消化整帧 HUD，
            # 立刻回读会把渲染彻底堵死（实测 FPS 掉到 6）。
            if self._record_frame_idx > getattr(self, "_record_warmup_frames", 0) \
               and self._record_frame_idx % self._record_every_n == 0 \
               and not os.path.exists("/tmp/rec_nocapture"):
              _t_cap = time.monotonic()
              try:
                _frame = self._capture_record_frame(render_texture)
                # 诊断开关（仅排查用）：/tmp/rec_noencode 存在时照常抓帧但不送编码，
                # 用来区分「抓帧本身」和「后台编码线程」各占多少开销。
                if _frame and not os.path.exists("/tmp/rec_noencode"):
                  self._hw_recorder.submit(_frame)
              except Exception as e:
                print(f"[REC] capture failed: {type(e).__name__} {e}")
              _t_done = time.monotonic()
              self._rec_diag.append((_t_done - self._record_t0, rl.get_fps(), _t_done - _t_cap))
              self._t_after = _t_done
          rl.begin_drawing()
          rl.clear_background(rl.BLACK)
          src_rect = rl.Rectangle(0, 0, float(self._scaled_width), -float(self._scaled_height))
          dst_rect = rl.Rectangle(0, 0, float(self._scaled_width), float(self._scaled_height))
          texture = render_texture.texture
          if texture:
            if BURN_IN_MODE and self._burn_in_shader:
              rl.begin_shader_mode(self._burn_in_shader)
              rl.draw_texture_pro(texture, src_rect, dst_rect, rl.Vector2(0, 0), 0.0, rl.WHITE)
              rl.end_shader_mode()
            else:
              rl.draw_texture_pro(texture, src_rect, dst_rect, rl.Vector2(0, 0), 0.0, rl.WHITE)

        if self._show_fps:
          rl.draw_fps(10, 10)

        if self._show_touches:
          self._draw_touch_points()

        if self._grid_size > 0:
          self._draw_grid()

        rl.end_drawing()
        if self._t_after is not None:
          self._rec_after.append(time.monotonic() - self._t_after)
          self._t_after = None

        if (RECORD or self._record_enabled) and render_texture is not None and self._hw_recorder is None:
          self._record_frame_idx += 1
          # A saturated encoder queue cannot use another frame. Skip the costly
          # synchronous GPU readback and copy rather than discarding it afterward.
          if self._record_frame_idx % self._record_every_n == 0 and self._ffmpeg_queue is not None and not self._ffmpeg_queue.full():
            image = rl.load_image_from_texture(render_texture.texture)
            data_size = image.width * image.height * 4
            data = bytes(rl.ffi.buffer(image.data, data_size))
            try:
              self._ffmpeg_queue.put_nowait(data)  # Async write via background thread
            except queue.Full:
              pass          
            rl.unload_image(image)
            
          if self._record_enabled:
            if (time.monotonic() - self._record_t0) >= self._record_max_sec:
              self.stop_recording()
              self.start_recording()

        self._monitor_fps()
        self._frame += 1

        if self._profile_render_frames > 0 and self._frame >= self._profile_render_frames:
          self._output_render_profile()
    except KeyboardInterrupt:
      pass

  def font(self, font_weight: FontWeight = FontWeight.NORMAL) -> rl.Font:
    return self._fonts[font_weight]

  def has_font(self, font_weight: FontWeight) -> bool:
    return font_weight in self._fonts

  @property
  def width(self):
    return self._width

  @property
  def height(self):
    return self._height

  def _load_fonts(self, font_weights: Iterable[FontWeight] | None = None):
    # Bootstrap UIs run before SCons has generated the large multilingual font
    # atlases. Let them load only the small set they actually render.
    weights = tuple(FontWeight) if font_weights is None else tuple(dict.fromkeys((FontWeight.NORMAL, *font_weights)))
    for fw in weights:
      fnt_path = FONT_DIR / fw
      font_path = self._resolve_font_path(fnt_path)
      if font_path != fnt_path:
        cloudlog.warning(f"Font atlas missing, loading source font instead: {font_path}")

      font = self._load_font_path(font_path, fw)
      if fw != FontWeight.UNIFONT and self._font_texture_valid(font):
        rl.gen_texture_mipmaps(font.texture)
        rl.set_texture_filter(font.texture, rl.TextureFilter.TEXTURE_FILTER_TRILINEAR)

      self._fonts[fw] = font

  def _resolve_font_path(self, fnt_path: Path) -> Path:
    if fnt_path.exists():
      return fnt_path

    stem = fnt_path.with_suffix("")
    for ext in FONT_SOURCE_EXTS:
      source_path = stem.with_suffix(ext)
      if source_path.exists():
        return source_path
    return fnt_path

  def _load_font_path(self, font_path: Path, font_weight: FontWeight) -> rl.Font:
    if font_path.suffix.lower() == ".fnt":
      return rl.load_font(font_path.as_posix())

    try:
      font_size = 16 if font_weight == FontWeight.UNIFONT else 48 if font_weight == FontWeight.DISPLAY else 200
      codepoints = self._font_codepoints(font_weight)
      cp_buffer = rl.ffi.new("int[]", codepoints)
      cp_ptr = rl.ffi.cast("int *", cp_buffer)
      return rl.load_font_ex(font_path.as_posix(), font_size, cp_ptr, len(codepoints))
    except Exception:
      cloudlog.exception(f"Failed to load source font with codepoints: {font_path}")
      return rl.load_font(font_path.as_posix())

  def _font_codepoints(self, font_weight: FontWeight) -> list[int]:
    codepoints = set(range(32, 127))
    # Match the common symbols in the generated atlases (fonts/process.py).
    codepoints.update(map(ord, "–‑✓×°§•X⚙✕◀▶✔⌫⇧␣○●↳çêüñ–‑✓×°§•€£¥"))
    if font_weight in (FontWeight.DISPLAY, FontWeight.UNIFONT):
      codepoints.update(range(0xAC00, 0xD7A4))
      codepoints.update(range(0x1100, 0x1200))
      codepoints.update(range(0x3130, 0x3190))
      codepoints.update(range(0x4E00, 0xA000))
      codepoints.update(range(0x3400, 0x4DC0))
    return sorted(codepoints)

  @staticmethod
  def _font_texture_valid(font: rl.Font) -> bool:
    try:
      return int(font.texture.id) > 0
    except Exception:
      return False

  def _patch_text_functions(self):
    from openpilot.system.ui.lib import native_text
    # Wrap pyray text APIs to apply a global text size scale so our px sizes match Qt
    if not hasattr(rl, "_orig_draw_text_ex"):
      rl._orig_draw_text_ex = rl.draw_text_ex

    def _draw_text_ex_scaled(font, text, position, font_size, spacing, tint):
      # font_with_glyphs：字体里缺字（路名里的生僻字）时换成按需补建的字体
      font = font_with_glyphs(font_fallback(font, text), text)
      if native_text.try_plain_text(rl, font, text, position, font_size * FONT_SCALE, spacing, tint):
        return
      return rl._orig_draw_text_ex(font, text, position, font_size * FONT_SCALE, spacing, tint)

    rl.draw_text_ex = _draw_text_ex_scaled

    # 测宽必须用同一个字体，否则缺字文本的宽度按旧图集算，右对齐/截断会错位
    if not hasattr(rl, "_orig_measure_text_ex"):
      rl._orig_measure_text_ex = rl.measure_text_ex

    def _measure_text_ex_patched(font, text, font_size, spacing):
      return rl._orig_measure_text_ex(font_with_glyphs(font_fallback(font, text), text), text,
                                      font_size, spacing)

    rl.measure_text_ex = _measure_text_ex_patched

  def _patch_scissor_mode(self):
    if self._scale == 1.0:
      return

    if not hasattr(rl, "_orig_begin_scissor_mode"):
      rl._orig_begin_scissor_mode = rl.begin_scissor_mode

    def _begin_scissor_mode_scaled(x, y, width, height):
      return rl._orig_begin_scissor_mode(
        int(x * self._scale), int(y * self._scale),
        int(math.ceil(width * self._scale)), int(math.ceil(height * self._scale)))

    rl.begin_scissor_mode = _begin_scissor_mode_scaled

  def _set_log_callback(self):
    ffi_libc = cffi.FFI()
    ffi_libc.cdef("""
      int vasprintf(char **strp, const char *fmt, void *ap);
      void free(void *ptr);
    """)
    libc = ffi_libc.dlopen(None)

    @rl.ffi.callback("void(int, char *, void *)")
    def trace_log_callback(log_level, text, args):
      try:
        text_addr = int(rl.ffi.cast("uintptr_t", text))
        args_addr = int(rl.ffi.cast("uintptr_t", args))
        text_libc = ffi_libc.cast("char *", text_addr)
        args_libc = ffi_libc.cast("void *", args_addr)

        out = ffi_libc.new("char **")
        if libc.vasprintf(out, text_libc, args_libc) >= 0 and out[0] != ffi_libc.NULL:
          text_str = ffi_libc.string(out[0]).decode("utf-8", "replace")
          libc.free(out[0])
        else:
          text_str = rl.ffi.string(text).decode("utf-8", "replace")
      except Exception as e:
        text_str = f"[Log decode error: {e}]"

      if log_level == rl.TraceLogLevel.LOG_ERROR:
        cloudlog.error(f"raylib: {text_str}")
      elif log_level == rl.TraceLogLevel.LOG_WARNING:
        cloudlog.warning(f"raylib: {text_str}")
      elif log_level == rl.TraceLogLevel.LOG_INFO:
        cloudlog.info(f"raylib: {text_str}")
      elif log_level == rl.TraceLogLevel.LOG_DEBUG:
        cloudlog.debug(f"raylib: {text_str}")
      else:
        cloudlog.error(f"raylib: Unknown level {log_level}: {text_str}")

    # ensure we get all the logs forwarded to us
    rl.set_trace_log_level(rl.TraceLogLevel.LOG_DEBUG)

    # Store callback reference
    self._trace_log_callback = trace_log_callback
    rl.set_trace_log_callback(self._trace_log_callback)

  def _monitor_fps(self):
    fps = rl.get_fps()

    # 常驻帧率采样：每 5 秒往 /tmp/uifps.log 记一行，带录制标记。
    # 用途只有一个——事后能对比「录制中」与「不录制」的界面帧率，
    # 判断卡顿到底来自录屏还是设备本来如此，不靠感觉。
    _now = time.monotonic()
    if _now - getattr(self, "_fps_log_t", 0.0) >= 5.0:
      self._fps_log_t = _now
      try:
        _p = "/tmp/uifps.log"
        if os.path.exists(_p) and os.path.getsize(_p) > 262144:
          os.remove(_p)
        with open(_p, "a", encoding="utf-8") as _f:
          _f.write("%s fps=%.1f rec=%d\n" % (
            datetime.datetime.now().strftime("%H:%M:%S"), fps, 1 if self._record_enabled else 0))
      except Exception:
        pass

    # Log FPS drop below threshold at regular intervals
    if fps < self._target_fps * FPS_DROP_THRESHOLD:
      current_time = time.monotonic()
      if current_time - self._last_fps_log_time >= FPS_LOG_INTERVAL:
        cloudlog.warning(f"FPS dropped below {self._target_fps}: {fps}")
        self._last_fps_log_time = current_time

    # Strict mode: terminate UI if FPS drops too much
    if STRICT_MODE and fps < self._target_fps * FPS_CRITICAL_THRESHOLD:
      cloudlog.error(f"FPS dropped critically below {fps}. Shutting down UI.")
      self.close_ffmpeg()
      os._exit(1)

  def _draw_touch_points(self):
    current_time = time.monotonic()

    for mouse_event in self._mouse_events:
      if mouse_event.left_pressed:
        self._mouse_history.clear()
      self._mouse_history.append(MousePosWithTime(mouse_event.pos.x * self._scale, mouse_event.pos.y * self._scale, current_time))

    # Remove old touch points that exceed the timeout
    while self._mouse_history and (current_time - self._mouse_history[0].t) > TOUCH_HISTORY_TIMEOUT:
      self._mouse_history.popleft()

    if self._mouse_history:
      mouse_pos = self._mouse_history[-1]
      rl.draw_circle(int(mouse_pos.x), int(mouse_pos.y), 15, rl.RED)
      for idx, mouse_pos in enumerate(self._mouse_history):
        perc = idx / len(self._mouse_history)
        color = rl.Color(min(int(255 * (1.5 - perc)), 255), int(min(255 * (perc + 0.5), 255)), 50, 255)
        rl.draw_circle(int(mouse_pos.x), int(mouse_pos.y), 5, color)

  def _draw_grid(self):
    grid_color = rl.Color(60, 60, 60, 255)
    # Draw vertical lines
    x = 0
    while x <= self._scaled_width:
      rl.draw_line(x, 0, x, self._scaled_height, grid_color)
      x += self._grid_size
    # Draw horizontal lines
    y = 0
    while y <= self._scaled_height:
      rl.draw_line(0, y, self._scaled_width, y, grid_color)
      y += self._grid_size

  def _output_render_profile(self):
    import io
    import pstats

    self._render_profiler.disable()
    elapsed_ms = (time.monotonic() - self._render_profile_start_time) * 1e3
    avg_frame_time = elapsed_ms / self._frame if self._frame > 0 else 0

    stats_stream = io.StringIO()
    pstats.Stats(self._render_profiler, stream=stats_stream).sort_stats("cumtime").print_stats(PROFILE_STATS)
    print("\n=== Render loop profile ===")
    print(stats_stream.getvalue().rstrip())

    green = "\033[92m"
    reset = "\033[0m"
    print(f"\n{green}Rendered {self._frame} frames in {elapsed_ms:.1f} ms{reset}")
    print(f"{green}Average frame time: {avg_frame_time:.2f} ms ({1000/avg_frame_time:.1f} FPS){reset}")
    sys.exit(0)

  def _calculate_auto_scale(self) -> float:
     # Create temporary window to query monitor info
    rl.init_window(1, 1, "")
    w, h = rl.get_monitor_width(0), rl.get_monitor_height(0)
    rl.close_window()

    if w == 0 or h == 0 or (w >= self._width and h >= self._height):
      return 1.0

    # Apply 0.95 factor for window decorations/taskbar margin
    return max(0.3, min(w / self._width, h / self._height) * 0.95)

  @staticmethod
  def _default_width() -> int:
    return 2160 if GuiApplication.big_ui() else 536

  @staticmethod
  def _default_height() -> int:
    return 1080 if GuiApplication.big_ui() else 240

  @staticmethod
  def big_ui() -> bool:
    return HARDWARE.get_device_type() in ('tici', 'tizi') or BIG_UI


gui_app = GuiApplication()
