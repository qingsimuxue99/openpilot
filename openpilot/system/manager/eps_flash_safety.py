import os


def validate_eps_flash_request(action: str, bus: str, image: str, *, offroad: bool, brand: str,
                               eps_dir: str, guided_files: tuple[str, ...], approved_image: str = "",
                               approved_bus: str = "") -> str:
  """Validate one requested EPS stage. Returns the normalized image path."""
  if not offroad:
    raise ValueError("EPS flashing is only available while offroad.")
  if brand != "honda":
    raise ValueError("EPS flashing is only available on Honda and Acura vehicles.")
  if action not in ("dry_run", "flash", "diag"):
    raise ValueError(f"Unknown EPS action: {action}")
  if bus not in ("0", "1"):
    raise ValueError(f"Invalid EPS CAN bus: {bus}")

  if action == "diag":
    return image

  normalized = os.path.realpath(image)
  allowed_images = {
    os.path.realpath(os.path.join(eps_dir, "rwd", *relative.split("/")))
    for relative in guided_files
  }
  if normalized not in allowed_images or not os.path.isfile(normalized):
    raise ValueError("EPS firmware image is not in the reviewed guided allowlist")

  if action == "flash" and (approved_image != normalized or approved_bus != bus):
    raise ValueError("A successful dry run is required for this exact image and CAN bus")

  return normalized


def eps_stage_succeeded(action: str, returncode: int, details: str, dry_run_ok_marker: str) -> bool:
  if returncode != 0:
    return False
  if action == "dry_run":
    return dry_run_ok_marker in details
  return True
