# C3 / C3XL 双分支启动器（含界面构成）复刻说明

本目录是从实机 `comma-f7b917ac`（C3XL，AGNOS `19.8-carrot-bt1`）提取的**全部启动器相关代码与配置**，可直接分享给朋友复刻。

## 一、文件清单

| 文件 | 作用 |
|---|---|
| `bootloader.py` | 核心：开机体检 + 全中文大字选择界面 + 触摸/倒计时 + `SELECTED=a\|b` 输出（514 行） |
| `continue.sh` | 设备原有开机守护脚本（已增量插入 A/B 分支选择、参数隔离、panda 预刷钩子，743 行） |
| `continue.sh.bak-ab` | 插入 A/B 之前的原始 `continue.sh`，供对照 |
| `补丁1_continue.sh.diff` | 上面两者的精确改动差异（**复刻时按此打补丁**） |
| `panda_sync.py` | 启动前按当前分支预刷内置 panda 固件，把切分支等待从约 5 分钟压到 30~40 秒 |
| `launch_openpilot.sh` / `.bak-ab` | B 树启动脚本（改后 / 改前）；`补丁2_...diff` 为 4 行参数路径改动 |
| `pandad.py` / `.bak-ab` | B 树 panda 守护进程（改后 / 改前）；`补丁3_...diff` 为 2 个兜底参数 |
| `.boot_branch` | 记住上次启动分支的文件（内容 `b`），倒计时结束自动进入该分支 |
| `bootloader.log` | 启动器运行日志样本（点击坐标、倒计时、体检耗时、结果） |
| `bootloader_check.log` | 开机体检报告样本（A/B 各 8 项 + ENV 4 项） |
| `panda_sync.log` | panda 预刷/跳过/签名校验日志样本 |

## 二、运行前提与设备适配

- Python：`/usr/local/venv/bin/python`，需已安装 `pyray`（raylib Python 绑定）。
- 字体：`/usr/share/fonts/NotoSansSC-Regular.otf`（8.4MB，系统自带思源黑体）。
- 触摸屏：`/dev/input/event2`（C3XL 为 Samsung Touchscreen）；**触摸坐标 X/Y 互换**：`screen_x = raw_y, screen_y = raw_x`（见 `bootloader.py:369`）。朋友的设备若不是这块屏，需按实测调整 `EVDEV` 与坐标映射。
- GPIO：`124 = STM_RST_N`、`134 = STM_BOOT0`，`comma` 用户需在 `gpio` 组可直接写（panda 预刷用）。
- 分支目录约定（可在 `bootloader.py:29-32` 改）：
  - A：`/data/openpilot`、参数 `/data/params/d`、模型 `/data/media/0/carrot/models`
  - B：`/data/openpilot_b`、参数 `/data/params_b/d`、模型 `/data/media/0/models`
- 两棵分支树**必须是独立真实目录**（不可软链），各自带 `launch_env.sh` / `launch_openpilot.sh` / `launch_chffrplus.sh` / `prebuilt` / `panda/board/obj/panda_h7.bin.signed`。

## 三、接入方式（增量插入，不改原逻辑）

1. 备份原 `/data/continue.sh`。
   > 本仓库文件为实机最终版，倒计时已设为 10 秒。
2. 按 `补丁1_continue.sh.diff` 在 `cd /data/openpilot || ...` 之后插入 `AB_SWITCH` 段：读 `/data/.boot_branch` → 调 `/data/bootloader.py "$AB_DEFAULT" 10` → 解析 stdout 的 `SELECTED=` → 写回 `/data/.boot_branch` → 设置 `BOOT_BRANCH`、`PARAMS_ROOT`、`TREE`、`PARAMS_DIR`。
   - **只在脚本顶部执行一次**，守护循环不重复弹窗。
   - 倒计时 10 秒内不触摸，`selection=2`，自动回默认分支（即上次选择）。
3. 把 `continue.sh` 里所有硬编码 `/data/params/d/` 改为 `${PARAMS_DIR}/`（补丁中已列出 8 处，主要是重启/关机请求检测与清理）。
4. 在主循环启动 `./launch_openpilot.sh` 之前插入两行：`cd "$TREE"` 与 `timeout 100 /usr/local/venv/bin/python /data/panda_sync.py "$TREE"`。
5. 部署 `bootloader.py` 与 `panda_sync.py` 到 `/data/` 并 `chmod +x`。
6. B 树打 `补丁2`（4 行 `${PARAMS_ROOT:-/data/params}/d/`，否则 B 启动会把参数写进 A 的目录）与 `补丁3`（`MAX_NORMAL_RESETS_BEFORE_RECOVERY = 1`、`PANDA_BOOT_WINDOW_S = 8`，避免切分支时等 5 分钟 nopanda）。
7. `bash -n /data/continue.sh`、`python -m py_compile /data/bootloader.py /data/panda_sync.py` 校验，整机 `sudo reboot` 生效（**改 UI 的 .py 后 kill 进程无效，必须整机重启**）。

## 四、界面构成（2160 × 1080，pyray 纯代码绘制）

`bootloader.py` 的 `main()` 从 250 行起，全部为自绘，不依赖任何图片资源：

1. **中文字体加载**（`load_ui_font()`，221-237 行）：扫描本源码文件全部字符，用 `rl.load_font_ex(FONT_PATH, 64, ptr, len(chars))` 按字符集预载 299 个字形，避免 raylib 默认 95 ASCII 导致中文显示成问号。**必须在 `init_window` 之后加载**（GPU 未就绪会导致字体纹理失败）。
2. **顶栏**（0~164px，深蓝灰 `C_BAR`）：左侧绿色 `openpilot` + 白色「双分支启动选择」+ 灰色「设备 / 系统版本 / 活动槽」；右侧大号倒计时秒数（`>5s` 绿、`≤5s` 橙）与「未触摸则进入默认分支 X」。
3. **左右双卡片**（y=192~790，左右边距 48、中间间隔 150，各宽 `(2160-96-150)/2 = 957`）：
   - 卡片标题「分支 A / 分支 B」+ 分支名胶囊（`CP-egpu` / `3xl`）+「当前激活 / 待切换」胶囊；
   - 分隔线以下 4 行信息：提交（git HEAD）、编译（prebuilt 日期）、版本（AGNOS，B 显示覆盖为当前系统版本）、系统槽（`system_a 共用`）；
   - 底部体检徽章：「体检通过」（绿）/「N 项警告」（橙）/「N 项异常」（红）+「开机检测: N 通过」。
   - 异常分支的启动按钮置灰且点击被拦截，防止进坏分支。
4. **中间手绘双箭头**（428-435 行）：用 6 条 `draw_line_ex` 画左右箭头，规避箭头符号缺字。
5. **底部启动按钮**（y=818~944）：「启动分支 A / B + 分支名」，体检异常追加「体检异常」。
6. **底部警告条 + 两个小按钮**（y=960~1048）：默认显示「共用 AGNOS 版本，切换需重刷 panda 约 40 秒」与「体检 X 秒，详见 /data/bootloader_check.log」；点「日志」切换显示体检报告最后 3 行；点「深度检测」跑深度体检（约 5.4 秒，多测运行时导入与 panda 库加载）并重置倒计时。
7. **配色**：深底 `#0D141E`、栏 `#141E2C`、卡片 `#182432`/`#1C2A3A`、主绿 `#38D878`、橙 `#FFA83C`、红 `#FF5C5C`、蓝 `#56A8FF`、边线 `#344860`、警告底 `#2A2014`。

## 五、开机体检（快速约 0.28s / 深度约 5.4s）

结果写到 `/data/bootloader_check.log`，界面只显示汇总与徽章，不阻塞倒计时：
- **ENV**：`/VERSION` 与 `abctl --boot_slot`、触摸屏/SPI panda/GPIO/预刷脚本/中文字体存在性、`panda_sync.py` 语法、`/data` 可用空间。
- **每棵分支树**：3 个启动脚本存在且 `bash -n` 通过、`prebuilt` 存在、git HEAD 可读、panda 固件完整（取文件尾 128 字节签名前 16 位）、camerad/loggerd/params 库 3 个核心二进制齐全、参数目录可写、模型目录 `.pkl` 数量。
- **深度模式追加**：`zmq + openpilot.common.params` 导入、`panda` 库加载并校验固件签名。

## 六、panda 预刷流程（`panda_sync.py`）

两棵分支的 panda 固件签名与 SPI 握手协议不同，共用一颗 panda 芯片，所以每次启动前按当前 `$TREE` 对齐：
1. 已有 USB DFU 设备 → 先 `recover()` 回 bootstub；
2. 用本树 `panda` 库枚举；8 秒枚举不到 → GPIO 124/134 拉 BOOT0 + 复位脉冲进 ST ROM bootloader → DFU 恢复 → 补一次复位脉冲；
3. 读当前签名与本树 `panda/board/obj/panda_h7.bin.signed` 期望签名对比：一致则 1~2 秒跳过；不一致则刷写并重连验证签名；
4. 任何异常只记 `/data/panda_sync.log` 并 `exit 0`，不阻塞 openpilot 启动（pandad 仍会兜底）。

## 七、重要提醒

- **A/B 两套 `DisableUpdates` 恒为 `1`**：B 树自带的 `updated` 服务会自动下载 AGNOS 刷到非活动槽并替换 B 树代码，会破坏「共用 `system_a`」前提并覆盖接口补丁。
- 今后任何 git 拉取、分支切换、系统刷写或代码更新，**必须先由用户明确指出更新哪个分支**，绝不自行拉取；更完 B 必须重打 `补丁2` 与 `补丁3`。
- 本套代码为实机增量插入方案，**不含** `continue_b.sh` / `slot_branch_switch.sh`（那是大佬双脚本方案的产物，本实现不需要）。
