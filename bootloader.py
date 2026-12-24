#!/usr/bin/env python3
"""bootloader.py - A/B 分支启动选择器（带只读开机体检）。

用法: bootloader.py [defbranch] [timeout]
退出码: 0=A  1=B  2=超时（进默认分支）
stdout 最后一行: SELECTED=a|b
"""
import ast
import fcntl
import os
import re
import struct
import subprocess
import sys
import time

import pyray as rl

EVDEV = "/dev/input/event2"
EV_KEY, EV_ABS = 1, 3
BTN_TOUCH = 330
ABS_MT_POSITION_X, ABS_MT_POSITION_Y = 53, 54
ABS_X, ABS_Y = 0, 1

LOG = "/data/bootloader.log"
CHECK_LOG = "/data/bootloader_check.log"
FONT_PATH = "/usr/share/fonts/NotoSansSC-Regular.otf"

TREES = {"a": "/data/openpilot", "b": "/data/openpilot_b"}
PARAMS = {"a": "/data/params/d", "b": "/data/params_b/d"}
MODELS = {"a": "/data/media/0/carrot/models", "b": "/data/media/0/models"}
BRANCH_NAME = {"a": "CP-egpu", "b": "3xl"}


def logline(msg):
    try:
        with open(LOG, "a") as f:
            f.write(msg + "\n")
    except Exception:
        pass


def run(cmd, timeout=6):
    try:
        return subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=timeout, text=True).strip()
    except Exception:
        return ""


def sig_of(path):
    with open(path, "rb") as f:
        f.seek(-128, 2)
        return f.read(128).hex()[:16]


def check_tree(br, deep=False):
    tree = TREES[br]
    r = {"name": BRANCH_NAME[br], "pass": 0, "warn": 0, "fail": 0, "lines": [], "info": {}}

    def add(level, msg):
        r[level] += 1
        tag = {"pass": "PASS", "warn": "WARN", "fail": "FAIL"}[level]
        r["lines"].append("[%s] %s %s" % (br.upper(), tag, msg))

    scripts = ["launch_env.sh", "launch_openpilot.sh", "launch_chffrplus.sh"]
    missing = [s for s in scripts if not os.path.isfile(os.path.join(tree, s))]
    if missing:
        add("fail", "启动脚本缺失: " + ",".join(missing))
    else:
        bad = []
        for s in scripts:
            rc = subprocess.run(["bash", "-n", os.path.join(tree, s)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5).returncode
            if rc != 0:
                bad.append(s)
        if bad:
            add("fail", "启动脚本语法错误: " + ",".join(bad))
        else:
            add("pass", "启动脚本完好 (bash -n 3/3)")

    env = os.path.join(tree, "launch_env.sh")
    if os.path.isfile(env):
        try:
            m = re.search(r'AGNOS_VERSION\s*=\s*"([^"]+)"', open(env, encoding="utf-8", errors="replace").read())
            if m:
                r["info"]["agnos"] = m.group(1)
        except Exception:
            pass

    pb = os.path.join(tree, "prebuilt")
    if os.path.isfile(pb):
        r["info"]["build"] = time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(pb)))
        add("pass", "预编译标志存在 (%s)" % r["info"]["build"])
    else:
        add("fail", "缺少 prebuilt，开机将触发现场编译（耗时不可控）")

    head = run(["git", "-C", tree, "rev-parse", "--short", "HEAD"])
    if head:
        r["info"]["head"] = head
        add("pass", "git HEAD %s" % head)
    else:
        add("fail", "git HEAD 读取失败 / 代码树损坏")

    fw = os.path.join(tree, "panda/board/obj/panda_h7.bin.signed")
    if os.path.isfile(fw) and os.path.getsize(fw) > 1024:
        try:
            sg = sig_of(fw)
            r["info"]["sig"] = sg
            add("pass", "panda 固件完整 (签名 %s)" % sg)
        except Exception as e:
            add("fail", "panda 固件读取失败: %s" % str(e)[:60])
    else:
        add("fail", "panda 固件缺失")

    params_so = "openpilot/common/params_pyx.so" if br == "a" else "openpilot/common/libparams_c.so"
    bins = ["openpilot/system/camerad/camerad", "openpilot/system/loggerd/loggerd", params_so]
    miss_b = [b for b in bins if not os.path.isfile(os.path.join(tree, b))]
    if miss_b:
        add("warn", "预编译二进制缺失: " + ",".join(os.path.basename(x) for x in miss_b))
    else:
        add("pass", "核心预编译二进制齐全 (3/3)")

    pd = PARAMS[br]
    if os.path.isdir(pd) and os.access(pd, os.W_OK):
        add("pass", "参数目录可写 %s" % pd)
    else:
        add("fail", "参数目录不可写 %s" % pd)

    md = MODELS[br]
    if os.path.isdir(md):
        pkls = [f for f in os.listdir(md) if f.endswith(".pkl")]
        r["info"]["models"] = len(pkls)
        if pkls:
            add("pass", "模型目录就绪 (%d 个模型文件)" % len(pkls))
        else:
            add("warn", "模型目录为空，首次启动将自动下载模型")
    else:
        add("fail", "模型目录不存在 %s" % md)

    if deep:
        t0 = time.monotonic()
        envp = dict(os.environ, PYTHONPATH="%s/pydeps:%s:%s" % (tree, tree, "/data/pythonpath"))
        rc = subprocess.run([sys.executable, "-c", "import zmq, openpilot.common.params"],
                            env=envp, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=30)
        if rc.returncode == 0:
            add("pass", "运行时导入成功 (zmq + params, %.1fs)" % (time.monotonic() - t0))
        else:
            add("fail", "运行时导入失败: " + rc.stderr.decode("utf-8", "replace").strip().splitlines()[-1][:80])
        t1 = time.monotonic()
        rc2 = subprocess.run([sys.executable, "-c",
                              "import sys; sys.path.insert(0,'%s'); sys.path.insert(0,'%s/panda'); "
                              "from panda import Panda; print(Panda.get_signature_from_firmware('%s'))"
                              % (tree, tree, fw)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=30)
        if rc2.returncode == 0:
            add("pass", "panda 库可加载并校验固件 (%.1fs)" % (time.monotonic() - t1))
        else:
            add("fail", "panda 库加载失败")
    return r


def check_env():
    lines = []
    env = {}

    def add(level, msg):
        lines.append("[ENV] %s %s" % ({"pass": "PASS", "warn": "WARN", "fail": "FAIL"}[level], msg))

    ver = run(["cat", "/VERSION"])
    env["version"] = ver or "未知"
    slot = run(["sudo", "-n", "abctl", "--boot_slot"]) or "未知"
    env["slot"] = slot
    add("pass", "系统版本 %s (活动槽 %s)" % (env["version"], slot))
    dev = ["/dev/input/event2", "/dev/spidev0.0", "/sys/class/gpio/gpio124", "/sys/class/gpio/gpio134",
           "/data/panda_sync.py", FONT_PATH]
    miss = [d for d in dev if not os.path.exists(d)]
    if miss:
        add("fail", "关键设备/文件缺失: " + ",".join(miss))
    else:
        add("pass", "触摸屏 / SPI panda / GPIO / 预刷脚本 / 中文字体全部就绪")
    try:
        ast.parse(open("/data/panda_sync.py", encoding="utf-8").read())
        add("pass", "panda_sync.py 语法正常")
    except Exception as e:
        add("fail", "panda_sync.py 语法错误: %s" % str(e)[:60])
    try:
        s = os.statvfs("/data")
        free_gb = s.f_bavail * s.f_frsize / 1073741824.0
        env["free"] = "%.1fG" % free_gb
        add("pass" if free_gb > 1 else "fail", "/data 可用空间 %.1fG" % free_gb)
    except Exception:
        pass
    return env, lines


def do_check(deep=False):
    t0 = time.monotonic()
    env, elines = check_env()
    res = {"a": check_tree("a", deep), "b": check_tree("b", deep), "env": env, "env_lines": elines,
           "deep": deep, "sec": time.monotonic() - t0}
    out = []
    out.append("=== 开机体检 %s mode=%s /VERSION=%s slot=%s 耗时 %.2fs ===" %
               (time.strftime("%Y-%m-%d %H:%M:%S"), "深度" if deep else "快速",
                env["version"], env["slot"], res["sec"]))
    out += elines
    for br in ("a", "b"):
        out += res[br]["lines"]
    out.append("=== 汇总: A %d异常/%d警告  B %d异常/%d警告 ===" %
               (res["a"]["fail"], res["a"]["warn"], res["b"]["fail"], res["b"]["warn"]))
    try:
        with open(CHECK_LOG, "w") as f:
            f.write("\n".join(out) + "\n")
    except Exception:
        pass
    logline("CHECK %s A=%dF/%dW B=%dF/%dW %.2fs" %
            ("deep" if deep else "fast", res["a"]["fail"], res["a"]["warn"],
             res["b"]["fail"], res["b"]["warn"], res["sec"]))
    return res, out


def load_ui_font():
    """按本文件实际用到的全部字符预载字形，避免中文 fallback 成问号。"""
    src = open(__file__, encoding="utf-8").read()
    chars = set(chr(c) for c in range(32, 127)) | set(src)
    chars = sorted(c for c in chars if c.isprintable() and ord(c) < 0x20000)
    try:
        arr = rl.ffi.new("int[]", [ord(c) for c in chars])
        ptr = rl.ffi.cast("int *", arr)
        f = rl.load_font_ex(FONT_PATH.encode(), 64, ptr, len(chars))
        if rl.is_font_valid(f):
            logline("FONT_EX_OK glyphs=%d" % len(chars))
            return f
    except Exception as e:
        logline("FONT_EX failed: %s" % str(e)[:120])
    f = rl.load_font(FONT_PATH)
    logline("FONT_FALLBACK valid=%s" % bool(rl.is_font_valid(f)))
    return f if rl.is_font_valid(f) else None


def rounded_lines(rec, roundness, segments, thick, color):
    try:
        rl.draw_rectangle_rounded_lines(rec, roundness, segments, thick, color)
    except Exception:
        try:
            rl.draw_rectangle_rounded_lines_ex(rec, roundness, segments, thick, color)
        except Exception:
            rl.draw_rectangle_lines(int(rec.x), int(rec.y), int(rec.width), int(rec.height), color)


def main():
    defbranch = sys.argv[1] if len(sys.argv) > 1 else "a"
    if defbranch not in ("a", "b"):
        defbranch = "a"
    timeout = int(sys.argv[2]) if len(sys.argv) > 2 else 10
    if timeout < 1:
        timeout = 10

    try:
        with open(LOG, "w") as f:
            f.write("=== boot %s def=%s timeout=%s ===\n" % (time.strftime("%H:%M:%S"), defbranch, timeout))
    except Exception:
        pass

    # 快速体检在开窗口前完成，不占用倒计时
    res, check_lines = do_check(False)
    hostname = run(["hostname"]) or "comma"

    try:
        rl.set_config_flags(rl.ConfigFlags.FLAG_VSYNC_HINT)
        rl.init_window(2160, 1080, "bootloader")
    except Exception as e:
        logline("init_window FAILED: %s" % e)
        print("SELECTED=%s" % defbranch, flush=True)
        return 2

    # 必须在 init_window 之后加载中文字形（GPU 未就绪会导致字体纹理失败）
    font = load_ui_font()
    has_font = font is not None

    def txt(s, x, y, size, color):
        if has_font:
            rl.draw_text_ex(font, s, rl.Vector2(x, y), float(size), 1.0, color)
        else:
            rl.draw_text(s, int(x), int(y), int(size), color)

    def mw(s, size):
        if has_font:
            return float(rl.measure_text_ex(font, s, float(size), 1.0).x)
        return float(rl.measure_text(s, int(size)))

    def center(s, cx, y, size, color):
        txt(s, cx - mw(s, size) / 2, y, size, color)

    def pill(s, x, y, size, bg, fg, pad=22):
        w = mw(s, size) + pad * 2
        h = size + 24
        rl.draw_rectangle_rounded(rl.Rectangle(x, y, w, h), 0.45, 8, bg)
        txt(s, x + pad, y + 10, size, fg)
        return w

    fd = -1
    try:
        fd = os.open(EVDEV, os.O_RDONLY | os.O_NONBLOCK)
        fcntl.fcntl(fd, fcntl.F_SETFL, os.O_NONBLOCK)
    except OSError as e:
        logline("open %s FAILED: %s" % (EVDEV, e))

    sw, sh = rl.get_screen_width(), rl.get_screen_height()
    C_BG = rl.Color(13, 20, 30, 255)
    C_BAR = rl.Color(20, 30, 44, 255)
    C_CARD = rl.Color(24, 36, 50, 255)
    C_CARD2 = rl.Color(28, 42, 58, 255)
    C_WHITE = rl.Color(238, 244, 250, 255)
    C_GRAY = rl.Color(160, 176, 194, 255)
    C_DIM = rl.Color(104, 120, 138, 255)
    C_GREEN = rl.Color(56, 216, 120, 255)
    C_GREEN_D = rl.Color(28, 120, 70, 255)
    C_ORANGE = rl.Color(255, 168, 60, 255)
    C_RED = rl.Color(255, 92, 92, 255)
    C_BLUE = rl.Color(86, 168, 255, 255)
    C_BORDER = rl.Color(52, 72, 96, 255)
    C_WARN_BG = rl.Color(42, 32, 20, 255)

    margin = 48
    gap = 150
    card_w = (sw - margin * 2 - gap) // 2
    card_x = {"a": margin, "b": margin + card_w + gap}
    card_y0, card_y1 = 192, 790
    btn_y0, btn_y1 = 818, 944
    log_btn = rl.Rectangle(sw - margin - 240, 976, 240, 72)
    deep_btn = rl.Rectangle(log_btn.x - 20 - 280, 976, 280, 72)

    fmt = struct.Struct("llHHi")
    EVSZ = fmt.size
    raw_x = raw_y = None
    touching = False
    start = time.monotonic()
    selection = -1
    show_detail = False

    logline("init_window OK screen=%dx%d font=%s" % (sw, sh, has_font))
    logline("layout A=[%d,%d] B=[%d,%d] card_y=[%d,%d]" %
            (card_x["a"], card_x["a"] + card_w, card_x["b"], card_x["b"] + card_w, card_y0, card_y1))

    while True:
        elapsed = time.monotonic() - start
        remain = max(0, timeout - int(elapsed))
        screen_x = screen_y = None
        if fd >= 0:
            try:
                while True:
                    data = os.read(fd, EVSZ)
                    if len(data) < EVSZ:
                        break
                    _, _, etype, ecode, evalue = fmt.unpack(data)
                    if etype == EV_ABS:
                        if ecode in (ABS_MT_POSITION_X, ABS_X):
                            raw_x = evalue
                        elif ecode in (ABS_MT_POSITION_Y, ABS_Y):
                            raw_y = evalue
                    elif etype == EV_KEY and ecode == BTN_TOUCH:
                        touching = (evalue == 1)
                        if touching and raw_x is not None and raw_y is not None:
                            logline("t=%.2f DOWN raw=(%d,%d) screen=(%d,%d)" %
                                    (elapsed, raw_x, raw_y, raw_y, raw_x))
            except (BlockingIOError, OSError):
                pass
            if touching and raw_x is not None and raw_y is not None:
                screen_x, screen_y = raw_y, raw_x

        rl.begin_drawing()
        rl.clear_background(C_BG)

        # 顶栏
        rl.draw_rectangle(0, 0, sw, 164, C_BAR)
        txt("openpilot", 56, 28, 76, C_GREEN)
        txt("双分支启动选择", 440, 40, 64, C_WHITE)
        txt("设备 %s   系统 %s   活动槽 %s" % (hostname, res["env"]["version"], res["env"]["slot"]),
            440, 114, 34, C_GRAY)
        center("%ds" % remain, sw - 130, 34, 92, C_GREEN if remain > 5 else C_ORANGE)
        txt("未触摸则进入默认分支 %s" % defbranch.upper(), sw - 470, 124, 28, C_DIM)

        # 左右卡片（大字、精简）
        for br in ("a", "b"):
            x0 = card_x[br]
            is_active = (defbranch == br)
            info = res[br]
            rl.draw_rectangle_rounded(rl.Rectangle(x0, card_y0, card_w, card_y1 - card_y0), 0.04, 8,
                                      C_CARD if is_active else C_CARD2)
            rounded_lines(rl.Rectangle(x0, card_y0, card_w, card_y1 - card_y0), 0.04, 8, 3,
                          C_GREEN if is_active else C_BORDER)

            txt("分支 %s" % br.upper(), x0 + 44, card_y0 + 32, 68, C_WHITE)
            pill(info["name"], x0 + 310, card_y0 + 46, 40, C_GREEN_D if is_active else C_BORDER,
                 C_WHITE, 20)
            pill("当前激活" if is_active else "待切换", x0 + card_w - 240, card_y0 + 48, 34,
                 C_GREEN if is_active else rl.Color(74, 90, 110, 255),
                 C_BG if is_active else C_WHITE, 18)

            rl.draw_line_ex(rl.Vector2(x0 + 44, card_y0 + 150),
                            rl.Vector2(x0 + card_w - 44, card_y0 + 150), 2, C_BORDER)

            ver_disp = info["info"].get("agnos", "未知")
            if br == "b":
                ver_disp = "%s 覆盖为 %s" % (ver_disp, res["env"]["version"])
            rows = [
                ("提交", info["info"].get("head", "读取失败")),
                ("编译", info["info"].get("build", "未编译")),
                ("版本", ver_disp),
                ("系统槽", "system_a 共用"),
            ]
            y = card_y0 + 184
            for k, v in rows:
                txt(k, x0 + 48, y, 36, C_GRAY)
                txt(v, x0 + 200, y, 40, C_RED if "失败" in v else C_WHITE)
                y += 76

            bcnt, wcnt = info["fail"], info["warn"]
            if bcnt:
                badge, bc = "%d 项异常" % bcnt, C_RED
            elif wcnt:
                badge, bc = "%d 项警告" % wcnt, C_ORANGE
            else:
                badge, bc = "体检通过", C_GREEN
            pill(badge, x0 + 44, card_y1 - 92, 40, bc, C_BG, 22)
            txt("开机检测: %d 通过" % info["pass"], x0 + 340, card_y1 - 84, 34, C_GRAY)

        # 中间手绘双箭头（避免符号缺字）
        mx = card_x["a"] + card_w + gap // 2
        rl.draw_line_ex(rl.Vector2(mx - 30, 470), rl.Vector2(mx + 30, 470), 5, C_GREEN)
        rl.draw_line_ex(rl.Vector2(mx + 30, 470), rl.Vector2(mx + 12, 452), 5, C_GREEN)
        rl.draw_line_ex(rl.Vector2(mx + 30, 470), rl.Vector2(mx + 12, 488), 5, C_GREEN)
        rl.draw_line_ex(rl.Vector2(mx + 30, 510), rl.Vector2(mx - 30, 510), 5, C_GREEN)
        rl.draw_line_ex(rl.Vector2(mx - 30, 510), rl.Vector2(mx - 12, 492), 5, C_GREEN)
        rl.draw_line_ex(rl.Vector2(mx - 30, 510), rl.Vector2(mx - 12, 528), 5, C_GREEN)

        # 底部启动按钮
        for br in ("a", "b"):
            x0 = card_x[br]
            bad = res[br]["fail"] > 0
            rl.draw_rectangle_rounded(rl.Rectangle(x0, btn_y0, card_w, btn_y1 - btn_y0), 0.14, 8,
                                      rl.Color(18, 28, 40, 255) if bad else rl.Color(20, 56, 42, 255))
            rounded_lines(rl.Rectangle(x0, btn_y0, card_w, btn_y1 - btn_y0), 0.14, 8, 3,
                          C_DIM if bad else C_GREEN)
            label = "启动分支 %s  %s" % (br.upper(), res[br]["name"])
            if bad:
                label += "  体检异常"
            center(label, x0 + card_w // 2, btn_y0 + 34, 52, C_DIM if bad else C_GREEN)

        # 警告条（左侧，右侧留给按钮，互不遮挡）
        warn_rect = rl.Rectangle(margin, 960, deep_btn.x - 20 - margin, 104)
        rl.draw_rectangle_rounded(warn_rect, 0.06, 8, C_WARN_BG)
        rounded_lines(warn_rect, 0.06, 8, 2, C_ORANGE)
        if show_detail:
            for i, line in enumerate(check_lines[-3:]):
                txt(line[:95], margin + 20, 968 + i * 30, 26, C_GRAY)
        else:
            txt("共用 AGNOS %s, 切换需重刷 panda 约 40 秒" % res["env"]["version"],
                margin + 20, 974, 34, C_ORANGE)
            txt("体检 %.2f 秒, 详见 /data/bootloader_check.log" % res["sec"],
                margin + 20, 1018, 28, C_GRAY)

        rl.draw_rectangle_rounded(deep_btn, 0.25, 8, rl.Color(28, 48, 70, 255))
        rounded_lines(deep_btn, 0.25, 8, 2, C_BLUE)
        center("深度检测", deep_btn.x + deep_btn.width / 2, deep_btn.y + 14, 36, C_WHITE)
        rl.draw_rectangle_rounded(log_btn, 0.25, 8, rl.Color(28, 48, 70, 255))
        rounded_lines(log_btn, 0.25, 8, 2, C_BORDER)
        center("收起" if show_detail else "日志", log_btn.x + log_btn.width / 2, log_btn.y + 16, 34, C_WHITE)
        rl.end_drawing()

        if screen_x is not None and screen_y is not None:
            if deep_btn.x <= screen_x <= deep_btn.x + deep_btn.width and deep_btn.y <= screen_y <= deep_btn.y + deep_btn.height:
                logline("DEEP_CHECK start")
                res, check_lines = do_check(True)
                start = time.monotonic()
                logline("DEEP_CHECK done")
                continue
            if log_btn.x <= screen_x <= log_btn.x + log_btn.width and log_btn.y <= screen_y <= log_btn.y + log_btn.height:
                show_detail = not show_detail
                continue
            hit = "a" if screen_x < sw // 2 else "b"
            if res[hit]["fail"] > 0:
                logline("MATCH %s BLOCKED_BY_CHECK" % hit.upper())
                continue
            selection = 0 if hit == "a" else 1
            logline("MATCH %s screen=(%d,%d)" % (hit.upper(), screen_x, screen_y))
            break

        if remain <= 0:
            selection = 2
            logline("TIMEOUT")
            break
        time.sleep(0.002)

    if fd >= 0:
        try:
            os.close(fd)
        except OSError:
            pass
    rl.close_window()

    if selection == 0:
        final, code = "a", 0
    elif selection == 1:
        final, code = "b", 1
    else:
        final, code = defbranch, 2
    logline("RESULT SELECTED=%s code=%s" % (final, code))
    print("SELECTED=%s" % final, flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
