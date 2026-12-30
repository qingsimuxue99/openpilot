#!/usr/bin/env python3
"""0x238 前雷达点云诊断日志：记录原始槽位变化与控制决策的完整输入。

两条独立的流，按每行里的 t（epoch 秒）对齐：
  src —— radarcan 进程，0x238 十个槽位的原始信号与解析层判定（含被丢弃的点）
  ctl —— radard 进程，雷达点快照 + 视觉 lead + 规划路径 + 交叉确认/控制放行 + 最终 leadOne/leadTwo

落盘 /data/carrot_state/radar_diag/：不能放 /data/params/d/，开机 clearAll 会清掉。
开关文件 <目录>/enable：内容 "0" 关闭，缺失或其他值开启；运行中每 5 秒重查一次。
单文件 32MB 轮转，每个流最多 12 个文件，超出逐个删最旧的。

设计底线：本模块只做旁路记录，所有 IO 异常都被吞掉并自动停用，
绝不把异常抛回 radarcan / radard 的实时循环。
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

DIAG_DIR = "/data/carrot_state/radar_diag"
ENABLE_FILE = os.path.join(DIAG_DIR, "enable")
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_FILES_PER_STREAM = 12
FLUSH_EVERY_LINES = 20          # 20Hz 约每 1 秒落盘一次
ENABLE_CHECK_INTERVAL_S = 5.0


def num(value: Any, digits: int = 3) -> float | None:
  """有限浮点统一裁剪，NaN/Inf 写 null，保证产出的是合法 JSON。"""
  try:
    v = float(value)
  except (TypeError, ValueError):
    return None
  return round(v, digits) if v == v and abs(v) != float("inf") else None


class RadarDiagLogger:
  def __init__(self, stream: str, constants: dict[str, Any] | None = None) -> None:
    self.stream = stream
    self._constants = constants or {}
    self._fp = None
    self._path = ""
    self._stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime())
    self._part = 0
    self._file_bytes = 0
    self._lines_since_flush = 0
    self._frame = 0
    self._last_enable_check = 0.0
    self._on = True
    self._broken = False
    self._reason = ""
    try:
      os.makedirs(DIAG_DIR, exist_ok=True)
      self._last_enable_check = time.time()
      if self._switch_on():
        self._open_new()
        self._write_meta()
    except Exception as e:
      self._disable(f"init: {e}")

  def _disable(self, reason: str) -> None:
    self._broken = True
    self._reason = reason
    self._close()

  def _close(self) -> None:
    if self._fp is not None:
      try:
        self._fp.flush()
        self._fp.close()
      except Exception:
        pass
      self._fp = None

  def _switch_on(self) -> bool:
    try:
      with open(ENABLE_FILE, "r") as f:
        self._on = f.read().strip() != "0"
    except FileNotFoundError:
      self._on = True
    except Exception:
      self._on = True
    return self._on

  def _prune(self) -> None:
    prefix = f"{self.stream}_"
    try:
      files = [
        os.path.join(DIAG_DIR, name) for name in os.listdir(DIAG_DIR)
        if name.startswith(prefix) and name.endswith(".jsonl")
      ]
      files.sort(key=lambda p: os.path.getmtime(p))
      for path in files[:max(0, len(files) - MAX_FILES_PER_STREAM + 1)]:
        os.remove(path)
    except Exception:
      pass

  def _open_new(self) -> None:
    self._close()
    self._prune()
    stem = f"{self.stream}_{self._stamp}_{os.getpid()}"
    self._part += 1
    self._path = os.path.join(DIAG_DIR, f"{stem}_{self._part}.jsonl")
    # 同进程内若存在同名非空文件（多实例/重建），顺延分片号而不是追加写花
    while os.path.exists(self._path) and os.path.getsize(self._path) > 0 and self._part < 1000:
      self._part += 1
      self._path = os.path.join(DIAG_DIR, f"{stem}_{self._part}.jsonl")
    self._fp = open(self._path, "a", buffering=1 << 16)
    self._file_bytes = 0
    self._lines_since_flush = 0

  def _write_meta(self) -> None:
    if self._fp is None:
      return
    meta = {
      "type": "meta",
      "stream": self.stream,
      "t": round(time.time(), 3),
      "pid": os.getpid(),
      "constants": self._constants,
    }
    line = json.dumps(meta, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    self._fp.write(line + "\n")
    self._file_bytes += len(line) + 1

  def write(self, record: dict[str, Any]) -> None:
    if self._broken:
      return
    try:
      now = time.time()
      if now - self._last_enable_check >= ENABLE_CHECK_INTERVAL_S:
        self._last_enable_check = now
        if not self._switch_on():
          self._close()
          return
      if self._fp is None:
        # 初始化时开关为关：此处不能绕过 enable 检查重新开文件
        if not self._switch_on():
          return
        self._open_new()
        self._write_meta()
      record["n"] = self._frame
      self._frame += 1
      line = json.dumps(record, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
      self._fp.write(line + "\n")
      self._file_bytes += len(line) + 1
      self._lines_since_flush += 1
      if self._lines_since_flush >= FLUSH_EVERY_LINES:
        self._fp.flush()
        self._lines_since_flush = 0
      if self._file_bytes >= MAX_FILE_BYTES:
        self._open_new()
        self._write_meta()
    except Exception as e:
      self._disable(f"write: {e}")
