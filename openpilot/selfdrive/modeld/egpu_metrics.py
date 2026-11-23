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

数值编码
--------
不能想当然按 Q10 定点算：本机 SMU 14.0.2（Phoenix）的 metrics 表里，
温度**直接就是 °C**、功率**直接就是 W**、频率**直接就是 MHz**、转速直接是 RPM。
AMD 老平台才写 Q10（真实值 = raw / 1024）。所以统一走 smu_eng() 自适应：
超过判定线才当 Q10 还原，否则原样用。

⚠️ 血泪经验：这块表在**传输命令没真正生效**时，buffer 里是 palloc(zero=False)
的随机显存残值。随机 uint16 除以 1024 有 93% 的概率落在 0~64 这个"看起来
合理"的区间（所以曾经读到过 34W / 37°C 这种漂亮但完全虚假的数，且永不变化）。
判断真假唯一的硬指标是 **MetricsCounter 必须逐次递增**。

已知本机硬件特性
----------------
这块是 APU（CPU+GPU 集成），未接独显：
  * AverageSocketPower  = 有效值（整包功耗，33~40W 随负载变动）← 要显示的是它
  * AvgApuSocketPower   = 本固件恒 0，不能用（老平台才是这个字段有效）
  * TEMP_EDGE / TEMP_HOTSPOT / TEMP_MEM 全部有效（约 45~60°C，随负载变动）
  * TEMP_LIQUID0 / LIQUID1 / PLX = 0（无液冷/无 PLX，不是坏值）
  * AvgFanRpm / AvgFanPwm = 有效（风扇会随温度调整）
  * AverageGfxclkFrequencyPostDs = 有效（约 770MHz）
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


def smu_eng(value, q10_above: int) -> int:
  """把 SMU 表里的原始值还原成工程单位，自动兼容 Q10 定点 / 直接数值两种编码。

  同一份 metrics 表在不同 PMFW 上编码不一样：本机（SMU 14.0.2 / Phoenix）
  温度直接写 °C、功率直接写 W、频率直接写 MHz；而 AMD 老平台写 Q10 定点
  （真实值 = raw / 1024）。判据：Q10 下 1 个工程单位 = 1024，所以正常读数
  在 Q10 下必然 ≥1024；而直接编码的温度不会超过 200、功率不会超过 500。
  超过判定线就按 Q10 还原，否则原样返回。
  """
  v = int(value)
  return (v + 512) >> 10 if v > q10_above else v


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
    # SMU 命令的返回码（C2PMSG_82）。0 = 成功；非 0 = SMU 拒绝了该命令。
    # 之前没读这个值，SMU 拒绝时完全静默，读到的只是冻结的旧缓冲区。
    self.smu_status = None
    # 实际使用的表号（排查用）
    self.table_id = None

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

  def _read_table(self, timeout_ms: int = 2000):
    """读 metrics 表：发官方 SMU 消息刷新表，再从 VRAM 反序列化。

    ⚠️⚠️ 表号必须用 TABLE_SMU_METRICS(=5)，不能用 SMU_TABLE_SMU_METRICS(=8)：
       这是两套完全不同的常量。转移消息只认 PMFW 那套表号（5）；
       传 8 时 SMU 照样回 "成功"(0)，但根本没往 DRAM 写任何东西，
       缓冲区一直保持开机时那份快照 —— 这就是温度/功率永远不动的真正原因。
    ⚠️ 必须带 read_back_arg=True 读回 SMU 响应码（C2PMSG_82）：
       返回值 0=OK、171=传输中、255=失败。tinygrad 默认不读，失败时完全静默。
    ⚠️ 不能只读 VRAM 不发命令，也不能在别的进程做：
       前者会和推理的 bulk 传输抢带宽，把模型搞挂；后者连接口都 claim 不到。
    """
    smu = self._dev.smu
    mod = smu.smu_mod

    # PMFW 表号（转移消息专用）；老版本没有这个常量时退回通用表枚举
    table_id = getattr(mod, "TABLE_SMU_METRICS", None)
    if table_id is None:
      table_id = getattr(mod, "SMU_TABLE_SMU_METRICS", 0)
    self.table_id = table_id

    pending = getattr(mod, "TABLE_TRANSFER_PENDING", 171)
    failed = getattr(mod, "TABLE_TRANSFER_FAILED", 255)

    if self._hwip in ((13, 0, 6), (13, 0, 12), (13, 0, 15)):
      msg = mod.PPSMC_MSG_GetMetricsTable
    else:
      msg = mod.PPSMC_MSG_TransferTableSmu2Dram

    status = None
    try:
      # 171 = SMU 还在传输中，等一下再问，最多 5 次
      for _ in range(5):
        status = smu._send_msg(msg, table_id, read_back_arg=True, timeout=timeout_ms)
        if status != pending:
          break
        time.sleep(0.005)
    except Exception as e:
      self.smu_status = -1
      self.last_error = f"send_msg: {type(e).__name__}: {e}"
      return None

    self.smu_status = -1 if status is None else status
    if status == failed:
      self.last_error = f"transfer failed, table_id={table_id}"
      return None

    raw = bytearray(self._dev.vram.view(smu.driver_table_paddr,
                                        ctypes.sizeof(self._table_t))[:])
    return self._table_t.from_buffer(raw)

  # ---------- 对外 ----------

  def read(self) -> dict | None:
    """读一次温度与功率。失败返回 None（不抛异常，避免影响推理）。"""
    if not self._ensure():
      return None
    try:
      table = self._read_table()
      if table is None:
        return None
      m = table.SmuMetrics

      # --- 温度：遍历官方槽位，跳过未接的（值为 0）---
      temps: dict[str, int] = {}
      try:
        for k, name in self._temp_index.items():
          if k >= self._temp_count:
            continue
          raw = m.AvgTemperature[k]
          if raw == 0:
            continue
          temps[name] = smu_eng(raw, 200)
      except Exception:
        pass

      # --- 功率 ---
      def _safe(name, q10_above, lo, hi):
        try:
          x = smu_eng(getattr(m, name, 0), q10_above)
        except Exception:
          return None
        return x if lo <= x <= hi else None

      # 本机（Phoenix APU，SMU 14.0.2）实测：AverageSocketPower 才是整包功耗
      # （33~34W，随负载变动）；AvgApuSocketPower 在本固件里恒为 0，不能用。
      power = _safe("AverageSocketPower", 500, 1, 500)
      if power is None:
        power = _safe("AvgApuSocketPower", 500, 1, 500)
      power_dgpu = _safe("AvgApuSocketPower", 500, 1, 500)
      activity = _safe("AverageGfxActivity", 200, 0, 100)
      fan_rpm = _safe("AvgFanRpm", 6000, 1, 6000)
      fan_pwm = _safe("AvgFanPwm", 200, 0, 255)

      # 诊断钩子：touch /tmp/egpu_dump_raw 后，下一次采样把整张表的**原始值**
      # 全量写到 /tmp/egpu_raw_dump.txt。用来核对哪些传感器真的有数据、
      # 以及字段到底是 Q10 定点还是原始值，不用改代码也不用重启。
      try:
        if os.path.exists("/tmp/egpu_dump_raw"):
          os.remove("/tmp/egpu_dump_raw")
          lines = [f"hwip={self._hwip} table={self._table_t.__name__} table_id={self.table_id} "
                   f"smu_status={self.smu_status} last_error={self.last_error!r}"]
          for k, name in sorted(self._temp_index.items()):
            if k < self._temp_count:
              raw = m.AvgTemperature[k]
              lines.append(f"  TEMP[{k:2d}] {name:18s} raw={raw:6d} eng={smu_eng(raw, 200)}")
          for f in ("AverageSocketPower", "AvgApuSocketPower", "AverageTotalBoardPower",
                    "AverageGfxActivity", "AverageUclkActivity", "AverageVcn0ActivityPercentage",
                    "AverageGfxclkFrequencyPostDs", "AverageMemclkFrequencyPostDs",
                    "AvgFanRpm", "AvgFanPwm", "ApuSTAPMLimit", "ApuSTAPMSmartShiftLimit",
                    "dGPU_W_MAX", "MetricsCounter"):
            try:
              lines.append(f"  {f:32s} raw={getattr(m, f)}")
            except Exception as _fe:
              lines.append(f"  {f:32s} ERR {type(_fe).__name__}")
          lines.append(f"  ==> 最终 UI 取值: temp={temps} power={power} activity={activity} "
                       f"fan_rpm={fan_rpm} fan_pwm={fan_pwm}")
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
        "fan_rpm": fan_rpm,
        "fan_pwm": fan_pwm,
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
