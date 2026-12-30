#!/usr/bin/env python3
"""Independent RadarD using vision primary matching and physical dPath leadTwo."""

from __future__ import annotations

import time
from typing import Any

from openpilot.cereal import car, log, messaging
from openpilot.common.params import Params
from openpilot.common.realtime import Priority, config_realtime_process
from openpilot.common.runtime_diagnostics import RuntimeDiagnostics
from openpilot.selfdrive.carrot.radar_motion.native import BACKEND as MOTION_BACKEND
from openpilot.common.swaglog import cloudlog
from opendbc.car.hyundai.values import HyundaiExtFlags
from openpilot.selfdrive.carrot.radar import effective_radar_track_mode
from openpilot.selfdrive.carrot.radar_motion.coordinates import device_yaw_to_radar
from openpilot.selfdrive.carrot.radar_motion.timing import front_radar_distance_delay_s
from openpilot.selfdrive.carrot.radar.diag_log import RadarDiagLogger, num
from openpilot.selfdrive.carrot.radar_motion import (
  DPathRadarController,
)
from openpilot.selfdrive.carrot.radar_motion.controller import (
  CUSTIN_CONTROL_ESCC_ONLY,
  CUSTIN_CROSS_CHECK_MAX_DPATH_M,
  CUSTIN_CROSS_CHECK_MAX_DREL_ERR_M,
  CUSTIN_CROSS_CHECK_MAX_VLEAD_ERR_MPS,
  CUSTIN_CROSS_CHECK_MAX_YREL_ERR_M,
  CUSTIN_CROSS_CHECK_LOW_VISION_MAX_DREL_ERR_M,
  CUSTIN_CROSS_CHECK_LOW_VISION_MAX_VLEAD_ERR_MPS,
  CUSTIN_RADAR_TID_BASE,
  CUSTIN_RADAR_TRACKS,
  _custin_cross_checked_ids,
  _model_path,
)
from openpilot.selfdrive.carrot.radar_motion.primary import (
  VISION_LEAD_MIN_PROB,
  vision_lead_from_model,
)


CORNER_RADAR_FLAGS = int(
  HyundaiExtFlags.CORNER_RADAR_OBJECTS_235
  | HyundaiExtFlags.CORNER_RADAR_OBJECTS_180
  | HyundaiExtFlags.CORNER_RADAR_OBJECTS_430
)
PRODUCTION_CUT_IN_SENSITIVITY = 3
EMPTY_LEAD = {
  "dRel": 0.0,
  "yRel": 0.0,
  "vRel": 0.0,
  "aRel": 0.0,
  "vLead": 0.0,
  "aLead": 0.0,
  "dPath": 0.0,
  "vLat": 0.0,
  "vLeadK": 0.0,
  "aLeadK": 0.0,
  "fcw": False,
  "status": False,
  "aLeadTau": 0.0,
  "modelProb": 0.0,
  "radar": False,
  "radarTrackId": -1,
  "jLead": 0.0,
  "score": 0.0,
  "cutOutTime": 0.0,
  "cutOutConfidence": 0.0,
}


def empty_lead() -> dict[str, Any]:
  return EMPTY_LEAD.copy()


def corner_radar_enabled(CP: car.CarParams, enable_corner_radar: int) -> bool:
  return (
    CP.brand == "hyundai"
    and enable_corner_radar > 0
    and bool(int(CP.extFlags) & CORNER_RADAR_FLAGS)
  )


def bosch_radar_tracks_active(CP: car.CarParams, enable_radar_tracks: int) -> bool:
  """Cars whose liveTracks cadence comes from RadarInterface's frame counter.

  This is the same condition that builds the Hyundai Bosch provider in
  opendbc hyundai/radar_interface.py, so it selects exactly the configurations
  whose liveTracks publication is gated on `self.frame % 5 == 0` inside
  radarcan's exact 100 Hz card-batch stream instead of a radar CAN trigger.
  """
  return (
    CP.brand == "hyundai"
    and bool(int(CP.extFlags) & int(HyundaiExtFlags.BOSCH_RADAR))
    and enable_radar_tracks > 0
  )


def _yaw_rate(live_pose: Any) -> float:
  angular_velocity = getattr(live_pose, "angularVelocityDevice", None)
  if (
    angular_velocity is not None
    and bool(getattr(angular_velocity, "valid", False))
    and bool(getattr(live_pose, "inputsOK", False))
    and bool(getattr(live_pose, "sensorsOK", False))
  ):
    value = float(getattr(angular_velocity, "z", 0.0))
    return device_yaw_to_radar(value)
  return 0.0


def _model_measurement_time_s(sm: messaging.SubMaster) -> float:
  """Use the camera exposure time, not model publication time."""
  timestamp_eof_ns = int(getattr(sm["modelV2"], "timestampEof", 0))
  model_log_ns = int(sm.logMonoTime["modelV2"])
  return float(timestamp_eof_ns if timestamp_eof_ns > 0 else model_log_ns) * 1e-9


class DPathRadarD:
  """Own and publish radarState without importing controls.radard."""

  def __init__(self, CP: car.CarParams) -> None:
    params = Params()
    enable_radar_tracks = effective_radar_track_mode(
      CP.brand,
      CP.radarUnavailable,
      params.get_int("EnableRadarTracks"),
    )
    self.controller = DPathRadarController(
      prefer_corner_radar=corner_radar_enabled(
        CP,
        params.get_int("EnableCornerRadar"),
      ),
      enable_radar_tracks=enable_radar_tracks,
      cut_in_sensitivity=PRODUCTION_CUT_IN_SENSITIVITY,
      front_radar_measurement_delay_s=front_radar_distance_delay_s(CP),
      production_live_tracks=True,
    )
    self.radar_state = log.RadarState.new_message()
    self.radar_state_valid = False
    # 控制决策诊断日志：每帧存下重放门控所需的全部输入与最终 lead 决策
    self.diag = RadarDiagLogger("ctl", constants={
      "cross_drel_err_m": CUSTIN_CROSS_CHECK_MAX_DREL_ERR_M,
      "cross_drel_err_low_vision_m": CUSTIN_CROSS_CHECK_LOW_VISION_MAX_DREL_ERR_M,
      "cross_yrel_err_m": CUSTIN_CROSS_CHECK_MAX_YREL_ERR_M,
      "cross_vlead_err_mps": CUSTIN_CROSS_CHECK_MAX_VLEAD_ERR_MPS,
      "cross_vlead_err_low_vision_mps": CUSTIN_CROSS_CHECK_LOW_VISION_MAX_VLEAD_ERR_MPS,
      "cross_dpath_m": CUSTIN_CROSS_CHECK_MAX_DPATH_M,
      "vision_lead_min_prob": VISION_LEAD_MIN_PROB,
      "control_escc_only": CUSTIN_CONTROL_ESCC_ONLY,
      "enable_radar_tracks": self.controller.enable_radar_tracks,
      "cloud_tid_base": CUSTIN_RADAR_TID_BASE,
      "cloud_tracks": CUSTIN_RADAR_TRACKS,
    })

  def update(self, sm: messaging.SubMaster, rr: car.RadarData) -> None:
    self.radar_state_valid = sm.all_checks()
    # Cap'n Proto arenas cannot reclaim replaced lists/structs. Keeping this
    # builder across frames retains old allocations for the whole drive, even
    # though publish() copies only the currently reachable data.
    self.radar_state = log.RadarState.new_message()
    self.radar_state.mdMonoTime = sm.logMonoTime["modelV2"]
    self.radar_state.carStateMonoTime = sm.logMonoTime["carState"]
    self.radar_state.radarErrors = rr.errors

    model_time_s = _model_measurement_time_s(sm)
    radar_time_s = float(sm.logMonoTime["liveTracks"]) * 1e-9
    time_s = (
      model_time_s
      if model_time_s > 0.0
      else 1e-9 * max(sm.logMonoTime.values())
    )
    yaw_rate_rad_s = _yaw_rate(sm["livePose"])
    output = self.controller.update(
      time_s=time_s,
      v_ego=float(sm["carState"].vEgo),
      radar_points=rr.points,
      model=sm["modelV2"],
      yaw_rate_rad_s=yaw_rate_rad_s,
      radar_to_model_time_s=model_time_s - radar_time_s,
    )
    self.radar_state.leadOne = output.lead_one or empty_lead()
    self.radar_state.leadTwo = output.lead_two or empty_lead()
    self.radar_state.leadLeft = output.lead_left or empty_lead()
    self.radar_state.leadRight = output.lead_right or empty_lead()
    self.radar_state.leadsLeft = output.leads_left
    self.radar_state.leadsCenter = output.leads_center
    self.radar_state.leadsRight = output.leads_right
    self.radar_state.leadsCutIn = output.leads_cutin
    self.radar_state.leadCutInRisk = output.lead_cutin_risk or empty_lead()
    self.radar_state.leadsLeft2 = output.leads_left2
    self.radar_state.leadsRight2 = output.leads_right2
    self._record_diag(sm, rr, output, model_time_s, radar_time_s, time_s, yaw_rate_rad_s)

  @staticmethod
  def _lead_brief(lead: dict[str, Any] | None) -> dict[str, Any] | None:
    if lead is None:
      return None
    return {
      "d": num(lead.get("dRel")),
      "vr": num(lead.get("vRel")),
      "vl": num(lead.get("vLead")),
      "ar": num(lead.get("aRel")),
      "dp": num(lead.get("dPath")),
      "al": num(lead.get("aLeadTau")),
      "prob": num(lead.get("modelProb")),
      "radar": int(bool(lead.get("radar"))),
      "tid": int(lead.get("radarTrackId", -1) or -1),
      "score": num(lead.get("score")),
    }

  def _record_diag(self, sm, rr, output, model_time_s, radar_time_s, time_s, yaw_rate_rad_s) -> None:
    """旁路写诊断帧；任何异常都吞掉，不影响 radarState 发布。"""
    if self.diag is None:
      return
    try:
      model = sm["modelV2"]
      path = _model_path(model)
      vision = vision_lead_from_model(model)
      xchk = sorted(_custin_cross_checked_ids(rr.points, model, path))
      pts = [
        [int(p.trackId), num(p.dRel), num(p.yRel), num(p.vRel), num(p.vLead),
         num(p.aRel), int(p.trackState or 0), str(p.radarSource)]
        for p in rr.points
      ]
      ctrl = (xchk if CUSTIN_CONTROL_ESCC_ONLY else
              sorted(int(p.trackId) for p in rr.points
                     if CUSTIN_RADAR_TID_BASE <= int(p.trackId) < CUSTIN_RADAR_TID_BASE + CUSTIN_RADAR_TRACKS))
      self.diag.write({
        "t": round(time.time(), 3),
        "ts": num(time_s, 4),
        "mt": num(model_time_s, 4),
        "rt": num(radar_time_s, 4),
        "dts": num(model_time_s - radar_time_s, 4),
        "ve": num(sm["carState"].vEgo),
        "yaw": num(yaw_rate_rad_s, 4),
        "path": [[num(x), num(y)] for x, y in path],
        "vis": (None if vision is None else {
          "p": num(vision.probability),
          "d": num(vision.d_rel),
          "y": num(vision.y_rel),
          "v": num(vision.velocity),
          "xs": num(vision.x_std),
          "ys": num(vision.y_std),
          "vs": num(vision.v_std),
          "a": num(vision.acceleration),
        }),
        "pts": pts,
        "xchk": xchk,
        "ctrl": ctrl,
        "lead1": self._lead_brief(output.lead_one),
        "lead2": self._lead_brief(output.lead_two),
      })
    except Exception:
      pass

  def publish(self, pm: messaging.PubMaster) -> None:
    radar_msg = messaging.new_message("radarState")
    radar_msg.valid = self.radar_state_valid
    radar_msg.radarState = self.radar_state
    pm.send("radarState", radar_msg)


def main() -> None:
  config_realtime_process(5, Priority.CTRL_LOW)

  cloudlog.info("dPath radard is waiting for CarParams")
  CP = messaging.log_from_bytes(
    Params().get("CarParams", block=True),
    car.CarParams,
  )
  cloudlog.info("dPath radard got CarParams")

  # Hyundai Bosch publishes liveTracks on RadarInterface's 20 Hz frame counter,
  # driven by card's exact batches and independent of modelV2. A conflated read
  # once per modelV2 wake therefore aliases 2:1 whenever the two 20 Hz clocks
  # drift onto the same boundary, and the conflated queue discards the second
  # record. Waking on liveTracks as well keeps the observed cadence equal to the
  # publication cadence.
  # Its 11.2 Hz lower bound is unchanged, and every other car keeps the single poll.
  poll: str | list[str] = "modelV2"
  if bosch_radar_tracks_active(CP, effective_radar_track_mode(
      CP.brand, CP.radarUnavailable, Params().get_int("EnableRadarTracks"))):
    poll = ["modelV2", "liveTracks"]

  sm = messaging.SubMaster(
    ["modelV2", "carState", "liveTracks", "livePose"],
    poll=poll,
    ignore_alive=["livePose"],
    ignore_valid=["livePose"],
  )
  pm = messaging.PubMaster(["radarState"])
  radar = DPathRadarD(CP)
  diagnostics = RuntimeDiagnostics('radard', cloudlog.event)

  while True:
    sm.update()
    if sm.updated["modelV2"]:
      start, cpu_start = time.monotonic(), time.thread_time()
      radar.update(sm, sm["liveTracks"])
      radar.publish(pm)
      diagnostics.record(context={'motion_backend': MOTION_BACKEND}, work_ms=(time.monotonic() - start) * 1000,
                         thread_cpu_ms=(time.thread_time() - cpu_start) * 1000,
                         model_age_ms=(start - sm.logMonoTime['modelV2'] * 1e-9) * 1000,
                         tracks_age_ms=(start - sm.logMonoTime['liveTracks'] * 1e-9) * 1000)


if __name__ == "__main__":
  main()
