#!/usr/bin/env python3
"""carrot 的 TBT 转向码 -> (maneuverType, maneuverModifier) 映射表。

单独成模块是为了让 phone_navi 这类进程能用它而不必导入
``carrot.amapnavi``（那个包的 ``__init__`` 会拉起 opendbc / OpenCV 等重依赖）。

码值来自 App 的高德 iconType 换算（见 AmapNavi 的 ``convertTbtType``）：
12 左转、13 右转、7 左前/左岔路、6 右前/右岔路、51 直行通知、
14 掉头、131-142 环岛、101-118 右侧出口、16 急左、19 急右、201 到达。
"""

TURN_TYPE_TEXT = {
  12: ("turn", "left"), 16: ("turn", "sharp left"),
  13: ("turn", "right"), 19: ("turn", "sharp right"),
  102: ("off ramp", "slight left"), 105: ("off ramp", "slight left"),
  112: ("off ramp", "slight left"), 115: ("off ramp", "slight left"),
  101: ("off ramp", "slight right"), 104: ("off ramp", "slight right"),
  111: ("off ramp", "slight right"), 114: ("off ramp", "slight right"),
  7: ("fork", "left"), 44: ("fork", "left"), 17: ("fork", "left"),
  75: ("fork", "left"), 76: ("fork", "left"), 118: ("fork", "left"),
  6: ("fork", "right"), 43: ("fork", "right"), 73: ("fork", "right"),
  74: ("fork", "right"), 123: ("fork", "right"), 124: ("fork", "right"),
  117: ("fork", "right"),
  131: ("rotary", "slight right"), 132: ("rotary", "slight right"),
  133: ("rotary", "right"), 134: ("rotary", "sharp right"), 135: ("rotary", "sharp right"),
  136: ("rotary", "sharp left"), 137: ("rotary", "sharp left"), 138: ("rotary", "sharp left"),
  139: ("rotary", "left"), 140: ("rotary", "slight left"), 141: ("rotary", "slight left"),
  142: ("rotary", "straight"),
  14: ("turn", "uturn"), 201: ("arrive", "straight"),
}
