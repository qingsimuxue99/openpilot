from openpilot.cereal import log, custom
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.carrot.amapnavi.remote_desire import RemoteLaneChangeCommand
from openpilot.selfdrive.controls.lib.blindspot_state import blindspot_state
from openpilot.selfdrive.controls.lib.lane_line_guard import LaneLineGuard
from openpilot.selfdrive.controls.lib.lc_exit import (
  LcExitLatch, release_remote_command,
  LC_EXIT_APP_EXPIRED, LC_EXIT_COMPLETED, LC_EXIT_DRIVER_SIGNAL, LC_EXIT_DRIVER_STEER, LC_EXIT_NOT_ELIGIBLE,
  LC_EXIT_SPEED_LOW,
)
from openpilot.sunnypilot.selfdrive.controls.lib.auto_lane_change import AutoLaneChangeController, AutoLaneChangeMode
from openpilot.sunnypilot.selfdrive.controls.lib.lane_turn_desire import LaneTurnController

LaneChangeState = log.LaneChangeState
LaneChangeDirection = log.LaneChangeDirection
TurnDirection = custom.ModelDataV2SP.TurnDirection

LANE_CHANGE_SPEED_MIN = 20 * CV.MPH_TO_MS
LANE_CHANGE_TIME_MAX = 10.
LANE_CHANGE_START_TIME = 0.5
# 跨线后停在 finishing 的时间：让 App（20Hz 收 7705）能观测到 atcState=3 并完成收尾。
LANE_CHANGE_FINISH_TIME = 0.5

TURN_DESIRES = {
  TurnDirection.none: log.Desire.none,
  TurnDirection.turnLeft: log.Desire.turnLeft,
  TurnDirection.turnRight: log.Desire.turnRight,
}

class DesireHelper:
  def __init__(self):
    self.lane_change_state = LaneChangeState.off
    self.lane_change_direction = LaneChangeDirection.none
    self.lane_change_timer = 0.0
    self.prev_one_blinker = False
    self.prev_driver_lamps = False  # 上一帧亮的是车内自己的转向灯（不是 App 虚拟灯）
    self.desire = log.Desire.none
    self.alc = AutoLaneChangeController(self)
    self.lane_turn_controller = LaneTurnController(self)
    self.lane_turn_direction = TurnDirection.none
    self.remote_lane_change = RemoteLaneChangeCommand()
    self.lane_line_guard = LaneLineGuard()
    # 退出原因锁存：Off 发生的那一帧记录，App 慢一拍也能读到。
    self.lc_exit = LcExitLatch()

  @staticmethod
  def get_lane_change_direction(CS):
    return LaneChangeDirection.left if CS.leftBlinker else LaneChangeDirection.right

  def _set_lane_change_off(self, reason):
    """所有退出 Off 的统一出口：锁存原因，并放开/缩短 App 命令屏蔽。"""
    was_off = self.lane_change_state == LaneChangeState.off
    self.lane_change_state = LaneChangeState.off
    self.lane_change_direction = LaneChangeDirection.none
    self.lane_change_timer = 0.0
    if not was_off:
      self.lc_exit.set(reason)
    release_remote_command(getattr(self, 'remote_lane_change', None), reason)

  def update(self, carstate, lateral_active, lane_change_prob, left_edge_detected=False, right_edge_detected=False,
             carrot_man=None):
    self.alc.update_params()
    self.lc_exit.tick()
    self.lane_turn_controller.update_params()
    self.lane_line_guard.update_params()
    v_ego = carstate.vEgo
    # 外挂 App 的变道命令（真实转向灯优先，详见 remote_desire.py）
    remote_dir = self.remote_lane_change.update(carstate, carrot_man)
    remote_force = self.remote_lane_change.force
    blinker_dir = remote_dir if remote_dir != LaneChangeDirection.none else self.get_lane_change_direction(carstate)
    one_blinker = carstate.leftBlinker != carstate.rightBlinker or remote_dir != LaneChangeDirection.none
    # 灯灭退出时区分：驾驶员关掉自己的灯(2) / App 虚拟灯到期(3)。
    driver_lamps = bool(carstate.leftBlinker or carstate.rightBlinker)
    # FORCELEFT/FORCERIGHT 供低速/静止测试，只跳过最低变道车速，其余安全检查不变
    below_lane_change_speed = v_ego < LANE_CHANGE_SPEED_MIN and not remote_force

    left_blindspot = blindspot_state(carstate, "left")
    right_blindspot = blindspot_state(carstate, "right")
    left_line_ok = self.lane_line_guard.side_ok(carstate, "left")
    right_line_ok = self.lane_line_guard.side_ok(carstate, "right")

    # Lane turn controller update
    self.lane_turn_controller.update_lane_turn(blindspot_left=left_blindspot or not left_line_ok,
                                               blindspot_right=right_blindspot or not right_line_ok,
                                               left_blinker=carstate.leftBlinker, right_blinker=carstate.rightBlinker, v_ego=v_ego)
    self.lane_turn_direction = self.lane_turn_controller.get_turn_direction()

    if not lateral_active or self.lane_change_timer > LANE_CHANGE_TIME_MAX or self.alc.lane_change_set_timer == AutoLaneChangeMode.OFF:
      self._set_lane_change_off(LC_EXIT_NOT_ELIGIBLE)
    else:
      if self.lane_change_state == LaneChangeState.off and one_blinker and not self.prev_one_blinker and not below_lane_change_speed:
        self.lane_change_state = LaneChangeState.preLaneChange
        self.lane_change_timer = 0.0
        # Initialize lane change direction to prevent UI alert flicker
        self.lane_change_direction = blinker_dir
        # 新命令成功触发，旧的干预/超时原因立即失效。
        self.lc_exit.clear()

      elif self.lane_change_state == LaneChangeState.preLaneChange:
        # Update lane change direction
        self.lane_change_direction = blinker_dir

        torque_applied = carstate.steeringPressed and \
                         ((carstate.steeringTorque > 0 and self.lane_change_direction == LaneChangeDirection.left) or
                          (carstate.steeringTorque < 0 and self.lane_change_direction == LaneChangeDirection.right))

        blindspot_detected = ((left_blindspot and self.lane_change_direction == LaneChangeDirection.left) or
                              (right_blindspot and self.lane_change_direction == LaneChangeDirection.right))

        edge_detected = ((left_edge_detected and self.lane_change_direction == LaneChangeDirection.left) or
                         (right_edge_detected and self.lane_change_direction == LaneChangeDirection.right))

        lane_line_blocked = self.lane_line_guard.blocked(
          self.lane_change_direction == LaneChangeDirection.left,
          self.lane_change_direction == LaneChangeDirection.right,
          left_line_ok, right_line_ok, torque_applied)

        self.alc.update_lane_change(blindspot_detected, edge_detected, carstate.brakePressed, torque_applied)

        if not one_blinker:
          self._set_lane_change_off(LC_EXIT_DRIVER_SIGNAL if self.prev_driver_lamps else LC_EXIT_APP_EXPIRED)
        elif below_lane_change_speed:
          self._set_lane_change_off(LC_EXIT_SPEED_LOW)
        elif (torque_applied or self.alc.auto_lane_change_allowed) and not self.alc.lane_change_blocked and \
             not lane_line_blocked:
          self.lane_change_state = LaneChangeState.laneChangeStarting
          self.lane_change_timer = 0.0
          # 已经进入 starting，虚拟转向灯可以释放，避免 5s 保持期内重复触发
          self.remote_lane_change.release()

      elif self.lane_change_state == LaneChangeState.laneChangeStarting:
        self.lane_change_timer += DT_MDL

        if lane_change_prob < 0.02 and self.lane_change_timer >= LANE_CHANGE_START_TIME:
          self.lane_change_timer = 0.0
          # 车道概率掉下来 = 已经跨过车道线。进 finishing 缓冲态停一拍：
          #   · 不再回 preLaneChange —— App 在 Prepare/Off 每 250ms 补发新 index 命令，
          #     回 Prepare 会把补发当成第二次变道，造成"一次命令连续变多次"。
          #   · 让 atcState=Finishing 发到 App(7705)，App 走"finishing→off"的带冷却
          #     完成路径（见 App processLaneChangeState），与 carrot-wip 语义一致。
          # 屏蔽期在进 Starting 时 release() 已开启，finishing 期间不 release、不响应新脉冲。
          self.lane_change_state = LaneChangeState.laneChangeFinishing

      elif self.lane_change_state == LaneChangeState.laneChangeFinishing:
        self.lane_change_timer += DT_MDL
        # finishing 期间保持方向/desire（虚拟转向灯不灭），只等固定时长后按正常完成退出。
        if self.lane_change_timer >= LANE_CHANGE_FINISH_TIME:
          self._set_lane_change_off(LC_EXIT_COMPLETED)

    # 反向方向盘扭矩 = 驾驶员真干预。用 lane_change_direction 而不是 blinker_dir：
    # 进入 Starting 后 remote_lane_change.release() 已清掉虚拟转向灯，blinker_dir 会是 none。
    if self.lane_change_state != LaneChangeState.off and \
       self.lc_exit.steer_cancel(carstate, self.lane_change_direction):
      self._set_lane_change_off(LC_EXIT_DRIVER_STEER)

    self.prev_one_blinker = one_blinker and lateral_active
    self.prev_driver_lamps = driver_lamps

    if self.lane_turn_direction != TurnDirection.none:
      self.desire = TURN_DESIRES[self.lane_turn_direction]
    else:
      self.desire = log.Desire.none
      # finishing 期间也保持变道 desire，避免刚跨线就丢 desire 造成 CP 抖动。
      if self.lane_change_state in (LaneChangeState.laneChangeStarting, LaneChangeState.laneChangeFinishing):
        if self.lane_change_direction == LaneChangeDirection.left:
          self.desire = log.Desire.laneChangeLeft
        elif self.lane_change_direction == LaneChangeDirection.right:
          self.desire = log.Desire.laneChangeRight

    self.alc.update_state()
