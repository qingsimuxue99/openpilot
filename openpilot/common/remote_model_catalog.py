"""Server-side overlay for the reviewed external model catalog.

Kept separate from big_model_catalog so the latter stays a thin local catalog
reader. The server copy uses the same dict format; adding an eGPU-only model
then only needs a server-side catalog edit.

Reads are local-only and never block on the network. Cache refresh is done by
a short-lived daemon thread, at most one at a time, started only when a stale
cache is actually read. Nothing polls periodically.
"""
from pathlib import Path
import json
import os
import tempfile
import threading
import time
from urllib.request import Request, urlopen

REMOTE_CATALOG_URL = 'http://op.gitop.vip:82/egpu/models/reviewed/catalog.json'
REMOTE_CACHE_NAME = 'reviewed-catalog.json'
REMOTE_TIMEOUT = 3.0
REMOTE_TTL = 600.0
REMOTE_FAILURE_TTL = 60.0

# 单飞后台刷新：全局锁 + 标志，保证同时最多一个刷新线程。
# 无常驻线程、无定时器；只有当有人读到过期缓存时才短暂启动一个 daemon 线程。
_REFRESH_LOCK = threading.Lock()
_REFRESHING = False


def _read_json(path):
  try:
    value = json.loads(path.read_text(encoding='utf-8'))
    return value if isinstance(value, dict) else {}
  except (OSError, ValueError):
    return {}


def _atomic_json(path, value):
  path.parent.mkdir(parents=True, exist_ok=True)
  fd, name = tempfile.mkstemp(prefix='.reviewed-catalog-', dir=path.parent)
  try:
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
      json.dump(value, f, indent=2)
      f.write('\n')
      f.flush()
      os.fsync(f.fileno())
    os.replace(name, path)
  finally:
    if os.path.exists(name):
      os.unlink(name)


def _cache_state(cache_dir):
  cache = Path(cache_dir) / REMOTE_CACHE_NAME
  cached = _read_json(cache)
  value = cached.get('catalog') if isinstance(cached.get('catalog'), dict) else None
  fetched = cached.get('fetched')
  return cache, value, fetched


def _fetch_remote_catalog(cache_dir):
  """后台刷新：网络请求 + 原子写缓存。只由刷新线程调用，绝不阻塞读路径。"""
  global _REFRESHING
  cache, value, _ = _cache_state(cache_dir)
  try:
    with urlopen(Request(REMOTE_CATALOG_URL, headers={'User-Agent': 'carrot-model-catalog/1'}),
                 timeout=REMOTE_TIMEOUT) as response:
      if response.status != 200:
        raise ValueError(f'HTTP {response.status}')
      remote = json.loads(response.read().decode('utf-8'))
    if not isinstance(remote, dict):
      raise ValueError('remote catalog must be a JSON object')
    value = remote
  except Exception:
    # Keep the last good copy offline, and avoid hammering a missing server.
    value = value if value is not None else {}
  _atomic_json(cache, {'fetched': time.time(), 'catalog': value})
  return value


def _schedule_refresh(cache_dir):
  """触发一次后台刷新；并发调用合并为一次，刷新完线程即退出。"""
  global _REFRESHING
  with _REFRESH_LOCK:
    if _REFRESHING:
      return
    _REFRESHING = True

    def worker():
      global _REFRESHING
      try:
        _fetch_remote_catalog(cache_dir)
      except Exception:
        pass
      finally:
        with _REFRESH_LOCK:
          _REFRESHING = False

    threading.Thread(target=worker, name='remote-catalog-refresh', daemon=True).start()


def _remote_catalog(cache_dir):
  """返回服务器目录叠加内容。纯本地读取，永不发网络请求、不阻塞。

  缓存过期或缺失时返回上次的好副本（或空字典）并顺带触发一次后台刷新，
  下一拍读取即可拿到新内容。刷新失败时 60s 内不会重复触发。
  """
  _, value, fetched = _cache_state(cache_dir)
  if value is not None and isinstance(fetched, (int, float)):
    ttl = REMOTE_TTL if value else REMOTE_FAILURE_TTL
    if 0 <= time.time() - fetched < ttl:
      return value
  # 缓存过期/缺失：触发一次异步刷新，立即用旧值返回，不等待网络。
  _schedule_refresh(cache_dir)
  return value if value is not None else {}


def load_catalog(path, cache_dir):
  """Read the local catalog and add keys published by the server copy."""
  value = json.loads(Path(path).read_text(encoding='utf-8'))
  for key, entry in _remote_catalog(cache_dir).items():
    if isinstance(key, str) and isinstance(entry, dict) and isinstance(entry.get('egpu'), dict) and isinstance(entry.get('manifest_url'), str):
      value.setdefault(key, entry)
  return value
