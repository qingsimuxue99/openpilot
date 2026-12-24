#!/usr/bin/env bash

# ============================================================================
# /data/continue.sh  —— 设备开机启动入口（由 /usr/comma/comma.sh exec 调用）
#
# 【守护说明】原始版本用 `exec ./launch_openpilot.sh`，一旦 launch 中途退出，
# 因为 comma.sh 已经 exec 掉了自己，tmux session 直接结束，
# 而 systemd 侧 comma.service 是 Type=oneshot + RemainAfterExit=true，
# 认为服务已成功运行过，永远不会再拉起 —— 屏幕就永久停在逗号 logo。
#
# 本版本改为守护循环：launch 无论以何种方式退出（含被信号杀死），
# 都会被记录原因并自动重新拉起，设备不再可能"卡在逗号"。
# ============================================================================

BOOTLOG=/data/carrot_backup/boot_native.log       # 启动输出（持久化，供诊断）
GUARDLOG=/data/carrot_state/launch_guard.log       # 守护事件日志

mkdir -p /data/carrot_state 2>/dev/null

# ===========================================================================
# 软件 RTC —— 必须跑在此脚本最前面，早于日志轮转、取证、launch 的任何动作
#
# 背景：本机 qpnp_rtc 拒绝 RTC_SET_TIME（所有年份都返回 EINVAL，sysfs 也没有
# 可写的时间节点），断电后 RTC 冻结在 1970 附近，内核启动时把系统时钟直接设成
# 1970-01-01。系统里本来就有软件兜底（drive_stats.restore_clock_ts），但它跑在
# manager 之后的 drive_stats 进程里，等它执行时开机头一分多钟的日志、文件 mtime、
# git 操作早就带着 1970 时间戳写完了。
#
# 这里把同一套思路提前到开机第一秒：读"最后已知良好时间"快照，若系统时间明显
# 落后就立刻恢复。误差等于关机时长，NTP 稍后同步会精确化。
# ===========================================================================
CLOCK_SNAP=/data/carrot_state/last_known_time   # 本脚本自己维护的快照
CLOCK_FALLBACK=/data/drive_stats/clock.ts        # drive_stats 每 30s 更新的快照
CLOCK_SANE=1700000000                            # 2023-11-14，早于此时刻一律不可信
CLOCK_MAX=2051222400                             # 2035-01-01，晚于此时刻视为脏数据

# 从文件读一个可信 epoch（秒）。只接受 [CLOCK_SANE, CLOCK_MAX] 区间内的整数。
read_sane_epoch() {
  local f="$1" v
  [ -f "$f" ] || return 1
  # 只保留数字和小数点，防止读到 JSON/半截内容
  v="$(tr -cd '0-9.' < "$f" 2>/dev/null | cut -c1-16)"
  v="${v%%.*}"
  case "$v" in ''|*[!0-9]*) return 1 ;; esac
  [ "${#v}" -ge 10 ] || return 1
  [ "$v" -ge "$CLOCK_SANE" ] 2>/dev/null || return 1
  [ "$v" -le "$CLOCK_MAX" ] 2>/dev/null || return 1
  printf '%s' "$v"
}

restore_wall_clock() {
  local saved=0 f val now
  for f in "$CLOCK_SNAP" "$CLOCK_FALLBACK"; do
    val="$(read_sane_epoch "$f" 2>/dev/null)" || continue
    [ -n "$val" ] || continue
    [ "$val" -gt "$saved" ] && saved="$val"
  done

  if [ "$saved" -eq 0 ]; then
    echo "[clock] 没有可用时间快照，保持现状（NTP 会校时）"
    return 0
  fi

  now="$(date +%s)"
  if [ "$saved" -le $((now + 1)) ]; then
    echo "[clock] 系统时间 $(date '+%F %T') 不落后于快照，无需恢复"
    return 0
  fi

  echo "[clock] ⚠️ 系统时间是 $(date '+%F %T')（RTC 未设），落后快照 ${saved}，恢复中"
  if sudo -n date -s "@$saved" >/dev/null 2>&1; then
    echo "[clock] ✅ 已恢复为 $(date '+%F %T')（误差=关机时长，NTP 稍后精确化）"
  else
    echo "[clock] ⚠️ 恢复失败（sudo -n date 不可用），继续启动"
  fi
}

# 只写可信时间：绝不让 1970 覆盖掉好快照（这是整条链的命门）
save_wall_clock() {
  local now
  now="$(date +%s)"
  [ "${#now}" -ge 10 ] || return 0
  [ "$now" -ge "$CLOCK_SANE" ] 2>/dev/null || return 0
  [ "$now" -le "$CLOCK_MAX" ] 2>/dev/null || return 0
  printf '%s\n' "$now" > "$CLOCK_SNAP.tmp" 2>/dev/null && \
    mv -f "$CLOCK_SNAP.tmp" "$CLOCK_SNAP" 2>/dev/null
}

restore_wall_clock
save_wall_clock

# ---------------------------------------------------------------------------
# 电源请求基线 —— 必须放在 restore_wall_clock / save_wall_clock 之后
#
# 第一版把 GUARD_BOOT_EPOCH 写在脚本最开头，结果 mtime 过滤形同失效：
# 本机 RTC 冻在 1970，开机第一秒 date +%s 只有几十，任何 param 的 mtime
# 都"比它新"（2026-12-10 13:33 实测：残留 DoReboot 又触发一次重启）。
# ---------------------------------------------------------------------------
GUARD_BOOT_EPOCH=$(date +%s)

# 开机即清上一轮残留的电源请求。
#
# manager.py 只读取 DoReboot/DoShutdown 后调用 HARDWARE.reboot()，不会删除
# 文件；所以一次重启之后 param 仍然存在，下次开机 manager 读到就再重启一次
# —— 这是"开机重复重启"的另一半来源（2026-12-10 实测，日志见 launch_guard.log）。
#
# 此刻 UI 尚未启动，用户不可能正在点按钮，因此这次清理是安全的。
# 正在使用中点的重启会带全新的 mtime，由 power_watch_loop 正常接住。
for _pf in DoReboot DoShutdown; do
  _pv="/data/params/d/$_pf"
  [ -f "$_pv" ] || continue
  _pb="$(od -An -tu1 -N1 "$_pv" 2>/dev/null | tr -d ' \n')"
  case "$_pb" in
    1|49)
      rm -f "$_pv" 2>/dev/null || sudo -n rm -f "$_pv" 2>/dev/null || true
      echo "[guard] 已清理上一轮残留的 ${_pf}（该次重启已完成，避免二次重启）"
      ;;
  esac
done
unset _pf _pv _pb

cd /data/openpilot || { echo "[guard] 致命：/data/openpilot 不存在，无法启动"; exit 1; }
# ===== AB_SWITCH: 开机分支选择（只在脚本顶部执行一次，守护循环不重复弹窗）=====
AB_DEFAULT="a"
[ -f /data/.boot_branch ] && AB_DEFAULT="$(tr -d '[:space:]' < /data/.boot_branch 2>/dev/null)"
case "$AB_DEFAULT" in a|b) ;; *) AB_DEFAULT="a" ;; esac
AB_SELECTED=""
if [ -x /data/bootloader.py ]; then
  AB_OUT="$(timeout 45 /usr/local/venv/bin/python /data/bootloader.py "$AB_DEFAULT" 10 2>/dev/null || true)"
  AB_SELECTED="$(printf '%s\n' "$AB_OUT" | sed -n 's/^SELECTED=//p' | tail -1 | tr -d '[:space:]')"
fi
case "$AB_SELECTED" in a|b) ;; *) AB_SELECTED="$AB_DEFAULT" ;; esac
echo -n "$AB_SELECTED" > /data/.boot_branch 2>/dev/null || true
if [ "$AB_SELECTED" = "b" ] && [ -f /data/openpilot_b/launch_openpilot.sh ]; then
  export BOOT_BRANCH=b
  export PARAMS_ROOT=/data/params_b
  export AGNOS_VERSION="$(cat /VERSION 2>/dev/null || echo 19.8-carrot-bt1)"
  TREE=/data/openpilot_b
else
  export BOOT_BRANCH=a
  unset PARAMS_ROOT
  TREE=/data/openpilot
fi
PARAMS_DIR="${PARAMS_ROOT:-/data/params}/d"
mkdir -p "$PARAMS_DIR" 2>/dev/null || true
cd "$TREE" || { echo "[guard] 致命：分支目录 $TREE 不存在，无法启动"; exit 1; }
echo "[ab] branch=$AB_SELECTED tree=$TREE params=$PARAMS_DIR agnos=${AGNOS_VERSION:-(默认)}"
# ===== AB_SWITCH END =====


# ---------------------------------------------------------------------------
# 日志轮转：单文件超过约 2MB 时保留最后 4000 行，避免无限增长
# ---------------------------------------------------------------------------
rotate() {
  local f="$1" max="$2" keep="$3"
  [ -f "$f" ] || return 0
  # 体积超限 → 只保留尾部
  if [ "$(stat -c %s "$f" 2>/dev/null || echo 0)" -gt "$max" ]; then
    tail -n "$keep" "$f" > "$f.tmp" 2>/dev/null && mv -f "$f.tmp" "$f" 2>/dev/null
  fi
  # 清除 NUL 空洞：launch 的输出偶发会写出一整行 \0（被截断/预分配导致），
  # 会让 grep 把日志当二进制文件而静默跳过，影响后续排查。
  if [ -s "$f" ] && grep -qa -P '\x00' "$f" 2>/dev/null; then
    if tr -d '\000' < "$f" > "$f.tmp" 2>/dev/null && [ -s "$f.tmp" ]; then
      mv -f "$f.tmp" "$f" 2>/dev/null
      echo "[guard] 已清除 $f 中的 NUL 空洞"
    else
      rm -f "$f.tmp" 2>/dev/null
    fi
  fi
}

# ---------------------------------------------------------------------------
# WiFi 自愈守护（保持原逻辑，只跑一份）
# ---------------------------------------------------------------------------
if [ -x /data/wlan_selfheal.sh ]; then
  (nohup /data/wlan_selfheal.sh >/dev/null 2>&1 </dev/null &)
fi

# ---------------------------------------------------------------------------
# Venus 硬件编码器自愈看门狗（msm_vidc 挂死后自动重启 encoderd）
# ---------------------------------------------------------------------------
if [ -x /data/venus_selfheal.sh ]; then
  (nohup /data/venus_selfheal.sh >/dev/null 2>&1 </dev/null &)
fi

# ---------------------------------------------------------------------------
# eGPU 温度/功率采集（诊断用，一次性）
#   只有存在 /data/egpu_diag/ENABLE 才启动；采集结束会自动写 DONE 并删掉
#   ENABLE，所以只会生效一次。彻底移除：删掉本节 + rm -rf /data/egpu_diag
# ---------------------------------------------------------------------------
if [ -f /data/egpu_diag/ENABLE ] && [ -x /data/egpu_diag/run.sh ]; then
  (nohup /data/egpu_diag/run.sh --oneshot --max-seconds 7200 --idle-grace 1800 >/dev/null 2>&1 </dev/null &)
fi

# ---------------------------------------------------------------------------
# 开机取证快照：记录冷启动瞬间的关键状态（仅诊断用，不改任何东西）
# ---------------------------------------------------------------------------
rotate "$BOOTLOG" 2000000 4000
{
  echo ""
  echo "==================== BOOT $(date '+%F %T') ===================="
  echo "[uptime]        $(uptime 2>&1)"
  echo "[VERSION]       $(cat /VERSION 2>&1)"
  echo "[RTC]           $(date 2>&1)"
  echo "[kernel]        $(uname -r 2>&1)"
  echo "--- 关键目录权限（big_model_catalog 要写 /data/media/0/carrot/models）---"
  for d in /data /data/media /data/media/0 /data/media/0/carrot /data/media/0/carrot/models; do
    if [ -e "$d" ]; then
      echo "  $d : $(stat -c '%U:%G %A' "$d" 2>&1)  writable=$([ -w "$d" ] && echo YES || echo NO)"
    else
      echo "  $d : 不存在"
    fi
  done
  echo "--- params 关键项 ---"
  for p in DoReboot DoShutdown DoUninstall; do
    echo "  $p = $(cat "${PARAMS_DIR}/$p" 2>/dev/null || echo '(无)')"
  done
  echo "--- 编译标记 ---"
  ls -la /data/carrot_build.* 2>&1
  echo "  prebuilt: $([ -f /data/openpilot/prebuilt ] && echo 存在 || echo 缺失)"
  for b in openpilot/system/loggerd/loggerd openpilot/system/loggerd/encoderd openpilot/system/camerad/camerad; do
    echo "  $b: $([ -x "/data/openpilot/$b" ] && echo 存在 || echo 缺失)"
  done
  echo "--- 关键命令复现：launch 里唯一能主动 exit 的那一行 ---"
  (
    source /etc/profile 2>/dev/null
    export PYTHONPATH=/data/openpilot/pydeps:/data/openpilot:/data/pythonpath
    cd /data/openpilot || exit 1
    out="$(timeout 25 flock /tmp/big_model_selection.lock python3 -m openpilot.common.big_model_catalog 2>&1)"
    rc=$?
    echo "$out" | sed 's/^/    /'
    echo "    退出码: $rc"
    if [ "$rc" -eq 0 ]; then
      echo "    => 正常，launch 不会在这里 exit 1"
    else
      echo "    => ❌ 异常！这会让 launch 立刻 exit 1，屏幕永久停在逗号"
      [ "$rc" -eq 124 ] && echo "    => 是超时（flock 等锁无响应）"
      echo "    --- 失败原因详诊 ---"
      python3 -c "
import os
from openpilot.common.big_model_catalog import storage
s = storage()
print('    storage =', s)
print('    exists  =', s.exists())
print('    writable=', os.access(str(s), os.W_OK) if s.exists() else 'N/A')
try:
    s.mkdir(parents=True, exist_ok=True)
    print('    mkdir   = OK')
except Exception as e:
    print('    mkdir   = FAIL:', type(e).__name__, e)
" 2>&1
      echo "    锁文件持有者: $(sudo -n fuser /tmp/big_model_selection.lock 2>&1 | tr -d '\n')"
    fi
  )
  echo "==================== LAUNCH START ===================="
} >> "$BOOTLOG" 2>&1

# ---------------------------------------------------------------------------
# 清理上一次 launch 遗留的子进程
# launch 被 SIGKILL 时，它 fork 的 manager/ui/carrot_server 会变成孤儿继续跑，
# 直接重启会撞 params 锁和 7000 端口，所以先清干净再起。
# 用精确进程名匹配，且排除自身与守护自身进程树。
# ---------------------------------------------------------------------------
cleanup_stale() {
  local pat pids
  for pat in \
      "python3 ./manager.py" \
      "openpilot.selfdrive.ui.ui" \
      "openpilot.selfdrive.carrot.carrot_server" \
      "openpilot/common/startup_recovery" \
      "openpilot/selfdrive/carrot/recovery/server.py" \
      "openpilot/selfdrive/pandad" \
      "openpilot.selfdrive.modeld" \
      "openpilot.selfdrive.controls"; do
    pids="$(pgrep -f "$pat" 2>/dev/null | grep -v "^$$\$" | head -40)"
    if [ -n "$pids" ]; then
      echo "[guard] 清理残留 ($pat): $(echo "$pids" | tr '\n' ' ')"
      echo "[guard] 清理残留 ($pat): $(echo "$pids" | tr '\n' ' ')" >> "$GUARDLOG"
      echo "$pids" | xargs -r kill -9 2>/dev/null
    fi
  done
  sleep 2
}

# ---------------------------------------------------------------------------
# 递归杀进程树（launch 与守护同在一个进程组，不能用 kill -PGID，
# 否则会把守护自己一起杀掉）
# ---------------------------------------------------------------------------
kill_tree() {
  local root="$1" sig="${2:-9}" k kids
  kids="$(ps -eo pid,ppid --no-headers 2>/dev/null | awk -v p="$root" '$2==p {print $1}')"
  for k in $kids; do kill_tree "$k" "$sig"; done
  kill -"$sig" "$root" 2>/dev/null
}

# ---------------------------------------------------------------------------
# 心跳检测辅助
# ---------------------------------------------------------------------------
# 注意：c3 上单次 pgrep -f 要 ~230ms（要遍历 /proc 读每个进程的 cmdline），
# 每轮跑 5 次就白吃 1.1 秒，还会拖慢刚启动的系统。
# 所以改成每轮只读一次进程表快照，用 shell 内建匹配。
PROC_SNAPSHOT=""

refresh_proc_snapshot() {
  PROC_SNAPSHOT="$(ps -eo args= 2>/dev/null)"
}

snapshot_has() {
  case "$PROC_SNAPSHOT" in
    *"$1"*) return 0 ;;
    *) return 1 ;;
  esac
}

# 是否有 manager 在跑（launch 的主要目的）
manager_alive() {
  [ -n "$PROC_SNAPSHOT" ] || refresh_proc_snapshot
  snapshot_has "python3 ./manager.py"
}

# 是否在编译。编译可能长达 6~20 分钟，期间绝不能被判定为 hang。
# 判据：build.py（cwd=openpilot/system/manager）、scons、交叉编译器
building() {
  [ -n "$PROC_SNAPSHOT" ] || refresh_proc_snapshot
  snapshot_has "python3 ./build.py" && return 0
  snapshot_has "bin/scons" && return 0
  snapshot_has "arm-none-eabi-" && return 0
  return 1
}

# manager 是否还有心跳（swaglog 最新文件在最近 N 秒内被写过）
manager_heartbeat_age() {
  local latest age
  latest="$(ls -t /data/log/swaglog.* 2>/dev/null | head -1)"
  [ -n "$latest" ] || { echo 99999; return; }
  age=$(( $(date +%s) - $(stat -c %Y "$latest" 2>/dev/null || echo 0) ))
  echo "$age"
}

# ---------------------------------------------------------------------------
# 守护主循环 —— 永不退出
# ---------------------------------------------------------------------------
attempt=0
fast_fail=0
STALL_TIMEOUT=${CARROT_STALL_TIMEOUT:-180}   # 非编译状态下，等 manager 的最长时间
HEARTBEAT_WARN=${CARROT_HEARTBEAT_WARN:-600} # manager 活着但日志停更多久后告警（不杀）

# ---------------------------------------------------------------------------
# 电源请求看门狗（DoReboot / DoShutdown）
#
# manager 收到 DoReboot 后会走 manager_cleanup()，逐个 stop(block=True) 全部进程。
# 实测 carrot 的 bluetooth.daemon / cweb_push 停得极慢，整个清理能卡 80 秒以上；
# 这段窗口里 camerad 已被停掉却没有重启，屏幕会冒出「摄像头故障」一类告警，
# 用户体感就是「点了重启没反应」。
#
# 兜底逻辑：电源请求存在超过 POWER_GRACE 秒还没重启，就绕过 manager 直接执行。
# params 全部实时落盘，学习值不会因此丢失。
#
# 只处理 DoReboot / DoShutdown。DoUninstall 的清理流程不能简化，交回 manager。
# ---------------------------------------------------------------------------
POWER_REQ_SINCE=""
POWER_REQ_NAME=""
POWER_GRACE=${CARROT_POWER_GRACE:-8}

power_request_pending() {
  local f b mt
  for f in DoReboot DoShutdown; do
    [ -f "${PARAMS_DIR}/$f" ] || continue
    # 只认本次守护启动之后写入的请求。上次残留的 param 若不加这层过滤，
    # 每个开机轮次都会再重启一次（实测 13:22 连环 4 次）。
    mt=$(stat -c %Y "${PARAMS_DIR}/$f" 2>/dev/null || echo 0)
    [ "$mt" -ge "${GUARD_BOOT_EPOCH:-0}" ] 2>/dev/null || continue
    # 取第一个字节的十进制值判断，两种存储格式都吃：
    #   本机实测 Params 写 ASCII '1'（十进制 49）
    #   早期/二进制写入路径可能写 \x01（十进制 1）
    b="$(od -An -tu1 -N1 "${PARAMS_DIR}/$f" 2>/dev/null | tr -d ' \n')"
    case "$b" in
      1|49) printf '%s' "$f"; return 0 ;;
    esac
  done
  return 1
}

# 断电前先清掉电源请求标记。
# manager.py 只读取 DoReboot/DoShutdown 触发 HARDWARE.reboot()，不会删除文件，
# 残留的 param 会让下次开机又触发一轮重启 —— 这就是连环重启的死循环来源。
clear_power_params() {
  rm -f "${PARAMS_DIR}/DoReboot" "${PARAMS_DIR}/DoShutdown" 2>/dev/null || \
    sudo -n rm -f "${PARAMS_DIR}/DoReboot" "${PARAMS_DIR}/DoShutdown" 2>/dev/null || true
}

do_power_action() {
  local name="$1"
  echo "[guard] ⚠️ 强制执行 ${name}（绕过卡住的 manager 清理）"
  {
    echo "[guard] $(date '+%F %T') 强制执行 ${name}"
    echo "  原因      : 电源请求等待超过 ${POWER_GRACE}s，manager 清理未见完成"
    echo "  学习值    : 已在 ${PARAMS_DIR}/ 实时落盘，不受影响"
  } >> "$GUARDLOG" 2>&1
  clear_power_params
  sync
  case "$name" in
    DoShutdown) sudo -n poweroff ;;
    *)          sudo -n reboot ;;
  esac
}

check_power_request() {
  local name waited
  if ! name="$(power_request_pending)"; then
    POWER_REQ_SINCE=""
    POWER_REQ_NAME=""
    return 0
  fi
  if [ -z "$POWER_REQ_SINCE" ]; then
    POWER_REQ_SINCE="$(date +%s)"
    POWER_REQ_NAME="$name"
    echo "[guard] 检测到 ${name} 请求，等待 manager 自行处理（宽限 ${POWER_GRACE}s）"
    echo "[guard] $(date '+%F %T') 检测到 ${name}，宽限 ${POWER_GRACE}s" >> "$GUARDLOG" 2>&1
    return 0
  fi
  waited=$(( $(date +%s) - POWER_REQ_SINCE ))
  [ "$waited" -lt "$POWER_GRACE" ] && return 0
  do_power_action "${POWER_REQ_NAME:-$name}"
}

# ---------------------------------------------------------------------------
# 立即断电监听（独立子进程，0.3s 轮询，不受心跳轮询间隔影响）
#
# 2026-12-10 实测 launch_guard.log：原「检测到 → 强制执行」稳定 20 秒
# （POWER_GRACE 宽限期），主循环 poll 退到 10s 时还会叠加，极端一次 65 秒。
# 用户体感就是「点了关机/重启，屏幕停在那张画面上二十秒」。
#
# 这里改成独立进程 0.3 秒盯 param，命中立刻 sync 后断电。
# 只响应本次开机之后写入的请求（比对 mtime），避免上次残留的 param
# 在开机瞬间又触发一次重启、形成死循环。
#
# 代价（必须知道）：绕过 manager 清理，最后几秒尚未落盘的录像段会丢；
# params 全部实时落盘，学习值 / 校准值 / 参数不受影响。
# ---------------------------------------------------------------------------
# 单调时钟（不受 NTP/时钟回拨影响），用于计算等待时长
mono_now() { cut -d' ' -f1 /proc/uptime | cut -d'.' -f1; }

power_action() {
  local name="$1" why="$2"
  echo "[guard] $(date '+%F %T') 执行 ${name}（${why}）" >> "$GUARDLOG" 2>&1
  # 先清请求标记：断电/重启若不生效，下一轮不会再触发同一个请求
  clear_power_params
  sync
  case "$name" in
    DoShutdown) sudo -n poweroff ;;
    *)          sudo -n reboot ;;
  esac
}

# manager 树的现存子进程数；manager 已不在则输出 -1
# 注意：manager 是两层（外层 13538 只 fork 出内层 14866，真正管进程的是内层），
# 所以要把所有 manager.py 进程的 --ppid 一起算，只取 head -1 会恒等于 1。
# pgrep 模式带 [m] 方括号，避免匹配到调用它的 shell 自身（自匹配坑）。
manager_kids() {
  local mp
  mp=$(pgrep -f 'python3 .*[m]anager\.py' 2>/dev/null | tr '\n' ',' | sed 's/,$//')
  [ -n "$mp" ] || { echo "-1"; return; }
  ps -o pid= --ppid "$mp" 2>/dev/null | wc -l
}

# 自适应等待：给 manager 清理的机会，但卡住/超限就立刻断电
handle_power_request() {
  local name="$1"
  local t0 now kids prev stall=0 gone=0 seen=0
  t0=$(mono_now)
  prev=-2
  echo "[guard] $(date '+%F %T') [${name}] 检测到电源请求，开始自适应等待（硬上限 ${POWER_GRACE}s）" >> "$GUARDLOG" 2>&1
  while true; do
    now=$(mono_now)
    if [ "$((now - t0))" -ge "$POWER_GRACE" ]; then
      power_action "$name" "已达硬上限 ${POWER_GRACE}s"
      return
    fi
    kids=$(manager_kids)
    if [ "$kids" = "-1" ]; then
      # 连续 2 次（约 1s）都看不到 manager 才认定真退出，防 pgrep 瞬时抖动
      gone=$((gone + 1))
      echo "[guard] [${name}] +$((now - t0))s 未见 manager（连续 ${gone} 次，曾见=${seen}）" >> "$GUARDLOG" 2>&1
      # 关键：必须"曾经见过 manager"才算它自己走完了清理。
      # 开机早期 manager 尚未拉起时若按"已退出"处理，会 1 秒就断电，
      # 永远抢在 manager 消化 param 之前 —— 这正是连环重启的推手。
      if [ "$seen" -eq 1 ] && [ "$gone" -ge 2 ]; then
        sleep 1
        power_action "$name" "manager 已退出（连续确认），幂等兜底"
        return
      fi
      # 从未见过 manager 且持续 2 秒仍无踪影：按无清理进度处理，别无限等
      if [ "$seen" -eq 0 ] && [ "$gone" -ge 4 ]; then
        power_action "$name" "manager 始终未出现，无清理可等，立即断电"
        return
      fi
      sleep 0.5
      continue
    fi
    seen=1
    gone=0
    if [ "$kids" -lt "$prev" ]; then
      stall=0
    else
      stall=$((stall + 1))
    fi
    prev=$kids
    echo "[guard] [${name}] +$((now - t0))s 剩 ${kids} 个子进程（停滞 ${stall}）" >> "$GUARDLOG" 2>&1
    if [ "$stall" -ge 6 ]; then
      power_action "$name" "清理停滞 3 秒（卡在信号超时），立即断电"
      return
    fi
    sleep 0.5
  done
}

power_watch_loop() {
  local f b mt
  # 过滤基准统一用 GUARD_BOOT_EPOCH，与 power_request_pending 保持一致
  while true; do
    for f in DoReboot DoShutdown; do
      [ -f "${PARAMS_DIR}/$f" ] || continue
      mt=$(stat -c %Y "${PARAMS_DIR}/$f" 2>/dev/null || echo 0)
      [ "$mt" -ge "${GUARD_BOOT_EPOCH:-0}" ] 2>/dev/null || continue
      b="$(od -An -tu1 -N1 "${PARAMS_DIR}/$f" 2>/dev/null | tr -d ' \n')"
      case "$b" in
        1|49)
          handle_power_request "$f"
          sleep 5
          ;;
      esac
    done
    sleep 0.3
  done
}

power_watch_loop &

while true; do
  attempt=$((attempt + 1))
  t_start=$(date +%s)
  now_human="$(date '+%F %T')"
  # 每轮刷新时间快照，保证下次冷启动恢复得尽量准
  save_wall_clock

  # 心跳输出到 tmux，保证画面里能看出守护在活动
  echo ""
  echo "========== [guard] LAUNCH #$attempt  开始 $now_human =========="
  rotate "$GUARDLOG" 1000000 2000
  {
    echo ""
    echo "========== [guard] LAUNCH #$attempt  开始 $now_human =========="
    echo "  磁盘 /data: $(df -h /data 2>/dev/null | awk 'NR==2{print $4" 可用 ("$5" 已用)"}')"
    echo "  内存可用: $(free -m 2>/dev/null | awk 'NR==2{print $7"M"}')"
    echo "  心跳阈值: 非编译状态 ${STALL_TIMEOUT}s 内须见 manager"
  } >> "$GUARDLOG" 2>&1

  # 非首次启动时清理残留
  if [ "$attempt" -gt 1 ]; then
    cleanup_stale
  fi

  # ===== 后台启动 launch，进入心跳轮询 =====
  # 必须后台跑：前台阻塞时无法检测 hang。
  # stdin 接 /dev/null：后台任务读终端会收到 SIGTTIN 被挂起。
  t_launch_ms=$(date +%s%N)
  cd "$TREE" || exit 1
  # AB_SWITCH: 启动前按本分支预刷 panda 固件（失败只记日志，不阻塞）
  timeout 100 /usr/local/venv/bin/python /data/panda_sync.py "$TREE" >/dev/null 2>&1 || true
  ./launch_openpilot.sh >> "$BOOTLOG" 2>&1 < /dev/null &
  launch_pid=$!

  stall_since=$t_start        # 「开始等 manager」的时刻
  beat_warned=0
  stall_killed=0
  manager_ready=0
  ready_after=-1
  # 前 90 秒每秒轮询（精确测量启动耗时 + 更早发现就绪），
  # 之后放慢到 10 秒，避免长期占 CPU。
  poll=1

  while kill -0 "$launch_pid" 2>/dev/null; do
    sleep "$poll"
    now=$(date +%s)

    # 已等很久或 manager 已就绪 → 放慢轮询；前 20 秒用 0.5s 精细采样
    if [ "$manager_ready" = "1" ] || [ "$((now - t_start))" -ge 90 ]; then
      poll=10
    elif [ "$((now - t_start))" -ge 20 ]; then
      poll=1
    else
      poll=0.5
    fi
    # 有电源请求时提高检查频率，尽快兜底
    [ -n "$POWER_REQ_SINCE" ] && poll=1

    # 本轮只读一次进程表快照，供 building/manager_alive 共用
    refresh_proc_snapshot
    # 每轮刷一次时间快照（最慢 10 秒一次，比 drive_stats 的 30 秒更勤）
    save_wall_clock
    # 电源请求看门狗：manager 清理卡住时兜底重启
    check_power_request

    # launch 已退出，立刻结束轮询
    kill -0 "$launch_pid" 2>/dev/null || break

    if building; then
      # 编译中：重置计时，绝不判 hang
      stall_since=$now
      continue
    fi

    if manager_alive; then
      # manager 已起：启动阶段成功，后续只做轻量健康告警
      if [ "$manager_ready" = "0" ]; then
        manager_ready=1
        ready_after_ms=$(( ($(date +%s%N) - t_launch_ms) / 1000000 ))
        ready_after=$(( ready_after_ms / 1000 ))
        msg="[guard] ✅ manager 已就绪，启动耗时 ${ready_after_ms}ms（第 #$attempt 轮）"
        echo "$msg"
        {
          echo "$msg"
          echo "  精确耗时  : ${ready_after_ms}ms"
          echo "  本轮 launch: ${launch_pid}"
        } >> "$GUARDLOG" 2>&1
      fi
      stall_since=$now
      age=$(manager_heartbeat_age)
      if [ "$age" -gt "$HEARTBEAT_WARN" ] && [ "$beat_warned" = "0" ]; then
        beat_warned=1
        msg="[guard] ⚠️ manager 存活但日志已 ${age}s 未更新，可能卡死（仅告警，不介入）"
        echo "$msg"
        {
          echo "$msg"
          echo "  时间      : $(date '+%F %T')"
          echo "  manager   : $(pgrep -f 'python3 \./manager\.py' 2>/dev/null | tr '\n' ' ')"
          echo "  UI 进程   : $(pgrep -f 'selfdrive\.ui\.ui' 2>/dev/null | tr '\n' ' ')"
          echo "  负载      : $(cat /proc/loadavg 2>/dev/null)"
          echo "  内存可用  : $(free -m 2>/dev/null | awk 'NR==2{print $7"M"}')"
          echo "  磁盘 /data: $(df -h /data 2>/dev/null | awk 'NR==2{print $4}')"
        } >> "$GUARDLOG" 2>&1
      fi
      continue
    fi

    # launch 活着、不在编译、manager 也没起 —— 检查是否超出宽限
    idle=$((now - stall_since))

    # 启动时间线采样：launch 的输出全部写进 BOOTLOG。
    # 记录「已用毫秒 + BOOTLOG 行数 + launch 的 wchan + 最后一行」，
    # 行数长时间不涨、wchan 一直不变的那几秒就是卡住的位置。
    if [ "$manager_ready" = "0" ]; then
      cur_lines=$(wc -l < "$BOOTLOG" 2>/dev/null || echo 0)
      echo "  +$(( ($(date +%s%N) - t_launch_ms) / 1000000 ))ms  行数=$cur_lines  wchan=$(cat "/proc/$launch_pid/wchan" 2>/dev/null)  $(tail -n 1 "$BOOTLOG" 2>/dev/null | tr -d '\000' | strings | cut -c1-90)" >> "$GUARDLOG" 2>&1
    fi

    if [ "$idle" -ge "$STALL_TIMEOUT" ]; then
      stall_killed=1
      msg="[guard] ❌ 心跳超时：launch 存活 ${idle}s 仍未启动 manager（未在编译）→ 判定挂住，强制重启"
      echo "$msg"
      {
        echo "---------- [guard] 心跳超时，强制重启 ----------"
        echo "  轮次      : #$attempt"
        echo "  已等待    : ${idle}s（阈值 ${STALL_TIMEOUT}s）"
        echo "  launch PID: $launch_pid"
        echo "  编译状态  : 否"
        echo "  manager   : 无"
        echo "  launch 栈 :"
        # 记录卡在哪，为后续定位真因留证据
        cat "/proc/$launch_pid/wchan" 2>/dev/null | sed 's/^/    wchan: /'
        ps -o pid,ppid,stat,etime,wchan:20,args -p "$launch_pid" 2>/dev/null | sed 's/^/    /'
        echo "  子孙进程  :"
        ps -eo pid,ppid,stat,args --no-headers 2>/dev/null | awk -v p="$launch_pid" '$2==p' | sed 's/^/    /'
        echo "  最近日志  :"
        tail -n 12 "$BOOTLOG" 2>/dev/null | tr -d '\000' | strings | sed 's/^/    /'
      } >> "$GUARDLOG" 2>&1

      # 杀 launch 及其整棵进程树
      kill_tree "$launch_pid" 9
      sleep 2
      break
    fi
  done

  wait "$launch_pid" 2>/dev/null
  rc=$?

  # launch 已退出：电源请求若还挂着，说明 manager 清理完却没重启成功
  # （或新 manager 会把 DoReboot 当 CLEAR_ON_MANAGER_START 清掉，请求就此丢失），
  # 这里再兜底一次。
  if power_request_pending > /dev/null 2>&1; then
    POWER_REQ_SINCE=""
    check_power_request
  fi

  t_end=$(date +%s)
  dur=$((t_end - t_start))

  # 退出码 → 信号名
  if [ "$stall_killed" = "1" ]; then
    signame="心跳超时被守护强杀"
  else
    case "$rc" in
      0)   signame="正常退出（本不应发生）" ;;
      129) signame="SIGHUP(1) 终端挂断" ;;
      130) signame="SIGINT(2) 中断" ;;
      137) signame="SIGKILL(9) 被强杀" ;;
      143) signame="SIGTERM(15) 被要求退出" ;;
      *)   signame="非信号退出码 $rc" ;;
    esac
  fi

  {
    echo "---------- [guard] launch 退出 ----------"
    echo "  轮次      : #$attempt"
    echo "  退出码    : $rc  ($signame)"
    echo "  运行时长  : ${dur}s"
    echo "  结束时间  : $(date '+%F %T')"
    echo "  残留进程  : $(pgrep -fc openpilot 2>/dev/null || echo 0) 个含 openpilot 的进程"
  } >> "$GUARDLOG" 2>&1

  echo "[guard] launch 退出 rc=$rc ($signame)，运行 ${dur}s，准备重新拉起"

  # 心跳超时属于确定的故障，退避短一些；其余按运行时长判断
  if [ "$stall_killed" = "1" ] || [ "$dur" -lt 60 ]; then
    fast_fail=$((fast_fail + 1))
  else
    fast_fail=0
  fi

  if [ "$fast_fail" -ge 1 ]; then
    delay=$((fast_fail * 20))
    if [ "$delay" -gt 180 ]; then delay=180; fi
  else
    delay=5
  fi

  echo "[guard] 连续异常 ${fast_fail} 次 → 等待 ${delay}s 后重试"
  echo "[guard] 等待 ${delay}s 后重试" >> "$GUARDLOG" 2>&1
  sleep "$delay"
done
