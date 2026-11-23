"""eGPU(GPU) 遥测采集 —— 复刻大佬的 chestnut 方案。

与大佬实现（moumou758/openpilot 4ab4033）保持一致的地方
-----------------------------------------------------
  * GPU 侧在**持有 GPU 上下文的进程内**读 SMU metrics 表；
  * 走官方流程：PPSMC_MSG_TransferTableSmu2Dram 刷新表 → 读 VRAM → 从 buffer 反序列化；
  * 结果通过 cereal 消息 `chestnutGpuState` 发出去，UI 直接订阅，不再落盘轮询。

为什么必须在这个进程里
----------------------
USB 接口 0 只能被一个进程 claim（libusb_claim_interface 返回 -6 = BUSY）。
实际持有者是 modeld 启动的 precompiled_worker.py。另开进程去 open 会触发
USB3.__init__ 里的 libusb_reset_device()，把正在跑的模型打断；
而"只读 VRAM"这条捷径会和推理的 bulk 传输抢带宽，实测会导致
bulk IN 0x81 timeout，更严重时破坏内存（corrupted double-linked list → core dump）。

定点换算
--------
AMD SMU metrics 表里温度/功率/活动率都是 Q10 定点（uint16 原始值），
真实值 = (raw + 512) >> 10；AvgFanRpm / AvgFanPwm 不是 Q10，直接用原值。
⚠️ 大佬那段 UI 代码是 `metrics.AvgTemperature[TEMP_HOTSPOT]` 直接赋值，
   在他那套里没做 Q10 —— 照抄会显示成 41984°C 这种数，所以这里保留换算。

已知本机硬件特性
----------------
这块是 APU（CPU+GPU 集成），未接独显：
  * AverageSocketPower  = 0        ← 独显功率，无意义
  * AvgApuSocketPower   = 有效值   ← 整个 SoC 封装功率，这才是要显示的"显卡功率"
  * TEMP_EDGE / TEMP_HOTSPOT 部分机型未接，读回 0
  * 可用温度槽位：TEMP_VR_MEM1 / TEMP_LIQUID0 / TEMP_LIQUID1 / TEMP_PLX
所以温度取所有非零槽位，UI 侧按 EDGE → HOTSPOT → LIQUID0 优先挑。
"""
from __future__ import annotations

import ctypes
import os
import time

# 每 N 帧采集一次（推理 ~20Hz，即约 5 秒一次），避免干扰推理调度。
SAMPLE_EVERY_N = 100


def smuq10(value) -> int:
  """Q10 定点 -> 真实整数。"""
  return (int(value) + 512) >> 10


class EgpuMetricsReader:
  """在持有 eGPU 的进程内读取温度与功率。"""

  def __init__(self, device_name: str = "AMD", device_obj=None):
    self.device_name = device_name
    # device_obj: 已经存在的 Device 实例。tinygrad 会缓存 Device 实例，
    # 复用它就不会再 open 一次 USB 设备。
    self._device_obj = device_obj
    self._dev = None
    self._table_t = None
    self._temp_index: dict[str, int] = {}
    self._temp_count = 0
    self._hwip = None
    self.last_error: str = ""

  # ---------- 内部 ----------

  def _ensure(self) -> bool:
    """惰性建立 SMU 访问路径。"""
    if self._dev is not None:
      return True
    try:
      from tinygrad import Device

      # am 常量模块的位置随 tinygrad 版本不同：
      #   主仓: tinygrad.runtime.autogen.am       (包)
      #   实际: tinygrad.runtime.autogen.am.am    (模块，smu_mod 也是它)
      am = None
      for import_path in ("tinygrad.runtime.autogen.am",
                          "tinygrad.runtime.autogen.am.am"):
        try:
          mod = __import__(import_path, fromlist=["MP1_HWIP"])
          if hasattr(mod, "MP1_HWIP"):
            am = mod
            break
        except Exception:
          continue
      if am is None:
        raise ImportError("找不到 am 常量模块 (MP1_HWIP)")

      dev = self._device_obj if self._device_obj is not None else Device[self.device_name]
      impl = dev.iface.dev_impl
      smu = impl.smu

      hwip = impl.ip_ver[am.MP1_HWIP]
      if hwip == (13, 0, 6):
        table_t = smu.smu_mod.MetricsTableV0_t
      elif hwip == (13, 0, 12):
        table_t = smu.smu_mod.MetricsTable_t
      else:
        table_t = smu.smu_mod.SmuMetricsExternal_t

      # 温度槽位 -> 名字（官方映射）
      self._temp_index = {k: name for k, name in smu.smu_mod.TEMP_e.items()}
      self._temp_count = smu.smu_mod.TEMP_COUNT

      self._dev = impl
      self._table_t = table_t
      self._hwip = hwip
      return True
    except Exception as e:
      self.last_error = f"{type(e).__name__}: {e}"
      return False

  def _read_table(self, timeout_ms: int = 200):
    """读 metrics 表：发官方 SMU 消息刷新表，再从 VRAM 反序列化。"""
    smu = self._dev.smu
    mod = smu.smu_mod

    # ⚠️ 不能只读 VRAM 不发命令，也不能在别的进程做：
    #    前者会和推理的 bulk 传输抢带宽，把模型搞挂；后者连接口都 claim 不到。
    if self._hwip in ((13, 0, 6), (13, 0, 12), (13, 0, 15)):
      smu._send_msg(mod.PPSMC_MSG_GetMetricsTable, mod.SMU_TABLE_SMU_METRICS,
                    timeout=timeout_ms)
    else:
      smu._send_msg(mod.PPSMC_MSG_TransferTableSmu2Dram, mod.SMU_TABLE_SMU_METRICS,
                    timeout=timeout_ms)
    raw = bytearray(self._dev.vram.view(smu.driver_table_paddr,
                                        ctypes.sizeof(self._table_t))[:])
    return self._table_t.from_buffer(raw)

  # ---------- 对外 ----------

  def read(self) -> dict | None:
    """读一次温度与功率。失败返回 None（不抛异常，避免影响推理）。"""
    if not self._ensure():
      return None
    try:
      m = self._read_table().SmuMetrics

      # --- 温度：遍历官方槽位，跳过未接的（值为 0）---
      temps: dict[str, int] = {}
      try:
        for k, name in self._temp_index.items():
          if k >= self._temp_count:
            continue
          raw = m.AvgTemperature[k]
          if raw == 0:
            continue
          temps[name] = smuq10(raw)
      except Exception:
        pass

      # --- 功率：这颗是 APU，AvgApuSocketPower 才是封装功率 ---
      def _safe(v, lo, hi):
        try:
          x = smuq10(v)
        except Exception:
          return None
        return x if lo <= x <= hi else None

      power = _safe(getattr(m, "AvgApuSocketPower", 0), 0, 1000)
      power_dgpu = _safe(getattr(m, "AverageSocketPower", 0), 0, 1000)
      activity = _safe(getattr(m, "AverageGfxActivity", 0), 0, 100)

      # 诊断钩子：touch /tmp/egpu_dump_raw 后，下一次采样把整张表的**原始值**
      # 全量写到 /tmp/egpu_raw_dump.txt。用来核对哪些传感器真的有数据、
      # 以及字段到底是 Q10 定点还是原始值，不用改代码也不用重启。
      try:
        if os.path.exists("/tmp/egpu_dump_raw"):
          os.remove("/tmp/egpu_dump_raw")
          lines = [f"hwip={self._hwip} table={self._table_t.__name__}"]
          for k, name in sorted(self._temp_index.items()):
            if k < self._temp_count:
              raw = m.AvgTemperature[k]
              lines.append(f"  TEMP[{k:2d}] {name:18s} raw={raw:6d} q10={(raw + 512) >> 10}")
          for f in ("AverageSocketPower", "AvgApuSocketPower", "AverageTotalBoardPower",
                    "AverageGfxActivity", "AverageUclkActivity", "AverageVcn0ActivityPercentage",
                    "AverageGfxclkFrequencyPostDs", "AverageMemclkFrequencyPostDs",
                    "AvgFanRpm", "AvgFanPwm", "ApuSTAPMLimit", "ApuSTAPMSmartShiftLimit",
                    "dGPU_W_MAX", "MetricsCounter"):
            try:
              lines.append(f"  {f:32s} raw={getattr(m, f)}")
            except Exception as _fe:
              lines.append(f"  {f:32s} ERR {type(_fe).__name__}")
          with open("/tmp/egpu_raw_dump.txt", "w", encoding="utf-8") as _fh:
            _fh.write("\n".join(lines) + "\n")
      except Exception:
        pass

      self.last_error = ""
      return {
        "ts": time.time(),
        "temps": temps,
        "power": power,            # APU 封装功率（本机实际有效值）
        "power_dgpu": power_dgpu,  # 独显功率（本机为 0）
        "gfx_activity": activity,
        "fan_rpm": getattr(m, "AvgFanRpm", None),
        "fan_pwm": getattr(m, "AvgFanPwm", None),
      }
    except Exception as e:
      self.last_error = f"{type(e).__name__}: {e}"
      return None

  # ---------- 发布 ----------

  @staticmethod
  def publish(pm, data: dict | None) -> bool:
    """把一次采集结果发成 chestnutGpuState 消息（复刻大佬做法，不落盘）。

    字段映射对齐 log.capnp 的 ChestnutGpuState：UI 只用到 tempC / powerDrawW，
    其余（显存温度、占用率、频率、转速、PCIe 状态）留着给以后扩展。
    """
    import openpilot.cereal.messaging as messaging

    msg = messaging.new_message('chestnutGpuState')
    state = msg.chestnutGpuState
    if data is None:
      msg.valid = False
      pm.send('chestnutGpuState', msg)
      return False

    temps = data.get("temps") or {}
    temp = temps.get("TEMP_EDGE")
    if temp is None:
      temp = temps.get("TEMP_HOTSPOT")
    if temp is None:
      temp = temps.get("TEMP_LIQUID0")
    power = data.get("power_dgpu") or data.get("power")

    if temp is not None:
      state.tempC = float(temp)
    if temps.get("TEMP_VR_MEM1") is not None:
      state.memoryTempC = float(temps["TEMP_VR_MEM1"])
    if power is not None:
      state.powerDrawW = float(power)
    if data.get("gfx_activity") is not None:
      state.gpuUsagePercent = max(0, min(255, int(data["gfx_activity"])))
    if data.get("fan_rpm"):
      state.fanSpeedRpm = max(0, min(65535, int(data["fan_rpm"])))

    msg.valid = temp is not None or power is not None
    pm.send('chestnutGpuState', msg)
    return msg.valid
