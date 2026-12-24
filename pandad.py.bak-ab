#!/usr/bin/env python3
# simple pandad wrapper that updates the panda first
import os
import usb1
import time
import signal
import subprocess
from itertools import accumulate

from panda import Panda, PandaDFU, PandaProtocolMismatch, McuType, FW_PATH
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.hardware import HARDWARE
from openpilot.common.swaglog import cloudlog

from openpilot.sunnypilot.selfdrive.pandad.rivian_long_flasher import flash_rivian_long

# 内置 panda 复位后没枚举出来时，先重试几次普通复位，仍不行才进 ROM 恢复。
# ROM 恢复会先擦掉 app 区再重烧，属于破坏性操作，所以给慢启动的板子留足窗口；
# 上游把次数提成了常量并降到 1，这里沿用上游的写法但仍保留 3 次。
MAX_NORMAL_RESETS_BEFORE_RECOVERY = 3

# 复位后等 panda 起来的窗口（秒）。按实际耗时算，不按次数算：
# panda 卡死时每次 Panda() 都要等满 libusb 的 15s 超时，按次数算会拖到几十分钟。
PANDA_BOOT_WINDOW_S = 60


def flash_dfu_pandas() -> None:
  """把当前处于 DFU 的 panda 的 bootstub 刷回去；app 由下一轮 flash_panda 负责。"""
  for serial in PandaDFU.list():
    cloudlog.info(f"Panda in DFU mode found, flashing recovery {serial}")
    try:
      PandaDFU(serial).recover()
    except Exception:
      cloudlog.exception(f"failed to recover panda {serial}")
    time.sleep(1)


def get_expected_signature(panda) -> bytes:
  """按 panda 实际 MCU 取期望固件签名：C3 的 DOS(F4) 用 panda.bin，C3XL 的 CUATRO(H7) 用 panda_h7.bin。"""
  fn = os.path.join(FW_PATH, panda.mcu_type.config.app_fn)
  return Panda.get_signature_from_firmware(fn)


def wait_for_panda_serial(serial: str, timeout: float = 30.0) -> bool:
  t0 = time.monotonic()
  while time.monotonic() - t0 < timeout:
    try:
      if serial in Panda.list():
        return True
    except Exception:
      pass
    time.sleep(0.5)
  return False


def flash_internal_dos(panda_serial: str):
  """Full reflash of the internal DOS panda (STM32F4, comma three / C3).

  The DOS panda is soldered onto the mainboard and connected to the SoC over
  USB only (there is no SPI connection). Its firmware does not respond to the
  USB 0xd1 "enter bootloader" vendor command (it returns STALL), so neither
  the normal flasher path (panda.flash) nor the USB DFU recover path works.

  The only reliable way to reflash it is:
    1. GPIO: hold BOOT0 and reset -> ST ROM bootloader enumerates as 0483:df11
    2. DFU:  erase and write bootstub + app over the ST bootloader
    3. GPIO: release BOOT0 and reset -> boot the app from flash
  """
  f4 = McuType.F4.config

  # 1. enter DFU by holding BOOT0 and resetting
  cloudlog.info("DOS panda: entering ROM bootloader (DFU) via GPIO")
  HARDWARE.recover_internal_panda()
  dfu_serials: list[str] = []
  t0 = time.monotonic()
  while time.monotonic() - t0 < 30:
    try:
      dfu_serials = PandaDFU.list()
    except Exception:
      dfu_serials = []
    if dfu_serials:
      break
    time.sleep(0.5)
  if not dfu_serials:
    raise Exception("DOS panda: did not enter DFU after GPIO recover")

  # 2. full reflash over DFU
  dfu = PandaDFU(dfu_serials[0])
  handle = dfu._handle
  try:
    handle.clear_status()

    with open(os.path.join(FW_PATH, f4.bootstub_fn), "rb") as f:
      bootstub_code = f.read()
    with open(os.path.join(FW_PATH, f4.app_fn), "rb") as f:
      app_code = f.read()

    # bootstub lives in sector 0; app starts at sector 1
    apps_sectors_cumsum = list(accumulate(f4.sector_sizes[1:]))
    last_sector = next((i + 1 for i, v in enumerate(apps_sectors_cumsum) if v > len(app_code)), None)
    if last_sector is None or last_sector < 1:
      raise Exception(f"DOS panda: bad app size {len(app_code)}")
    if last_sector >= 7:
      raise Exception(f"DOS panda: app too large ({len(app_code)} bytes)")

    for i in range(0, last_sector + 1):
      handle.erase_sector(i)

    cloudlog.info(f"DOS panda: writing bootstub ({len(bootstub_code)} bytes) + app ({len(app_code)} bytes)")
    handle.program(f4.bootstub_address, bootstub_code)
    handle.program(f4.app_address, app_code)
  finally:
    dfu.close()

  # 3. boot from flash
  cloudlog.info("DOS panda: reflashed, resetting to boot app")
  HARDWARE.reset_internal_panda()

def flash_panda(panda_serial: str):
  panda = Panda(panda_serial)

  # skip flashing if the detected panda is not supported
  if panda.get_type() not in Panda.SUPPORTED_DEVICES:
    cloudlog.warning(f"Panda {panda_serial} is not supported (hw_type: {panda.get_type()}), skipping flash...")
    panda.close()
    return

  fw_signature = get_expected_signature(panda)
  hw_type = panda.get_type()
  internal_panda = panda.is_internal()

  panda_version = "bootstub" if panda.bootstub else panda.get_version()
  panda_signature = b"" if panda.bootstub else panda.get_signature()
  cloudlog.warning(f"Panda {panda_serial} connected, version: {panda_version}, signature {panda_signature.hex()[:16]}, expected {fw_signature.hex()[:16]}")

  if panda.bootstub or panda_signature != fw_signature:
    cloudlog.info("Panda firmware out of date, update required")
    panda.close()
    if internal_panda and hw_type == Panda.HW_TYPE_DOS:
      # C3: internal DOS panda (USB-only, no SPI). Its firmware does not
      # respond to the USB 0xd1 bootloader command (STALL), so reflash the
      # full image over the ST ROM bootloader reached via GPIO BOOT0.
      flash_internal_dos(panda_serial)
    else:
      panda = Panda(panda_serial)
      try:
        panda.flash()
      except Exception:
        cloudlog.exception("flasher-based flash failed, falling back to DFU recover")
        panda = Panda(panda_serial)
        panda.recover(reset=(not internal_panda))
    cloudlog.info("Done flashing")

  # wait for the panda to re-enumerate and connect after flashing
  if not wait_for_panda_serial(panda_serial, timeout=30):
    raise Exception("panda did not come back after flashing")
  panda = Panda(panda_serial)

  if panda.bootstub:
    bootstub_version = panda.get_version()
    cloudlog.info(f"Flashed firmware not booting, flashing development bootloader. {bootstub_version=}, {internal_panda=}")
    if internal_panda:
      HARDWARE.recover_internal_panda()
    panda.recover(reset=(not internal_panda))
    cloudlog.info("Done flashing bootstub")

  if panda.bootstub:
    cloudlog.info("Panda still not booting, exiting")
    raise AssertionError

  panda_signature = panda.get_signature()
  if panda_signature != fw_signature:
    cloudlog.info("Version mismatch after flashing, exiting")
    raise AssertionError

  panda.close()


def check_panda_support(panda_serials: list[str]) -> list[str]:
  # 1. 优先内部 panda(SPI 或内部 USB)
  spi_serials = set(Panda.spi_list())
  for serial in panda_serials:
    if serial in spi_serials:
      return [serial]

  for serial in panda_serials:
    try:
      panda = Panda(serial)
      is_internal = panda.is_internal()
      panda.close()
      if is_internal:
        return [serial]
    except Exception as e:
      # 卡死的 panda 在这里会抛 usb1.USBErrorTimeout，之前被静默吞掉，
      # 日志里只看得到 "no supported panda found"，无从判断原因。
      cloudlog.warning(f"failed to query panda {serial}: {e!r}")
      continue

  # 2. 没有内部 panda 时，接受任何受支持的 panda(例如外挂的 USB panda，或 C3 上未被识别为 internal 的 DOS)
  for serial in panda_serials:
    try:
      panda = Panda(serial)
      is_supported = panda.get_type() in Panda.SUPPORTED_DEVICES
      panda.close()
      if is_supported:
        return [serial]
    except Exception:
      continue

  return []


def main() -> None:
  # signal pandad to close the relay and exit
  def signal_handler(signum, frame):
    cloudlog.info(f"Caught signal {signum}, exiting")
    nonlocal do_exit
    do_exit = True
    if process is not None:
      process.send_signal(signal.SIGINT)

  process = None
  do_exit = False
  signal.signal(signal.SIGINT, signal_handler)

  # check health for lost heartbeat
  try:
    for s in Panda.list():
      with Panda(s) as p:
        health = p.health()
        if p.is_internal() and health["heartbeat_lost"]:
          Params().put_bool("PandaHeartbeatLost", True, block=True)
          cloudlog.event("heartbeat lost", deviceState=health)
  except Exception:
    cloudlog.exception("pandad.uncaught_exception")

  count = 0
  recover_attempts = 0
  while not do_exit:
    try:
      cloudlog.event("pandad.flash_and_connect", count=count)
      count += 1

      # 只在 panda 不在位时才复位；panda 已经跑起来时复位反而会打断它
      # (C3 的 DOS panda 是 USB-only，复位后需要数秒才重新枚举)
      panda_serials: list[str] = Panda.list()
      if not panda_serials and not PandaDFU.list():
        # 有 DFU 设备时不要复位：复位会把板子从 ROM bootloader 踢出去，
        # 反而丢掉重烧的机会（真空白/卡死的板子就靠这一步救回来）。
        cloudlog.info("No pandas found, resetting internal panda")
        HARDWARE.reset_internal_panda()

      # The internal panda can take a while (up to ~60s on occasion) to
      # boot its app after a reset, so wait generously — but bound the wait by
      # wall clock. A hung panda makes every Panda() call block for the whole
      # libusb timeout (15s), so counting iterations (was range(120)) can burn
      # half an hour in a single pass and look like a dead device.
      t_wait = time.monotonic()
      while time.monotonic() - t_wait < PANDA_BOOT_WINDOW_S:
        panda_serials = Panda.list()
        if panda_serials:
          try:
            with Panda(panda_serials[0]) as p:
              if not p.bootstub:
                break
          except Exception:
            pass
        time.sleep(0.5)
      if not panda_serials:
        # Allow one full boot window for an existing app to appear. If it
        # still does not enumerate, recover through the ROM bootloader instead
        # of leaving users in a multi-minute retry loop after an update.
        if not PandaDFU.list() and recover_attempts < MAX_NORMAL_RESETS_BEFORE_RECOVERY:
          recover_attempts += 1
          cloudlog.warning(f"Panda did not appear after reset ({recover_attempts}/{MAX_NORMAL_RESETS_BEFORE_RECOVERY}), retrying normal reset...")
          continue
        cloudlog.info("Panda missing after normal resets, entering ROM bootloader (recover)...")
        HARDWARE.recover_internal_panda()
        time.sleep(2)

      # Flash all Pandas in DFU mode
      flash_dfu_pandas()

      panda_serials = Panda.list()
      if len(panda_serials):
        # custom flasher for xnor's Rivian Longitudinal Upgrade Kit
        flash_rivian_long(panda_serials)
        # prefer an internal panda; otherwise fall back to a supported external panda
        panda_serials = check_panda_support(panda_serials)

        if len(panda_serials) == 1:
          cloudlog.info(f"{len(panda_serials)} panda found, connecting - {panda_serials}")
          flash_panda(panda_serials[0])
          recover_attempts = 0   # 这一轮已经拿到可用 panda，恢复预算重新计算

          # give the python libusb handles a moment to fully release the USB
          # interface before handing off to the C++ pandad
          time.sleep(2)

          # run real pandad. Pass the serial explicitly: USB-only pandas (e.g.
          # C3's internal DOS) can be unreliable to re-list from a fresh C++
          # process right after a python session.
          os.environ['MANAGER_DAEMON'] = 'pandad'
          process = subprocess.Popen(["./pandad", panda_serials[0]], cwd=os.path.join(BASEDIR, "openpilot/selfdrive/pandad"))
          process.wait()
        elif len(panda_serials) > 1:
          cloudlog.warning(f"multiple supported pandas found, cannot run single-panda pandad: {panda_serials}")
        else:
          # 枚举到了，但控制传输超时（LIBUSB_ERROR_TIMEOUT）或类型不被支持。
          # 这里如果只打一行日志就继续，下一轮 Panda.list() 仍然非空，
          # 顶部的复位又会被跳过，于是一直重试同一个坏状态、永远不自愈。
          # 直接拉 BOOT0 进 ROM bootloader，把 bootstub 刷回去，让下一轮能重新烧 app。
          cloudlog.warning("panda enumerated but unusable (hung or unsupported), forcing ROM recovery...")
          HARDWARE.recover_internal_panda()
          time.sleep(2)
          flash_dfu_pandas()
          continue
      else:
        cloudlog.warning("no panda found, retrying...")
    # TODO: wrap all panda exceptions in a base panda exception
    except (usb1.USBErrorNoDevice, usb1.USBErrorPipe):
      # a panda was disconnected while setting everything up. let's try again
      cloudlog.exception("Panda USB exception while setting up")
    except PandaProtocolMismatch:
      cloudlog.exception("pandad.protocol_mismatch")
    except Exception:
      cloudlog.exception("pandad.uncaught_exception")


if __name__ == "__main__":
  main()
