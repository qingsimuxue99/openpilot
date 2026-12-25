#!/usr/bin/env python3
import datetime
import os
import signal
import subprocess
import sys
import time
import traceback

from openpilot.cereal import log
import openpilot.cereal.messaging as messaging
from openpilot.common.utils import atomic_write
from openpilot.common.params import Params, ParamKeyFlag
from openpilot.common.text_window import TextWindow
from openpilot.common.basedir import BASEDIR
from openpilot.common.eps_flash_state import reset_control_state, take_request, update_status
from openpilot.common.hardware import HARDWARE, PC
from openpilot.system.manager.helpers import unblock_stdout, save_bootlog
from openpilot.system.manager.process import ensure_running
from openpilot.system.manager.process_config import managed_processes
from openpilot.system.manager.eps_flash_safety import eps_stage_succeeded, validate_eps_flash_request
from openpilot.common.swaglog import cloudlog, add_file_handler
from openpilot.common.version import get_build_metadata
from openpilot.common.hardware.hw import Paths

from openpilot.sunnypilot.system.params_migration import run_migration


def manager_init() -> None:
  save_bootlog()

  build_metadata = get_build_metadata()

  params = Params()
  reset_control_state()
  params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)
  params.clear_all(ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION)
  params.clear_all(ParamKeyFlag.CLEAR_ON_OFFROAD_TRANSITION)
  params.clear_all(ParamKeyFlag.CLEAR_ON_IGNITION_ON)
  # if build_metadata.release_channel:
  #   params.clear_all(ParamKeyFlag.DEVELOPMENT_ONLY)

  # device boot mode
  if params.get("DeviceBootMode") == 1:  # start in Always Offroad mode
    params.put_bool("OffroadMode", True, block=True)

  # quick boot
  if params.get_bool("QuickBootToggle") and not PC:
    prebuilt_path = "/data/openpilot/prebuilt"
    if not os.path.exists(prebuilt_path):
      open(prebuilt_path, 'x').close()

  if params.get_bool("RecordFrontLock"):
    params.put_bool("RecordFront", True, block=True)

  if not PC:
    run_migration(params)

  # set unset params to their default value
  for k in params.all_keys():
    default_value = params.get_default_value(k)
    if default_value is not None and params.get(k) is None:
      params.put(k, default_value, block=True)

  # Create folders needed for msgq
  try:
    os.mkdir(Paths.shm_path())
  except FileExistsError:
    pass
  except PermissionError:
    print(f"WARNING: failed to make {Paths.shm_path()}")

  # set params
  serial = HARDWARE.get_serial()
  params.put("Version", build_metadata.openpilot.version, block=True)
  params.put("GitCommit", build_metadata.openpilot.git_commit, block=True)
  params.put("GitCommitDate", build_metadata.openpilot.git_commit_date, block=True)
  params.put("GitBranch", build_metadata.channel, block=True)
  params.put("GitRemote", build_metadata.openpilot.git_origin, block=True)
  params.put_bool("IsDevelopmentBranch", build_metadata.development_channel, block=True)
  params.put_bool("IsTestedBranch", build_metadata.tested_channel, block=True)
  params.put_bool("IsReleaseBranch", build_metadata.release_channel, block=True)
  params.put_bool("IsReleaseSpBranch", build_metadata.release_sp_channel, block=True)
  params.put("HardwareSerial", serial, block=True)

  # 禁止更新时不启动 updated，由 manager 启动时写一次本地版本描述供首页/软件页显示
  try:
    branch = subprocess.check_output(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=BASEDIR, stderr=subprocess.STDOUT, encoding="utf8").rstrip()
    commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=BASEDIR, stderr=subprocess.STDOUT, encoding="utf8").rstrip()
    ts = subprocess.check_output(["git", "show", "-s", "--format=%ct", "HEAD"], cwd=BASEDIR, stderr=subprocess.STDOUT, encoding="utf8").rstrip()
    date = datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d") if ts.isdigit() else ""
    desc = " / ".join(x for x in (branch, commit, date) if x)
    params.put("UpdaterCurrentDescription", desc, block=True)
  except Exception:
    cloudlog.exception("manager.write_current_description")

  # 远程后台已剥离：不向任何服务器注册，仅使用本地标识
  dongle_id = params.get("DongleId") or "UnregisteredDevice"
  os.environ['DONGLE_ID'] = dongle_id  # Needed for swaglog
  os.environ['GIT_ORIGIN'] = build_metadata.openpilot.git_normalized_origin # Needed for swaglog
  os.environ['GIT_BRANCH'] = build_metadata.channel # Needed for swaglog
  os.environ['GIT_COMMIT'] = build_metadata.openpilot.git_commit # Needed for swaglog

  if not build_metadata.openpilot.is_dirty:
    os.environ['CLEAN'] = '1'

  # init logging
  cloudlog.bind_global(dongle_id=dongle_id,
                       version=build_metadata.openpilot.version,
                       origin=build_metadata.openpilot.git_normalized_origin,
                       branch=build_metadata.channel,
                       commit=build_metadata.openpilot.git_commit,
                       dirty=build_metadata.openpilot.is_dirty,
                       device=HARDWARE.get_device_type())

def manager_cleanup() -> None:
  # send signals to kill all procs
  for p in managed_processes.values():
    p.stop(block=False)

  # ensure all are killed
  for p in managed_processes.values():
    p.stop(block=True)

  cloudlog.info("everything is dead")


def run_tsk_extract(params: Params) -> None:
  """Run the Toyota TSK extractor without pandad holding the CAN interface."""
  params.remove("DumpSecOC")
  params.remove("TSKExtractResult")
  params.put_bool("TSKExtractRunning", True, block=True)

  try:
    if not params.get_bool("IsOffroad"):
      output = "TSK key extraction is only available while offroad."
    else:
      for process_name in ("pandad", "_pandad"):
        process = managed_processes.get(process_name)
        if process is not None:
          process.stop(block=True)

      env = os.environ.copy()
      env["PYTHONPATH"] = BASEDIR + os.pathsep + env.get("PYTHONPATH", "")
      env["PWD"] = BASEDIR
      script = os.path.join(BASEDIR, "openpilot", "tools", "tsk_extract.py")

      try:
        result = subprocess.run([sys.executable, script], cwd=BASEDIR, env=env, capture_output=True, text=True,
                                timeout=120, check=False)
        details = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())
        if result.returncode == 0:
          output = "TSK key extraction completed successfully.\n\n" + details
        else:
          output = f"TSK key extraction failed (exit {result.returncode}).\n\n" + details
      except subprocess.TimeoutExpired:
        output = "TSK key extraction timed out after 120 seconds."
  except Exception as exc:
    output = f"TSK key extraction failed: {exc}"
  finally:
    cloudlog.info(output)
    params.put("TSKExtractResult", output, block=True)
    params.put_bool("TSKExtractRunning", False, block=True)


def resolve_car_brand(params: Params, live_brand: str) -> str:
  if live_brand:
    return live_brand
  data = params.get("CarParamsPersistent")
  if not data:
    return ""
  try:
    from opendbc.car.structs import car
    with car.CarParams.from_bytes(data) as cp:
      return cp.brand
  except Exception:
    return ""


def run_eps_flash(params: Params, brand: str, request: dict) -> None:
  """Run one checked EPS stage without pandad holding the CAN interface."""
  action = str(request.get("action", ""))
  image = str(request.get("image", ""))
  bus = str(request.get("bus", "1"))
  request_id = str(request.get("request_id", ""))
  cloudlog.info({"eps_flash_request": action, "request_id": request_id, "brand": brand})

  eps_dir = os.path.join(BASEDIR, "openpilot", "sunnypilot", "nrdr", "tools", "eps")
  eps_flash = None
  success = False
  output = ""
  approved_image = ""
  approved_bus = ""

  try:
    status = update_status(
      request_id=request_id,
      action=action,
      running=True,
      result_action="",
      success=False,
      result="",
    )
    approved_image = str(status.get("approved_image", ""))
    approved_bus = str(status.get("approved_bus", ""))

    guided_files = ()
    if action != "diag":
      from openpilot.sunnypilot.nrdr.tools.eps import flash as eps_flash
      guided_files = eps_flash.GUIDED_FLASH_FILES

    image = validate_eps_flash_request(
      action, bus, image, offroad=params.get_bool("IsOffroad"), brand=brand, eps_dir=eps_dir,
      guided_files=guided_files, approved_image=approved_image, approved_bus=approved_bus,
    )

    env = os.environ.copy()
    env["PYTHONPATH"] = BASEDIR + os.pathsep + env.get("PYTHONPATH", "")
    env["PWD"] = BASEDIR
    env["PYTHONUTF8"] = "1"

    if action == "diag":
      command = [sys.executable, os.path.join(eps_dir, "eps-diag.py"), "-b", bus, "--strict"]
      timeout = 120
    else:
      # Any dry run invalidates older write approval. A write approval is also
      # single-use and is cleared before the real flash subprocess starts.
      update_status(approved_image="", approved_bus="")
      command = [sys.executable, os.path.join(eps_dir, "eps-update.py"), image, "-b", bus,
                 "--seed-timeout", "600", "--require-offroad"]
      if action == "flash":
        command.append("--danger")
      timeout = 900

    # No process other than this manager runner may hold the panda while the
    # standalone tool opens it. Validation above happens before this transition.
    for process_name in ("pandad", "_pandad"):
      process = managed_processes.get(process_name)
      if process is not None:
        process.stop(block=True)

    result = subprocess.run(command, cwd=BASEDIR, env=env, capture_output=True, text=True,
                            timeout=timeout, check=False)
    details = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part and part.strip())
    if len(details) > 12000:
      details = "...\n" + details[-12000:]

    dry_run_marker = eps_flash.DRY_RUN_OK_MARKER if eps_flash is not None else ""
    success = eps_stage_succeeded(action, result.returncode, details, dry_run_marker)
    if success and action == "dry_run":
      approved_image = image
      approved_bus = bus

    if success:
      labels = {
        "dry_run": "EPS dry run completed successfully.",
        "flash": "EPS flash completed successfully.",
        "diag": "EPS diagnostic completed successfully.",
      }
      output = labels[action] + "\n\n" + details
    else:
      output = f"EPS {action.replace('_', ' ')} failed (exit {result.returncode}).\n\n" + details
  except subprocess.TimeoutExpired:
    output = f"EPS {action.replace('_', ' ')} timed out."
  except Exception as exc:
    output = f"EPS {action.replace('_', ' ')} failed: {exc}"
  finally:
    cloudlog.info(output)
    update_status(
      request_id=request_id,
      action=action,
      running=False,
      result_action=action,
      success=success,
      result=output,
      approved_image=approved_image,
      approved_bus=approved_bus,
    )


def manager_thread() -> None:
  cloudlog.bind(daemon="manager")
  cloudlog.info("manager start")
  cloudlog.info({"environ": os.environ})

  params = Params()

  ignore: list[str] = []
  if os.getenv("NOBOARD") is not None:
    ignore.append("pandad")
  ignore += [x for x in os.getenv("BLOCK", "").split(",") if len(x) > 0]

  sm = messaging.SubMaster(['deviceState', 'carParams', 'pandaStates'], poll='deviceState')
  pm = messaging.PubMaster(['managerState'])

  params.put_bool("IsOffroad", True, block=True)
  ensure_running(managed_processes.values(), False, params=params, CP=sm['carParams'], not_run=ignore)

  started_prev = False
  ignition_prev = False

  while True:
    sm.update(1000)

    started = sm['deviceState'].started

    if started and not started_prev:
      params.clear_all(ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION)
    elif not started and started_prev:
      params.clear_all(ParamKeyFlag.CLEAR_ON_OFFROAD_TRANSITION)

    ignition = any(ps.ignitionLine or ps.ignitionCan for ps in sm['pandaStates'] if ps.pandaType != log.PandaState.PandaType.unknown)
    if ignition and not ignition_prev:
      params.clear_all(ParamKeyFlag.CLEAR_ON_IGNITION_ON)

    # update offroad state for services that don't subscribe to deviceState
    if started != started_prev:
      params.put_bool("IsOffroad", not started, block=True)

    started_prev = started
    ignition_prev = ignition

    ensure_running(managed_processes.values(), started, params=params, CP=sm['carParams'], not_run=ignore)

    running = ' '.join("{}{}\u001b[0m".format("\u001b[32m" if p.proc.is_alive() else "\u001b[31m", p.name)
                       for p in managed_processes.values() if p.proc)
    print(running)
    cloudlog.debug(running)

    # send managerState
    msg = messaging.new_message('managerState', valid=True)
    msg.managerState.processes = [p.get_process_state_msg() for p in managed_processes.values()]
    pm.send('managerState', msg)

    if params.get_bool("DumpSecOC"):
      run_tsk_extract(params)

    if request := take_request():
      brand = resolve_car_brand(params, sm['carParams'].brand)
      run_eps_flash(params, brand, request)

    # kick AGNOS power monitoring watchdog
    try:
      if sm.all_checks(['deviceState']):
        with atomic_write("/var/tmp/power_watchdog", "w", overwrite=True) as f:
          f.write(str(time.monotonic()))
    except Exception:
      pass

    # Exit main loop when uninstall/shutdown/reboot is needed
    shutdown = False
    for param in ("DoUninstall", "DoShutdown", "DoReboot"):
      if params.get_bool(param):
        shutdown = True
        params.put("LastManagerExitReason", f"{param} {datetime.datetime.now()}", block=True)
        cloudlog.warning(f"Shutting down manager - {param} set")

    if shutdown:
      break


def main() -> None:
  manager_init()
  if os.getenv("PREPAREONLY") is not None:
    return

  # SystemExit on sigterm
  signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(1))

  try:
    manager_thread()
  except Exception:
    traceback.print_exc()
    cloudlog.exception("crash")
  finally:
    manager_cleanup()

  params = Params()
  if params.get_bool("DoUninstall"):
    cloudlog.warning("uninstalling")
    HARDWARE.uninstall()
  elif params.get_bool("DoReboot"):
    cloudlog.warning("reboot")
    HARDWARE.reboot()
  elif params.get_bool("DoShutdown"):
    cloudlog.warning("shutdown")
    HARDWARE.shutdown()


if __name__ == "__main__":
  unblock_stdout()

  try:
    main()
  except KeyboardInterrupt:
    print("got CTRL-C, exiting")
  except Exception:
    add_file_handler(cloudlog)
    cloudlog.exception("Manager failed to start")

    try:
      managed_processes['ui'].stop()
    except Exception:
      pass

    # Show last 3 lines of traceback
    error = traceback.format_exc(-3)
    error = "Manager failed to start\n\n" + error
    with TextWindow(error) as t:
      t.wait_for_exit()

    raise

  # manual exit because we are forked
  sys.exit(0)
