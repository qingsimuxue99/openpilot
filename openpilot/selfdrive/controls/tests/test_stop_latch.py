from openpilot.common.test import OpenpilotTestCase

from openpilot.cereal import custom
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState, long_control_state_trans
from openpilot.selfdrive.controls.lib.stop_latch import StopHoldLatch

DT = 0.01


class TestStopHoldLatch(OpenpilotTestCase):

  def test_no_latch_while_moving(self):
    """还在走的时候不锁存，避免拖慢正常减速。"""
    latch = StopHoldLatch()
    for _ in range(100):
      assert latch.update(True, 1.0, -0.5, False, False, DT) is False

  def test_latch_after_really_stopped(self):
    """规划要停 + 真的停住了 -> 锁存。"""
    latch = StopHoldLatch()
    assert latch.update(True, 0.05, -0.5, False, False, DT) is False   # 未到时长
    held = False
    for _ in range(int(0.3 / DT)):
      held = latch.update(True, 0.02, -0.5, False, False, DT)
    assert held is True

  def test_hold_survives_should_stop_flicker(self):
    """红灯无前车：should_stop 抖动不能松刹车。"""
    latch = StopHoldLatch()
    for _ in range(int(0.5 / DT)):
      latch.update(True, 0.0, -0.5, False, False, DT)
    assert latch.latched

    # 规划抖成 "不停了"，但加速度仍为负、车没动 -> 继续保持
    for _ in range(300):
      assert latch.update(False, 0.0, -0.4, False, False, DT) is True
    assert latch.latched

  def test_release_on_gas(self):
    """驾驶员踩油门 -> 立即放行。"""
    latch = StopHoldLatch()
    for _ in range(int(0.5 / DT)):
      latch.update(True, 0.0, -0.5, False, False, DT)
    assert latch.latched
    assert latch.update(False, 0.0, -0.5, True, False, DT) is False
    assert not latch.latched

  def test_release_on_brake(self):
    latch = StopHoldLatch()
    for _ in range(int(0.5 / DT)):
      latch.update(True, 0.0, -0.5, False, False, DT)
    assert latch.update(False, 0.0, -0.5, False, True, DT) is False
    assert not latch.latched

  def test_release_on_sustained_accel(self):
    """规划持续要求加速 0.5s -> 放行（绿灯 / 前车起步）。"""
    latch = StopHoldLatch()
    for _ in range(int(0.5 / DT)):
      latch.update(True, 0.0, -0.5, False, False, DT)

    held = True
    for _ in range(int(0.6 / DT)):
      held = latch.update(False, 0.0, 0.5, False, False, DT)
    assert held is False
    assert not latch.latched

  def test_no_release_on_weak_accel(self):
    """规划只有微弱正加速度（模型抖动）-> 继续锁住。"""
    latch = StopHoldLatch()
    for _ in range(int(0.5 / DT)):
      latch.update(True, 0.0, -0.5, False, False, DT)
    for _ in range(int(2.0 / DT)):
      assert latch.update(False, 0.0, 0.2, False, False, DT) is True

  def test_release_when_already_moving(self):
    """车已经在动（蠕行/坡道）-> 锁存没有意义，放行。"""
    latch = StopHoldLatch()
    for _ in range(int(0.5 / DT)):
      latch.update(True, 0.0, -0.5, False, False, DT)
    assert latch.update(False, 0.3, -0.5, False, False, DT) is False
    assert not latch.latched

  def test_reset(self):
    latch = StopHoldLatch()
    for _ in range(int(0.5 / DT)):
      latch.update(True, 0.0, -0.5, False, False, DT)
    assert latch.latched
    latch.reset()
    assert not latch.latched
    assert latch.update(True, 0.0, -0.5, False, False, DT) is False


class TestStateTransWithHold(OpenpilotTestCase):

  def test_hold_blocks_exit(self):
    """hold=True 时即使 should_stop 变假也不退出 stopping。"""
    CP_SP = custom.CarParamsSP.new_message()
    assert long_control_state_trans(CP_SP, True, LongCtrlState.stopping,
                                    should_stop=False, brake_pressed=False,
                                    cruise_standstill=False, a_ego=0.0,
                                    hold=True) == LongCtrlState.stopping
    assert long_control_state_trans(CP_SP, True, LongCtrlState.stopping,
                                    should_stop=False, brake_pressed=False,
                                    cruise_standstill=False, a_ego=0.0,
                                    hold=False) == LongCtrlState.pid

  def test_hold_does_not_enter(self):
    """hold 只影响退出，不影响进入 stopping。"""
    CP_SP = custom.CarParamsSP.new_message()
    assert long_control_state_trans(CP_SP, True, LongCtrlState.pid,
                                    should_stop=True, brake_pressed=False,
                                    cruise_standstill=False, a_ego=0.5,
                                    hold=True) == LongCtrlState.stopping
