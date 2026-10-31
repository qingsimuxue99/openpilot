"""AmapNavi 外挂 App 的变道命令 -> DesireHelper 的桥接。

数据流：
  App --(UDP 4211)--> amapnavi 进程(protocol.update_command) --(写 JSON)-->
  本模块轮询 -> DesireHelper.update()

之所以用文件而不是 cereal：DesireHelper 位于 controls 循环里，只拿到 carState，
没有自己的 SubMaster，用文件传递是对 upstream 侵入最小的方式。

设计目标：**尽量不改 upstream 文件**。所有轮询、去重、超时、优先级逻辑都放在
本模块，``desire_helper.py`` 里只保留三处最小改动：
  1) import 本模块
  2) 构造阶段挂一个实例
  3) update() 里取一次 remote_dir，参与 one_blinker 判断与方向选择

语义（与 carrot 一致）：App 下发的 LANECHANGE 只当作「一次虚拟转向灯按键」，
只产生变道请求；能否真正变道仍由 upstream 的速度/盲区/ALC/扭矩等条件决定，
本模块不绕过任何安全检查。
"""

import json
import os
import time

from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL

LaneChangeDirection = log.LaneChangeDirection

# App 下发的命令落盘位置（由 amapnavi 进程的 protocol.update_command() 写入）
REMOTE_CMD_FILE = os.getenv("AMAP_NAV_CMD", "/data/amapnav_cmd.json")
# 一条命令维持多久（秒）：覆盖一次完整的变道请求过程
REMOTE_HOLD_S = 3.0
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
    self._timer = 0.0
    self._index = None      # None = 还没读过；首读默认只同步索引，避免重放旧命令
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
      return
    if self._index is None:
      # 首次读到：一般只记下索引，避免开机时把上次残留的老命令重放一遍。
      # 但如果文件是刚写进来的（App 在这之前几秒内下发的），说明命令是新的，
      # 照常执行 —— 否则设备/controls 每次重启后，App 发的第一条变道命令
      # 都会被这里吞掉，要按第二次才有反应。
      self._index = index
      if not self._is_fresh():
        return
    elif index == self._index:       # 同一条命令不重复触发
      return
    else:
      self._index = index

    if str(data.get("cmd", "")).upper() != "LANECHANGE":
      return
    arg = str(data.get("arg", "")).upper()
    if arg == "LEFT":
      self._dir = LaneChangeDirection.left
    elif arg == "RIGHT":
      self._dir = LaneChangeDirection.right
    else:
      return
    self._timer = self.hold_s

  def _is_fresh(self) -> bool:
    """命令文件是不是刚写进来的（hold_s 以内），用来区分新命令和开机残留。"""
    try:
      return (time.time() - os.path.getmtime(self.cmd_file)) <= self.hold_s
    except OSError:
      return False

  # ---------------------------------------------------------------- 对外
  def update(self, carstate, dt: float = DT_MDL) -> int:
    """推进一帧，返回本帧应采用的变道方向。

    真实转向灯优先（左/右单边点亮时），其次才是外挂命令；
    都没有意图时返回 ``LaneChangeDirection.none``。
    """
    self._poll()

    if self._timer > 0.0:
      self._timer = max(0.0, self._timer - dt)
      if self._timer == 0.0:
        self._dir = _NONE

    if carstate.leftBlinker and not carstate.rightBlinker:
      return LaneChangeDirection.left
    if carstate.rightBlinker and not carstate.leftBlinker:
      return LaneChangeDirection.right
    return self._dir
