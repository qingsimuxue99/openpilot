"""AmapNavi 外挂 App 的变道命令 -> DesireHelper 的桥接。

数据流：
  App --(UDP 7706)--> carrot_man --> carrotMan cereal --> 本模块
  App --(UDP 4211)--> protocol --> /data/amapnav_cmd.json --> 本模块（旧通道兜底）

DesireHelper 位于 modeld，没有自己的 SubMaster；modeld 已经把
carrotMan 传进来，因此主路径不再经过文件。文件只保留给旧的 4211
cmd 通道，避免老 App 失效。

语义（与 carrot 一致）：App 下发的 LANECHANGE 只当作「一次虚拟转向灯
按键」，只产生变道请求；能否真正变道仍由速度/盲区/ALC/扭矩等条件决定。
FORCELEFT/FORCERIGHT 额外跳过最低变道车速，供低速/静止测试使用。

命令是短脉冲；进入 laneChangeStarting 后 release() 会屏蔽后续递增 index，
避免 App 的保活重发被当成第二次变道（carrot-wip 语义）。
"""

import json
import os
import time

from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL

LaneChangeDirection = log.LaneChangeDirection

# 旧 4211 通道的命令落盘位置（由 amapnavi 进程写入）
REMOTE_CMD_FILE = os.getenv("AMAP_NAV_CMD", "/data/amapnav_cmd.json")
# App 命令按短脉冲处理（carrot-wip 用 0.2s，这里留 0.5s 覆盖 ALC 启动抖动）。
# 进入 laneChangeStarting 后 release() 会清掉虚拟转向灯并开启屏蔽期，
# 期间的 App 保活/重发只更新 index、不重新触发变道。
REMOTE_HOLD_S = 0.5
# 执行期屏蔽时长：对齐 carrot-wip 的 AUTO_APP_WAIT_S，避免干预后 Off 保活被当成新请求。
REMOTE_BLOCK_S = 10.0
# 文件兜底通道每隔多少帧读一次（不需要 100Hz）
POLL_FRAMES = 10

_NONE = LaneChangeDirection.none


class RemoteLaneChangeCommand:
  """把 carrotMan 或旧命令文件里的 LANECHANGE 转成一次虚拟转向灯方向。"""

  def __init__(self, cmd_file: str = REMOTE_CMD_FILE, hold_s: float = REMOTE_HOLD_S,
               poll_frames: int = POLL_FRAMES):
    self.cmd_file = cmd_file
    self.hold_s = hold_s
    self.poll_frames = max(1, int(poll_frames))

    self._dir = _NONE
    self._force = False
    self._timer = 0.0
    self._file_index = None
    self._carrot_index = None
    self._frame = 0
    self._suppress_until = 0.0

  # ---------------------------------------------------------------- 内部
  def _apply(self, arg: str) -> bool:
    arg = str(arg or "").upper()
    if arg in ("LEFT", "FORCELEFT"):
      self._dir = LaneChangeDirection.left
    elif arg in ("RIGHT", "FORCERIGHT"):
      self._dir = LaneChangeDirection.right
    else:
      return False
    self._force = arg.startswith("FORCE")
    self._timer = self.hold_s
    return True

  def _consume_carrot(self, carrot_man) -> bool:
    """Consume a new carrotMan command. Return True if this source handled the frame."""
    if carrot_man is None:
      return False
    try:
      cmd = str(carrot_man.carrotCmd).upper()
    except Exception:
      return False
    if cmd != "LANECHANGE":
      return False
    try:
      index = int(carrot_man.carrotCmdIndex)
    except (TypeError, ValueError):
      return False

    if index == self._carrot_index:
      # Same command already consumed; suppress the legacy file path too.
      return True
    if self._carrot_index is None:
      # carrot_man 会一直以 5Hz 重发最后一条命令，所以进程刚起来时读到的那条可能是
      # 几分钟前的旧命令（App 早就松手了）。第一次只记索引、不执行，等索引真正变化
      # 才算新命令——与文件通道的 _is_fresh 同样的保护。
      self._carrot_index = index
      return True
    self._carrot_index = index
    if time.monotonic() < self._suppress_until:
      # 执行期/屏蔽期内的递增 index 只消费，不当成新请求（carrot-wip 语义）。
      return True
    self._apply(getattr(carrot_man, "carrotArg", ""))
    return True

  def _poll_file(self) -> None:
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

    if self._file_index is None:
      # 首次读到：只有文件是刚写入的才执行；旧命令只记索引不重放。
      # 注意先检查 freshness 再记索引，否则同一 index 的新命令会被永久吞掉。
      if not self._is_fresh():
        return
      self._file_index = index
    elif index == self._file_index:
      return
    else:
      self._file_index = index

    if str(data.get("cmd", "")).upper() != "LANECHANGE":
      return
    if time.monotonic() < self._suppress_until:
      # 文件兜底通道同理：屏蔽期内只更新索引，不重新触发。
      return
    self._apply(data.get("arg", ""))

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
    """变道已进入 laneChangeStarting，释放虚拟转向灯并屏蔽后续保活重发。"""
    self._dir = _NONE
    self._force = False
    self._timer = 0.0
    self._suppress_until = time.monotonic() + REMOTE_BLOCK_S

  def clear_suppression(self) -> None:
    """变道已结束：放行下一条 App 命令，完成后的连续变道不用等 10 秒。"""
    self._suppress_until = 0.0

  def suppress_for(self, seconds: float) -> None:
    """真干预后只留短保护窗，等 App 收到原因并暂停保活即可。"""
    self._suppress_until = time.monotonic() + seconds

  def update(self, carstate, carrot_man=None, dt: float = DT_MDL) -> int:
    """推进一步，返回本帧应采用的变道方向。

    真实转向灯优先（已单边点亮时），其次才是外挂命令；
    都没有意图时返回 ``LaneChangeDirection.none``。
    """
    if not self._consume_carrot(carrot_man):
      self._poll_file()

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
