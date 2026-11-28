"""Write App LANECHANGE commands to the file consumed by desire_helper.

The App uses the carrot protocol fields ``carrotCmd``/``carrotArg``/
``carrotIndex`` on UDP 7706.  controls cannot subscribe to carrotMan in this
branch, so carrot_man (and the older 4211 protocol path) publish the command
through this small atomic JSON file.

This module intentionally has no cereal/params imports so either process can
use it.
"""

import json
import os
import time

REMOTE_CMD_FILE = os.getenv("AMAP_NAV_CMD", "/data/amapnav_cmd.json")

_last_key = None
_last_cmdarg = {}
_fallback_index = 0


def _norm(value) -> str:
  return str(value or "").strip().upper()


def _next_fallback_index() -> int:
  global _fallback_index
  _fallback_index = max(_fallback_index + 1, int(time.time() * 1000))
  return _fallback_index


def publish(cmd, arg, index=None, path: str | None = None) -> bool:
  """Atomically publish a LANECHANGE command.

  Returns False for a non-lane command, a bad direction, or an exact duplicate
  (same command/argument/index).  If the App omits its index, a local
  monotonic index is used, but repeated identical commands are still ignored.
  """
  global _last_key
  cmd = _norm(cmd)
  arg = _norm(arg)
  if cmd != "LANECHANGE" or arg not in ("LEFT", "RIGHT", "FORCELEFT", "FORCERIGHT"):
    return False

  target = path or REMOTE_CMD_FILE
  if index is None:
    if _last_cmdarg.get(target) == (cmd, arg):
      return False
    index = _next_fallback_index()
  else:
    try:
      index = int(index)
    except (TypeError, ValueError):
      index = _next_fallback_index()

  key = (target, cmd, arg, index)
  if key == _last_key:
    return False
  _last_key = key
  _last_cmdarg[target] = (cmd, arg)

  tmp = target + ".tmp"
  try:
    with open(tmp, "w", encoding="utf-8") as f:
      json.dump({"cmd": cmd, "arg": arg, "index": index}, f)
    os.replace(tmp, target)
    return True
  except OSError as e:
    print(f"[amapnavi] write cmd file failed: {e}")
    return False
