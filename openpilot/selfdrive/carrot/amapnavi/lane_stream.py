#!/usr/bin/env python3
"""amapnavi 车道线视频流服务（MJPEG 推流，与 lane.py 并存）。

为什么要再加一个服务
====================
``lane.py``（默认 8888）是「一帧一个 HTTP 请求」的抓取接口：App 每帧都要发一次
请求、等一次响应。实测这款 App 的端到端耗时中位数 ~20ms，但会周期性出现
50~130ms 的尖峰，拆开看**全部落在取流这一段**，推理（HTP）始终是 2~3ms。
尖峰来源是「每帧一次往返 + 服务器线程调度/编码占 CPU」，不是网络带宽
（一帧 416x416 JPEG 只有 14KB）。

本服务把同一条相机流做成 ``multipart/x-mixed-replace`` 推送：App 只保持一条 TCP
长连接，帧到了直接读，不再有每帧请求的往返和排队。

兼容性
======
* 8888 的老服务和老 App **完全不动**，新服务只占新端口（默认 8889）。
* 老接口 ``/`` ``/status`` ``/roadrgb.jpg`` ``/roadgray.jpg`` 在新端口上原样保留，
  所以老 App 只改端口也能用。
* 新增 ``/roadrgb.mjpg`` ``/roadgray.mjpg`` 两个推流地址。

帧率协商
========
推流默认按启动参数 ``--fps``（8）编码；App 可以在推流地址上带 ``?fps=N`` 告诉
本服务它要多少帧（N 限制在 1~``MAX_FPS``）。多个客户端时编码节拍取所有客户端里
**最高**的帧率，慢客户端自己按请求的帧率取帧，不重复发旧帧；客户端全部断开后
节拍退回默认帧率。这样 App 把「检测间隔」调大时，车机侧的 JPEG 编码量也跟着降。

相机采集、NV12 处理、JPEG 编码全部复用 ``lane.py``（直接继承 ``LaneStreamServer``），
本文件只做「帧缓存 -> 长连接推送」这一层，避免两份取流代码各写一套。

同一份文件可直接用于 carrot-wip / egpucp 分支（那两条分支的 ``lane.py`` 直接用 cv2，
没有 ``imgcodec`` 模块，``codec_check()`` 会自动识别）。

单独进程运行：
    python -m openpilot.selfdrive.carrot.amapnavi.lane_stream --port 8889
"""

import argparse
import socket
import threading
import time
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs

from openpilot.selfdrive.carrot.amapnavi import lane

DEFAULT_PORT = 8889
# 推流帧率：App 侧推理约 4Hz（250ms 一帧），8fps 足够保证每次推理拿到的都是新帧，
# 同时把 Python 侧的 JPEG 编码量压在 8fps（每帧 10~20ms，约占 10% CPU）
DEFAULT_FPS = 8
MAX_FPS = 20
# 同时推流的客户端上限：防止有人开一堆播放器把车机 CPU 吃满
MAX_STREAM_CLIENTS = 4

BOUNDARY = "amapnaviframe"

HTML = """<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Lane Stream</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        body {
            margin: 0;
            background: black;
            color: #0f0;
            font-family: monospace;
            font-size: 14px;
        }
        #text {
            padding: 6px 10px;
            white-space: pre-wrap;
        }
        #frame {
            display: block;
            width: 100%;
            max-width: 1280px;
            margin: 0 auto;
        }
    </style>
</head>
<body>
<div id="text">waiting stream...</div>
<img id="frame" src="/roadrgb.mjpg" alt="road camera stream">
<script>
    var el = document.getElementById("text");
    function update() {
        fetch("/status")
            .then(function (r) { return r.text(); })
            .then(function (t) { el.textContent = t; })
            .catch(function () {});
    }
    update();
    setInterval(update, 1000);
</script>
</body>
</html>
"""


class LaneStreamService(lane.LaneStreamServer):
  """在 lane.LaneStreamServer 之上加 MJPEG 长连接推送。"""

  def __init__(self, port=DEFAULT_PORT, fps=DEFAULT_FPS,
               target_width=lane.TARGET_WIDTH, target_height=lane.TARGET_HEIGHT,
               quality=lane.JPEG_QUALITY):
    super().__init__(port=port, target_width=target_width,
                     target_height=target_height, quality=quality)
    self.fps = max(1, min(MAX_FPS, int(fps)))
    self.period = 1.0 / self.fps
    # 编码节拍：没有客户端指定帧率时按 --fps 编码；有客户端时由 _apply_pacing()
    # 改成「所有客户端里要求最高的帧率」，父类那套「请求数 × 2」的自适应在推流模式用不上
    self.req_frame_time = self.period
    # 每个推流客户端期望的帧率（id -> fps），既决定编码节拍，也用于 /streams 展示
    self.client_fps = {}
    self.stream_seq = 0
    self.stream_clients = 0
    self.stream_lock = threading.Lock()

  def snapshot_frame(self, gray):
    """推流取帧：只刷新活跃时间并返回最新缓存，不做请求速率统计。"""
    self.last_snapshot_time = time.monotonic()
    with self.req_lock:
      self.gray_mode = gray
    with self.frame_lock:
      jpeg = self.latest_gray if gray else self.latest_color
    if jpeg is None:
      # 相机还没出第一帧：返回纯黑占位图，避免空 body（父类同样处理）
      jpeg = lane.blank_jpeg(self.target_width, self.target_height, self.quality, gray)
    return jpeg

  def _clamp_fps(self, fps):
    """把客户端传进来的 fps 收进 [1, MAX_FPS]；无效值退回默认帧率。"""
    try:
      value = int(fps)
    except (TypeError, ValueError):
      return self.fps
    return max(1, min(MAX_FPS, value))

  def _apply_pacing(self):
    """编码节拍跟随要求最高的客户端；没有客户端时回到默认帧率。"""
    with self.stream_lock:
      fps = max(self.client_fps.values()) if self.client_fps else self.fps
    self.req_frame_time = 1.0 / fps
    return fps

  def _enter_stream(self, fps):
    """原子地占一个推流名额并登记期望帧率；满了返回 None。"""
    with self.stream_lock:
      if len(self.client_fps) >= MAX_STREAM_CLIENTS:
        return None
      cid = self.stream_seq
      self.stream_seq += 1
      self.client_fps[cid] = fps
      self.stream_clients = len(self.client_fps)
    self._apply_pacing()
    return cid

  def _exit_stream(self, cid):
    with self.stream_lock:
      self.client_fps.pop(cid, None)
      self.stream_clients = len(self.client_fps)
    self._apply_pacing()

  def stream_to(self, handler, gray, fps=None):
    """把最新帧按 multipart/x-mixed-replace 持续写给客户端（阻塞直到断开）。"""
    fps = self._clamp_fps(fps)
    period = 1.0 / fps
    cid = self._enter_stream(fps)
    if cid is None:
      handler.send_error(503, "too many stream clients")
      return
    try:
      handler.send_response(200)
      handler.send_header(
        "Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
      handler.send_header("Cache-Control", "no-store")
      handler.send_header("Access-Control-Allow-Origin", "*")
      # 推流没有 Content-Length，必须显式关闭长连接语义，否则 HTTP/1.1 会互相等
      handler.send_header("Connection", "close")
      handler.end_headers()
      handler.close_connection = True
      try:
        # 低延迟：别让 Nagle 把小的 HTTP 头和 JPEG 拆成两次发包
        handler.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
      except Exception:
        pass
      try:
        # 客户端不读了（WiFi 掉线/进程被杀）时 write 会一直阻塞，用超时兜底释放名额
        handler.connection.settimeout(10)
      except Exception:
        pass

      head = f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\n".encode()

      last_jpeg = None
      while True:
        started = time.monotonic()
        jpeg = self.snapshot_frame(gray)
        # 编码节拍由「要求最高的客户端」决定，请求帧率更低的客户端在这里只等新帧，
        # 不把同一张 JPEG 重复发 N 次（否则带宽和 App 侧解码都白费）
        if jpeg and jpeg is not last_jpeg:
          handler.wfile.write(
            head + f"Content-Length: {len(jpeg)}\r\n\r\n".encode() + jpeg + b"\r\n")
          last_jpeg = jpeg
        sleep_time = period - (time.monotonic() - started)
        if sleep_time > 0:
          time.sleep(sleep_time)
    except OSError:
      # BrokenPipe / ConnectionReset / socket.timeout：客户端走了，正常收尾
      pass
    finally:
      self._exit_stream(cid)

  def create_handler(self):
    base = super().create_handler()
    service = self

    class LaneStreamHTTPHandler(base):
      def _send_text_bytes(self, body, content_type):
        try:
          self.send_response(200)
          self.send_header("Content-Type", content_type)
          self.send_header("Content-Length", str(len(body)))
          self.send_header("Cache-Control", "no-store")
          self.send_header("Access-Control-Allow-Origin", "*")
          self.end_headers()
          self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
          pass

      def do_GET(self):
        path, _, query = self.path.partition("?")

        if path in ("/roadrgb.mjpg", "/roadgray.mjpg"):
          # App 用 ?fps=N 告诉车机它要多少帧（检测间隔换算而来），缺省用默认帧率
          fps = None
          params = parse_qs(query)
          if params.get("fps"):
            fps = params["fps"][0]
          service.stream_to(self, gray=(path == "/roadgray.mjpg"), fps=fps)
          return

        if path == "/":
          self._send_text_bytes(HTML.encode("utf-8"), "text/html; charset=utf-8")
          return

        if path == "/streams":
          with service.stream_lock:
            requested = sorted(service.client_fps.values())
          encode_fps = 1.0 / service.req_frame_time if service.req_frame_time else 0.0
          self._send_text_bytes(
            f"clients={len(requested)} encode_fps={encode_fps:.1f} "
            f"default_fps={service.fps} requested={requested}\n".encode(),
            "text/plain; charset=utf-8")
          return

        # 其余路径（/status、/roadrgb.jpg、/roadgray.jpg、404）沿用父类实现
        super().do_GET()

    return LaneStreamHTTPHandler

  def serve(self, host="0.0.0.0"):
    """启动 HTTP 服务（阻塞），打印的地址与 lane.py 区分开。"""
    threading.Thread(target=self.camera_thread, daemon=True).start()
    time.sleep(1)

    print("=" * 60)
    print("车道线推流服务（MJPEG）")
    print(f"推流: http://{host}:{self.port}/roadrgb.mjpg  /roadgray.mjpg")
    print(f"单帧: http://{host}:{self.port}/roadrgb.jpg   /roadgray.jpg")
    print(f"帧率: {self.fps} fps | 每帧 {self.target_width}x{self.target_height}")
    print("=" * 60)

    httpd = ThreadingHTTPServer((host, self.port), self.create_handler())
    httpd.daemon_threads = True
    try:
      httpd.serve_forever()
    finally:
      httpd.server_close()


def codec_check():
  """返回 (编码后端是否可用, 错误信息)。

  本服务要同时跑在几条分支上，编码入口不一样：
  * 3xl：``lane.py`` 走 ``imgcodec`` 包装（自动选 cv2 / PIL）
  * carrot-wip、egpucp：``lane.py`` 直接用 cv2，没有 imgcodec 模块
  """
  imgcodec = getattr(lane, "imgcodec", None)
  if imgcodec is not None:
    return imgcodec.backend_ready(), getattr(lane, "CODEC_ERROR", "")
  if getattr(lane, "cv2", None) is None:
    return False, getattr(lane, "CV2_IMPORT_ERROR", "lane 需要 OpenCV")
  return True, ""


def main():
  ready, error = codec_check()
  if not ready:
    raise SystemExit(f"[lane_stream] {error}")

  parser = argparse.ArgumentParser(description="amapnavi lane MJPEG 推流服务")
  parser.add_argument("--host", default="0.0.0.0")
  parser.add_argument("--port", type=int, default=DEFAULT_PORT)
  parser.add_argument("--fps", type=int, default=DEFAULT_FPS)
  parser.add_argument("--width", type=int, default=lane.TARGET_WIDTH)
  parser.add_argument("--height", type=int, default=lane.TARGET_HEIGHT)
  parser.add_argument("--quality", type=int, default=lane.JPEG_QUALITY)
  args = parser.parse_args()

  LaneStreamService(
    port=args.port, fps=args.fps,
    target_width=args.width, target_height=args.height, quality=args.quality,
  ).serve(args.host)


if __name__ == "__main__":
  main()
