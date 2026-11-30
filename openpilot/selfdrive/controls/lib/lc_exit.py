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


class LcExitSourceTracker:
  """旁路记录"这一帧的转向灯是谁点的"，供 Off 那一刻判断原因码。

  大 FSM(egpucp/carrot-wip) 里不少 Off 是裸赋值，最后统一兜底成 NOT_ELIGIBLE(5)，
  App 就分不清"驾驶员关掉自己的转向灯"和"App 虚拟灯脉冲到期"。
  本类不参与任何判定，只记住上一帧的灯源。
  """

  def __init__(self):
    self.virtual = False       # 本帧的灯是 App/ATC 虚拟点亮的
    self.driver = False        # 本帧的灯是驾驶员自己的（车内 CAN 转向灯）
    self.prev_virtual = False
    self.prev_driver = False

  def update(self, *, virtual, driver):
    self.prev_virtual, self.prev_driver = self.virtual, self.driver
    self.virtual = bool(virtual) and not driver
    self.driver = bool(driver)

  def off_reason(self, *, below_speed=False, stalk=0):
    if below_speed:
      return LC_EXIT_SPEED_LOW
    if stalk:
      return LC_EXIT_DRIVER_SIGNAL
    # Off 发生的那一帧灯已经灭了，所以看上一帧是谁点的灯。
    if self.prev_virtual:
      return LC_EXIT_APP_EXPIRED
    if self.prev_driver:
      return LC_EXIT_DRIVER_SIGNAL
    return LC_EXIT_NOT_ELIGIBLE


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
