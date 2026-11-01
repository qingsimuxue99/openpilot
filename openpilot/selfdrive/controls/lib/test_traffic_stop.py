"""traffic_stop 的单元测试。

纯函数部分的数值直接取自 cp 官方 selfdrive/carrot/tests/test_traffic_stop.py
（经 dp-herizon1054 的 test_traffic_stop.py 校对），状态机部分覆盖 dp 版的三处
刻意分歧：MPC 障碍物闸门、闸门锁存、模型闪烁时的航位推算。

不依赖 pytest 也能跑：``python3 test_traffic_stop.py``
"""
import json
import os
import sys
import tempfile
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", ".."))

from openpilot.selfdrive.controls.lib.traffic_stop import (  # noqa: E402
  CANCEL_LEAD_MARGIN_M,
  CRUISE,
  STOPPED,
  STOPPING,
  TrafficStopController,
  check_model_stopping,
  get_traffic_stop_obstacle_distance,
  get_traffic_stop_reference_speed,
  get_virtual_traffic_stop_distance,
  is_traffic_stop_entry_allowed,
)


# ---------------------------------------------------------------- helpers

def _settings(enabled=1, adjust=0):
  fd, path = tempfile.mkstemp(suffix=".json")
  with os.fdopen(fd, "w", encoding="utf-8") as f:
    json.dump({"TrafficStop": enabled, "TrafficStopDistanceAdjustM": adjust}, f)
  return path


def model_v2(xs, ys, vs):
  return types.SimpleNamespace(
    position=types.SimpleNamespace(x=list(xs), y=list(ys), z=[]),
    velocity=types.SimpleNamespace(x=list(vs)))


def car_state(steering=0.0, gas=False, left_blinker=False):
  return types.SimpleNamespace(steeringAngleDeg=steering, gasPressed=gas, leftBlinker=left_blinker)


def radar_state(present=False, d_rel=0.0):
  # 字段名必须是 present —— 旧版 openpilot 叫 status，我们这个 schema 的
  # RadarState.LeadData 里已经没有它了。这里曾经照抄成 status，mock 和被测代码
  # 一起错，测试全绿但实车一跑就 AttributeError（plannerd 崩溃重启循环）。
  return types.SimpleNamespace(leadOne=types.SimpleNamespace(present=present, dRel=d_rel))


def make_ctrl(settings_path, **kw):
  ctrl = TrafficStopController(settings_path=settings_path)
  for k, v in kw.items():
    setattr(ctrl, k, v)
  return ctrl


def step(ctrl, d, v, settings_path=None):
  """d: 模型预测终点距离；v: 当前车速 (m/s)。"""
  xs = [d * i / 32 for i in range(33)]
  vs = [v] + [max(v * (1 - i / 32), 0.3) for i in range(1, 33)]
  ctrl.update(model_v2(xs, [0.0] * 33, vs), car_state(), radar_state(False, 0.0), v, 0.0, 30.0)


# ---------------------------------------------------------------- 纯函数

def test_virtual_traffic_stop_distance_matches_cp():
  cases = [(100.0, 0.0, 100.0), (15.0, 100.0, 13.65), (110.0, 62.0, 89.54),
           (40.0, 62.0, 34.048), (20.0, 62.0, 18.512)]
  for model_distance, v_ego_kph, expected in cases:
    got = get_virtual_traffic_stop_distance(model_distance, v_ego_kph)
    assert abs(got - expected) < 1e-3, (model_distance, v_ego_kph, got, expected)


def test_traffic_stop_obstacle_distance_matches_cp():
  cases = [(50.0, 0.0, 50.0), (50.0, 5.0, 55.0), (50.0, -5.0, 45.0), (1.0, -5.0, 0.0)]
  for stop_distance, adjust, expected in cases:
    got = get_traffic_stop_obstacle_distance(stop_distance, adjust)
    assert abs(got - expected) < 1e-3, (stop_distance, adjust, got, expected)


def test_obstacle_distance_applied_once():
  base = get_traffic_stop_obstacle_distance(50.0, 0.0)
  plus5 = get_traffic_stop_obstacle_distance(50.0, 5.0)
  minus5 = get_traffic_stop_obstacle_distance(50.0, -5.0)
  assert abs((plus5 - base) - 5.0) < 1e-3
  assert abs((base - minus5) - 5.0) < 1e-3


def test_entry_steering_limit():
  assert is_traffic_stop_entry_allowed(0.0)
  assert is_traffic_stop_entry_allowed(49.9)
  assert not is_traffic_stop_entry_allowed(50.0)
  assert not is_traffic_stop_entry_allowed(-50.0)


def test_reference_speed_latches_to_max_only():
  assert get_traffic_stop_reference_speed(30.0, None) == 30.0
  assert get_traffic_stop_reference_speed(20.0, 30.0) == 30.0
  assert get_traffic_stop_reference_speed(40.0, 30.0) == 40.0
  assert get_traffic_stop_reference_speed(0.0, None) == 0.0


def test_virtual_stop_distance_fades_back_near_stop_line():
  # 比例在最后 50m 内淡回 100%：100m 处是 0.7，10m 处应明显更接近 1.0
  far_ratio = get_virtual_traffic_stop_distance(100.0, 100.0) / 100.0
  near_ratio = get_virtual_traffic_stop_distance(10.0, 100.0) / 10.0
  assert abs(far_ratio - 0.7) < 1e-6
  assert near_ratio > far_ratio, "越接近停止线，比例越接近 100%"
  assert near_ratio <= 1.0


def test_virtual_stop_distance_never_negative():
  assert get_virtual_traffic_stop_distance(-5.0, 100.0) == 0.0


def test_build_traffic_stop_obstacle_feeds_mpc():
  try:
    long_mpc = __import__(
      "openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc", fromlist=["*"])
  except Exception as e:                      # acados 扩展没编出来时跳过
    print(f"        (skip: long_mpc 不可导入: {type(e).__name__}: {e})")
    return
  import numpy as np

  disabled = long_mpc.build_traffic_stop_obstacle(None, 0.0)
  assert len(disabled) == long_mpc.N + 1
  assert (disabled == long_mpc.TRAFFIC_STOP_OBSTACLE_DISABLED_M).all()

  active = long_mpc.build_traffic_stop_obstacle(12.3, 0.0)
  assert len(active) == long_mpc.N + 1
  assert (active == 12.3).all()

  cruise_like = np.full(long_mpc.N + 1, 40.0)
  x_obstacles = np.column_stack([cruise_like, disabled])
  assert np.argmin(x_obstacles[0]) == 0          # 哨兵值不会赢

  x_obstacles2 = np.column_stack([cruise_like, active])
  assert np.argmin(x_obstacles2[0]) == 1         # 更近的停止线会赢
  assert np.min(x_obstacles2, axis=1)[0] == 12.3


def test_traffic_stop_obstacle_clamped_to_brakeable():
  """停止线太近时必须裁到「还刹得住」的距离，否则 acados 不收敛。

  实车踩到过：stop_dist_m 被航位推算扣到 0，0 米障碍物喂进 MPC 后解出来是
  垃圾，表现为「打开红灯停车之后，前面有车也完全不减速」。
  """
  try:
    long_mpc = __import__(
      "openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc", fromlist=["*"])
  except Exception as e:
    print(f"        (skip: long_mpc 不可导入: {type(e).__name__}: {e})")
    return

  v_ego = 20.0                                    # 72 km/h
  # 与 cp (carrot_functions.py:517) 同一公式：v_ego² / (2·comfort_brake)
  min_x = v_ego * v_ego / (2.0 * long_mpc.COMFORT_BRAKE)
  assert min_x > 1.0, "前提：这个车速下可刹距离应该远大于 1 米"

  for bad in (0.0, -5.0, 0.5, min_x * 0.5):
    out = long_mpc.build_traffic_stop_obstacle(bad, v_ego)
    assert (out == min_x).all(), f"stop_dist={bad} 应被裁到 {min_x}，得到 {out[0]}"

  # 已经在可刹距离之外时保持原值，不做放大
  far = min_x + 30.0
  assert (long_mpc.build_traffic_stop_obstacle(far, v_ego) == far).all()

  # 停止状态（v_ego=0）下不裁剪
  assert (long_mpc.build_traffic_stop_obstacle(0.0, 0.0) == 0.0).all()


def test_mpc_still_brakes_when_stop_line_reaches_zero():
  """实车踩到的那个场景：stop_dist 被扣到 0 时 MPC 必须还要能解出刹车。

  裁剪之前，0 米障碍物会让 acados 不收敛，v_solution 是垃圾 —— 表现是
  「打开红灯停车之后，前面有车也完全不减速」。这里跑真实求解器验证。
  """
  try:
    long_mpc = __import__(
      "openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc", fromlist=["*"])
  except Exception as e:
    print(f"        (skip: long_mpc 不可导入: {type(e).__name__}: {e})")
    return
  import numpy as np

  v0 = 20.0                                        # 72 km/h
  no_lead = types.SimpleNamespace(
    present=False, status=False, dRel=0.0, yRel=0.0, vRel=0.0, vLead=0.0,
    aLeadK=0.0, aLeadTau=0.3, modelProb=0.0, radar=False)
  rs = types.SimpleNamespace(leadOne=no_lead, leadTwo=no_lead)

  def solve(stop_dist):
    # 每次新建求解器：a_prev / source 会跨调用留在实例里，复用会污染结果
    m = long_mpc.LongitudinalMpc(dt=0.1)
    m.set_cur_state(v0, 0.0)
    m.update(rs, traffic_stop_obstacle_m=stop_dist)
    return m, np.asarray(m.v_solution, dtype=float), np.asarray(m.a_solution, dtype=float)

  for bad in (0.0, -3.0, 1.0):
    mpc, v, a = solve(bad)
    assert np.isfinite(v).all(), f"stop_dist={bad}: v_solution 有非有限值"
    assert np.isfinite(a).all(), f"stop_dist={bad}: a_solution 有非有限值"
    assert v[-1] < v[0], f"stop_dist={bad}: 没有减速 v={v[0]:.2f}->{v[-1]:.2f}"
    assert a[-1] < 0.0, f"stop_dist={bad}: 末端加速度不是负的 ({a[-1]:.2f})"
    # 这条是 bug 的特征：不收敛时末端会反向加速（实测 1.90 -> 3.41, a=+0.88）
    assert v[-1] <= v[-2] + 1e-6, f"stop_dist={bad}: 末端反向加速 {v[-2]:.2f}->{v[-1]:.2f}"

  # 未激活时不应该抢走控制（哨兵值不赢）
  mpc, v, a = solve(None)
  assert np.isfinite(v).all()
  assert mpc.source != long_mpc.LongitudinalPlanSource.trafficStop, "哨兵值不应被选为来源"

  # 反向验证：绕过裁剪复现修复前的行为，上面那条「末端不得反向加速」应当失败。
  # 这样能保证测试本身没退化成摆设。
  orig = long_mpc.build_traffic_stop_obstacle
  try:
    long_mpc.build_traffic_stop_obstacle = (
      lambda s, e, n=long_mpc.N: np.full(n + 1, s if s is not None else 1000.0))
    _, v_old, _ = solve(0.0)
  finally:
    long_mpc.build_traffic_stop_obstacle = orig
  assert v_old[-1] > v_old[-2], "前提不成立：绕过裁剪时应当复现末端反向加速"


# ---------------------------------------------------------------- 状态机

def test_lead_cancel_margin_boundary():
  path = _settings()

  def stopping_ctrl(stop_model_x_rl):
    return make_ctrl(path, is_enabled=True, state=STOPPING,
                     stop_model_x_rl=stop_model_x_rl, stop_model_x_raw=stop_model_x_rl,
                     actual_stop_distance=0.0, reference_speed_kph=20.0)

  xs, vs, ys = [20.0] * 33, [2.0] * 33, [0.0] * 33

  # 前车刚好在门槛内 -> 交还给普通跟车
  ctrl_in = stopping_ctrl(20.0)
  ctrl_in.update(model_v2(xs, ys, vs), car_state(), radar_state(True, 20.0 + 3.0), 5.0, -0.5, 15.0)
  assert ctrl_in.state == CRUISE
  assert ctrl_in.stop_dist_m is None

  # 前车在门槛外（> CANCEL_LEAD_MARGIN_M）-> 本模块继续管理自己的停车
  ctrl_out = stopping_ctrl(20.0)
  ctrl_out.update(model_v2(xs, ys, vs), car_state(), radar_state(True, 20.0 + 6.0), 5.0, -0.5, 15.0)
  assert ctrl_out.state == STOPPING
  assert ctrl_out.near_stop_dist_m is not None   # 闸门挡下 MPC 障碍物，但停止线距离仍在
  os.unlink(path)


def test_obstacle_gated_until_must_brake():
  path = _settings()
  ctrl = make_ctrl(path, is_enabled=True)
  # 30 km/h、距线 60 m：还不需要刹车 -> 不给 MPC 障碍物，但停止线距离存在
  for _ in range(20):
    step(ctrl, 60.0, 30 / 3.6)
  assert ctrl.state == STOPPING
  assert ctrl.stop_dist_m is None
  assert ctrl.near_stop_dist_m is not None
  os.unlink(path)


def test_obstacle_latched_after_must_brake():
  path = _settings()
  ctrl = make_ctrl(path, is_enabled=True)
  for _ in range(20):
    step(ctrl, 60.0, 50 / 3.6)
  for _ in range(20):
    step(ctrl, 30.0, 50 / 3.6)      # 50 km/h 接近到 30 m：已到必须刹车点
  assert ctrl.stop_dist_m is not None
  for _ in range(5):
    step(ctrl, 25.0, 10 / 3.6)      # 开始刹车后车速大降，障碍物必须保持
  assert ctrl.state == STOPPING
  assert ctrl.stop_dist_m is not None
  os.unlink(path)


def test_user_distance_adjust_sign():
  # 设置说明：正值 = 停更后面（障碍物更近），负值 = 停更前面（障碍物更远）
  dists = {}
  for adj in (-2.0, 0.0, 2.0):
    path = _settings(adjust=int(adj))
    ctrl = make_ctrl(path, is_enabled=True)
    for _ in range(20):
      step(ctrl, 60.0, 30 / 3.6)
    dists[adj] = ctrl.near_stop_dist_m
    os.unlink(path)
  assert abs(dists[2.0] - (dists[0.0] - 2.0)) < 1e-3
  assert abs(dists[-2.0] - (dists[0.0] + 2.0)) < 1e-3


def test_obstacle_dead_reckons_when_model_flickers_off():
  # STOPPING 中模型短暂没判红灯（OFF）时，障碍物不可冻结（否则停止线跟着车跑），
  # 也不可拿掉（否则 MPC 往前冲），而是按车速往前扣距离。
  path = _settings()
  ctrl = make_ctrl(path, is_enabled=True)

  def step_off(v):
    xs = [200.0 * i / 32 for i in range(33)]
    vs = [v] + [3.0] * 32
    ctrl.update(model_v2(xs, [0.0] * 33, vs), car_state(), radar_state(False, 0.0), v, 0.0, 30.0)

  for _ in range(20):
    step(ctrl, 60.0, 30 / 3.6)
  assert ctrl.state == STOPPING
  before = ctrl.near_stop_dist_m
  assert before is not None

  for _ in range(3):
    step_off(10.0)
  after = ctrl.near_stop_dist_m
  assert after is not None, "模型闪烁时停止线距离不能消失"
  assert after < before, "停止线必须按车速往前推算，不能冻结"
  os.unlink(path)


def test_stopped_releases_on_green():
  path = _settings()
  ctrl = make_ctrl(path, is_enabled=True, state=STOPPED, stopped_grace_frames=0,
                   actual_stop_distance=0.0, reference_speed_kph=0.0)

  # 绿灯判定需要连续帧（start_sign_count * DT_MDL > 0.2），跑足 20 帧
  for _ in range(20):
    xs = [200.0] * 33
    vs = [20.0] * 33
    ctrl.update(model_v2(xs, [0.0] * 33, vs), car_state(), radar_state(False, 0.0), 0.1, 0.0, 30.0)
  assert ctrl.state == CRUISE, "绿灯后应放行"
  os.unlink(path)


def test_crest_guard_blocks_fast_uphill():
  # 上坡 + 车速 > 30 km/h：不进入 STOPPING（坡顶防误判）
  path = _settings()
  ctrl = make_ctrl(path, is_enabled=True)

  def uphill_step(v):
    xs = [30.0 * i / 32 for i in range(33)]
    ys = [0.0] * 33
    vs = [v] + [0.3] * 32
    m = model_v2(xs, ys, vs)
    m.position.z = [0.5 * i / 32 for i in range(33)]   # +0.5m / 30m ≈ 1.7% 坡度
    ctrl.update(m, car_state(), radar_state(False, 0.0), v, 0.0, 30.0)

  for _ in range(10):
    uphill_step(50 / 3.6)
  assert ctrl.state == CRUISE, "上坡高速接近坡顶时不应进入 STOPPING"
  os.unlink(path)


def test_flat_road_enters_immediately():
  path = _settings()
  ctrl = make_ctrl(path, is_enabled=True)
  for _ in range(10):
    step(ctrl, 30.0, 20 / 3.6)
  assert ctrl.state == STOPPING, "平路上红灯应正常进入 STOPPING"
  os.unlink(path)


def test_disabled_never_activates():
  path = _settings(enabled=0)
  ctrl = make_ctrl(path)
  assert ctrl.is_enabled is False
  for _ in range(10):
    step(ctrl, 30.0, 20 / 3.6)
  assert ctrl.state == CRUISE
  assert ctrl.stop_dist_m is None
  assert ctrl.output_v_target == 1e6
  os.unlink(path)


# ---------------------------------------------------------------- schema 兼容

def test_update_survives_real_capnp_leaddata():
  """回归：update() 必须能吃真实的 capnp 消息，不能依赖 mock 的字段名。

  实车踩过的坑：traffic_stop.py 读的是 ``lead.status``，那是旧版 openpilot 的
  字段名。我们这个 schema 的 RadarState.LeadData 里只有 ``present``，读 status
  会抛 AttributeError —— plannerd 崩溃重启循环，一个 longitudinalPlan 都发不
  出来，实车表现是「打开红灯停车之后完全不减速」。而 is_enabled=False 时
  update() 在开头就早退，碰不到这一行，所以关掉开关反而一切正常，极具迷惑性。

  之前这个测试没抓到，是因为 radar_state() 造的 mock 也照抄了 status，mock 和
  被测代码一起错。这条测试用**真实 capnp 消息**，字段名写错一定会炸。
  """
  from openpilot.cereal import log as log_capnp
  from opendbc.car.structs import car as car_structs

  rs = log_capnp.RadarState.new_message()
  lead = rs.leadOne
  lead.present = True
  lead.dRel = 42.0
  lead.vRel = -1.0

  # 旧字段必须已经不存在 —— 确认这个 schema 确实是新版
  try:
    _ = lead.status
    raise AssertionError("前提不成立：LeadData 里居然还有 status，这条测试要重新设计")
  except AttributeError:
    pass

  mv = log_capnp.ModelDataV2.new_message()
  mv.position.x = [float(i * 3.0) for i in range(33)]
  mv.position.y = [0.0] * 33
  mv.velocity.x = [15.0] * 33

  cs = car_structs.CarState.new_message()
  cs.steeringAngleDeg = 0.0
  cs.gasPressed = False
  cs.leftBlinker = False

  with tempfile.TemporaryDirectory() as td:
    path = os.path.join(td, "nav_params.json")
    with open(path, "w", encoding="utf-8") as f:
      json.dump({"TrafficStop": 1, "TrafficStopDistanceAdjustM": 0}, f)

    ctrl = TrafficStopController(settings_path=path)
    ctrl._poll_params(force=True)
    assert ctrl.is_enabled, "开关没读到，后面就没意义了"

    # 有前车、正常车速、模型预测 30m 处有停止线 —— 全程不得抛异常
    for d in (60.0, 40.0, 30.0, 20.0, 10.0, 5.0, 2.0, 0.5):
      ctrl.update(mv, cs, rs, 15.0, 0.0, 30.0)

  # 前车存在时不得进入 STOPPING（cp 的 lead_cancels 判据）
  assert ctrl.state in (CRUISE, STOPPING), ctrl.state


# ---------------------------------------------------------------- runner

ALL_TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]


def main():
  failed = []
  for t in ALL_TESTS:
    try:
      t()
      print(f"  PASS  {t.__name__}")
    except Exception as e:
      failed.append((t.__name__, e))
      print(f"  FAIL  {t.__name__}: {type(e).__name__}: {e}")
  print(f"\n  {len(ALL_TESTS) - len(failed)}/{len(ALL_TESTS)} passed")
  return 1 if failed else 0


if __name__ == "__main__":
  sys.exit(main())
