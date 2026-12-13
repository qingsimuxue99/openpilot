"""eGPU 铭牌第三行（功率 / 温度）的配色与告警分档。

大屏和小屏共用这一份阈值，避免两边各写一套导致数值漂移。

阈值依据（2026-12-13 重新标定；此前按「28W TDP」平台定的全套作废）：
  * 平台：AMD RDNA4 独显（Navi 44 / gfx1200）。
    判据：tinygrad 编译缓存出现 gfx1200 架构代号；ApuSTAPMLimit / SmartShift
    均为 0（STAPM 是 APU 专属限制）；dGPU_W_MAX 有真实值。
    早前按「Phoenix APU、28W TDP」标的 45W/52W 阈值对这张卡严重偏低。
  * 标定口径：**按用户指定，以 100W 为上限来分档**（不采用 SMU 报的
    dGPU_W_MAX=120W 作参考系）。原因是这块坞站的外部供电与散热并不保证
    能稳住 120W，把 100W 当顶更贴近实际可用上限，告警也会更早、更保险。
    功耗分档：80W（上限的 80%）转琥珀 = 已进入持续重载；
    95W（上限的 95%）转红 = 逼近上限、准备降频/限功。
  * 实测基线（Springbock 大模型 20Hz 推理，占用 33%、核心 727MHz）：
    AverageSocketPower = 32W，EDGE 51~54°C，HOTSPOT 54~57°C，VR 47~52°C。
    32W / 100W ≈ 32%，属正常轻载，绝不能被判成告警。
  * 温度取核心 EDGE，与 RDNA4 结温参考系一致：95°C 接近降频区转琥珀，
    105°C 逼近结温墙（约 110°C）转红。
"""

import pyray as rl

# 分档阈值：温度单位 °C（核心 EDGE），功率单位 W（整卡板级功耗）
TEMP_WARN_C = 95
TEMP_HOT_C = 105
POWER_WARN_W = 80
POWER_HOT_W = 95

# 正常档 = 用户指定的青蓝色
NORMAL_COLOR = rl.Color(64, 188, 255, 255)
NORMAL_GLOW = rl.Color(0, 130, 220, 135)
# 偏高档：琥珀色，明显区别于青蓝、又不至于像故障
WARN_COLOR = rl.Color(255, 170, 40, 255)
WARN_GLOW = rl.Color(190, 85, 0, 140)
# 过高档：红色
HOT_COLOR = rl.Color(255, 64, 64, 255)
HOT_GLOW = rl.Color(165, 0, 0, 155)


def egpu_stat_colors(temp_c, power_w):
  """按温度/功率返回 (主字颜色, 描边柔光颜色)，任一项进档就取更严重的那一档。

  温度或功率缺数据时传 None，自动跳过该项。
  """
  level = 0
  if temp_c is not None:
    if temp_c >= TEMP_HOT_C:
      level = 2
    elif temp_c >= TEMP_WARN_C:
      level = 1
  if power_w is not None and level < 2:
    if power_w >= POWER_HOT_W:
      level = 2
    elif power_w >= POWER_WARN_W:
      level = max(level, 1)

  if level >= 2:
    return HOT_COLOR, HOT_GLOW
  if level == 1:
    return WARN_COLOR, WARN_GLOW
  return NORMAL_COLOR, NORMAL_GLOW
