"""Evidence that the nav model inputs really reached the model this second.

``nav_map`` and the 47-float ``navigation`` vector are optional model inputs.
A frame that produced them can still be dropped: MapInput omits expired or
route-mismatched data, and ``fill_inputs``/``PrecompiledModelState.run`` clear
both buffers on every frame before copying whatever survived. So "we built a
map" is not proof — only the buffer contents that the runtime hands to the
model are. modeld records those right after the copy, and the Web UI reads the
same record through carrot_server.

modeld is the only writer (local, eGPU and Jetlink all run in that process),
so one file is enough and the newest record wins.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import numpy as np

STATUS_PATH = Path('/dev/shm/carrot-nav-input.json')
SCHEMA_VERSION = 1
# A record older than this means modeld stopped feeding the model.
STALE_SECONDS = 2.
# Recent-feed window: one dropped frame must not make the UI flicker, but a
# genuinely absent input still shows up within a second.
RECENT_SECONDS = 1.
WRITE_INTERVAL = .25

_last_write = 0.
_recent = {'map': -1e9, 'navigation': -1e9}


def _array_stats(value: Any) -> dict[str, Any]:
  array = np.asarray(value)
  flat = array.reshape(-1)
  if flat.size == 0:
    return {'size': 0, 'nonzero': 0, 'filled': False}
  nonzero = int(np.count_nonzero(flat))
  stats: dict[str, Any] = {'shape': list(array.shape), 'dtype': str(array.dtype),
                           'size': int(flat.size), 'nonzero': nonzero, 'filled': nonzero > 0}
  if nonzero:
    # uint8 maps and one-hot commands; both keep the numbers readable over JSON.
    stats['min'] = float(flat.min())
    stats['max'] = float(flat.max())
  return stats


def _navigation_stats(value: Any) -> dict[str, Any]:
  """Decode the 46 Valhalla one-hot commands plus the distance slot."""
  array = np.asarray(value)
  flat = array.reshape(-1).astype(np.float32, copy=False)
  stats = _array_stats(array)
  if flat.size >= 47:
    commands = np.flatnonzero(flat[:46])
    stats['command'] = int(commands[0]) if commands.size else -1
    stats['distance_m'] = round(float(flat[46]) * 100., 1)
  return stats


def _filled(value: Any) -> bool:
  return bool(np.any(np.asarray(value)))


def record(views: dict[str, Any], *, source: str, model: str = '') -> None:
  """Note what this frame's model input buffers hold. Cheap enough for 20 Hz."""
  global _last_write
  now = time.monotonic()
  supported = 'nav_map' in views
  if supported and _filled(views['nav_map']):
    _recent['map'] = now
  if 'navigation' in views and _filled(views['navigation']):
    _recent['navigation'] = now
  if now - _last_write < WRITE_INTERVAL:
    return
  _last_write = now
  try:
    status = {
      'schema_version': SCHEMA_VERSION,
      'source': source,
      'model': model,
      'supported': supported,
      'updated': time.time(),
      'map': _array_stats(views['nav_map']) if supported else {'size': 0, 'nonzero': 0, 'filled': False},
      'navigation': _navigation_stats(views['navigation']) if 'navigation' in views else
      {'size': 0, 'nonzero': 0, 'filled': False},
      'recent': {'map': _recent['map'] > now - RECENT_SECONDS,
                 'navigation': _recent['navigation'] > now - RECENT_SECONDS},
    }
    temporary = STATUS_PATH.with_suffix('.tmp')
    temporary.write_text(json.dumps(status, separators=(',', ':')), encoding='utf-8')
    os.replace(temporary, STATUS_PATH)
  except OSError:
    # modeld must never fail a frame over a diagnostic file.
    pass


def read_nav_input_status() -> dict[str, Any]:
  """The last record plus freshness, for the Web UI."""
  try:
    value = json.loads(STATUS_PATH.read_text(encoding='utf-8'))
  except (OSError, ValueError):
    return {'available': False, 'stale': True, 'age': None}
  if not isinstance(value, dict) or value.get('schema_version') != SCHEMA_VERSION:
    return {'available': False, 'stale': True, 'age': None}
  try:
    age = max(0., time.time() - float(value.get('updated') or 0.))
  except (TypeError, ValueError):
    age = None
  return {**value, 'available': True, 'age': age,
          'stale': age is None or age > STALE_SECONDS}
