"""eGPU 铭牌第三行（功率 / 温度）的配色与告警分档。

大屏和小屏共用这一份阈值，避免两边各写一套导致数值漂移。

阈值依据（这块卡的实际硬件情况，不是拍脑袋）：
  * 平台：AMD Phoenix 系 APU（SMU metrics HWIP = 14.0.2），核心 Tjmax = 100°C，
    默认 TDP 28W，cTDP 最高档一般到 45~54W。
  * 实测基线：跑 openpilot 模型时恒为 TEMP_LIQUID0 = 37°C、AvgApuSocketPower = 34W。
    也就是说 34W / 37°C 是「正常工作态」，不是高负载，告警线必须明显高于它。
  * 温度用的是冷板（TEMP_LIQUID0），不是核心结温 —— 冷板普遍比核心低 15~25°C。
    冷板 60°C 大致对应核心 80~85°C，已经踩到降频区，所以定 60°C 为过热线；
    定到 85°C 那种核心告警温度就永远触发不了了。
  * 功率 34W 已在默认 TDP 之上（正常 boost）。50W 说明明显超出常态负载，
    60W 说明持续跑在 cTDP 上限，属于需要提醒的状态。
"""

import pyray as rl

# 分档阈值：温度单位 °C（冷板），功率单位 W（整包封装）
TEMP_WARN_C = 50
TEMP_HOT_C = 60
POWER_WARN_W = 50
POWER_HOT_W = 60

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
