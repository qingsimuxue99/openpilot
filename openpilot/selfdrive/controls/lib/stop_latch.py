"""停车锁存：把「逐帧判停」变成「停住后必须出现主动证据才放行」。

背景
----
原来的 stopping 状态完全由 should_stop 逐帧驱动：规划抖一下 -> should_stop 变假
-> 立刻退出 stopping -> 蠕行扭矩把车推着走。红灯前**没有前车**时尤其明显，
因为 should_stop 的三条判据里有两条依赖 lead（d_rel / v_lead），此时只剩弱判据。

做法
----
不新增任何判停规则，只消费 planner 已经算好的 should_stop（它已包含
should_start_from_plan 的否决）。车真正停住后进入锁存，锁存期间禁止退出
stopping，直到出现下面任一主动证据：

  * 驾驶员踩油门 / 踩刹车（接管）
  * 规划给出持续的正加速度（>= release_accel 且持续 release_time）
  * 车辆已经在移动（v >= v_release，蠕行/溜车兜底）

于是：模型抖动不会松刹车；真要起步时也不会被压住。

为什么用「规划加速度」而不是「前车速度」
----------------------------------------
LongControl.update() 只拿得到 carState 与 a_target，没有 SubMaster，
看不到 radarState.leadOne。前车起步时 planner 的 a_target 会随之抬升，
因此用 a_target 的持续正值作为等价证据，避免为加判断而改动 controlsd
的调用签名（进一步减少对 upstream 的改动）。
"""

from openpilot.common.realtime import DT_CTRL

# 进入锁存的门槛
LATCH_ENGAGE_V = 0.1        # m/s    低于此速度才认为「真的停住了」
LATCH_ENGAGE_TIME = 0.2     # s      持续这么久才锁存，躲开减速末端的瞬时低点

# 释放锁存的证据
LATCH_RELEASE_V = 0.2       # m/s    车已经动起来 -> 没必要继续拦
LATCH_RELEASE_ACCEL = 0.3   # m/s^2  规划要求这么强的加速才算「真要起步」
LATCH_RELEASE_TIME = 0.5    # s      且要持续这么久，避免规划抖一下就放行


class StopHoldLatch:
  """停住之后锁住 stopping 状态，直到出现主动起步证据。

  update() 返回 True 表示「本帧应当保持停车」，调用方据此抑制
  starting_condition（即禁止退出 stopping）。
  """

  def __init__(self,
               engage_v: float = LATCH_ENGAGE_V,
               engage_time: float = LATCH_ENGAGE_TIME,
               release_v: float = LATCH_RELEASE_V,
               release_accel: float = LATCH_RELEASE_ACCEL,
               release_time: float = LATCH_RELEASE_TIME):
    self.engage_v = engage_v
    self.engage_time = engage_time
    self.release_v = release_v
    self.release_accel = release_accel
    self.release_time = release_time

    self.latched = False
    self._stop_time = 0.0      # 已停住的累计时间
    self._accel_time = 0.0     # 规划要求加速的累计时间

  def reset(self) -> None:
    self.latched = False
    self._stop_time = 0.0
    self._accel_time = 0.0

  def update(self, should_stop: bool, v_ego: float, a_target: float,
             gas_pressed: bool, brake_pressed: bool, dt: float = DT_CTRL) -> bool:
    """返回 True = 保持停车（禁止退出 stopping）。"""

    if self.latched:
      # 驾驶员接管：立即放行（同时清掉锁存，避免松刹车后又锁回去）
      if gas_pressed or brake_pressed:
        self.reset()
        return False

      # 车已经在动（蠕行/坡道），继续拦没有意义
      if v_ego > self.release_v:
        self.reset()
        return False

      # 规划持续要求加速 -> 视为绿灯/前车起步
      if a_target >= self.release_accel:
        self._accel_time += dt
        if self._accel_time >= self.release_time:
          self.reset()
          return False
      else:
        self._accel_time = 0.0

      return True

    # 未锁存：只在「规划要停」且「真的停住了」时才进入
    if should_stop and v_ego < self.engage_v:
      self._stop_time += dt
      if self._stop_time >= self.engage_time:
        self.latched = True
        self._accel_time = 0.0
        return True
    else:
      self._stop_time = 0.0

    return False
