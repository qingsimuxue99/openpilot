"""车道居中参数持久化：把 /data/params/d/ 里的值同步到 /data/carrot_state/。

为什么要这个模块
----------------
openpilot 的 params 服务有两个特点：
  1. 新键必须注册进 common/params_keys.h 并重编 params_pyx.so，否则 UI 读不到。
  2. **未在白名单里的键，/data/params/d/ 里对应的文件每次开机都会被 unlink。**
     （common/manager.py 的 clearAll() 会清掉未注册的键）

所以我们把 LatCenter* 的值额外存一份到 /data/carrot_state/lat_center_params.json，
那里不受开机清理影响。

问题
----
params/d/ 的文件是「UI 写入的源头」，carrot_state 是「开机后能读回的副本」。
如果只依赖 controlsd 里的 LaneCenterEstimator._persist_state() 来同步，
那么**车辆没点火时（controlsd 不运行）用户在 UI 改的值就同步不过来**，
下次开机仍会读到旧的 carrot_state 值 —— 表现为「UI 改了，重启后又变回去」。

解决
----
本模块独立于两者，UI 进程（常驻，不依赖点火）和 controlsd 都可以调用它：
  sync_params_to_state()   把 params/d/ 里的当前值写进 state 文件
  read_state(key)          读 state 里的值（供 estimator 用）

写文件用「临时文件 + os.replace」原子替换，避免中途断电写出半个文件。
"""

import json
import os

STATE_DIR = '/data/carrot_state'
STATE_FILE = os.path.join(STATE_DIR, 'lat_center_params.json')
PARAMS_DIR = '/data/params/d'

# 需要同步的键（与 carrot_settings.json 里的 LatCenter* 一致 + ShowLaneCenter）
SYNC_KEYS = (
  'LatCenterGain', 'LatCenterTauMs', 'LatCenterFixTimeS', 'LatCenterMaxAccel',
  'LatCenterMarginCm', 'LatCenterMarginPct', 'LatCenterMaxKappa', 'LatCenterRateLimit',
  'LatCenterMinWidthCm', 'LatCenterMaxWidthCm', 'LatCenterMinProb', 'LatCenterMaxStd',
  'LatCenterMinSpeed', 'LatCenterSign', 'LatCenterModelAgreeM', 'LatCenterAgreeDistM',
  'ShowLaneCenter',
)

# 内存缓存，避免每帧读盘
_cache = None
_cache_mtime = 0.0


def read_state(key, default=None):
  """读 state 文件里的某个键（带缓存）。"""
  global _cache, _cache_mtime
  try:
    mtime = os.path.getmtime(STATE_FILE)
  except OSError:
    return default
  if _cache is None or mtime != _cache_mtime:
    try:
      with open(STATE_FILE, encoding='utf-8') as f:
        _cache = json.load(f)
      _cache_mtime = mtime
    except Exception:
      _cache = {}
      _cache_mtime = mtime
  val = _cache.get(key)
  return default if val is None else val


def _read_param_file(key):
  """读 /data/params/d/<key> 的原始文本（不存在返回 None）。"""
  try:
    with open(os.path.join(PARAMS_DIR, key), encoding='utf-8') as f:
      txt = f.read().strip()
    return txt or None
  except Exception:
    return None


def sync_params_to_state(keys=None, force=False):
  """把 params/d/ 里的当前值同步进 state 文件。

  返回 True 表示有变化并已写盘。
  ★ 只在值真的变了时才写盘 —— UI 每帧都会调这个，不能每帧都碰文件。
  """
  if keys is None:
    keys = SYNC_KEYS

  # 先读现有 state
  try:
    with open(STATE_FILE, encoding='utf-8') as f:
      st = json.load(f)
  except Exception:
    st = {}

  changed = False
  for k in keys:
    raw = _read_param_file(k)
    if raw is None:
      continue
    if st.get(k) != raw:
      st[k] = raw
      changed = True

  if not changed and not force:
    return False

  try:
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = STATE_FILE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
      json.dump(st, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_FILE)
    # 缓存失效
    global _cache, _cache_mtime
    _cache = None
    _cache_mtime = 0.0
    return True
  except Exception:
    return False
