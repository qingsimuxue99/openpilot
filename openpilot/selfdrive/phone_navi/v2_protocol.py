"""Carrot Navi WebSocket v2 protocol, receiver side.

Only the control and JSON-item parts are implemented here.  Image/render
streams are advertised in the full catalog (the App requires all 28 entries)
but are disabled, so this branch does not need aiohttp, H.264 or JPEG decode.
"""

from __future__ import annotations

import copy
import secrets
import threading
from typing import Any

PROTOCOL_VERSION = 2
CATALOG_REVISION = 1

JSON_NAMES = (
  "vehicle", "guidance_current", "guidance_next", "lane_current",
  "lane_ahead", "speed", "traffic_signal", "crossroad", "route",
  "navigation_status", "app_status", "camera_state", "composition_state",
)
IMAGE_NAMES = (
  "tbt_current_compact", "tbt_current_full", "tbt_next",
  "traffic_signal", "lane_top", "lane_bottom",
  "safety_primary", "safety_secondary", "safety_section",
  "crossroad_minimized", "crossroad_expanded",
  "center_tbt_icon", "center_tbt_text", "center_tbt_fee",
)
RENDER_NAMES = ("map_main",)
CATALOG = tuple(
  [("json", name) for name in JSON_NAMES]
  + [("image", name) for name in IMAGE_NAMES]
  + [("render", name) for name in RENDER_NAMES]
)
CATALOG_SET = frozenset(CATALOG)


def _stream_params(kind: str, name: str = "") -> dict[str, Any]:
  if kind == "json":
    return {
      "delivery_mode": "on_change",
      "interval_ms": 1000,
      "stale_timeout_ms": 10000,
    }
  if kind == "image":
    params = {
      "format": "png",
      "max_fps": 5,
      "stale_timeout_ms": 15000,
    }
    if name.startswith("crossroad_"):
      params["theme"] = "auto"
    return params
  return {
    "composition": "map_route_vehicle",
    "width": 960,
    "height": 540,
    "dpi": 360,
    "fps": 10,
    "jpeg_quality": 75,
    "codec": "h264",
    "h264_bitrate_kbps": 3000,
    "h264_keyframe_interval_sec": 2,
    "camera_mode": "app_sync",
    "map_theme": "auto",
    "map_type": "normal",
    "zoom": 11.0,
    "tilt": 50.0,
    "bearing": 0.0,
    "follow_vehicle_bearing": True,
    "fov": 40.0,
    "screen_center_y_ratio": 0.80,
    "follow_vehicle": True,
    "center_latitude": None,
    "center_longitude": None,
    "stale_timeout_ms": 5000,
  }


def build_manifest(session_id: str, revision: int = 1) -> dict[str, Any]:
  streams = []
  for handle, (kind, name) in enumerate(CATALOG, start=1):
    streams.append({
      "kind": kind,
      "name": name,
      # Image/render disabled: this receiver only consumes structured data.
      "schema_version": 1,
      "stream_handle": handle,
      "enabled": kind == "json",
      "params": _stream_params(kind, name),
    })
  return {
    "type": "subscription_manifest",
    "protocol_version": PROTOCOL_VERSION,
    "session_id": session_id,
    "revision": revision,
    "metrics_enabled": False,
    "limit_adjustments": [],
    "streams": streams,
  }


class V2Protocol:
  """Per-server v2 session state (one App connection at a time)."""

  def __init__(self) -> None:
    self.lock = threading.Lock()
    self.session_id: str | None = None
    self.app_version = ""
    self.manifest: dict[str, Any] | None = None
    self.records: dict[str, dict[str, Any]] = {}

  def negotiate(self, payload: dict[str, Any], app_version: str) -> dict[str, Any]:
    if payload.get("type") != "requirements_query" or payload.get("protocol_version") != PROTOCOL_VERSION:
      raise ValueError("invalid v2 requirements query")
    try:
      revision = int(payload.get("catalog_revision"))
    except (TypeError, ValueError):
      raise ValueError("invalid v2 catalog revision")
    if revision != CATALOG_REVISION:
      raise ValueError("unsupported v2 catalog revision")

    offered = payload.get("streams")
    if not isinstance(offered, list) or len(offered) != len(CATALOG):
      raise ValueError("v2 catalog must contain exactly 28 items")
    keys = []
    for stream in offered:
      if not isinstance(stream, dict) or stream.get("schema_version") != 1:
        raise ValueError("invalid v2 catalog entry")
      keys.append((str(stream.get("kind")), str(stream.get("name"))))
    if len(set(keys)) != len(keys) or set(keys) != CATALOG_SET:
      raise ValueError("v2 app catalog does not match receiver")

    with self.lock:
      self.session_id = secrets.token_hex(8)
      self.app_version = str(app_version or "")
      self.manifest = build_manifest(self.session_id)
      self.records.clear()
      return copy.deepcopy(self.manifest)

  def apply_manifest(self, payload: dict[str, Any]) -> None:
    if payload.get("type") != "manifest_applied":
      raise ValueError("invalid manifest result")
    if payload.get("protocol_version") != PROTOCOL_VERSION:
      raise ValueError("invalid manifest protocol version")
    with self.lock:
      if self.session_id is None or payload.get("session_id") != self.session_id:
        raise ValueError("manifest session mismatch")

  def update_item(self, name: str, payload: dict[str, Any]) -> tuple[Any, bool] | None:
    if name not in JSON_NAMES:
      raise ValueError("unknown v2 JSON item")
    if payload.get("type") != "item_update" or payload.get("protocol_version") != PROTOCOL_VERSION:
      raise ValueError("invalid v2 item envelope")
    if payload.get("kind") != "json" or payload.get("name") != name:
      raise ValueError("v2 item path mismatch")
    with self.lock:
      if self.session_id is None or payload.get("session_id") != self.session_id:
        raise ValueError("v2 item session mismatch")
    present = payload.get("present")
    if not isinstance(present, bool):
      raise ValueError("v2 item present must be boolean")
    if "value" not in payload:
      raise ValueError("v2 item missing value")
    value = payload.get("value")
    if present and value is None:
      raise ValueError("present v2 item cannot be null")
    if not present and value is not None:
      raise ValueError("absent v2 item must be null")
    with self.lock:
      self.records[name] = {
        "present": present,
        "value": copy.deepcopy(value) if present else None,
        "sequence": payload.get("sequence", 0),
        "source_timestamp_ms": payload.get("source_timestamp_ms", 0),
      }
    return (copy.deepcopy(value) if present else None, present)

  def latest(self, name: str) -> Any:
    with self.lock:
      record = self.records.get(name)
      return None if record is None or not record["present"] else copy.deepcopy(record["value"])
