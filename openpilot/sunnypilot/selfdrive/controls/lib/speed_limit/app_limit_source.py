"""
把 App（导航）下发的道路限速接到 SP 的限速功能。

数据链路：
  App --UDP 7706--> carrot_man 进程 --> carrotMan cereal --> 本模块
    --> SpeedLimitResolver --> longitudinalPlanSP --> UI 限速图标 / 限速辅助(SLA)

为什么单独一个源：SpeedLimitResolver 原本只有 car（车机相机识别）和 map
（离线地图）两个源，车上没有相机识别、mapd 也没数据时限速功能一直是空的。
导航 App 给的是道路真实限速，这里作为第三个源 app 接入，优先级最高。

字段口径（carrot_man 已做过归一）：
  * nRoadLimitSpeed  道路限速 km/h（>200 表示 (v-20)/10、120 修正为 115）
  * xSpdLimit        SDI 限速 km/h（区间/流动测速），>0 时更具体
  * xSpdDist         到 SDI 限速点的距离 m
  * vehicleNaviActive 数据新鲜度（App 超过约 3 秒没下发则为 False）
"""
import time

import openpilot.cereal.messaging as messaging
from openpilot.common.constants import CV

STALE_TIMEOUT = 3.0   # 超过 3 秒没新数据就认为限速失效


class AppLimitSource:
  """独立订阅 carrotMan。

  不去改 plannerd 的 SubMaster 服务列表 —— 本模块自带订阅，
  resolver 每帧调用 update() 即可拿到最新值。
  """

  def __init__(self):
    self.sm = messaging.SubMaster(['carrotMan'])
    self.limit_ms = 0.0      # 限速 (m/s)
    self.distance_m = 0.0    # 到限速点距离 (m)
    self._last_rx = 0.0

  def update(self) -> tuple[float, float]:
    """取一次最新值，返回 (限速 m/s, 距离 m)；无效时 (0, 0)。"""
    self.sm.update(0)

    if self.sm.updated['carrotMan']:
      self._last_rx = time.monotonic()
      cm = self.sm['carrotMan']

      sdi_kph = int(cm.xSpdLimit)
      road_kph = int(cm.nRoadLimitSpeed)

      if not cm.vehicleNaviActive:
        # App 断开：清掉限速，图标会退回灰色 ---
        self.limit_ms = 0.0
        self.distance_m = 0.0
      elif sdi_kph > 0:
        # SDI（区间/流动测速）更具体，带距离
        self.limit_ms = sdi_kph * CV.KPH_TO_MS
        self.distance_m = float(cm.xSpdDist)
      elif road_kph > 0:
        # 道路限速：当前就在限速路段，距离 0
        self.limit_ms = road_kph * CV.KPH_TO_MS
        self.distance_m = 0.0
      else:
        self.limit_ms = 0.0
        self.distance_m = 0.0

    elif self._last_rx and time.monotonic() - self._last_rx > STALE_TIMEOUT:
      self.limit_ms = 0.0
      self.distance_m = 0.0

    return self.limit_ms, self.distance_m


# 进程内单例：resolver 在 plannerd 进程里通过它取 App 限速
app_limit_source = AppLimitSource()
