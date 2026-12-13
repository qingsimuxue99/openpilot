#!/usr/bin/env python3
import numpy as np

import openpilot.cereal.messaging as messaging
from opendbc.car.interfaces import ACCEL_MIN, ACCEL_MAX
from openpilot.common.constants import CV
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.selfdrive.controls.lib.accel_boost import AccelBoost
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.controls.lib.traffic_stop import TrafficStopController
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import LongitudinalMpc, LongitudinalPlanSource
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import T_IDXS as T_IDXS_MPC
from openpilot.selfdrive.controls.lib.nav_turn_speed import NavTurnSpeedLimiter
from openpilot.selfdrive.controls.lib.drive_helpers import (CONTROL_N, get_accel_from_plan, should_start_from_plan,
                                                            should_stop, should_stop_from_plan)
from openpilot.selfdrive.car.cruise import V_CRUISE_MAX, V_CRUISE_UNSET
from openpilot.common.swaglog import cloudlog

from openpilot.sunnypilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlannerSP

J_CRUISE_VALS = [1.6, 1.2, 0.8, 0.6]
J_CRUISE_BP = [0., 10.0, 25., 40.]
A_CRUISE_MIN = -0.5
# 导航转弯/匝道限速生效时允许的减速度。carrot-wip-merge 用 A_CRUISE_MIN = -2.0 让
# "把设定速度压下来"真正落到刹车上（它的 v_cruise 是 MPC 的虚拟障碍物，减速度权限
# 天然够）；本分支没有 MPC 巡航项，设定速度只能靠 a_cruise 这个 P 控制器跟踪，
# 用 -0.5 时连 1.0 m/s^2 的转弯曲线都跟不上——60 设定减到 20 目标，到转弯点还有
# 43 km/h。这里只在导航限速生效的周期放宽，普通改设定速度仍是 -0.5 的舒适值。
A_CRUISE_MIN_NAV = -2.0
CONTROL_N_T_IDX = ModelConstants.T_IDXS[:CONTROL_N]

# v_desired_filter.x 是 "规划认为车现在跑多快", 它除了被 v_ego 以 2 s 时间常数弱回拉,
# 还会在 update() 末尾按 a_target 积分 -- 那个积分假设车真的跟着 a_target 走。
# 蠕行时车没跟, 积分就会把 x 一路推到远低于 v_ego 的地方, MPC 于是拿一个虚假的
# 低初速度去规划停车, 减速时机整体偏早。把偏差钳在测速附近即可。
V_DESIRED_MAX_ERROR = 0.2  # m/s

def get_cruise_accel(v_cruise, v_ego, a_cruise_prev, dt, a_min=A_CRUISE_MIN):
  target_accel = np.clip(v_cruise - v_ego, a_min, ACCEL_MAX)
  j_cruise = np.interp(v_ego, J_CRUISE_BP, J_CRUISE_VALS)
  target_accel = float(np.clip(target_accel, a_cruise_prev - j_cruise * dt, a_cruise_prev + j_cruise * dt))

  return target_accel


class LongitudinalPlanner(LongitudinalPlannerSP):
  def __init__(self, CP, CP_SP, init_v=0.0, init_a=0.0, dt=DT_MDL):
    self.CP = CP
    self.mpc = LongitudinalMpc(dt=dt)
    LongitudinalPlannerSP.__init__(self, self.CP, CP_SP, self.mpc)
    self.fcw = False
    self.dt = dt
    self.accel_boost = AccelBoost()
    self.traffic_stop = TrafficStopController()   # 红绿灯/停止标志虚拟停止线
    self.nav_turn_speed = NavTurnSpeedLimiter()

    self.v_desired_filter = FirstOrderFilter(init_v, 2.0, self.dt)
    self.a_cruise = init_a
    self.output_a_target = init_a
    self.output_should_stop = False

    self.v_desired_trajectory = np.zeros(CONTROL_N)
    self.a_desired_trajectory = np.zeros(CONTROL_N)
    self.j_desired_trajectory = np.zeros(CONTROL_N)

  def update(self, sm):
    LongitudinalPlannerSP.update(self, sm)

    v_ego = sm['carState'].vEgo
    v_cruise_kph = min(sm['carState'].vCruise, V_CRUISE_MAX)
    v_cruise = v_cruise_kph * CV.KPH_TO_MS
    if sm['controlsState'].forceDecel:
      v_cruise = 0.0

    # 红绿灯/停止标志虚拟停止线。车速用实际值 CS.vEgo（STOPPED 判定、停止线航位
    # 推算、必须刹车闸门都依赖真实车速，用规划值会有偏差）；a_ego 沿用规划加速度，
    # 只用于 check_model_stopping 里「已经在减速」的判断。
    self.traffic_stop.update(sm['modelV2'], sm['carState'], sm['radarState'],
                             v_ego, self.output_a_target, v_cruise)

    long_control_off = sm['controlsState'].longControlState == LongCtrlState.off

    # Reset current state when not engaged, or user is controlling the speed
    reset_state = long_control_off if self.CP.openpilotLongitudinalControl else not sm['selfdriveState'].enabled
    # PCM cruise speed may be updated a few cycles later, check if initialized
    v_cruise_initialized = sm['carState'].vCruise != V_CRUISE_UNSET
    reset_state = reset_state or not v_cruise_initialized

    if reset_state:
      self.v_desired_filter.x = v_ego
      self.output_a_target = np.clip(sm['carState'].aEgo, ACCEL_MIN, ACCEL_MAX)
      self.a_cruise = self.output_a_target

    # Prevent divergence, smooth in current v_ego
    self.v_desired_filter.x = max(0.0, self.v_desired_filter.update(v_ego))

    # No change cost when user is controlling the speed, or when standstill
    prev_accel_constraint = not (reset_state or sm['carState'].standstill)

    # Get new v_cruise and a_target from Smart Cruise Control and Speed Limit Assist
    v_cruise, self.output_a_target = LongitudinalPlannerSP.update_targets(self, sm, self.v_desired_filter.x, self.output_a_target, v_cruise)

    # V2 navigation: lower the cruise target smoothly as a turn approaches.
    # nav_limit_active 决定这一个周期能不能用导航限速的减速度权限（见 A_CRUISE_MIN_NAV）。
    nav_limit_active = False
    if self.CP.openpilotLongitudinalControl:
      v_cruise = self.nav_turn_speed.update(sm, v_cruise)
      nav_limit_active = self.nav_turn_speed.active

    self.mpc.set_weights(prev_accel_constraint, personality=sm['selfdriveState'].personality)
    if self.CP.openpilotLongitudinalControl:
      self.mpc.set_cur_state(self.v_desired_filter.x, self.output_a_target)
    else:
      self.mpc.set_cur_state(v_ego, sm['carState'].aEgo)
    model_for_mpc = sm['modelV2'] if self.CP.openpilotLongitudinalControl else None
    self.mpc.update(model_for_mpc, sm['radarState'], personality=sm['selfdriveState'].personality,
                    traffic_stop_obstacle_m=self.traffic_stop.stop_dist_m)

    self.v_desired_trajectory = np.interp(CONTROL_N_T_IDX, T_IDXS_MPC, self.mpc.v_solution)
    self.a_desired_trajectory = np.interp(CONTROL_N_T_IDX, T_IDXS_MPC, self.mpc.a_solution)
    self.j_desired_trajectory = np.interp(CONTROL_N_T_IDX, T_IDXS_MPC[:-1], self.mpc.j_solution)

    # TODO counter is only needed because radar is glitchy, remove once radar is gone
    self.fcw = self.mpc.crash_cnt > 2 and not sm['carState'].standstill
    if self.fcw:
      cloudlog.info("FCW triggered")

    # Save starting point for next iteration
    a_prev = self.output_a_target

    action_t =  self.CP.longitudinalActuatorDelay + DT_MDL
    output_a_target_mpc = get_accel_from_plan(self.v_desired_trajectory, self.a_desired_trajectory, CONTROL_N_T_IDX,
                                              action_t=action_t)
    lead = sm['radarState'].leadOne
    lead_d_rel = lead.dRel if lead.present else None
    lead_v_lead = lead.vLead if lead.present else None

    # 这一条只决定 "该不该停", 不再决定 "要不要丢开规划"。接管规划曲线的时机由
    # LongControl 里的入口迟滞和 stopping 控制律决定, 见 longcontrol.py。
    # 规划已经在明确加速 -> 这是起步, 不是停车。必须是否决而不是 or: 上游的低速条款
    # (v_ego < 0.3 且 a_target < 0.1) 在温和起步时同样成立, 会把规划规则的判别力短路掉。
    starting_from_plan = should_start_from_plan(self.v_desired_trajectory, self.a_desired_trajectory,
                                                CONTROL_N_T_IDX, action_t)
    output_should_stop_mpc = (not starting_from_plan) and (
        should_stop(v_ego, output_a_target_mpc, lead_d_rel, lead_v_lead) or
        should_stop_from_plan(self.v_desired_trajectory, self.a_desired_trajectory,
                              CONTROL_N_T_IDX, action_t))
    output_a_target_e2e = sm['modelV2'].action.desiredAcceleration
    output_should_stop_e2e = sm['modelV2'].action.shouldStop

    self.a_cruise = get_cruise_accel(v_cruise, v_ego, self.a_cruise, self.dt,
                                     A_CRUISE_MIN_NAV if nav_limit_active else A_CRUISE_MIN)
    cruise_should_stop = should_stop(v_ego, self.a_cruise, lead_d_rel, lead_v_lead)

    output_a_target_e2e = self.accel_boost.update(sm, output_a_target_e2e, output_a_target_mpc, self.a_cruise)

    candidates = [(output_a_target_mpc, self.mpc.source, output_should_stop_mpc),
                  (self.a_cruise, LongitudinalPlanSource.cruise, cruise_should_stop),
                  (output_a_target_e2e, LongitudinalPlanSource.e2e, output_should_stop_e2e)]

    output_a_target, self.mpc.source, _ = min(candidates, key=lambda c: c[0])
    # cruise / e2e 候选同样能独立把 should_stop 置真, 所以起步否决要在这里再盖一次
    self.output_should_stop = (not starting_from_plan) and any(should_stop for _, _, should_stop in candidates)
    self.output_a_target = np.clip(output_a_target, ACCEL_MIN, ACCEL_MAX)

    # 下界也要保住非负: 上面 (以及 update 开头的) max(0.0, ...) 都发生在这次钳位之前,
    # v_ego 很小时 v_ego - V_DESIRED_MAX_ERROR 是负的, 不夹住就会把 x 推到负速度。
    self.v_desired_filter.x = self.v_desired_filter.x + self.dt * (self.output_a_target + a_prev) / 2.0
    self.v_desired_filter.x = float(np.clip(self.v_desired_filter.x,
                                            max(0.0, v_ego - V_DESIRED_MAX_ERROR),
                                            v_ego + V_DESIRED_MAX_ERROR))

  def publish(self, sm, pm):
    plan_send = messaging.new_message('longitudinalPlan')

    plan_send.valid = sm.all_checks()

    longitudinalPlan = plan_send.longitudinalPlan
    longitudinalPlan.modelMonoTime = sm.logMonoTime['modelV2']
    longitudinalPlan.processingDelay = (plan_send.logMonoTime / 1e9) - sm.logMonoTime['modelV2']
    longitudinalPlan.solverExecutionTime = self.mpc.solve_time

    longitudinalPlan.speeds = self.v_desired_trajectory.tolist()
    longitudinalPlan.accels = self.a_desired_trajectory.tolist()
    longitudinalPlan.jerks = self.j_desired_trajectory.tolist()

    longitudinalPlan.hasLead = sm['radarState'].leadOne.present
    longitudinalPlan.longitudinalPlanSource = self.mpc.source
    longitudinalPlan.fcw = self.fcw

    longitudinalPlan.aTarget = float(self.output_a_target)
    longitudinalPlan.accelBoost = float(self.accel_boost.total_boost)
    longitudinalPlan.shouldStop = bool(self.output_should_stop)
    longitudinalPlan.allowBrake = True

    pm.send('longitudinalPlan', plan_send)

    self.publish_longitudinal_plan_sp(sm, pm)
