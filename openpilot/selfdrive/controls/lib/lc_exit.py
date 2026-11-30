import time

from openpilot.cereal import log

LaneChangeDirection = log.LaneChangeDirection

# 变道退出原因：Off 发生的那一帧记录，经 modelV2.meta -> 7705 JSON 下发 App。
# App 只对 1/2 保留干预冷却和语音，其余按快速重试处理，0 表示已清除。
LC_EXIT_NONE = 0
LC_EXIT_DRIVER_STEER = 1       # 反方向方向盘扭矩，真干预
LC_EXIT_DRIVER_SIGNAL = 2      # 驾驶员拨杆/转向灯取消
LC_EXIT_APP_EXPIRED = 3        # App 虚拟转向灯/短脉冲到期
LC_EXIT_SPEED_LOW = 4
LC_EXIT_NOT_ELIGIBLE = 5
LC_EXIT_BLOCKED = 6
LC_EXIT_NO_PROGRESS = 7
LC_EXIT_COMPLETED = 8
# App 是 5~20Hz 收 7705，锁存 10s 足够它读到；下一条命令成功触发时立即清除。
LC_EXIT_LATCH_S = 10.0

DRIVER_REASONS = (LC_EXIT_DRIVER_STEER, LC_EXIT_DRIVER_SIGNAL)


class LcExitLatch:
  """Off 那一帧的原因 + 递增序号，seq 让 App 能识别又结束了一次。"""

  def __init__(self):
    self.reason = LC_EXIT_NONE
    self.seq = 0
    self.mono = 0.0

  def set(self, reason):
    if reason == LC_EXIT_NONE:
      return
    self.reason = reason
    self.seq = (self.seq + 1) & 0xffffffff
    self.mono = time.monotonic()

  def clear(self):
    self.reason = LC_EXIT_NONE
    self.mono = 0.0

  def tick(self):
    """锁存超时自动清除；下一条命令触发时由 desire_helper 主动 clear()。"""
    if self.reason != LC_EXIT_NONE and time.monotonic() - self.mono > LC_EXIT_LATCH_S:
      self.clear()

  @staticmethod
  def steer_cancel(carstate, direction):
    """反向方向盘扭矩 = 驾驶员真干预（同向扭矩是变道许可，不算）。"""
    return bool(carstate.steeringPressed and (
      (carstate.steeringTorque < 0 and direction == LaneChangeDirection.left) or
      (carstate.steeringTorque > 0 and direction == LaneChangeDirection.right)))


def release_remote_command(remote, reason):
  """真干预只留 1 秒保护窗，等 App 看到原因并暂停保活；完成/超时立即放行。"""
  if remote is None:
    return
  if reason in DRIVER_REASONS:
    remote.suppress_for(1.0)
  else:
    remote.clear_suppression()


def write_meta(meta, latch):
  meta.laneChangeExitReason = latch.reason
  meta.laneChangeExitSeq = latch.seq


def read_meta(meta):
  return int(meta.laneChangeExitReason), int(meta.laneChangeExitSeq)
