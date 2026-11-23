"""eGPU 铭牌第三行（功率 / 温度）的配色与告警分档。

大屏和小屏共用这一份阈值，避免两边各写一套导致数值漂移。

阈值依据（2026-11-23 用**真实活数据**重新标定；旧版按 34W/37°C 定的全套作废）：
  * 平台：AMD Phoenix 系 APU（SMU metrics HWIP = 14.0.2），核心 Tjmax = 100°C，
    默认 TDP 28W，cTDP 最高档一般到 45~54W。
  * 实测基线（跑 openpilot 大模型、坞站风扇约 1600RPM 时）：
    TEMP_EDGE / TEMP_HOTSPOT / TEMP_MEM ≈ 51~59°C，AverageSocketPower ≈ 33~40W。
    这才是「正常工作态」，属于青蓝档，绝不能被判成告警。
  * 温度取的是核心 EDGE（die 边缘），与 Tjmax 100°C 同一参考系。
    75°C 说明已经明显升温（正常巡航很少到），88°C 接近降频区，定为过热线。
  * 功率常态 33~40W（默认 TDP 之上小幅 boost）。45W 说明持续大负载、
    52W 已贴近 cTDP 上限，定为过热线。
"""

import pyray as rl

# 分档阈值：温度单位 °C（核心 EDGE），功率单位 W（整包封装）
TEMP_WARN_C = 75
TEMP_HOT_C = 88
POWER_WARN_W = 45
POWER_HOT_W = 52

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
