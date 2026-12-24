#!/usr/bin/env python3
"""panda_sync.py - 启动前按当前分支预刷内置 panda 固件（A/B 双系统切换用）。

用法: panda_sync.py <tree_root> [--force]
  tree_root: /data/openpilot (A) 或 /data/openpilot_b (B)

为什么需要:
  A(CP-egpu) 与 B(3xl) 两棵树自带的 panda 固件签名不同，且两套 panda python 库
  SPI 握手协议互不兼容：切分支后，新分支的 panda 库看不到旧分支固件，pandad
  只能走"复位重试 N 分钟 -> ROM 恢复 -> 重烧"的慢路径，期间 UI 显示 nopanda。
  本脚本在 openpilot 启动前完成"检测签名 -> 必要时重烧"，把切换等待从 ~5 分钟
  压到 ~30 秒，UI 一出来 panda 就是好的。

流程:
  1. 已有 USB DFU 设备 -> 先刷回 bootstub
  2. 用本树 panda 库枚举 panda (SPI/USB)
  3. 枚举不到（多半是跑着另一分支的固件）-> GPIO 拉 BOOT0 进 ST ROM bootloader
     (USB DFU 0483:df11) -> recover 刷 bootstub -> SPI 枚举到 bootstub
  4. 读当前签名与本树 panda/board/obj/<app_fn> 期望签名比较：
     一致 -> 直接退出（同分支重启约 1~2 秒）
     不一致/bootstub -> 用本树固件刷写 -> 重连验证签名
  5. 任何失败只记日志并 exit 0，不阻塞 openpilot 启动（pandad 仍会兜底）

日志: /data/panda_sync.log
GPIO: STM_RST_N=124 (高=复位), STM_BOOT0=134 (comma 用户在 gpio 组，可直接写)
"""
import os
import sys
import time
import traceback

LOG = "/data/panda_sync.log"
RST_N = 124
BOOT0 = 134


def log(msg):
  line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
  try:
    print(line, flush=True)
  except Exception:
    pass
  try:
    with open(LOG, "a") as f:
      f.write(line + "\n")
  except Exception:
    pass


def short_exc():
  return traceback.format_exc().strip().splitlines()[-1]


def gpio_out(pin, val):
  try:
    with open("/sys/class/gpio/gpio%d/direction" % pin, "w") as f:
      f.write("out")
  except Exception:
    pass
  with open("/sys/class/gpio/gpio%d/value" % pin, "w") as f:
    f.write("1" if val else "0")


def gpio_recover():
  """BOOT0=1 + 复位脉冲 -> ST ROM bootloader (USB DFU 0483:df11)。"""
  gpio_out(RST_N, 1)
  gpio_out(BOOT0, 1)
  time.sleep(0.2)
  gpio_out(RST_N, 0)
  time.sleep(0.1)
  gpio_out(BOOT0, 0)
  time.sleep(0.5)


def gpio_reset():
  """BOOT0=0 + 复位脉冲 -> 从 flash 正常启动（bootstub/app）。
  实测 DFU recover 后 panda 有时不会立刻响应 SPI，补一个复位脉冲即可。"""
  gpio_out(BOOT0, 0)
  gpio_out(RST_N, 1)
  time.sleep(0.1)
  gpio_out(RST_N, 0)
  time.sleep(0.3)


def wait_for(pred, timeout, step=0.5):
  t0 = time.monotonic()
  while time.monotonic() - t0 < timeout:
    try:
      r = pred()
      if r:
        return r
    except Exception:
      pass
    time.sleep(step)
  return None


def main():
  args = [a for a in sys.argv[1:] if not a.startswith("--")]
  force = "--force" in sys.argv
  if not args:
    log("usage: panda_sync.py <tree_root> [--force]")
    return 0
  tree = os.path.abspath(args[0])
  log("=== panda_sync start tree=%s force=%s ===" % (tree, force))

  sys.path.insert(0, os.path.join(tree, "panda"))
  sys.path.insert(0, tree)
  from panda import Panda, PandaDFU, FW_PATH

  def dfu_list():
    try:
      return PandaDFU.list()
    except Exception:
      return []

  def recover_dfu():
    found = dfu_list()
    for s in found:
      log("DFU panda found %s, flashing recovery bootstub" % s)
      try:
        PandaDFU(s).recover()
      except Exception:
        log("DFU recover failed: %s" % short_exc())
      time.sleep(1)
    return bool(found)

  def recover_to_bootstub():
    """GPIO 进 ROM bootloader -> 刷回 bootstub -> 正常复位脉冲 -> 等 SPI 枚举。"""
    try:
      gpio_recover()
    except Exception:
      log("gpio_recover failed: %s" % short_exc())
    if not wait_for(dfu_list, 15):
      log("DFU device did not enumerate after GPIO recover")
    else:
      recover_dfu()
    serials = wait_for(lambda: Panda.list(), 6)
    if not serials:
      log("panda not visible after DFU recover -> normal reset pulse")
      try:
        gpio_reset()
      except Exception:
        log("gpio_reset failed: %s" % short_exc())
      serials = wait_for(lambda: Panda.list(), 12)
    return serials

  # 1) 已有 DFU 设备先恢复 bootstub
  recover_dfu()

  # 2) 枚举 panda (SPI + USB)
  serials = wait_for(lambda: Panda.list(), 8)
  if not serials:
    # 3) 枚举不到：多半是跑着另一分支的固件（SPI 握手协议不兼容）-> GPIO 进 ROM bootloader
    log("panda not visible to this tree's lib in 8s -> GPIO DFU recover")
    serials = recover_to_bootstub()

  if not serials:
    log("no panda after recovery attempts; leave to pandad")
    return 0

  serial = serials[0]

  # 4) 打开 panda（协议不匹配时同样走 GPIO DFU 恢复）
  try:
    p = Panda(serial)
  except Exception:
    log("open panda %s failed (%s) -> GPIO DFU recover" % (serial, short_exc()))
    serials = recover_to_bootstub()
    if not serials:
      log("no panda after protocol-mismatch recovery; leave to pandad")
      return 0
    serial = serials[0]
    p = Panda(serial)

  fw_sig = None
  try:
    mcu = p.get_mcu_type() if hasattr(p, "get_mcu_type") else p.mcu_type
    app_fn = mcu.config.app_fn
    fw_path = os.path.join(FW_PATH, app_fn)
    fw_sig = Panda.get_signature_from_firmware(fw_path)
    cur_ver = "bootstub" if p.bootstub else p.get_version()
    cur_sig = b"" if p.bootstub else p.get_signature()
    log("panda %s ver=%s sig=%s expected=%s fw=%s" %
        (serial, cur_ver, cur_sig.hex()[:16] or "-", fw_sig.hex()[:16], fw_path))

    if not force and not p.bootstub and cur_sig == fw_sig:
      log("firmware already matches, skip flashing")
      return 0

    log("flashing %s ..." % fw_path)
    t0 = time.monotonic()
    p.flash(fn=fw_path)
    log("flash done in %.1fs" % (time.monotonic() - t0))
  finally:
    try:
      p.close()
    except Exception:
      pass

  # 5) 重连验证
  serials = wait_for(lambda: Panda.list(), 12)
  if not serials:
    log("verify: panda not visible after flash")
    return 0
  try:
    p2 = Panda(serials[0])
    ok = (not p2.bootstub) and p2.get_signature() == fw_sig
    log("verify: bootstub=%s sig=%s -> %s" %
        (p2.bootstub, (b"" if p2.bootstub else p2.get_signature()).hex()[:16] or "-", "OK" if ok else "MISMATCH"))
    p2.close()
  except Exception:
    log("verify failed: %s" % short_exc())
  return 0


if __name__ == "__main__":
  try:
    rc = main()
  except Exception:
    log("uncaught: %s" % traceback.format_exc().strip().replace("\n", " | "))
    rc = 0
  try:
    log("=== panda_sync end rc=%s ===" % rc)
  except Exception:
    pass
  sys.exit(0)
