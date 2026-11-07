#!/usr/bin/env bash

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null && pwd )"

source "$DIR/launch_env.sh"

function agnos_init {
  # TODO: move this to agnos
  sudo rm -f /data/etc/NetworkManager/system-connections/*.nmmeta
  rm -f /data/scons_cache/config.lock

  # set success flag for current boot slot
  sudo abctl --set_success

  # TODO: do this without udev in AGNOS
  # udev does this, but sometimes we startup faster
  sudo chgrp gpu /dev/adsprpc-smd /dev/ion /dev/kgsl-3d0
  sudo chmod 660 /dev/adsprpc-smd /dev/ion /dev/kgsl-3d0

  # Check if AGNOS update is required
  if [ "$(< /VERSION)" != "$AGNOS_VERSION" ]; then
    AGNOS_PY="$DIR/openpilot/common/hardware/comma/agnos.py"
    MANIFEST="$DIR/openpilot/system/hardware/comma/agnos.json"
    if "$AGNOS_PY" --verify "$MANIFEST"; then
      sudo reboot
    fi
    # updater zipapp 的运行时依赖：UI 在 import 阶段就要 jeepney
    # （tici_updater.py -> system/ui/lib/wifi_manager.py），AGNOS 更新流程里
    # 还会用到 serial（tici/lpa.py）。镜像自带 venv 缺任何一个，updater 都会在
    # import 时直接崩溃，被下面的 while 循环反复重启 —— 表现为开机一直停在 logo。
    # 只用仓库自带的离线 wheel：不联网，因此不会拖住/卡死启动。
    PYDEPS="${PYDEPS:-$DIR/pydeps}"
    mkdir -p "$PYDEPS"
    case ":$PYTHONPATH:" in
      *":$PYDEPS:"*) ;;
      *) export PYTHONPATH="$PYDEPS:$PYTHONPATH" ;;
    esac
    wheel_dir="$DIR/third_party/wheels"
    for entry in jeepney:jeepney serial:pyserial; do
      import_name="${entry%%:*}"
      package_name="${entry##*:}"
      python3 -c "import $import_name" > /dev/null 2>&1 && continue
      echo "Installing ${package_name} for the AGNOS updater."
      if [ -d "$wheel_dir" ]; then
        python3 -m pip install --no-input --disable-pip-version-check --no-index --no-deps \
          --find-links "$wheel_dir" --target "$PYDEPS" --upgrade "$package_name" >> /tmp/pip_updater_deps.log 2>&1
      fi
    done

    # 按 updater 实际的导入顺序逐个检查（前 12 个是 import 阶段就要的，
    # serial 是更新流程里 tici/lpa.py 才用到的）。缺哪个直接打出来，
    # 免得又变成"只看到卡在 logo"。
    # pyray 刻意不在这个列表里：缺它不算致命，下面会自动退回 headless 刷写器。
    updater_deps_missing=""
    for import_name in cffi zmq numpy capnp zstandard setproctitle jeepney msgq requests jwt PIL serial; do
      python3 -c "import $import_name" > /dev/null 2>&1 || updater_deps_missing="$updater_deps_missing $import_name"
    done
    if [ -n "$updater_deps_missing" ]; then
      echo "The AGNOS updater cannot start, missing python modules:${updater_deps_missing}"
      echo "See /tmp/pip_updater_deps.log and ${wheel_dir}. Not entering the update loop."
      while true; do sleep 1; done
    fi

    if ! python3 -c 'import pyray' >/dev/null 2>&1; then
      # 老 AGNOS 镜像可能没有 pyray。GUI updater 只是 agnos.py headless 刷写器
      # 的包装，缺 pyray 时直接走刷写器（上游 a5da96cad 的做法）。
      while true; do
        "$AGNOS_PY" --swap "$MANIFEST" && sudo reboot
        sleep 5
      done
    else
      while true; do
        "$DIR/openpilot/common/hardware/comma/updater" "$AGNOS_PY" "$MANIFEST"
      done
    fi
  fi
}

function launch {
  # Remove orphaned git lock if it exists on boot
  [ -f "$DIR/.git/index.lock" ] && rm -f "$DIR/.git/index.lock"

  # Check to see if there's a valid overlay-based update available. Conditions
  # are as follows:
  #
  # 1. The DIR init file has to exist, with a newer modtime than anything in
  #    the DIR Git repo. This checks for local development work or the user
  #    switching branches/forks, which should not be overwritten.
  # 2. The FINALIZED consistent file has to exist, indicating there's an update
  #    that completed successfully and synced to disk.

  if [ -f "${DIR}/.overlay_init" ]; then
    find "${DIR}/.git" -newer "${DIR}/.overlay_init" | grep -q '.' 2> /dev/null
    if [ $? -eq 0 ]; then
      echo "${DIR} has been modified, skipping overlay update installation"
    else
      if [ -f "${STAGING_ROOT}/finalized/.overlay_consistent" ]; then
        if [ ! -d /data/safe_staging/old_openpilot ]; then
          echo "Valid overlay update found, installing"
          LAUNCHER_LOCATION="${BASH_SOURCE[0]}"

          mv "$DIR" /data/safe_staging/old_openpilot
          mv "${STAGING_ROOT}/finalized" "$DIR"
          cd "$DIR"
          # releases before the openpilot/ move can't swap AGNOS on newer AGNOS, use ours
          [ ! -L system/hardware/tici/agnos.json ] && /data/safe_staging/old_openpilot/openpilot/common/hardware/comma/agnos.py --verify system/hardware/tici/agnos.json && sudo reboot

          echo "Restarting launch script ${LAUNCHER_LOCATION}"
          unset AGNOS_VERSION
          exec "${LAUNCHER_LOCATION}"
        else
          echo "openpilot backup found, not updating"
          # TODO: restore backup? This means the updater didn't start after swapping
        fi
      fi
    fi
  fi

  # handle pythonpath
  ln -sfn "$(pwd)" /data/pythonpath
  export PYTHONPATH="$PWD"

  # submodule package symlinks for PYTHONPATH imports on device.
  # on PC these come from editable installs via pyproject.toml / uv.
  ln -sfn msgq_repo/msgq msgq
  ln -sfn opendbc_repo/opendbc opendbc
  ln -sfn rednose_repo/rednose rednose
  ln -sfn teleoprtc_repo/teleoprtc teleoprtc
  ln -sfn tinygrad_repo/tinygrad tinygrad

  # hardware specific init
  if [ -f /AGNOS ]; then
    agnos_init
  fi

  # write tmux scrollback to a file
  tmux capture-pane -pq -S-1000 > /tmp/launch_log

  # start manager
  cd openpilot/system/manager
  if [ ! -f "$DIR/prebuilt" ]; then
    ./build.py
  fi
  ./manager.py

  # if broken, keep on screen error
  while true; do sleep 1; done
}

launch
