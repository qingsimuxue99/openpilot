"""JPEG 编码 / 缩放的最小封装：优先 OpenCV，缺失时回退 Pillow。

carrot 的 lane.py 全程依赖 cv2，但 3xl 设备的 venv 里没有 opencv
（只有 PIL 12 + numpy），导致取图服务一启动就退出。这里做一层薄封装：

  * 有 cv2 时走原路径（与 carrot 完全一致，性能和画质都不变）
  * 没有 cv2 时用 PIL + numpy 实现同样的语义

三个函数对应原来的调用：
  imgcodec.encode_gray(y, q)        <-> cv2.imencode('.jpg', y, [IMWRITE_JPEG_QUALITY, q])
  imgcodec.encode_bgr(bgr, q)       <-> cv2.imencode('.jpg', bgr, ...)
  imgcodec.resize_area(bgr, w, h)   <-> cv2.resize(bgr, (w, h), interpolation=INTER_AREA)
  imgcodec.nv12_to_bgr(nv12)        <-> cv2.cvtColor(nv12, COLOR_YUV2BGR_NV12)
"""

import io

import numpy as np

try:
  import cv2
  cv2.setNumThreads(1)
  BACKEND = "cv2"
except ModuleNotFoundError as error:
  if error.name != "cv2":
    raise
  cv2 = None
  BACKEND = "PIL"

try:
  from PIL import Image
except ModuleNotFoundError:      # 两个后端都没有时，调用方会拿到明确错误
  Image = None


def _pil_encode(array, quality):
  if Image is None:
    raise RuntimeError("既没有 cv2 也没有 PIL，无法编码 JPEG")
  buf = io.BytesIO()
  Image.fromarray(array).save(buf, format="JPEG", quality=int(quality), optimize=False)
  return buf.getvalue()


def encode_gray(gray, quality):
  """8 位灰度图 -> JPEG 字节。失败返回 None（与 cv2.imencode 的用法保持一致）。"""
  array = np.ascontiguousarray(gray, dtype=np.uint8)
  if cv2 is not None:
    ok, jpg = cv2.imencode(".jpg", array, [cv2.IMWRITE_JPEG_QUALITY, int(quality)])
    return jpg.tobytes() if ok else None
  try:
    return _pil_encode(array, quality)
  except (RuntimeError, ValueError):
    return None


def encode_bgr(bgr, quality):
  """BGR 三通道 -> JPEG 字节。"""
  array = np.ascontiguousarray(bgr, dtype=np.uint8)
  if cv2 is not None:
    ok, jpg = cv2.imencode(".jpg", array, [cv2.IMWRITE_JPEG_QUALITY, int(quality)])
    return jpg.tobytes() if ok else None
  try:
    return _pil_encode(array[:, :, ::-1], quality)   # BGR -> RGB
  except (RuntimeError, ValueError):
    return None


def resize_area(bgr, width, height):
  """等比无关的强制缩放（与 cv2.INTER_AREA 的观感一致）。"""
  array = np.ascontiguousarray(bgr, dtype=np.uint8)
  if array.shape[1] == width and array.shape[0] == height:
    return array
  if cv2 is not None:
    return cv2.resize(array, (width, height), interpolation=cv2.INTER_AREA)
  if Image is None:
    raise RuntimeError("既没有 cv2 也没有 PIL，无法缩放")
  img = Image.fromarray(array[:, :, ::-1]).resize((width, height), Image.BOX)
  return np.asarray(img)[:, :, ::-1]


def nv12_to_bgr(nv12):
  """紧凑 NV12（Y 后接 UV）-> BGR。PIL 没有该转换，这里用 numpy 按 BT.601 实现。"""
  array = np.ascontiguousarray(nv12, dtype=np.uint8)
  if cv2 is not None:
    return cv2.cvtColor(array, cv2.COLOR_YUV2BGR_NV12)

  height = (array.shape[0] * 2) // 3
  width = array.shape[1]
  if height % 2 or width % 2:
    raise ValueError("NV12 width and height must be even")

  y = array[:height, :].astype(np.float32)
  uv = array[height:height + height // 2, :].reshape(height // 2, width // 2, 2).astype(np.float32)
  # 色度上采样到亮度分辨率
  u = np.repeat(np.repeat(uv[:, :, 0], 2, axis=0), 2, axis=1)[:height, :width]
  v = np.repeat(np.repeat(uv[:, :, 1], 2, axis=0), 2, axis=1)[:height, :width]

  # BT.601 有限范围（video range）
  yf = (y - 16.0) * 1.164
  uf = u - 128.0
  vf = v - 128.0
  b = yf + 2.018 * uf
  g = yf - 0.391 * uf - 0.813 * vf
  r = yf + 1.596 * vf
  return np.clip(np.dstack((b, g, r)), 0, 255).astype(np.uint8)


def backend_ready():
  """编码能力是否可用（lane 服务启动时自检用）。"""
  return cv2 is not None or Image is not None
