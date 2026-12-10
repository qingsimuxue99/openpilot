#!/usr/bin/env bash
# 自定义开机动画固化：第一屏 splash 分区 + 第二屏 /usr/comma
#
# 由 launch_chffrplus.sh 在每次开机时调用。设计原则：
#   1) 幂等：目标已与仓库资源一致时不写入任何字节（每次开机只做读取校验）
#   2) 自愈：AGNOS 升级会重写 /usr 与 splash 分区，校验发现不一致会自动补写
#   3) 无害：任何一步失败只记日志，绝不影响开机其余流程
#
# 目标：
#   第一屏  /dev/disk/by-partlabel/splash  <- splash_raw.bin
#           （DDPH 16 字节头 + RGB888 1080x2160 原始像素，由 bootloader 直接读）
#   第二屏  /usr/comma/bg.png               <- bg.png
#           /usr/comma/magic.py             <- magic.py（不缩放，按原图尺寸绘制）
#
# 手动用法：
#   bash apply_boot_animation.sh          # 按需校验并修复
#   bash apply_boot_animation.sh --force  # 强制重写全部目标

set -u

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
SPLASH_SRC="$DIR/splash_raw.bin"
BG_SRC="$DIR/bg.png"
MAGIC_SRC="$DIR/magic.py"

SPLASH_DEV="/dev/disk/by-partlabel/splash"
BG_DST="/usr/comma/bg.png"
MAGIC_DST="/usr/comma/magic.py"

STATE_DIR="/data/carrot_state"
LOG="$STATE_DIR/boot_anim.log"

# splash_raw.bin 的有效长度（含 DDPH 头与全部非零像素数据，分区尾部其余为 0）
SPLASH_BYTES=7014838

FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1

log() {
  mkdir -p "$STATE_DIR" 2>/dev/null
  printf '[%s] %s\n' "$(date '+%F %T')" "$*" >> "$LOG" 2>/dev/null
  if [ -f "$LOG" ] && [ "$(wc -l < "$LOG" 2>/dev/null || echo 0)" -gt 200 ]; then
    tail -100 "$LOG" > "$LOG.tmp" 2>/dev/null && mv "$LOG.tmp" "$LOG" 2>/dev/null
  fi
}

md5_of() { md5sum "$1" 2>/dev/null | cut -d' ' -f1; }

# ---------------- 前置检查 ----------------
for f in "$SPLASH_SRC" "$BG_SRC" "$MAGIC_SRC"; do
  if [ ! -f "$f" ]; then
    log "资源缺失：$f，跳过"
    exit 0
  fi
done

WANT_SPLASH="$(md5_of "$SPLASH_SRC")"
WANT_BG="$(md5_of "$BG_SRC")"
WANT_MAGIC="$(md5_of "$MAGIC_SRC")"
if [ -z "$WANT_SPLASH" ] || [ -z "$WANT_BG" ] || [ -z "$WANT_MAGIC" ]; then
  log "源文件校验和计算失败，跳过"
  exit 0
fi

# ---------------- 第二屏：/usr/comma ----------------
need_bg=0
need_magic=0
[ "$(md5_of "$BG_DST" 2>/dev/null)" = "$WANT_BG" ] || need_bg=1
[ "$(md5_of "$MAGIC_DST" 2>/dev/null)" = "$WANT_MAGIC" ] || need_magic=1
[ "$FORCE" -eq 1 ] && { need_bg=1; need_magic=1; }

if [ "$need_bg" -eq 0 ] && [ "$need_magic" -eq 0 ]; then
  log "第二屏已是最新（bg/magic 校验一致）"
else
  # rootfs 为只读，写入窗口内临时 remount rw，无论成败都恢复 ro
  if sudo -n mount -o remount,rw / 2>/dev/null; then
    rc=0
    if [ "$need_bg" -eq 1 ]; then
      if sudo -n cp "$BG_SRC" "$BG_DST.tmp" 2>/dev/null \
         && sudo -n mv -f "$BG_DST.tmp" "$BG_DST" 2>/dev/null \
         && sudo -n chmod 644 "$BG_DST" 2>/dev/null; then
        log "第二屏背景已更新：bg.png"
      else
        log "第二屏背景写入失败：bg.png"
        rc=1
      fi
    fi
    if [ "$need_magic" -eq 1 ]; then
      if sudo -n cp "$MAGIC_SRC" "$MAGIC_DST.tmp" 2>/dev/null \
         && sudo -n mv -f "$MAGIC_DST.tmp" "$MAGIC_DST" 2>/dev/null \
         && sudo -n chmod 755 "$MAGIC_DST" 2>/dev/null; then
        log "第二屏绘制脚本已更新：magic.py（下次开机生效）"
      else
        log "第二屏绘制脚本写入失败：magic.py"
        rc=1
      fi
    fi
    sudo -n mount -o remount,ro / 2>/dev/null || log "警告：remount ro 失败，根分区保持可写"
    if [ "$rc" -eq 0 ] && [ "$need_bg" -eq 1 ] \
       && [ "$(md5_of "$BG_DST" 2>/dev/null)" != "$WANT_BG" ]; then
      log "第二屏背景回读校验失败"
    fi
  else
    log "remount rw / 失败，跳过第二屏"
  fi
fi

# ---------------- 第一屏：splash 分区 ----------------
if [ ! -b "$SPLASH_DEV" ]; then
  log "无 splash 分区（非 AGNOS 设备？），跳过第一屏"
  exit 0
fi

got_splash="$(sudo -n head -c "$SPLASH_BYTES" "$SPLASH_DEV" 2>/dev/null | md5sum 2>/dev/null | cut -d' ' -f1)"
if [ "$FORCE" -eq 0 ] && [ "$got_splash" = "$WANT_SPLASH" ]; then
  log "第一屏已是最新（splash 校验一致）"
  exit 0
fi

if sudo -n dd if="$SPLASH_SRC" of="$SPLASH_DEV" bs=65536 conv=fsync,notrunc 2>/dev/null; then
  got_splash="$(sudo -n head -c "$SPLASH_BYTES" "$SPLASH_DEV" 2>/dev/null | md5sum 2>/dev/null | cut -d' ' -f1)"
  if [ "$got_splash" = "$WANT_SPLASH" ]; then
    log "第一屏已写入并校验通过（下次开机生效）"
  else
    log "第一屏校验失败：got=$got_splash want=$WANT_SPLASH"
  fi
else
  log "第一屏 dd 写入失败"
fi

exit 0
