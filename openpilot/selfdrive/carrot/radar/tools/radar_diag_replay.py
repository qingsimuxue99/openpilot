#!/usr/bin/env python3
"""离线回放 0x238 点云诊断日志，用「当前设备代码」重算门控并对比修复前后差异。

ctl 流每行都存了完整的门控输入（雷达点、视觉 lead、规划路径），所以修复
controller.py / radar_interface.py 之后，拿修复前录下的同一份日志跑一遍，
就能逐帧看出哪些点从「放行」变「拦住」或反过来，不用再上路复现。
src 流的 sw 字段记录点云总开关（1 开 / 0 关），--raw 会列出开关切换时刻，
便于区分「雷达没看到」和「点云被手动关掉」。

用法（在设备上）：
  cd /data/openpilot
  PYTHONPATH=/data/openpilot:/data/openpilot/openpilot /usr/local/venv/bin/python3 \
    openpilot/selfdrive/carrot/radar/tools/radar_diag_replay.py \
    /data/carrot_state/radar_diag/ctl_xxx.jsonl [--raw src_xxx.jsonl] [--events] [--limit N]

  --selftest 只用内置合成帧自检回放链路，不需要真实日志。
"""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from types import SimpleNamespace

from openpilot.selfdrive.carrot.radar_motion.controller import (
  CUSTIN_RADAR_TID_BASE,
  CUSTIN_RADAR_TRACKS,
  _custin_cross_checked_ids,
)
from openpilot.selfdrive.carrot.radar_motion.primary import RADAR_TO_CAMERA_M

CLOUD_TIDS = frozenset(range(CUSTIN_RADAR_TID_BASE, CUSTIN_RADAR_TID_BASE + CUSTIN_RADAR_TRACKS))


def _is_cloud(tid: int) -> bool:
  return tid in CLOUD_TIDS


def _f(value, default=0.0) -> float:
  return float(value) if value is not None else default


def _points(rec: dict) -> list[SimpleNamespace]:
  """还原 ctl 帧里的雷达点，使 _custin_cross_checked_ids 能直接吃。"""
  out = []
  for row in rec.get("pts", []):
    # [trackId, dRel, yRel, vRel, vLead, aRel, trackState, radarSource]
    a_rel = row[5]
    out.append(SimpleNamespace(
      trackId=int(row[0]),
      dRel=_f(row[1]),
      yRel=_f(row[2]),
      vRel=_f(row[3]),
      vLead=_f(row[4]),
      aRel=math.nan if a_rel is None else _f(a_rel),
      trackState=int(row[6] or 0),
      radarSource=row[7],
      measured=True,
    ))
  return out


def _model(rec: dict) -> SimpleNamespace:
  vis = rec.get("vis")
  if vis is None:
    return SimpleNamespace(leadsV3=(), position=SimpleNamespace(x=(), y=()))
  lead = SimpleNamespace(
    x=[_f(vis.get("d")) + RADAR_TO_CAMERA_M],
    y=[-_f(vis.get("y"))],
    v=[_f(vis.get("v"))],
    prob=_f(vis.get("p")),
    xStd=[_f(vis.get("xs"), 1.0)],
    yStd=[_f(vis.get("ys"), 1.0)],
    vStd=[_f(vis.get("vs"), 1.0)],
    a=[_f(vis.get("a"))],
  )
  return SimpleNamespace(leadsV3=[lead], position=SimpleNamespace(x=(), y=()))


def _path(rec: dict) -> tuple[tuple[float, float], ...]:
  return tuple((float(x), float(y)) for x, y in rec.get("path", []))


def _ctrl_ids(points, xchk) -> frozenset[int]:
  return frozenset(
    p.trackId for p in points
    if _is_cloud(p.trackId) and not (p.aRel < -100.0) and p.trackId in xchk
  )


def _load(path: str, limit: int):
  with open(path, "r") as f:
    for i, line in enumerate(f):
      if limit and i >= limit:
        break
      line = line.strip()
      if not line:
        continue
      try:
        rec = json.loads(line)
      except json.JSONDecodeError:
        continue
      if rec.get("type") == "meta":
        yield rec
      else:
        yield rec


def replay(ctl_path: str, limit: int, want_events: bool):
  stats = Counter()
  diff_added: Counter = Counter()
  diff_removed: Counter = Counter()
  events: list[str] = []
  prev_tids: set[int] = set()
  prev_drel: dict[int, float] = {}
  prev_ctrl: set[int] = set()
  prev_xchk: set[int] = set()
  prev_lead_tid = -1
  prev_vis_prob = 0.0
  first_t = last_t = None

  for rec in _load(ctl_path, limit):
    if rec.get("type") == "meta":
      print(f"日志版本信息: stream={rec.get('stream')} 时间={rec.get('t')} 常量={rec.get('constants')}")
      continue
    t = rec.get("t", 0.0)
    first_t = t if first_t is None else first_t
    last_t = t
    stats["frames"] += 1
    points = _points(rec)
    model = _model(rec)
    path = _path(rec)
    xchk_now = set(_custin_cross_checked_ids(points, model, path))
    ctrl_now = set(_ctrl_ids(points, xchk_now))
    xchk_old = set(rec.get("xchk", []))
    ctrl_old = set(rec.get("ctrl", []))
    cloud_tids = {p.trackId for p in points if _is_cloud(p.trackId)}
    stats["display_frames"] += bool(cloud_tids)
    stats["xchk_frames"] += bool(xchk_now)
    stats["ctrl_frames"] += bool(ctrl_now)
    stats["ctrl_points"] += len(ctrl_now)
    for tid in ctrl_now - ctrl_old:
      diff_added[tid] += 1
    for tid in ctrl_old - ctrl_now:
      diff_removed[tid] += 1
    if ctrl_now != ctrl_old:
      stats["ctrl_changed_frames"] += 1
    lead = rec.get("lead1") or {}
    lead_tid = int(lead.get("tid", -1) or -1)
    if _is_cloud(lead_tid):
      stats["cloud_lead_frames"] += 1
      if lead_tid in ctrl_now:
        stats["cloud_lead_now_allowed"] += 1
    vis_prob = float((rec.get("vis") or {}).get("p", 0.0))
    if want_events:
      n = rec.get("n", stats["frames"])
      for tid in sorted(cloud_tids - prev_tids):
        events.append(f"[{n}] t={t:.3f} 点云出现 TID{tid}")
      for tid in sorted(prev_tids - cloud_tids):
        events.append(f"[{n}] t={t:.3f} 点云消失 TID{tid}")
      for p in points:
        if not _is_cloud(p.trackId):
          continue
        d0 = prev_drel.get(p.trackId)
        if d0 is not None and abs(p.dRel - d0) >= 2.5:
          events.append(f"[{n}] t={t:.3f} 距离突跳 TID{p.trackId} {d0:.2f}->{p.dRel:.2f}m 视觉概率={vis_prob:.2f}")
      for tid in sorted(ctrl_now - prev_ctrl):
        events.append(f"[{n}] t={t:.3f} 进入控制 TID{tid}")
      for tid in sorted(prev_ctrl - ctrl_now):
        events.append(f"[{n}] t={t:.3f} 退出控制 TID{tid}")
      if xchk_now != prev_xchk:
        events.append(f"[{n}] t={t:.3f} 交叉确认 {sorted(prev_xchk)} -> {sorted(xchk_now)}")
      if lead_tid != prev_lead_tid:
        events.append(f"[{n}] t={t:.3f} 主目标来源 {prev_lead_tid} -> {lead_tid} dRel={lead.get('d')}")
      if (prev_vis_prob >= 0.40) != (vis_prob >= 0.40):
        events.append(f"[{n}] t={t:.3f} 视觉概率穿越0.40 {prev_vis_prob:.2f}->{vis_prob:.2f}")
    prev_tids = cloud_tids
    prev_drel = {p.trackId: p.dRel for p in points if _is_cloud(p.trackId)}
    prev_ctrl, prev_xchk = ctrl_now, xchk_now
    prev_lead_tid, prev_vis_prob = lead_tid, vis_prob

  print(f"\n回放 {ctl_path}")
  print(f"  帧数={stats['frames']} 时间跨度={(last_t or 0) - (first_t or 0):.1f}s")
  print(f"  有显示点云帧={stats['display_frames']} 交叉确认帧={stats['xchk_frames']}")
  print(f"  当前代码控制放行帧={stats['ctrl_frames']} 放行点次={stats['ctrl_points']}")
  print(f"  日志中点云被选为主目标帧={stats['cloud_lead_frames']}（其中当前代码仍放行={stats['cloud_lead_now_allowed']}）")
  print(f"  与录制时相比控制集合变化帧={stats['ctrl_changed_frames']}")
  print(f"  修复后新增放行: {dict(diff_added) or '无'}")
  print(f"  修复后新增拦住: {dict(diff_removed) or '无'}")
  if want_events:
    print(f"\n事件数={len(events)}（最多显示 200 条）")
    for line in events[:200]:
      print("  " + line)
  return stats


def summarize_raw(path: str, limit: int) -> None:
  stats: Counter = Counter()
  scores: Counter = Counter()
  jumps: list[str] = []
  switch_events: list[str] = []
  prev_drel: dict[int, float] = {}
  prev_ctrl: set[int] = set()
  prev_sw = None
  for rec in _load(path, limit):
    if rec.get("type") == "meta":
      print(f"原始流版本信息: 常量={rec.get('constants')}")
      continue
    stats["frames"] += 1
    # sw: 1=点云总开关开启、0=关闭（旧日志无此字段则不计）
    sw = rec.get("sw")
    stats["switch_on_frames"] += int(sw == 1)
    stats["switch_off_frames"] += int(sw == 0)
    if sw is not None and prev_sw is not None and sw != prev_sw:
      switch_events.append(f"[{rec.get('n')}] t={rec.get('t')} 点云开关 {prev_sw}->{sw}")
    if sw is not None:
      prev_sw = sw
    ctrl: set[int] = set()
    for slot in rec.get("slots", []):
      tid = int(slot["id"])
      if slot.get("sc") is not None:
        scores[int(slot["sc"])] += 1
      if slot.get("keep"):
        stats["kept_slots"] += 1
      if slot.get("ctrl"):
        stats["ctrl_slots"] += 1
        ctrl.add(tid)
      d = slot.get("r")
      d0 = prev_drel.get(tid)
      if d is not None and d0 is not None and abs(d - d0) >= 2.5:
        jumps.append(f"[{rec.get('n')}] t={rec.get('t')} TID{tid} {d0:.2f}->{d:.2f}m SCORE={slot.get('sc')}")
      prev_drel[tid] = d if d is not None else 0.0
    if ctrl != prev_ctrl:
      stats["ctrl_change_frames"] += 1
    prev_ctrl = ctrl
  print(f"\n原始流 {path}")
  print(f"  帧数={stats['frames']} 有效槽位={stats['kept_slots']} 控制候选槽位={stats['ctrl_slots']}")
  print(f"  控制候选集合变化帧={stats['ctrl_change_frames']}")
  print(f"  点云总开关: 开={stats['switch_on_frames']}帧 关={stats['switch_off_frames']}帧 切换 {len(switch_events)} 次")
  for line in switch_events[:20]:
    print("  " + line)
  print(f"  SCORE 分布(前12)={scores.most_common(12)}")
  print(f"  单帧距离跳变>=2.5m 共 {len(jumps)} 次（前20）")
  for line in jumps[:20]:
    print("  " + line)


SELFTEST = {
  "t": 1767000000.0, "n": 0, "ve": 15.0,
  "path": [[0.0, 0.0], [10.0, 0.0], [20.0, 0.0], [30.0, 0.0]],
  "vis": {"p": 0.12, "d": 40.0, "y": 0.0, "v": 8.0},
  "pts": [
    [1, 30.0, 0.0, -7.0, 8.0, 0.0, 2, "scc"],
    [200, 12.6, -0.3, -7.0, 8.0, -999.0, 0, "frontRadar"],
    [201, 45.0, -3.2, -2.0, 13.0, -999.0, 0, "frontRadar"],
  ],
  "xchk": [], "ctrl": [],
  "lead1": {"d": 30.0, "tid": 1},
}


def selftest(tmp_path: str = "/tmp/radar_diag_selftest.jsonl") -> None:
  with open(tmp_path, "w") as f:
    f.write(json.dumps(SELFTEST, ensure_ascii=False) + "\n")
  replay(tmp_path, 0, True)


def main() -> None:
  ap = argparse.ArgumentParser()
  ap.add_argument("ctl", nargs="?", help="ctl 流 jsonl 路径")
  ap.add_argument("--raw", help="可选的 src 流 jsonl 路径")
  ap.add_argument("--events", action="store_true", help="打印点云变化事件流")
  ap.add_argument("--limit", type=int, default=0, help="只回放前 N 条记录")
  ap.add_argument("--selftest", action="store_true", help="合成帧自检")
  args = ap.parse_args()
  if args.selftest:
    selftest()
  elif args.ctl:
    replay(args.ctl, args.limit, args.events)
  else:
    ap.error("需要 ctl 路径或 --selftest")
  if args.raw:
    summarize_raw(args.raw, args.limit)


if __name__ == "__main__":
  main()
