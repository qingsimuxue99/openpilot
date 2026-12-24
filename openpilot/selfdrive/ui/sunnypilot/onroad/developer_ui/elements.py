"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import pyray as rl
from dataclasses import dataclass

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.sunnypilot.model_info import default_model_name
from openpilot.sunnypilot.models.helpers import get_selected_bundle
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.lib.multilang import tr


@dataclass
class UiElement:
  value: str
  label: str
  unit: str
  color: rl.Color
  val_text: str = ""
  label_text: str = ""
  unit_text: str = ""
  val_width: float = 0.0
  label_width: float = 0.0
  unit_width: float = 0.0
  total_width: float = 0.0
  value_parts: list[tuple[str, rl.Color]] | None = None

  def measure(self, font, font_size: int):
    self.label_text = f"{self.label} " if self.label else ""
    self.val_text = self.value
    self.unit_text = f" {self.unit}" if self.unit else ""

    self.label_width = measure_text_cached(font, self.label_text, font_size, 0).x
    self.val_width = (sum(measure_text_cached(font, text, font_size, 0).x for text, _ in self.value_parts)
              if self.value_parts is not None else measure_text_cached(font, self.val_text, font_size, 0).x)
    self.unit_width = measure_text_cached(font, self.unit_text, font_size, 0).x if self.unit else 0

    self.total_width = self.label_width + self.val_width + self.unit_width


class LeadInfoElement:
  @staticmethod
  def get_lead_status(sm):
    lead_one = sm['radarState'].leadOne
    return lead_one.present, lead_one.dRel, lead_one.vRel

  @staticmethod
  def get_lead_color(lead_d_rel: float, lead_v_rel: float = 0.0, use_v_rel: bool = False) -> rl.Color:
    if use_v_rel:
      if lead_v_rel < -4.4704:
        return rl.RED
      elif lead_v_rel < 0:
        return rl.Color(255, 188, 0, 255)  # Orange
    else:
      if lead_d_rel < 5:
        return rl.RED
      elif lead_d_rel < 15:
        return rl.Color(255, 188, 0, 255)  # Orange
    return rl.WHITE


class LateralControlElement:
  @staticmethod
  def get_lat_color(lat_active: bool, steer_override: bool, angle_steers: float = 0.0,
                    check_angle: bool = False) -> rl.Color:
    color = rl.WHITE
    if lat_active:
      color = rl.Color(145, 155, 149, 255) if steer_override else rl.Color(0, 255, 0, 255)

    if check_angle and lat_active:
      if abs(angle_steers) > 180:
        color = rl.RED
      elif abs(angle_steers) > 90:
        color = rl.Color(255, 188, 0, 255)
      else:
        # Keep green/grey from above
        pass
    elif check_angle and not lat_active:
      if abs(angle_steers) > 180:
        color = rl.RED
      elif abs(angle_steers) > 90:
        color = rl.Color(255, 188, 0, 255)

    return color


class RelDistElement(LeadInfoElement):
  def __init__(self):
    self.unit = "m"

  def update(self, sm, is_metric: bool) -> UiElement:
    lead_status, lead_d_rel, _ = self.get_lead_status(sm)
    value = f"{lead_d_rel:.0f}" if lead_status else "-"
    color = self.get_lead_color(lead_d_rel) if lead_status else rl.WHITE
    return UiElement(value, tr("REL DIST"), self.unit, color)


class RelSpeedElement(LeadInfoElement):
  def __init__(self):
    self.unit = "km/h"

  def update(self, sm, is_metric: bool) -> UiElement:
    lead_status, _, lead_v_rel = self.get_lead_status(sm)

    self.unit = "km/h" if is_metric else "mph"

    conversion = CV.MS_TO_KPH if is_metric else CV.MS_TO_MPH
    value = f"{lead_v_rel * conversion:.0f}" if lead_status else "-"
    color = self.get_lead_color(0, lead_v_rel, use_v_rel=True) if lead_status else rl.WHITE

    return UiElement(value, tr("REL SPEED"), self.unit, color)


class SteeringAngleElement(LateralControlElement):
  def __init__(self):
    self.unit = ""

  def update(self, sm, is_metric: bool) -> UiElement:
    car_state = sm['carState']
    angle_steers = car_state.steeringAngleDeg
    lat_active = sm['carControl'].latActive
    steer_override = car_state.steeringPressed

    value = f"{angle_steers:.1f}°"
    color = self.get_lat_color(lat_active, steer_override, angle_steers, check_angle=True)

    return UiElement(value, tr("REAL STEER"), self.unit, color)


class DesiredSteeringAngleElement(LateralControlElement):
  def __init__(self):
    self.unit = ""

  def update(self, sm, is_metric: bool) -> UiElement:
    car_state = sm['carState']
    controls_state = sm['controlsState']
    lat_active = sm['carControl'].latActive
    angle_steers = car_state.steeringAngleDeg
    steer_angle_desired = controls_state.lateralControlState.angleState.steeringAngleDeg

    value = f"{steer_angle_desired:.1f}°" if lat_active else "-"

    color = rl.WHITE
    if lat_active:
      if abs(angle_steers) > 180:
        color = rl.RED
      elif abs(angle_steers) > 90:
        color = rl.Color(255, 188, 0, 255)
      else:
        color = rl.Color(0, 255, 0, 255)

    return UiElement(value, tr("DESIRED STEER"), self.unit, color)


class ActualLateralAccelElement(LateralControlElement):
  def __init__(self):
    self.unit = "m/s^2"

  def update(self, sm, is_metric: bool) -> UiElement:
    controls_state = sm['controlsState']
    curvature = controls_state.curvature
    v_ego = sm['carState'].vEgo
    roll = sm['vehicleParameters'].roll if sm.valid['vehicleParameters'] else 0.0
    lat_active = sm['carControl'].latActive
    steer_override = sm['carState'].steeringPressed

    actual_lat_accel = (curvature * v_ego ** 2) - (roll * 9.81)
    value = f"{actual_lat_accel:.2f}"
    color = self.get_lat_color(lat_active, steer_override)

    return UiElement(value, tr("ACTUAL L.A."), self.unit, color)


class DesiredLateralAccelElement(LateralControlElement):
  def __init__(self):
    self.unit = "m/s^2"

  def update(self, sm, is_metric: bool) -> UiElement:
    controls_state = sm['controlsState']
    desired_curvature = controls_state.desiredCurvature
    v_ego = sm['carState'].vEgo
    roll = sm['vehicleParameters'].roll if sm.valid['vehicleParameters'] else 0.0
    lat_active = sm['carControl'].latActive
    steer_override = sm['carState'].steeringPressed

    desired_lat_accel = (desired_curvature * v_ego ** 2) - (roll * 9.81)
    value = f"{desired_lat_accel:.2f}" if lat_active else "-"
    color = self.get_lat_color(lat_active, steer_override)

    return UiElement(value, tr("DESIRED L.A."), self.unit, color)


class DesiredSteeringPIDElement(LateralControlElement):
  def __init__(self):
    self.unit = ""

  def update(self, sm, is_metric: bool) -> UiElement:
    car_state = sm['carState']
    controls_state = sm['controlsState']
    lat_active = sm['carControl'].latActive
    angle_steers = car_state.steeringAngleDeg
    steer_angle_desired = controls_state.lateralControlState.pidState.steeringAngleDesiredDeg

    value = f"{steer_angle_desired:.1f}°" if lat_active else "-"

    color = rl.WHITE
    if lat_active:
      if abs(angle_steers) > 180:
        color = rl.RED
      elif abs(angle_steers) > 90:
        color = rl.Color(255, 188, 0, 255)
      else:
        color = rl.Color(0, 255, 0, 255)

    return UiElement(value, tr("DESIRED STEER"), self.unit, color)


class AEgoElement:
  def __init__(self):
    self.unit = "m/s^2"

  def update(self, sm, is_metric: bool) -> UiElement:
    a_ego = sm['carState'].aEgo
    value = f"{a_ego:.1f}"
    return UiElement(value, "ACC.", self.unit, rl.WHITE)


class LeadSpeedElement(LeadInfoElement):
  def __init__(self):
    self.unit = "km/h"

  def update(self, sm, is_metric: bool) -> UiElement:
    lead_status, _, lead_v_rel = self.get_lead_status(sm)
    v_ego = sm['carState'].vEgo

    self.unit = "km/h" if is_metric else "mph"

    conversion = CV.MS_TO_KPH if is_metric else CV.MS_TO_MPH
    value = f"{(lead_v_rel + v_ego) * conversion:.0f}" if lead_status else "-"
    color = self.get_lead_color(0, lead_v_rel, use_v_rel=True) if lead_status else rl.WHITE

    return UiElement(value, "L.S.", self.unit, color)


class FrictionCoefficientElement:
  def __init__(self):
    self.unit = ""

  def update(self, sm, is_metric: bool) -> UiElement:
    if ui_state.enforce_torque_control and ui_state.custom_torque_params and ui_state.torque_override_enabled:
      return UiElement(f"{ui_state.torque_override_friction:.3f}", tr("FRIC."), self.unit, rl.WHITE)

    ltp = sm['lateralTorqueParameters']
    value = f"{ltp.frictionCoefficientFiltered:.3f}"
    color = rl.Color(0, 255, 0, 255) if ltp.valid else rl.WHITE
    return UiElement(value, tr("FRIC."), self.unit, color)


class StorageElement:
  def __init__(self):
    self.unit = "%"

  def update(self, sm, is_metric: bool) -> UiElement:
    if not sm.valid['deviceState']:
      return UiElement("-", "剩余存储", self.unit, rl.WHITE)

    free_percent = float(sm['deviceState'].freeSpacePercent)
    value = f"{int(round(free_percent))}"

    if free_percent <= 2.0:
      color = rl.RED
    elif free_percent < 10.0:
      color = rl.Color(255, 188, 0, 200)
    else:
      color = rl.Color(0, 255, 0, 200)

    return UiElement(value, "剩余存储", self.unit, color)


class MemoryUsageElement:
  def __init__(self):
    self.unit = ""

  def update(self, sm, is_metric: bool) -> UiElement:
    if not sm.valid['deviceState']:
      return UiElement("-", "内存", self.unit, rl.WHITE)

    device_state = sm['deviceState']
    mem_percent = int(round(device_state.memoryUsagePercent))
    memory_temp = device_state.memoryTempC

    if mem_percent >= 95:
      color = rl.RED
    elif mem_percent >= 85:
      color = rl.Color(255, 188, 0, 200)
    else:
      color = rl.Color(0, 255, 0, 200)

    value_parts = [
      (f"{memory_temp:.0f}", color), (" ", rl.WHITE), ("°C", rl.WHITE), (" ", rl.WHITE),
      (f"{mem_percent}", color), (" ", rl.WHITE), ("%", rl.WHITE),
    ]
    value = "".join(text for text, _ in value_parts)
    return UiElement(value, "内存", self.unit, color, value_parts=value_parts)


class LatAccelFactorElement:
  def __init__(self):
    self.unit = ""

  def update(self, sm, is_metric: bool) -> UiElement:
    if ui_state.enforce_torque_control and ui_state.custom_torque_params and ui_state.torque_override_enabled:
      return UiElement(f"{ui_state.torque_override_lat_accel_factor:.3f}", "L.A.F.", self.unit, rl.WHITE)

    ltp = sm['lateralTorqueParameters']
    value = f"{ltp.latAccelFactorFiltered:.3f}"
    color = rl.Color(0, 255, 0, 255) if ltp.valid else rl.WHITE
    return UiElement(value, "L.A.F.", self.unit, color)


class CpuTempMaxElement:
  def __init__(self):
    self.unit = ""

  def update(self, sm, is_metric: bool) -> UiElement:
    if not sm.valid['deviceState']:
      return UiElement("-", "CPU", self.unit, rl.WHITE)

    device_state = sm['deviceState']
    cpu_temps = device_state.cpuTempC
    max_cpu_temp = max(cpu_temps) if cpu_temps else 0.0
    cpu_usages = device_state.cpuUsagePercent
    cpu_usage = int(round(sum(cpu_usages) / len(cpu_usages))) if cpu_usages else 0

    if max_cpu_temp >= 95:
      color = rl.RED
    elif max_cpu_temp >= 85:
      color = rl.Color(255, 188, 0, 200)
    elif max_cpu_temp >= 75:
      color = rl.Color(255, 230, 0, 200)
    else:
      color = rl.Color(0, 255, 0, 200)

    value_parts = [
      (f"{max_cpu_temp:.0f}", color), (" ", rl.WHITE), ("°C", rl.WHITE), (" ", rl.WHITE),
      (f"{cpu_usage}", color), (" ", rl.WHITE), ("%", rl.WHITE),
    ]
    value = "".join(text for text, _ in value_parts)
    return UiElement(value, "CPU", self.unit, color, value_parts=value_parts)


class EgpuElement:
  @staticmethod
  def _model_name(source: str) -> str:
    bundle = get_selected_bundle(ui_state.params, source)
    return bundle.internalName if bundle else default_model_name(source)

  def update(self, sm, chestnut_state) -> UiElement:
    state = chestnut_state.value
    status_labels = {
      "uncompiled": ("未编译", rl.RED),
      "ready": ("就绪", rl.Color(255, 188, 0, 200)),
      "loading": ("加载中", rl.Color(255, 188, 0, 200)),
      "active": ("运行", rl.Color(0, 255, 0, 200)),
      "failed": ("异常", rl.RED),
    }
    source = "qcom" if state == "disconnected" else "chestnut"
    model_name = self._model_name(source)
    name_color = rl.Color(0, 255, 0, 200) if state == "disconnected" else status_labels.get(state, ("未知", rl.WHITE))[1]
    personality_enumerants = log.LongitudinalPersonality.schema.enumerants
    personality = personality_enumerants.get(ui_state.personality, ui_state.personality)
    personality_color = {
      personality_enumerants["aggressive"]: rl.Color(206, 120, 236, 255),
      personality_enumerants["standard"]: rl.WHITE,
      personality_enumerants["relaxed"]: rl.Color(0, 255, 0, 200),
      personality_enumerants["moreRelaxed"]: rl.Color(120, 200, 255, 255),
    }.get(personality, rl.WHITE)
    value_parts = [("● ", personality_color), (model_name, name_color)]
    if state not in ("disconnected", "active"):
      status_text, status_color = status_labels.get(state, ("未知", rl.WHITE))
      value_parts.extend([(" ", rl.WHITE), (status_text, status_color)])
      if state in ("uncompiled", "failed"):
        value_parts.extend([(" | ", rl.WHITE), (self._model_name("qcom"), rl.Color(0, 255, 0, 200))])
    if state == "active":
      if sm.alive["chestnutGpuState"] and sm.valid["chestnutGpuState"]:
        telemetry = sm["chestnutGpuState"]
        value_parts.extend([
          (" | ", rl.WHITE),
          (f" {telemetry.tempC:.0f}", rl.Color(0, 255, 0, 200)), ("°C ", rl.WHITE),
          (f"{telemetry.gpuUsagePercent}", rl.Color(0, 255, 0, 200)), ("% ", rl.WHITE),
          (f"{telemetry.powerDrawW:.0f}", rl.Color(0, 255, 0, 200)), ("W ", rl.WHITE),
          (f"{telemetry.fanSpeedRpm}", rl.Color(0, 255, 0, 200)), ("rpm", rl.WHITE),
        ])
      else:
        value_parts.extend([(" | ", rl.WHITE), ("GPU遥测不可用", rl.Color(255, 188, 0, 200))])
    value = "".join(text for text, _ in value_parts)
    return UiElement(value, "", "", name_color, value_parts=value_parts)


class SteeringTorqueEpsElement:
  def __init__(self):
    self.unit = "N·dm"

  def update(self, sm, is_metric: bool) -> UiElement:
    steering_torque_eps = sm['carState'].steeringTorqueEps
    value = f"{abs(steering_torque_eps):.1f}"
    return UiElement(value, "E.T.", self.unit, rl.WHITE)


class GpsInfoElement:
  @staticmethod
  def get_gps_data(sm):
    if sm.valid['gpsLocationExternal']:
      return sm['gpsLocationExternal'], True
    elif sm.valid['gpsLocation']:
      return sm['gpsLocation'], True
    return None, False


class BearingDegElement(GpsInfoElement):
  def __init__(self):
    self.unit = ""

  def update(self, sm, is_metric: bool) -> UiElement:
    gps_data, valid = self.get_gps_data(sm)
    if not valid:
      return UiElement("OFF | -", "B.D.", self.unit, rl.WHITE)

    bearing_accuracy_deg = gps_data.bearingAccuracyDeg
    bearing_deg = gps_data.bearingDeg

    if bearing_accuracy_deg != 180.0:
      value = f"{bearing_deg:.0f}°"
      if (337.5 <= bearing_deg <= 360) or (0 <= bearing_deg <= 22.5):
        dir_value = "N"
      elif 22.5 < bearing_deg < 67.5:
        dir_value = "NE"
      elif 67.5 <= bearing_deg <= 112.5:
        dir_value = "E"
      elif 112.5 < bearing_deg < 157.5:
        dir_value = "SE"
      elif 157.5 <= bearing_deg <= 202.5:
        dir_value = "S"
      elif 202.5 < bearing_deg < 247.5:
        dir_value = "SW"
      elif 247.5 <= bearing_deg <= 292.5:
        dir_value = "W"
      else:  # 292.5 < bearing_deg < 337.5
        dir_value = "NW"
    else:
      value = "-"
      dir_value = "OFF"

    return UiElement(f"{dir_value} | {value}", "B.D.", self.unit, rl.WHITE)


class AltitudeElement(GpsInfoElement):
  def __init__(self):
    self.unit = "m"

  def update(self, sm, is_metric: bool) -> UiElement:
    gps_data, valid = self.get_gps_data(sm)

    gps_accuracy = 0.0
    altitude = 0.0

    if valid:
      altitude = gps_data.altitude
      if sm.valid['gpsLocationExternal']:
        gps_accuracy = gps_data.horizontalAccuracy
      else:
        gps_accuracy = 1.0  # Simulate valid for legacy check

    value = f"{altitude:.1f}" if gps_accuracy != 0.0 else "-"
    return UiElement(value, "ALT.", self.unit, rl.WHITE)
