#!/usr/bin/env python3
"""Replay CAN frames from a local rlog directory to a connected panda / panda jungle.

This script intentionally does not import openpilot's LogReader: LogReader pulls in
Linux-only modules (fcntl), which makes it unusable on a plain Windows Python.
Only `can` events are sent to the jungle. Other rlog services (carState,
selfdriveState, modelV2, amapNavi, 7705 JSON, ...) cannot be replayed over CAN;
use `tools/replay/replay` on a Linux host to republish those messages.
"""

import argparse
import re
import sys
import time
import types
from collections import Counter
from pathlib import Path

import zstandard as zstd


def find_repo_root() -> Path:
  start = Path(__file__).resolve()
  for p in [start.parent, *start.parents]:
    if (p / "panda" / "__init__.py").is_file() and (p / "openpilot" / "__init__.py").is_file():
      return p
  raise RuntimeError("Cannot locate openpilot repo root (panda/ + openpilot/ not found)")


REPO_ROOT = find_repo_root()
for path in (REPO_ROOT, REPO_ROOT / "opendbc_repo"):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from openpilot.cereal import log as capnp_log  # noqa: E402
from openpilot.cereal import car as capnp_car  # noqa: E402

# panda 固件默认 SAFETY_SILENT：所有 TX 都被丢掉，回放必须先放到 allOutput，
# 否则 USB 写入成功、总线上一条帧都没有（这正是"回放没反应"最常见的原因）。
SAFETY_MODES = {
  "all": capnp_car.CarParams.SafetyModel.allOutput,
  "silent": capnp_car.CarParams.SafetyModel.silent,
}


def install_fcntl_stub():
  """panda.python imports fcntl for SPI support; USB replay does not need it."""
  if "fcntl" in sys.modules:
    return
  try:
    import fcntl  # noqa: F401
    return
  except ImportError:
    pass
  stub = types.ModuleType("fcntl")
  stub.LOCK_EX = 2
  stub.LOCK_UN = 8
  stub.flock = lambda *_args, **_kwargs: None
  stub.ioctl = lambda *_args, **_kwargs: 0
  sys.modules["fcntl"] = stub

SEG_RE = re.compile(r"--(\d+)$")
DEFAULT_DATA_DIR = r"D:\code\openpilot\ajouatom\ajouatom\rlog-20261204\18_35"


def discover_segments(data_dir: Path):
  segs = {}
  for d in sorted(data_dir.iterdir()):
    if not d.is_dir():
      continue
    m = SEG_RE.search(d.name)
    if not m:
      continue
    rlog = d / "rlog.zst"
    if rlog.is_file():
      segs[int(m.group(1))] = rlog
  return segs


def select_segments(spec, available):
  if not spec:
    return sorted(available)
  wanted = []
  for part in spec.split(","):
    part = part.strip()
    if not part:
      continue
    if "-" in part:
      a, b = part.split("-", 1)
      wanted.extend(range(int(a), int(b) + 1))
    else:
      wanted.append(int(part))
  missing = [n for n in wanted if n not in available]
  if missing:
    print(f"[WARN] segments not found: {missing}")
  return sorted(set(wanted) & set(available))


def load_rlogs(paths, list_services=False):
  """Return [(logMonoTime, [(address, data, src), ...]), ...], service counts, fingerprint."""
  events = []
  services = Counter()
  fingerprint = None

  for path in paths:
    print(f"[LOAD] {path}")
    with path.open("rb") as f:
      data = zstd.ZstdDecompressor().stream_reader(f).read()
    for e in capnp_log.Event.read_multiple_bytes(data):
      w = e.which()
      services[w] += 1
      if w == "carParams" and fingerprint is None:
        try:
          fingerprint = e.carParams.carFingerprint
        except Exception:
          pass
      elif w == "can":
        frames = [(int(m.address), bytes(m.dat), int(m.src)) for m in e.can]
        events.append((int(e.logMonoTime), frames))

  if list_services:
    print("[SERVICES] replayable over CAN: can only")
    for name, n in services.most_common():
      print(f"  {name:<24} {n}")

  return events, services, fingerprint


def connect_devices(serial=None):
  install_fcntl_stub()
  try:
    from panda import Panda, PandaJungle
  except Exception as e:
    raise SystemExit(
      "Cannot import panda. Install libusb1 and make sure the panda USB driver "
      "is a libusb/WinUSB driver (Zadig), then retry.\n"
      f"  python -m pip install libusb1\n"
      f"  original error: {e}"
    ) from e

  jungle_serials = PandaJungle.list()
  if jungle_serials:
    serials = [serial] if serial else jungle_serials
    cls = PandaJungle
    kind = "panda jungle"
  else:
    serials = [serial] if serial else Panda.list()
    cls = Panda
    kind = "panda"

  if not serials:
    raise SystemExit("No panda / panda jungle found over USB.")

  devices = []
  for s in serials:
    print(f"[CONNECT] {kind}: {s}")
    devices.append(cls(s))
  return devices


def setup_device(dev, args):
  # On Windows, reset() re-enumerates the USB device and can drop the libusb
  # interface claim, after which can_send_many() fails with LIBUSB_ERROR_NOT_FOUND.
  if args.reset:
    dev.reset()
  # 必须在发帧之前设置：固件里 silent 模式会把所有 TX 静默丢弃
  try:
    dev.set_safety_mode(SAFETY_MODES[args.safety])
    print(f"[SETUP] safety={args.safety}")
  except Exception as e:
    print(f"[SETUP WARN] safety: {e}")
  for bus in (0, 1, 2, 3, 0xFFFF):
    try:
      dev.can_clear(bus)
      dev.set_can_speed_kbps(bus, 500)
    except Exception as e:
      print(f"[SETUP WARN] bus {bus}: {e}")
  try:
    dev.set_can_loopback(False)
  except Exception as e:
    print(f"[SETUP WARN] loopback: {e}")
  if hasattr(dev, "set_ignition"):
    dev.set_ignition(args.ignition)
  if hasattr(dev, "set_panda_power"):
    dev.set_panda_power(args.power)


def replay(events, devices, args):
  if not events:
    raise SystemExit("No CAN events found in selected segments.")

  buses = None if args.all_buses else set(args.buses)
  bus_map = {}
  for part in (args.bus_map or "").split(","):
    part = part.strip()
    if not part:
      continue
    try:
      src, dst = part.split("=", 1)
      bus_map[int(src)] = int(dst)
    except ValueError:
      raise SystemExit(f"Invalid --bus-map entry: {part!r} (expected SRC=DST)")
  total = len(events)

  while True:
    base_mono = None
    t0 = time.perf_counter()
    sent_frames = 0
    echoed = 0
    rejected = 0
    for i, (mono, frames) in enumerate(events):
      if base_mono is None:
        base_mono = mono
      target = t0 + (mono - base_mono) / 1e9 / args.speed
      now = time.perf_counter()
      if target > now:
        time.sleep(target - now)

      # src >= 128 是 panda 回读时的 returned(128)/rejected(192) 标记位，不是总线号，
      # 直接回放会把总线字段写坏，这里统一剔除
      send = [f for f in frames if f[2] < 128 and (buses is None or f[2] in buses)]
      if send and bus_map:
        send = [(addr, dat, bus_map.get(src, src)) for addr, dat, src in send]
      if send:
        for dev in devices:
          try:
            dev.can_send_many(send)
            sent_frames += len(send)
          except Exception as e:
            # USB TX buffer timeout is common at 100 Hz; skip this tick.
            if i % 500 == 0:
              print(f"[SEND WARN] frame {i}: {e}")
      for dev in devices:
        try:
          # 回读自己发出的帧：bus>=128 是 returned，bus>=192 是被固件拒发（多半是安全模式不对）
          for _addr, _dat, bus in dev.can_recv():
            if bus >= 192:
              rejected += 1
            elif bus >= 128:
              echoed += 1
        except Exception:
          pass

    print(f"[LOOP] replayed {total} CAN events, sent {sent_frames} frames, "
          f"echo returned={echoed} rejected={rejected}")
    if rejected and not echoed:
      print("[HINT] 固件拒绝发送：确认安全模式是 allOutput（默认 --safety all），"
            "并检查总线号是否用 --bus-map 映射到了实际接线的那条")
    if not args.loop:
      break


def main():
  p = argparse.ArgumentParser(description="Replay local rlog CAN frames to a connected panda / panda jungle.")
  p.add_argument("--data-dir", default=DEFAULT_DATA_DIR, help="directory containing 000...--N/rlog.zst folders")
  p.add_argument("--segments", default="", help="e.g. 2-13 or 2,3,7; default all")
  p.add_argument("--speed", type=float, default=1.0, help="playback speed, 0.2 - 3.0")
  p.add_argument("--buses", default="0,1,2", help="comma-separated source buses to send; default 0,1,2")
  p.add_argument("--safety", choices=sorted(SAFETY_MODES), default="all",
                 help="panda safety mode before replay; 'all'=allOutput（默认，回放必须）, 'silent'=只收不发")
  p.add_argument("--bus-map", default="", help="remap destination bus, e.g. 0=2,2=0 (source bus is filtered first)")
  p.add_argument("--all-buses", action="store_true", help="send CAN frames from every source bus")
  p.add_argument("--serial", default=None, help="specific panda/jungle serial; default all")
  p.add_argument("--no-loop", action="store_true", help="stop after one pass")
  p.add_argument("--reset", action="store_true", help="reset jungle before replay (may break USB claim on Windows)")
  p.add_argument("--no-ignition", action="store_true", help="do not assert ignition on the jungle")
  p.add_argument("--no-power", action="store_true", help="do not assert panda power on the jungle")
  p.add_argument("--power-off-after", action="store_true", help="deassert power/ignition when replay ends (default: keep on)")
  p.add_argument("--list-services", action="store_true", help="print all rlog service counts before replay")
  p.add_argument("--list-devices", action="store_true", help="enumerate panda/jungle over USB and exit")
  p.add_argument("--dry-run", action="store_true", help="parse and summarize only; do not touch USB")
  args = p.parse_args()

  if args.list_devices:
    connect_devices(args.serial)
    return

  if not 0.2 <= args.speed <= 3.0:
    p.error("--speed must be between 0.2 and 3.0")

  data_dir = Path(args.data_dir)
  if not data_dir.is_dir():
    p.error(f"data dir does not exist: {data_dir}")

  available = discover_segments(data_dir)
  if not available:
    p.error(f"no rlog.zst segment folders found under {data_dir}")

  segments = select_segments(args.segments, available)
  if not segments:
    p.error("no segments selected")

  events, services, fingerprint = load_rlogs([available[n] for n in segments], args.list_services)
  frame_count = sum(len(frames) for _, frames in events)
  print(f"[SUMMARY] route fingerprint={fingerprint!r} segments={segments} "
        f"CAN events={len(events)} frames={frame_count} services={len(services)}")

  if args.dry_run:
    print("[DRY-RUN] no USB device touched.")
    return

  buses = {int(x) for x in args.buses.split(",") if x.strip()}
  bad = sorted(b for b in buses if b < 0 or b >= 128)
  if bad:
    p.error(f"--buses 里 {bad} 不是总线号（用 0-3；>=128 是 returned/rejected 标记位）")
  args.buses = buses
  args.ignition = not args.no_ignition
  args.power = not args.no_power
  args.loop = not args.no_loop

  devices = connect_devices(args.serial)
  for dev in devices:
    setup_device(dev, args)

  try:
    replay(events, devices, args)
  except KeyboardInterrupt:
    print("\n[STOP] interrupted by user")
  finally:
    # Do not power down the jungle by default: a comma device connected to it
    # would reboot as soon as replay ends.
    if args.power_off_after:
      for dev in devices:
        try:
          dev.set_ignition(False)
          dev.set_panda_power(False)
        except Exception:
          pass


if __name__ == "__main__":
  main()
