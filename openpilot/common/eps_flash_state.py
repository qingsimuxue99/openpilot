import json
import os
import tempfile
import uuid
from pathlib import Path

from openpilot.common.utils import atomic_write


DEFAULT_STATUS = {
  "request_id": "",
  "action": "",
  "running": False,
  "result_action": "",
  "success": False,
  "result": "",
  "approved_image": "",
  "approved_bus": "",
}


def _state_dir() -> Path:
  override = os.environ.get("EPS_FLASH_STATE_DIR")
  if override:
    path = Path(override)
  elif os.path.isdir("/data/params/d"):
    path = Path("/data/params/d")
  else:
    path = Path(tempfile.gettempdir()) / "openpilot_eps_flash"
  path.mkdir(parents=True, exist_ok=True)
  return path


def _request_path() -> Path:
  return _state_dir() / "EpsFlashRequest.json"


def _status_path() -> Path:
  return _state_dir() / "EpsFlashStatus.json"


def _read_json(path: Path) -> dict:
  try:
    value = json.loads(path.read_text(encoding="utf-8"))
    return value if isinstance(value, dict) else {}
  except (FileNotFoundError, OSError, json.JSONDecodeError, UnicodeDecodeError):
    return {}


def _write_json(path: Path, value: dict) -> None:
  with atomic_write(str(path), encoding="utf-8", overwrite=True) as f:
    json.dump(value, f, ensure_ascii=False)


def read_status() -> dict:
  return {**DEFAULT_STATUS, **_read_json(_status_path())}


def update_status(**changes) -> dict:
  status = {**read_status(), **changes}
  _write_json(_status_path(), status)
  return status


def reset_control_state() -> None:
  try:
    _request_path().unlink()
  except FileNotFoundError:
    pass
  _write_json(_status_path(), DEFAULT_STATUS.copy())


def submit_request(action: str, image: str, bus: str) -> str:
  request_id = uuid.uuid4().hex
  _write_json(_request_path(), {
    "request_id": request_id,
    "action": action,
    "image": image,
    "bus": bus,
  })
  return request_id


def take_request() -> dict | None:
  path = _request_path()
  request = _read_json(path)
  if not request:
    return None
  try:
    path.unlink()
  except FileNotFoundError:
    return None
  if request.get("action") not in ("diag", "dry_run", "flash"):
    return None
  return request
