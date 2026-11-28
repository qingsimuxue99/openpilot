"""AmapNavi 外挂 App 的变道命令 -> DesireHelper 的桥接。

数据流：
  App --(UDP 4211 / 7706)--> amapnavi 进程(写入 JSON) -->
  本模块轮询 -> DesireHelper.update()

DesireHelper 位于 controls 循环里，只拿得到 carState，没有自己的
SubMaster，所以用文件传递命令，避免为一条命令去改 modeld 的订阅。

语义（与 carrot 一致）：App 下发的 LANECHANGE 只当作「一次虚拟转向灯
按键」，只产生变道请求；能否真正变道仍由速度/盲区/ALC/扭矩等条件决定。
FORCELEFT/FORCERIGHT 额外跳过最低变道车速，供低速/静止测试使用。
"""

import json
import os
import time

from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL

LaneChangeDirection = log.LaneChangeDirection

# App 下发的命令落盘位置（由 amapnavi 进程写入）
REMOTE_CMD_FILE = os.getenv("AMAP_NAV_CMD", "/data/amapnav_cmd.json")
# 一条命令维持多久（秒）：覆盖 ALC 最长 3s 延时 + 0.5s 启动窗口
# 真正进入 laneChangeStarting 时会调用 release() 提前释放，避免重复触发。
REMOTE_HOLD_S = 5.0
# 每隔多少帧读一次文件（不需要 100Hz）
POLL_FRAMES = 10

_NONE = LaneChangeDirection.none


class RemoteLaneChangeCommand:
  """把命令文件里的 LANECHANGE 转成一次有超时的「虚拟转向灯方向」。"""

  def __init__(self, cmd_file: str = REMOTE_CMD_FILE, hold_s: float = REMOTE_HOLD_S,
               poll_frames: int = POLL_FRAMES):
    self.cmd_file = cmd_file
    self.hold_s = hold_s
    self.poll_frames = max(1, int(poll_frames))

    self._dir = _NONE
    self._force = False
    self._timer = 0.0
    self._index = None
    self._frame = 0

  # ---------------------------------------------------------------- 内部
  def _poll(self) -> None:
    self._frame += 1
    if self._frame % self.poll_frames != 0:
      return
    try:
      with open(self.cmd_file, encoding="utf-8") as f:
        data = json.load(f)
    except (OSError, ValueError):
      return

    index = data.get("index")
    if index is None:
      # 兼容没有 index 的旧 App：用文件 mtime 作为一次性索引
      try:
        index = int(os.path.getmtime(self.cmd_file) * 1000)
      except OSError:
        return
    try:
      index = int(index)
    except (TypeError, ValueError):
      pass

    if self._index is None:
      # 首次读到：只有文件是刚写入的才执行；旧命令只记索引不重放。
      # 注意先检查 freshness 再记索引，否则同一 index 的新命令会被永久吞掉。
      if not self._is_fresh():
        return
      self._index = index
    elif index == self._index:
      return
    else:
      self._index = index

    if str(data.get("cmd", "")).upper() != "LANECHANGE":
      return
    arg = str(data.get("arg", "")).upper()
    if arg in ("LEFT", "FORCELEFT"):
      self._dir = LaneChangeDirection.left
    elif arg in ("RIGHT", "FORCERIGHT"):
      self._dir = LaneChangeDirection.right
    else:
      return
    self._force = arg.startswith("FORCE")
    self._timer = self.hold_s

  def _is_fresh(self) -> bool:
    """命令文件是不是刚写进来的（hold_s 以内）。"""
    try:
      return (time.time() - os.path.getmtime(self.cmd_file)) <= self.hold_s
    except OSError:
      return False

  # ---------------------------------------------------------------- 对外
  @property
  def force(self) -> bool:
    """当前远程命令是否要求跳过最低变道车速。"""
    return self._force

  def release(self) -> None:
    """变道已进入 laneChangeStarting，释放虚拟转向灯，避免重复触发。"""
    self._dir = _NONE
    self._force = False
    self._timer = 0.0

  def update(self, carstate, dt: float = DT_MDL) -> int:
    """推进一步，返回本帧应采用的变道方向。

    真实转向灯优先（已单边点亮时），其次才是外挂命令；
    都没有意图时返回 ``LaneChangeDirection.none``。
    """
    self._poll()

    if self._timer > 0.0:
      self._timer = max(0.0, self._timer - dt)
      if self._timer == 0.0:
        self._dir = _NONE
        self._force = False

    if carstate.leftBlinker and not carstate.rightBlinker:
      self._force = False
      return LaneChangeDirection.left
    if carstate.rightBlinker and not carstate.leftBlinker:
      self._force = False
      return LaneChangeDirection.right
    return self._dir
