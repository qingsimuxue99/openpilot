#!/usr/bin/env python3
"""Phone navigation receiver: LAN discovery, WebSocket JSON, official cereal output."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import queue
import socket
import struct
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageOps
from msgq.visionipc import VisionIpcServer

import openpilot.cereal.messaging as messaging
from openpilot.cereal.visionipc import VisionStreamType
from openpilot.common.params import Params
from openpilot.selfdrive.carrot.turn_types import TURN_TYPE_TEXT
from openpilot.selfdrive.navigation.helpers import latest_gps_source
from openpilot.selfdrive.phone_navi.v2_protocol import V2Protocol

LOGGER = logging.getLogger("phone_navi")
DISCOVERY_PORT = 7705
WEBSOCKET_PORT = 7714
MAP_STREAM_NAME = "phone_navi"
MAP_WIDTH = 384
MAP_HEIGHT = 512
MAP_JPEG_MAX_BYTES = 4 * 1024 * 1024
SERVICE = "mrone-phone-navi"
STATE_PATH = Path("/data/phone_navi_state.json")
MAX_FRAME_BYTES = 16 * 1024 * 1024
# App 断开后仍然重发多久（给重连留时间）；超过就停发并把导航标成无效
CLIENT_GRACE_S = 30.0
# 超过这么久没有收到 App 推进的数据就认为导航已经结束：停止重发并清空
# （对齐 carrot-wip-merge 里 carrot_serv 的做法——没有数据就把 TBT/SDI 清零，
#  否则 App 结束导航后 TCP 半开残留会让最后一条 TBT 一直挂在屏幕上）
NAV_DATA_STALE_S = 5.0
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _safe_json(data: bytes) -> dict[str, Any] | None:
  try:
    value = json.loads(data.decode("utf-8"))
    return value if isinstance(value, dict) else None
  except Exception:
    return None


def _local_ip() -> str:
  probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
  try:
    probe.connect(("8.8.8.8", 80))
    return str(probe.getsockname()[0])
  except OSError:
    return ""
  finally:
    probe.close()


def _recv_exact(conn: socket.socket, length: int) -> bytes:
  data = bytearray()
  while len(data) < length:
    chunk = conn.recv(length - len(data))
    if not chunk:
      raise ConnectionError("socket closed")
    data.extend(chunk)
  return bytes(data)


def _read_frame(conn: socket.socket) -> tuple[int, bytes]:
  header = _recv_exact(conn, 2)
  opcode = header[0] & 0x0F
  masked = bool(header[1] & 0x80)
  length = header[1] & 0x7F
  if length == 126:
    length = struct.unpack("!H", _recv_exact(conn, 2))[0]
  elif length == 127:
    length = struct.unpack("!Q", _recv_exact(conn, 8))[0]
  if length > MAX_FRAME_BYTES:
    raise ValueError("WebSocket frame too large")
  mask = _recv_exact(conn, 4) if masked else b""
  payload = _recv_exact(conn, length)
  if masked:
    payload = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
  return opcode, payload


def _send_frame(conn: socket.socket, opcode: int, payload: bytes) -> None:
  first = 0x80 | opcode
  length = len(payload)
  if length < 126:
    header = bytes((first, length))
  elif length <= 0xFFFF:
    header = bytes((first, 126)) + struct.pack("!H", length)
  else:
    header = bytes((first, 127)) + struct.pack("!Q", length)
  conn.sendall(header + payload)


def _send_json(conn: socket.socket, payload: dict[str, Any]) -> None:
  _send_frame(conn, 0x1, json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


class MapStreamPublisher:
  """Decode phone JPEG map frames and expose RGB frames on VisionIPC."""

  def __init__(self):
    self.server = VisionIpcServer(MAP_STREAM_NAME)
    self.server.create_buffers_with_sizes(
      VisionStreamType.VISION_STREAM_MAP,
      4,
      MAP_WIDTH,
      MAP_HEIGHT,
      MAP_WIDTH * MAP_HEIGHT * 3,
      MAP_WIDTH * 3,
      0,
    )
    self.server.start_listener()
    self.frames: queue.Queue[bytes | None] = queue.Queue(maxsize=2)
    self.frame_id = 0
    threading.Thread(target=self._run, name="phone-map-stream", daemon=True).start()

  def submit(self, jpeg: bytes) -> None:
    if not jpeg or len(jpeg) > MAP_JPEG_MAX_BYTES:
      return
    try:
      self.frames.put_nowait(jpeg)
    except queue.Full:
      try:
        self.frames.get_nowait()
      except queue.Empty:
        pass
      try:
        self.frames.put_nowait(jpeg)
      except queue.Full:
        pass

  def _run(self) -> None:
    while True:
      jpeg = self.frames.get()
      if jpeg is None:
        return
      try:
        with Image.open(io.BytesIO(jpeg)) as source:
          image = ImageOps.fit(source.convert("RGB"), (MAP_WIDTH, MAP_HEIGHT), method=Image.Resampling.BILINEAR)
        rgb = np.asarray(image, dtype=np.uint8).reshape(-1)
        now = time.monotonic_ns()
        self.server.send(VisionStreamType.VISION_STREAM_MAP, rgb.tobytes(), self.frame_id, now, now)
        self.frame_id += 1
      except Exception:
        LOGGER.exception("phone map frame decode failed")


def _handshake(conn: socket.socket, request: bytes) -> str | None:
  lines = request.decode("latin-1", "replace").split("\r\n")
  if not lines or not lines[0].startswith("GET "):
    return None
  path = lines[0].split(" ", 2)[1]
  headers = {}
  for line in lines[1:]:
    if ":" in line:
      name, value = line.split(":", 1)
      headers[name.strip().lower()] = value.strip()
  key = headers.get("sec-websocket-key")
  if not key:
    return None
  accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
  response = (
    "HTTP/1.1 101 Switching Protocols\r\n"
    "Upgrade: websocket\r\n"
    "Connection: Upgrade\r\n"
    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
  )
  conn.sendall(response.encode("ascii"))
  return path


class CerealPublisher:
  def __init__(self, client_active=None):
    self.pm = messaging.PubMaster(["navInstruction", "navRoute"])
    self.lock = threading.Lock()
    self.last_route: list[dict[str, float]] | None = None
    self.last_instruction: dict[str, Any] | None = None
    self.heartbeat_stop = threading.Event()
    # 心跳只在"还有 App 连着"时重发。没有这个判断的话，App 关掉以后
    # navInstruction 会一直以 1Hz 重发最后一条，UI 按消息时间判新鲜度就永远
    # 不认为数据过期，右下角会一直显示几小时前的旧导航。
    self._client_active = client_active or (lambda: True)
    threading.Thread(target=self._heartbeat, name="phone-nav-heartbeat", daemon=True).start()

  def publish_route(self, coordinates: list[dict[str, Any]]) -> None:
    cleaned = []
    for item in coordinates:
      try:
        cleaned.append({"longitude": float(item["longitude"]), "latitude": float(item["latitude"])})
      except (KeyError, TypeError, ValueError):
        continue
    if len(cleaned) < 2:
      raise ValueError("navRoute needs at least two coordinates")
    with self.lock:
      message = messaging.new_message("navRoute", valid=True)
      message.navRoute.coordinates = cleaned
      self.pm.send("navRoute", message)
      self.last_route = cleaned

  def publish_instruction(self, payload: dict[str, Any]) -> None:
    with self.lock:
      message = messaging.new_message("navInstruction", valid=True)
      instruction = message.navInstruction
      instruction.maneuverPrimaryText = str(payload.get("maneuverPrimaryText") or "")
      instruction.maneuverSecondaryText = str(payload.get("maneuverSecondaryText") or "")
      instruction.maneuverDistance = float(payload.get("maneuverDistance") or 0.0)
      instruction.maneuverType = str(payload.get("maneuverType") or "turn")
      instruction.maneuverModifier = str(payload.get("maneuverModifier") or "straight")
      instruction.distanceRemaining = float(payload.get("distanceRemaining") or 0.0)
      instruction.timeRemaining = float(payload.get("timeRemaining") or 0.0)
      instruction.timeRemainingTypical = float(payload.get("timeRemainingTypical") or instruction.timeRemaining)
      instruction.showFull = bool(payload.get("showFull", True))
      speed_limit = float(payload.get("speedLimit") if payload.get("speedLimit") is not None else -1.0)
      if speed_limit >= 0:
        instruction.speedLimit = speed_limit
      maneuvers = payload.get("allManeuvers") or []
      if isinstance(maneuvers, list):
        instruction.allManeuvers = [
          {
            "distance": float(item.get("distance") or 0.0),
            "type": str(item.get("type") or ""),
            "modifier": str(item.get("modifier") or ""),
          }
          for item in maneuvers if isinstance(item, dict)
        ]
      self.pm.send("navInstruction", message)
      self.last_instruction = payload

  def replay(self) -> None:
    if self.last_route is not None:
      self.publish_route(self.last_route)
    if self.last_instruction is not None:
      self.publish_instruction(self.last_instruction)

  def clear(self) -> None:
    with self.lock:
      route = messaging.new_message("navRoute", valid=True)
      route.navRoute.coordinates = []
      self.pm.send("navRoute", route)
      instruction = messaging.new_message("navInstruction", valid=False)
      self.pm.send("navInstruction", instruction)
      self.last_route = None
      self.last_instruction = None

  def _heartbeat(self) -> None:
    last_route_at = 0.0
    cleared = True
    while not self.heartbeat_stop.is_set():
      try:
        if not self._client_active():
          # App 已经断开：停止重发，并把最后一条导航标成无效（只发一次；
          # 本来就没有导航数据时不用发）。
          if not cleared or self.last_instruction is not None or self.last_route is not None:
            cleared = True
            self.clear()
        else:
          cleared = False
          if self.last_instruction is not None:
            self.publish_instruction(self.last_instruction)
          now = time.monotonic()
          if self.last_route is not None and now - last_route_at >= 5.0:
            self.publish_route(self.last_route)
            last_route_at = now
      except Exception:
        LOGGER.exception("phone navigation heartbeat failed")
      self.heartbeat_stop.wait(1.0)

  def resend_last(self) -> None:
    self.replay()


class PhoneNaviServer:
  def __init__(self):
    self.params = Params()
    self.device_id = str(self.params.get("DongleId") or "comma-device")
    self.hostname = socket.gethostname()
    self.last_client_at = 0.0
    self.last_rx_at = 0.0
    self.publisher = CerealPublisher(self._client_active)
    self.map_publisher = MapStreamPublisher()
    self.stop_event = threading.Event()
    self.clients_lock = threading.Lock()
    self.clients: dict[socket.socket, threading.Lock] = {}
    self.v1_clients: set[socket.socket] = set()
    self.last_location: dict[str, Any] | None = None
    self.v2 = V2Protocol()
    self.local_ip = _local_ip()
    self._v2_speed_limit_mps = -1.0
    self._v2_route_remaining_m = 0.0
    self._v2_route_remaining_s = 0.0
    self._v2_guidance: dict[str, Any] | None = None
    self._v2_guidance_next: dict[str, Any] | None = None
    self._v2_navigation_enabled = False
    # App 有没有明确报过导航状态；以及当前是不是在导航。
    # 结束导航后高德/App 还会吐几包残留 guidance，必须挡住，否则 TBT 会闪回。
    self._v2_status_seen = False
    self._v2_navigating = False
    # SDI（测速点/收费站伪 SDI）要带"距离"才能提前减速，navInstruction 没有这个字段。
    # 车机内部的 carrot_man 桥接（UDP 7706）已经在发布 carrotMan.xSpdType/xSpdLimit/
    # xSpdDist，这里把 V2 的 sdi 直接转给它，避免再改 cereal schema。
    self._sdi_sock = None
    self._sdi_target = ("127.0.0.1", 7706)
    self.state = self.load_state()
    Path("/data/phone_navi_active").touch()
    self.params.put_bool("NavigationEnabled", True, block=True)
    self.restore_state()
    threading.Thread(target=self.telemetry_loop, name="phone-nav-telemetry", daemon=True).start()

  def _client_active(self) -> bool:
    """最近是否还有 App 在推进导航数据。

    不能只看"有没有 TCP 连接对象"：App 被杀、切后台或结束导航后连接常常
    半开残留，服务端收不到 FIN，于是会一直重发最后一条导航，右下角 TBT 就
    永远不消失（carrot-wip-merge 的 carrot_serv 是数据停了就清零，这里对齐）。
    收到过数据后，一切以"数据是否还在更新"为准；从没收到过数据时才退回
    连接/重连宽限判断，保持原来的重连行为。
    """
    now = time.monotonic()
    last_rx = getattr(self, "last_rx_at", 0.0)
    if last_rx > 0.0:
      return (now - last_rx) < NAV_DATA_STALE_S
    if getattr(self, "clients", None) or getattr(self, "v1_clients", None):
      return True
    return (now - getattr(self, "last_client_at", 0.0)) < CLIENT_GRACE_S

  def _mark_client(self) -> None:
    self.last_client_at = time.monotonic()

  def _mark_rx(self) -> None:
    self.last_client_at = time.monotonic()
    self.last_rx_at = self.last_client_at

  def send_json(self, conn: socket.socket, payload: dict[str, Any]) -> None:
    with self.clients_lock:
      send_lock = self.clients.get(conn)
    if send_lock is None:
      return
    with send_lock:
      _send_json(conn, payload)

  @staticmethod
  def _v2_turn_type(value: dict[str, Any]) -> str:
    try:
      turn = int(value.get("turn_type"))
    except (TypeError, ValueError):
      return "turn"
    if 131 <= turn <= 142:
      return "rotary"
    if turn == 201:
      return "arrive"
    if turn in (6, 7, 17, 43, 44, 73, 74, 75, 76, 117, 118, 123, 124):
      return "fork"
    if turn in (101, 102, 104, 105, 111, 112, 114, 115):
      return "off ramp"
    return "turn"

  # turn_type 明确表示"直行/通知"的码，其余未知码才退回方向文本匹配。
  _V2_STRAIGHT_TURNS = frozenset((0, 51, 52, 53, 54, 55, 153, 154, 249))

  @classmethod
  def _v2_modifier(cls, value: dict[str, Any]) -> str:
    """方向只能从 turn_type 推。

    App 的 near/mid/far_direction 里放的是路名（"丹梓大道"/"聚龙山路"），
    以前拿它们匹配 left/right/straight 永远不命中，TBT 方向就一直直行；
    现在按 carrot 的 turn_type 映射表（TURN_TYPE_TEXT）取 modifier，
    文本只在 turn_type 缺失时作为兜底。
    """
    try:
      turn = int(value.get("turn_type"))
    except (TypeError, ValueError):
      turn = -1
    known = TURN_TYPE_TEXT.get(turn)
    if known is not None:
      return known[1]
    if turn in cls._V2_STRAIGHT_TURNS:
      return "straight"
    for key in ("near_direction", "mid_direction", "far_direction"):
      text = str(value.get(key) or "").lower()
      for word in ("uturn", "left", "right", "straight"):
        if word in text:
          return word
    return "straight"

  def _v2_instruction_payload(self, value: dict[str, Any]) -> dict[str, Any]:
    distance = float(value.get("distance_m") or 0.0)
    time_remaining = float(value.get("time_sec") or 0.0)
    payload: dict[str, Any] = {
      "maneuverPrimaryText": str(value.get("main_text") or ""),
      "maneuverSecondaryText": str(value.get("road_name") or ""),
      "maneuverDistance": distance,
      "maneuverType": self._v2_turn_type(value),
      "maneuverModifier": self._v2_modifier(value),
      "distanceRemaining": self._v2_route_remaining_m or distance,
      "timeRemaining": self._v2_route_remaining_s or time_remaining,
      "timeRemainingTypical": self._v2_route_remaining_s or time_remaining,
      "showFull": True,
    }
    if self._v2_speed_limit_mps >= 0:
      payload["speedLimit"] = self._v2_speed_limit_mps
    if self._v2_guidance_next is not None:
      nxt = self._v2_guidance_next
      payload["allManeuvers"] = [{
        "distance": float(nxt.get("distance_m") or 0.0),
        "type": self._v2_turn_type(nxt),
        "modifier": self._v2_modifier(nxt),
      }]
    return payload

  def _forward_sdi(self, sdi: Any) -> None:
    """把 V2 speed 项里的 sdi 转给 carrot_man 桥接（UDP 7706，仅本机）。

    App 的 SDI 语义：type=distance_m/speed_limit_kph；收费站伪 SDI 也是同一条
    通道（type=1、limit=station_speed、dist 每帧递减）。桥接会写进
    carrotMan.xSpdType/xSpdLimit/xSpdDist，plannerd 的 NavTurnSpeedLimiter 用它
    做"提前按固定减速度降到 SDI 限速"。
    """
    payload: dict[str, Any] = {"v2Sdi": None}
    if isinstance(sdi, dict):
      try:
        sdi_type = int(sdi.get("type", -1))
        limit_kph = int(sdi.get("speed_limit_kph") or 0)
        distance_m = int(sdi.get("distance_m") or 0)
      except (TypeError, ValueError):
        sdi_type, limit_kph, distance_m = -1, 0, 0
      if sdi_type >= 0:
        payload = {"v2Sdi": {"type": sdi_type, "limit": limit_kph, "dist": distance_m}}
    try:
      if self._sdi_sock is None:
        self._sdi_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
      self._sdi_sock.sendto(json.dumps(payload).encode("utf-8"), self._sdi_target)
    except (OSError, TypeError, ValueError):
      LOGGER.debug("phone_navi v2 sdi forward failed", exc_info=True)

  def _on_v2_item(self, name: str, value: Any, present: bool) -> None:
    if not present:
      if name == "speed":
        # 清掉限速；重发当前 guidance 时不再带 speedLimit，capnp 默认 0。
        self._v2_speed_limit_mps = -1.0
        self._forward_sdi(None)
        if self._v2_guidance is not None:
          try:
            self.publisher.publish_instruction(self._v2_instruction_payload(self._v2_guidance))
          except Exception:
            LOGGER.exception("phone_navi v2 speed clear failed")
      elif name == "route":
        self.publisher.clear()
      return
    if not isinstance(value, dict):
      if name == "lane_ahead" and isinstance(value, list):
        return
      return

    # App 已经明确报过"没在导航"：忽略迟到/残留的引导数据，避免 TBT 闪回。
    # 对齐 carrot-wip-merge：carrot_serv 在 active_carrot<=1 时根本不发布 TBT。
    if self._v2_status_seen and not self._v2_navigating and \
        name in ("guidance_current", "guidance_next", "route", "speed"):
      return

    if name == "route":
      self._v2_route_remaining_m = float(value.get("remain_distance_m") or 0.0)
      self._v2_route_remaining_s = float(value.get("remain_time_sec") or 0.0)
      if not self._v2_navigation_enabled:
        self.params.put_bool("NavigationEnabled", True, block=True)
        self._v2_navigation_enabled = True
      coordinates = []
      for point in value.get("polyline") or []:
        if not isinstance(point, dict):
          continue
        lat, lon = point.get("lat"), point.get("lon")
        if lat is None or lon is None:
          continue
        coordinates.append({"latitude": float(lat), "longitude": float(lon)})
      if len(coordinates) >= 2:
        try:
          self.publisher.publish_route(coordinates)
        except ValueError:
          pass
      return

    if name == "speed":
      limit = value.get("road_limit_kph")
      if limit is None and isinstance(value.get("sdi"), dict):
        limit = value["sdi"].get("speed_limit_kph")
      try:
        self._v2_speed_limit_mps = float(limit) * 0.2777778 if limit is not None else -1.0
      except (TypeError, ValueError):
        self._v2_speed_limit_mps = -1.0
      # SDI 带距离走 carrotMan（xSpd*），道路限速仍然只走 navInstruction.speedLimit
      self._forward_sdi(value.get("sdi"))
      if self._v2_guidance is not None:
        try:
          self.publisher.publish_instruction(self._v2_instruction_payload(self._v2_guidance))
        except Exception:
          LOGGER.exception("phone_navi v2 speed republish failed")
      return

    if name == "guidance_current":
      self._v2_guidance = value
      try:
        self.publisher.publish_instruction(self._v2_instruction_payload(value))
      except Exception:
        LOGGER.exception("phone_navi v2 guidance publish failed")
      return

    if name == "guidance_next":
      self._v2_guidance_next = value
      if self._v2_guidance is not None:
        try:
          self.publisher.publish_instruction(self._v2_instruction_payload(self._v2_guidance))
        except Exception:
          LOGGER.exception("phone_navi v2 next guidance publish failed")
      return

    if name == "vehicle":
      self.last_location = {
        "type": "vehicleLocation",
        "latitude": float(value.get("lat") or 0.0),
        "longitude": float(value.get("lon") or 0.0),
        "bearingDeg": float(value.get("heading_deg") or 0.0),
        "speed": float(value.get("speed_kph") or 0.0) / 3.6,
        "source": "carrot_navi_v2",
      }
      return

    if name == "navigation_status":
      mode = str(value.get("mode") or "")
      self._v2_status_seen = True
      if mode in ("guiding", "off_route"):
        self._v2_navigating = True
        if not self._v2_navigation_enabled:
          self.params.put_bool("NavigationEnabled", True, block=True)
          self._v2_navigation_enabled = True
      elif mode == "idle":
        # App 报"没在导航"就立刻清空：carrot-wip-merge 里 carrot_serv 也是
        # 没有导航就清零，不能等 route_present 归零（高德常把路线信息留到
        # 下一次导航），否则结束导航后 TBT 会一直挂着。
        self._v2_navigating = False
        # 清掉缓存，后续迟到包的 republish 路径也不会再把旧 TBT 发出来
        self._v2_guidance = None
        self._v2_guidance_next = None
        self._v2_route_remaining_m = 0.0
        self._v2_route_remaining_s = 0.0
        self._v2_speed_limit_mps = -1.0
        if self.publisher.last_instruction is not None or self.publisher.last_route is not None:
          self.publisher.clear()
        if self._v2_navigation_enabled:
          self.params.put_bool("NavigationEnabled", False, block=True)
          self._v2_navigation_enabled = False

  def _v2_control_loop(self, conn: socket.socket, app_version: str) -> None:
    with self.clients_lock:
      self.clients[conn] = threading.Lock()
    self._mark_client()
    try:
      while not self.stop_event.is_set():
        opcode, data = _read_frame(conn)
        if opcode == 0x8:
          break
        if opcode == 0x9:
          _send_frame(conn, 0xA, data)
          continue
        if opcode != 0x1:
          continue
        payload = _safe_json(data)
        if payload is None:
          continue
        try:
          message_type = str(payload.get("type") or "")
          if message_type == "requirements_query":
            self.send_json(conn, self.v2.negotiate(payload, app_version))
          elif message_type == "manifest_applied":
            self.v2.apply_manifest(payload)
        except ValueError as exc:
          self.send_json(conn, {
            "type": "protocol_error",
            "protocol_version": 2,
            "code": "invalid_request",
            "message": str(exc),
          })
    except (ConnectionError, OSError, ValueError, struct.error):
      pass
    finally:
      with self.clients_lock:
        self.clients.pop(conn, None)
      self._mark_client()   # 断开时刻也算一次活动：重连宽限从这里开始算

  def _v2_json_loop(self, conn: socket.socket, session_id: str, name: str) -> None:
    if self.v2.session_id != session_id:
      return
    with self.clients_lock:
      self.clients[conn] = threading.Lock()
    self._mark_client()
    try:
      while not self.stop_event.is_set():
        opcode, data = _read_frame(conn)
        if opcode == 0x8:
          break
        if opcode == 0x9:
          _send_frame(conn, 0xA, data)
          continue
        if opcode != 0x1:
          continue
        payload = _safe_json(data)
        if payload is None:
          continue
        try:
          result = self.v2.update_item(name, payload)
          self._mark_rx()
          if result is not None:
            value, present = result
            self._on_v2_item(name, value, present)
        except ValueError:
          continue
    except (ConnectionError, OSError, ValueError, struct.error):
      pass
    finally:
      with self.clients_lock:
        self.clients.pop(conn, None)
      self._mark_client()   # 断开时刻也算一次活动：重连宽限从这里开始算

  def telemetry_loop(self) -> None:
    sm = messaging.SubMaster(["gpsLocation", "gpsLocationExternal"])
    while not self.stop_event.is_set():
      sm.update(200)
      source = latest_gps_source(sm)
      if source is None:
        continue
      gps = sm[source]
      location = {
        "type": "vehicleLocation",
        "latitude": float(gps.latitude),
        "longitude": float(gps.longitude),
        "bearingDeg": float(gps.bearingDeg),
        "speed": float(gps.speed),
        "horizontalAccuracy": float(gps.horizontalAccuracy),
        "satelliteCount": int(gps.satelliteCount),
        "source": source,
      }
      self.last_location = location
      with self.clients_lock:
        clients = [(conn, send_lock) for conn, send_lock in self.clients.items()
                   if conn in self.v1_clients]
      for conn, _ in clients:
        try:
          self.send_json(conn, location)
        except OSError:
          pass

  def discovery_loop(self) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind(("", DISCOVERY_PORT))
    sock.settimeout(1.0)
    LOGGER.warning("phone_navi discovery listening on UDP %d", DISCOVERY_PORT)
    last_beacon = 0.0
    while not self.stop_event.is_set():
      # Carrot Navi v2 App listens for the receiver address on UDP 7705.
      now = time.monotonic()
      if now - last_beacon >= 1.0:
        last_beacon = now
        if self.local_ip:
          try:
            beacon = json.dumps({"ip": self.local_ip, "navi_debug": 0}).encode("utf-8")
            sock.sendto(beacon, ("255.255.255.255", DISCOVERY_PORT))
          except OSError:
            pass
      try:
        data, address = sock.recvfrom(4096)
      except socket.timeout:
        continue
      payload = _safe_json(data)
      if not payload or payload.get("service") != SERVICE or payload.get("type") != "discover":
        continue
      probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
      try:
        probe.connect(address)
        local_ip = probe.getsockname()[0]
      except OSError:
        local_ip = ""
      finally:
        probe.close()
      reply = {
        "service": SERVICE,
        "version": 1,
        "type": "device",
        "device_id": self.device_id,
        "name": self.hostname,
        "ip": local_ip,
        "ws_port": WEBSOCKET_PORT,
      }
      try:
        sock.sendto(json.dumps(reply, ensure_ascii=False).encode("utf-8"), address)
      except OSError:
        pass

  def load_state(self) -> dict[str, dict[str, Any] | None]:
    state: dict[str, dict[str, Any] | None] = {"destination": None, "route": None, "instruction": None}
    try:
      saved = json.loads(STATE_PATH.read_text(encoding="utf-8"))
      for key in state:
        if isinstance(saved.get(key), dict):
          state[key] = saved[key]
      legacy = saved.get("last_message")
      if isinstance(legacy, dict):
        legacy_type = legacy.get("type")
        if legacy_type == "destination" and state["destination"] is None:
          state["destination"] = legacy
        elif legacy_type == "navRoute" and state["route"] is None:
          state["route"] = legacy
        elif legacy_type == "navInstruction" and state["instruction"] is None:
          state["instruction"] = legacy
    except (OSError, ValueError, TypeError):
      pass
    return state

  def save_state(self, payload: dict[str, Any]) -> None:
    message_type = payload.get("type")
    if message_type == "destination":
      self.state["destination"] = payload
    elif message_type == "navRoute":
      self.state["route"] = payload
    elif message_type == "navInstruction":
      self.state["instruction"] = payload
    try:
      tmp = STATE_PATH.with_suffix(".tmp")
      data = {"updated_at": time.time(), **self.state}
      tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
      os.replace(tmp, STATE_PATH)
    except OSError:
      LOGGER.exception("failed to save phone navigation state")

  def clear_navigation(self) -> None:
    self.publisher.clear()
    self.state = {"destination": None, "route": None, "instruction": None}
    try:
      tmp = STATE_PATH.with_suffix(".tmp")
      data = {"updated_at": time.time(), **self.state}
      tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
      os.replace(tmp, STATE_PATH)
    except OSError:
      LOGGER.exception("failed to clear phone navigation state")
    self.params.remove("NavDestination")
    self.params.put_bool("NavigationEnabled", False, block=True)

  def restore_state(self) -> None:
    destination = self.state.get("destination")
    if isinstance(destination, dict):
      longitude = float(destination.get("longitude") or 0.0)
      latitude = float(destination.get("latitude") or 0.0)
      if longitude != 0.0 and latitude != 0.0:
        self.params.put("NavDestination", {
          "name": str(destination.get("name") or ""),
          "longitude": longitude,
          "latitude": latitude,
        }, block=True)
    route = self.state.get("route")
    if isinstance(route, dict) and isinstance(route.get("coordinates"), list):
      try:
        self.publisher.publish_route(route["coordinates"])
      except ValueError:
        pass
    instruction = self.state.get("instruction")
    if isinstance(instruction, dict):
      self.publisher.publish_instruction(instruction)

  def handle_client(self, conn: socket.socket, address: tuple[str, int]) -> None:
    try:
      conn.settimeout(10)
      request = bytearray()
      while b"\r\n\r\n" not in request and len(request) < 16384:
        chunk = conn.recv(4096)
        if not chunk:
          return
        request.extend(chunk)
      path = _handshake(conn, bytes(request))
      if path is None:
        return
      conn.settimeout(None)

      # Carrot Navi v2: control + JSON item sockets
      if path.startswith("/api/navi/ws/v2/control/"):
        app_version = path.rstrip("/").rsplit("/", 1)[-1]
        LOGGER.warning("phone_navi v2 control connected: %s (%s)", address, app_version)
        self._v2_control_loop(conn, app_version)
        return
      if path.startswith("/api/navi/ws/v2/json/"):
        parts = [part for part in path.split("/") if part]
        if len(parts) >= 7:
          session_id, name = parts[-2], parts[-1]
          LOGGER.warning("phone_navi v2 json connected: %s/%s", address, name)
          self._v2_json_loop(conn, session_id, name)
        return
      if path.startswith("/api/navi/ws/v2/image/") or path.startswith("/api/navi/ws/v2/render/"):
        # The v2 manifest disables image/render streams on this branch.
        return
      if not path.startswith("/api/phone-navi/v1"):
        return

      with self.clients_lock:
        self.clients[conn] = threading.Lock()
        self.v1_clients.add(conn)
      self._mark_client()
      LOGGER.warning("phone_navi client connected: %s", address)
      map_info = {"encoding": "jpeg", "width": MAP_WIDTH, "height": MAP_HEIGHT, "fps": 5}
      self.send_json(conn, {"type": "welcome", "protocol": 1, "device_id": self.device_id, "map": map_info})
      self.publisher.resend_last()
      if self.publisher.last_route is not None:
        self.send_json(conn, {"type": "navRouteAck", "count": len(self.publisher.last_route)})
      if self.publisher.last_instruction is not None:
        self.send_json(conn, {"type": "navInstructionAck"})
      if self.last_location is not None:
        self.send_json(conn, self.last_location)
      while not self.stop_event.is_set():
        opcode, data = _read_frame(conn)
        if opcode == 0x8:
          break
        if opcode == 0x9:
          _send_frame(conn, 0xA, data)
          continue
        if opcode == 0x2:
          self.map_publisher.submit(data)
          continue
        if opcode != 0x1:
          continue
        payload = _safe_json(data)
        if payload is None:
          continue
        message_type = str(payload.get("type") or "")
        self.save_state(payload)
        self._mark_rx()
        if message_type == "hello":
          self.send_json(conn, {"type": "helloAck", "protocol": 1, "map": map_info})
        elif message_type == "destination":
          destination = {
            "name": str(payload.get("name") or ""),
            "longitude": float(payload.get("longitude") or 0.0),
            "latitude": float(payload.get("latitude") or 0.0),
          }
          if destination["longitude"] != 0.0 and destination["latitude"] != 0.0:
            self.params.put("NavDestination", destination, block=True)
          self.params.put_bool("NavigationEnabled", True, block=True)
          self.send_json(conn, {"type": "destinationAck"})
        elif message_type == "navRoute":
          coordinates = payload.get("coordinates") or []
          self.publisher.publish_route(coordinates)
          self.send_json(conn, {"type": "navRouteAck", "count": len(coordinates)})
        elif message_type == "navInstruction":
          self.publisher.publish_instruction(payload)
          self.send_json(conn, {"type": "navInstructionAck"})
        elif message_type == "navigationStop":
          self.clear_navigation()
          self.send_json(conn, {"type": "navigationStopAck"})
        else:
          self.send_json(conn, {"type": "error", "message": f"unsupported type: {message_type}"})
    except Exception as exc:
      LOGGER.warning("phone_navi client disconnected: %s", exc)
    finally:
      with self.clients_lock:
        self.clients.pop(conn, None)
        self.v1_clients.discard(conn)
      self._mark_client()   # 断开时刻也算一次活动：重连宽限从这里开始算
      try:
        conn.close()
      except OSError:
        pass
      LOGGER.warning("phone_navi client closed: %s", address)

  def websocket_loop(self) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("", WEBSOCKET_PORT))
    sock.listen(4)
    LOGGER.warning("phone_navi WebSocket listening on TCP %d", WEBSOCKET_PORT)
    while not self.stop_event.is_set():
      try:
        conn, address = sock.accept()
      except OSError:
        break
      threading.Thread(target=self.handle_client, args=(conn, address), daemon=True).start()
    sock.close()


def main() -> None:
  logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
  server = PhoneNaviServer()
  discovery = threading.Thread(target=server.discovery_loop, daemon=True)
  discovery.start()
  try:
    server.websocket_loop()
  except KeyboardInterrupt:
    pass
  finally:
    server.stop_event.set()


if __name__ == "__main__":
  main()
