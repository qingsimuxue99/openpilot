#!/usr/bin/env python3
"""手机 GPS 的 UI 标识（蓝字 "GPS"）。

**为什么需要这个**：``onroad/hud_renderer.py`` 里那颗绿 "GPS" 只看
``gpsLocation`` / ``gpsLocationExternal`` 的 ``hasFix``，也就是 C3 自带的
Quectel GNSS（qcomgpsd）或外接 ublox（ubloxd）。手机通过 carrot 服务发上来的定位
只会进 ``selfdrive/carrot/gps_sources.py`` 的 GPSSources，最终发布成
``carrotMan.xPosLat/xPosLon/positionSource``，**不会写任何 gpsLocation***，
所以"手机有定位、车机自己没定位"时屏幕上什么都不显示。

这里的做法：不动 upstream 的判定逻辑，只补一个独立标识：
* 车机 GPS 有 fix            → 不画（交给原来那颗绿字，即 C3 优先）
* 车机没 fix、手机定位新鲜   → 画蓝 "GPS"

数据来源（都已存在，无需改 CP 的 GPS 链路）：
* ``carrotMan.positionSource``：GPSSources 选中的来源，手机是 ``phone`` /
  ``external_navi``（见 ``selfdrive/carrot/gps_sources.py`` 的 PRIORITY）
* ``carrotMan.positionMonoTime``：融合后位置的单调时钟（ns），
  ``carrot_serv.py`` 里是 ``int(self.position_mono_time * 1e9)``

改动生效方式：manager 启动时会 preimport UI 模块，**只重启 selfdrive.ui.ui
不会加载本模块**，改完要重启 manager / ``sudo reboot``（同 amapnavi_overlay.py）。
"""
from __future__ import annotations

import time

import pyray as rl

# 手机来源的名字（与 selfdrive/carrot/gps_sources.py 的 PRIORITY 保持一致）
PHONE_SOURCES = ("phone", "external_navi")

# 位置新鲜度：与 navigation/helpers.py 里 carrotMan 位置的判据一致（2s）
FRESH_S = 2.0

# 蓝色：与绿色 GPS 明显区分，不用纯蓝以免夜间刺眼
BADGE_BLUE = rl.Color(60, 150, 255, 255)


def _ui_sm():
  """取 UI 的 SubMaster（延迟导入：本模块可脱离 UI 单独测试，也不引入循环依赖）"""
  from openpilot.selfdrive.ui.ui_state import ui_state
  return ui_state.sm


def device_gps_has_fix(sm=None) -> bool:
  """C3 自带 GPS 是否已定位（与 hud_renderer._gps_has_fix 同口径）"""
  if sm is None:
    try:
      sm = _ui_sm()
    except Exception:
      return False

  try:
    if bool(sm["gpsLocationExternal"].hasFix):
      return True
  except Exception:
    pass

  try:
    return bool(sm["gpsLocation"].hasFix)
  except Exception:
    pass

  return False


def phone_position_age() -> float | None:
  """手机定位距今秒数；来源不是手机 / 没有时间戳时返回 None"""
  try:
    cm = _ui_sm()["carrotMan"]
  except Exception:
    return None

  try:
    source = str(cm.positionSource)
  except Exception:
    return None

  if source not in PHONE_SOURCES:
    return None

  try:
    mono_ns = int(cm.positionMonoTime)
  except Exception:
    return None

  if mono_ns <= 0:
    return None

  age = time.monotonic() - mono_ns * 1e-9
  return age if age >= 0.0 else None


def phone_gps_active() -> bool:
  """手机定位是否可用（来源是手机且新鲜）"""
  age = phone_position_age()
  return age is not None and age <= FRESH_S


def draw_phone_gps_badge(x: float, y: float, size: int, font, draw_text) -> bool:
  """车机没定位但手机定位新鲜时，画蓝色 "GPS"。

  ``draw_text`` 传 hud_renderer 里的 ``draw_text_ui_style``，保持字体/描边一致。
  返回是否真的画了（供测试断言）。
  """
  if not phone_gps_active():
    return False

  if device_gps_has_fix():
    return False

  draw_text(
    "GPS", x, y, size, BADGE_BLUE,
    font=font,
    border_width=2.0,
    shadow_offset=4.0,
    align="center_bottom",
  )
  return True
