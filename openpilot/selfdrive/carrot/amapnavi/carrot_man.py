#!/usr/bin/env python3
"""AmapNavi 外挂 App 的 carrot_man 桥接（从 carrot-wip 移植）。

carrot 的 carrot_man.py 是两千行的大杂烩，除了通讯还管 SDI 减速、TBT 显示、
路线点下载、GPS 融合……本分支不需要那些控车逻辑，只保留通讯本身：

  * bind UDP 7706，接收 App 下发的导航 JSON（SDI / 道路限速 / TBT / 位置）
  * 解析成结构化状态，发布 carrotMan cereal 供其它进程消费
  * 每 1 秒（已知对端时 5Hz）向 7705 广播自身状态，让 App 发现车机

字段语义与 carrot 的 CarrotServ.update() 保持一致，包括几个容易踩的坑：
限速值的两种编码、120→115 的修正、6 次去抖；TBT 转向码到 xTurnInfo 的映射；
区间测速（block）时用 blockDist 覆盖 dist。

与 carrot 的差异（有意为之）：
  * 不做控制策略裁剪 —— carrot 会根据 AutoNaviSpeedCtrlMode 把 xSpdLimit 乘安全
    系数、或者干脆清零；这里输出 App 给的原始值，策略留给消费方决定。
  * 不写 IsOnroad 参数（本分支由 amapnavi 维护），只读取。
"""

import json
import socket
import threading
import time

# TBT 转向码 -> (maneuverType, maneuverModifier)。表本体放在轻量模块里，
# 因为 phone_navi 也要用它推 TBT 方向，而那里不能导入本包
# （``amapnavi/__init__`` 会拉起 opendbc / OpenCV）。
from openpilot.selfdrive.carrot.turn_types import TURN_TYPE_TEXT

# cereal / Params 在 CarrotManBridge 里延迟导入：NaviState 是纯解析逻辑，
# 单独 import 本模块时不需要 capnp 环境（方便跑单元测试）。

MAN_PORT = 7706              # App -> 车机：本模块 bind 这个口
APP_PORT = 7705              # 车机 -> App：广播/单播的目标口
BROADCAST_INTERVAL = 1.0     # 还没见过 App 时，每秒广播一次
REMOTE_INTERVAL = 0.2        # 已知 App 地址后，5Hz 单播
STALE_TIMEOUT = 3.0          # 超过这个时间没收到数据就认为导航已断开
STAT_FILE = "/tmp/carrot_man_stat.json"   # 收发统计，现场排查用
LIMIT_MAX_KPH = 130          # 限速上限：超过 130 只给 130
# V2 SDI（phone_navi 转发）的新鲜度与类型白名单，与 _update_sdi 的派生规则一致
V2_SDI_STALE_S = 2.5
V2_SDI_TYPES = (0, 1, 2, 3, 4, 7, 8, 75, 76)

# TBT 转向码 -> xTurnInfo
# 1 左转 2 右转 3 左变道 4 右变道 5 环岛 6 TG 7 到达/掉头
TURN_TYPE_MAP = {
  12: 1, 16: 1,                       # 左转 / 急左
  13: 2, 19: 2,                       # 右转 / 急右
  102: 3, 105: 3, 112: 3, 115: 3,     # 左侧出口
  7: 3, 44: 3, 17: 3, 75: 3, 76: 3, 118: 3,   # 左侧岔路
  101: 4, 104: 4, 111: 4, 114: 4,     # 右侧出口
  6: 4, 43: 4, 73: 4, 74: 4, 123: 4, 124: 4, 117: 4,   # 右侧岔路
  131: 5, 132: 5, 133: 5, 134: 5, 135: 5,   # 环岛
  136: 5, 137: 5, 138: 5, 139: 5, 140: 5, 141: 5, 142: 5,
  14: 7,                              # 掉头
  201: 8,                             # 到达
  51: 0, 52: 0, 53: 0, 54: 0, 55: 0,  # 通知类
  153: 6, 154: 6, 249: 6,             # TG
}

# 与 carrot 的 turn_type_mapping 对应，供将来做 UI 提示时使用（见 TURN_TYPE_TEXT 导入）


def _i(value, default=0):
  try:
    return default if value is None else int(value)
  except (TypeError, ValueError):
    return default


def _f(value, default=0.0):
  try:
    return default if value is None else float(value)
  except (TypeError, ValueError):
    return default


def _s(value, default=""):
  return default if value is None else str(value)


class NaviState:
  """App 下发的导航状态（纯数据，无 socket、无 cereal，方便单测）。"""

  def __init__(self):
    # 元信息
    self.valid = False
    self.last_rx = 0.0
    self.raw = {}
    self.carrotIndex = 0
    self.carrotCmd = ""
    self.carrotArg = ""
    self.carrotCmdIndex = 0

    # 目的地
    self.goalPosX = 0.0
    self.goalPosY = 0.0
    self.szGoalName = ""

    # 道路限速（km/h）
    self.nRoadLimitSpeed = 30
    self._road_limit_last = 30
    self._road_limit_counter = 0

    # SDI（测速/区间测速）
    self.nSdiType = -1
    self.nSdiSpeedLimit = 0
    self.nSdiSection = -1
    self.nSdiDist = 0
    self.nSdiBlockType = -1
    self.nSdiBlockSpeed = 0
    self.nSdiBlockDist = 0
    self.nSdiPlusType = -1
    self.nSdiPlusSpeedLimit = 0
    self.nSdiPlusDist = 0
    self.nSdiPlusBlockType = -1
    self.nSdiPlusBlockSpeed = 0
    self.nSdiPlusBlockDist = 0
    self.roadcate = 0

    # 转向（TBT）
    self.nTBTDist = 0
    self.nTBTTurnType = -1
    self.szTBTMainText = ""
    self.szNearDirName = ""
    self.szFarDirName = ""
    self.nTBTNextRoadWidth = 0
    self.nTBTDistNext = 0
    self.nTBTTurnTypeNext = -1
    self.szTBTMainTextNext = ""

    # 沿途位置
    self.nGoPosDist = 0
    self.nGoPosTime = 0
    self.szPosRoadName = ""
    self.vpPosPointLat = 0.0
    self.vpPosPointLon = 0.0
    self.nPosAngle = 0.0
    self.nPosSpeed = 0.0

    # 手机 GPS
    self.phone_latitude = 0.0
    self.phone_longitude = 0.0
    self.phone_heading = 0.0
    self.phone_accuracy = 0.0

    # 派生值（对齐 carrot 的 CarrotServ）
    self.xSpdType = -1
    self.xSpdLimit = 0
    self.xSpdDist = 0
    self.xTurnInfo = -1
    self.xTurnInfoNext = -1
    self.xDistToTurn = 0
    self.xDistToTurnNext = 0

  # ------------------------------------------------------------------ 解析
  def update(self, data: dict | None, now: float | None = None):
    """吃一帧 App 下发的 JSON。返回是否有字段被更新。"""
    if not isinstance(data, dict):
      return False
    now = time.monotonic() if now is None else now
    self.raw = data
    self.last_rx = now
    self.valid = True

    if "carrotIndex" in data:
      self.carrotIndex = _i(data.get("carrotIndex"), self.carrotIndex + 1)

    if "carrotCmd" in data:
      self.carrotCmdIndex = self.carrotIndex
      self.carrotCmd = _s(data.get("carrotCmd"))
      self.carrotArg = _s(data.get("carrotArg"))

    if "goalPosX" in data and "goalPosY" in data:
      self.goalPosX = _f(data.get("goalPosX"), self.goalPosX)
      self.goalPosY = _f(data.get("goalPosY"), self.goalPosY)
      self.szGoalName = _s(data.get("szGoalName"), self.szGoalName)

    # 道路限速 + SDI 是同一帧带来的，carrot 也这么处理
    if "nRoadLimitSpeed" in data:
      self._update_road_limit(_i(data.get("nRoadLimitSpeed"), 20))
      self._update_sdi(data)
      self._update_tbt(data)

    # 手机 GPS 可以单独来
    if "latitude" in data:
      self.phone_latitude = _f(data.get("latitude"))
      self.phone_longitude = _f(data.get("longitude"))
      self.phone_heading = _f(data.get("heading"))
      self.phone_accuracy = _f(data.get("accuracy"))

    return True

  def _update_road_limit(self, value):
    """限速归一：
    * >200 表示 (v-20)/10（App 的线编码，保留）
    * <=0 记 30（carrot 的默认值，保留）
    * 不做下修：carrot 把 120 修正成 115 是给限速控制留的安全余量，
      这里按实际值输出（120 就是 120），SP 有自己的 SpeedLimitOffset 设置
    * 上限 130：超过 130 只给 130
    """
    if value > 0:
      if value > 200:
        value = (value - 20) / 10
      if value > LIMIT_MAX_KPH:
        value = LIMIT_MAX_KPH
    else:
      value = 30

    # 连续 6 帧不同才采纳，避免导航频繁小幅跳变（carrot: counter > 5）
    if self._road_limit_last != value:
      self._road_limit_counter += 1
      if self._road_limit_counter > 5:
        self._road_limit_last = value
        self.nRoadLimitSpeed = value
    else:
      self._road_limit_counter = 0

  def _update_sdi(self, data):
    self.nSdiType = _i(data.get("nSdiType"), -1)
    self.nSdiSpeedLimit = _i(data.get("nSdiSpeedLimit"), 0)
    self.nSdiSection = _i(data.get("nSdiSection"), -1)
    self.nSdiDist = _i(data.get("nSdiDist"), -1)
    self.nSdiBlockType = _i(data.get("nSdiBlockType"), -1)
    self.nSdiBlockSpeed = _i(data.get("nSdiBlockSpeed"), 0)
    self.nSdiBlockDist = _i(data.get("nSdiBlockDist"), 0)
    self.nSdiPlusType = _i(data.get("nSdiPlusType"), -1)
    self.nSdiPlusSpeedLimit = _i(data.get("nSdiPlusSpeedLimit"), 0)
    self.nSdiPlusDist = _i(data.get("nSdiPlusDist"), 0)
    self.nSdiPlusBlockType = _i(data.get("nSdiPlusBlockType"), -1)
    self.nSdiPlusBlockSpeed = _i(data.get("nSdiPlusBlockSpeed"), 0)
    self.nSdiPlusBlockDist = _i(data.get("nSdiPlusBlockDist"), 0)
    self.roadcate = _i(data.get("roadcate"), 0)

    # 派生 xSpd*：区间测速(block 2/3)时用 blockDist 覆盖，类型标记为 4
    # 限速同样封顶 LIMIT_MAX_KPH（和道路限速一致）
    if self.nSdiType in (0, 1, 2, 3, 4, 7, 8, 75, 76) and self.nSdiSpeedLimit > 0:
      self.xSpdType = self.nSdiType
      self.xSpdLimit = min(self.nSdiSpeedLimit, LIMIT_MAX_KPH)
      self.xSpdDist = self.nSdiDist
      if self.nSdiBlockType in (2, 3):
        self.xSpdType = 4
        self.xSpdDist = self.nSdiBlockDist
    elif self.nSdiPlusType == 22 or self.nSdiType == 22:
      # 防事故减速带
      self.xSpdType = 22
      self.xSpdLimit = min(self.nSdiPlusSpeedLimit or self.nSdiSpeedLimit, LIMIT_MAX_KPH)
      self.xSpdDist = self.nSdiPlusDist if self.nSdiPlusType == 22 else self.nSdiDist
    else:
      self.xSpdType = -1
      self.xSpdLimit = 0
      self.xSpdDist = 0

  def _update_tbt(self, data):
    self.nTBTDist = _i(data.get("nTBTDist"), 0)
    self.nTBTTurnType = _i(data.get("nTBTTurnType"), -1)
    self.szTBTMainText = _s(data.get("szTBTMainText"))
    self.szNearDirName = _s(data.get("szNearDirName"))
    self.szFarDirName = _s(data.get("szFarDirName"))
    self.nTBTNextRoadWidth = _i(data.get("nTBTNextRoadWidth"), 0)
    self.nTBTDistNext = _i(data.get("nTBTDistNext"), 0)
    self.nTBTTurnTypeNext = _i(data.get("nTBTTurnTypeNext"), -1)
    self.szTBTMainTextNext = _s(data.get("szTBTMainText"))

    self.nGoPosDist = _i(data.get("nGoPosDist"), 0)
    self.nGoPosTime = _i(data.get("nGoPosTime"), 0)
    self.szPosRoadName = _s(data.get("szPosRoadName"))
    if self.szPosRoadName == "null":
      self.szPosRoadName = ""

    self.vpPosPointLat = _f(data.get("vpPosPointLat"))
    self.vpPosPointLon = _f(data.get("vpPosPointLon"))
    if self.vpPosPointLat != 0.0:
      self.nPosAngle = _f(data.get("nPosAngle"), self.nPosAngle)
    self.nPosSpeed = _f(data.get("nPosSpeed"), self.nPosSpeed)

    self.xTurnInfo = TURN_TYPE_MAP.get(self.nTBTTurnType, -1)
    self.xTurnInfoNext = TURN_TYPE_MAP.get(self.nTBTTurnTypeNext, -1)
    if self.nTBTDist > 0 and self.xTurnInfo > 0:
      self.xDistToTurn = self.nTBTDist
    if self.nTBTDistNext > 0 and self.xTurnInfoNext > 0:
      self.xDistToTurnNext = self.nTBTDistNext + self.nTBTDist

  # ------------------------------------------------------------------ 输出
  def is_fresh(self, now: float | None = None) -> bool:
    now = time.monotonic() if now is None else now
    return self.valid and (now - self.last_rx) <= STALE_TIMEOUT

  def clear_navigation(self):
    """App 断开后把导航/TBT/SDI 字段清空。

    对齐 carrot_serv 的 ``if active_carrot <= 1:`` 分支（那里也是把 xTurnInfo、
    nGoPosDist、SDI 等一起清零）。消息本身要继续按 5Hz 发——心跳不能停，否则
    SubMaster 会把进程判死；但内容必须是空的，因为 UI 判断新鲜度用的是"消息到达
    时间"，字段不清就会一直画着几小时前的旧导航。
    """
    self.xSpdType = -1
    self.xSpdLimit = 0
    self.xSpdDist = 0
    self.xTurnInfo = -1
    self.xTurnInfoNext = -1
    self.xDistToTurn = 0
    self.xDistToTurnNext = 0
    self.nTBTTurnType = -1
    self.nTBTTurnTypeNext = -1
    self.nTBTDist = 0
    self.nTBTDistNext = 0
    self.szTBTMainText = ""
    self.szTBTMainTextNext = ""
    self.szNearDirName = ""
    self.szFarDirName = ""
    self.nTBTNextRoadWidth = 0
    self.nSdiType = -1
    self.nSdiSpeedLimit = 0
    self.nSdiSection = -1
    self.nSdiDist = 0
    self.nSdiBlockType = -1
    self.nSdiBlockSpeed = 0
    self.nSdiBlockDist = 0
    self.nSdiPlusType = -1
    self.nSdiPlusSpeedLimit = 0
    self.nSdiPlusDist = 0
    self.nSdiPlusBlockType = -1
    self.nSdiPlusBlockSpeed = 0
    self.nSdiPlusBlockDist = 0
    self.nGoPosDist = 0
    self.nGoPosTime = 0
    self.szPosRoadName = ""
    self.roadcate = 8

  def snapshot(self) -> dict:
    """给其它模块直接消费的扁平快照（不含 socket 细节）。"""
    return {
      "valid": self.is_fresh(),
      "carrot_index": self.carrotIndex,
      "carrot_cmd": self.carrotCmd,
      "carrot_arg": self.carrotArg,
      "road_limit_kph": self.nRoadLimitSpeed,
      "sdi_type": self.nSdiType,
      "sdi_limit_kph": self.nSdiSpeedLimit,
      "sdi_dist_m": self.nSdiDist,
      "sdi_section": self.nSdiSection,
      "sdi_block_type": self.nSdiBlockType,
      "sdi_block_limit_kph": self.nSdiBlockSpeed,
      "sdi_block_dist_m": self.nSdiBlockDist,
      "roadcate": self.roadcate,
      "x_spd_type": self.xSpdType,
      "x_spd_limit_kph": self.xSpdLimit,
      "x_spd_dist_m": self.xSpdDist,
      "tbt_turn_info": self.xTurnInfo,
      "tbt_dist_m": self.xDistToTurn,
      "tbt_turn_info_next": self.xTurnInfoNext,
      "tbt_dist_next_m": self.xDistToTurnNext,
      "tbt_main_text": self.szTBTMainText,
      "tbt_near_dir": self.szNearDirName,
      "tbt_far_dir": self.szFarDirName,
      "go_pos_dist_m": self.nGoPosDist,
      "go_pos_time_s": self.nGoPosTime,
      "pos_road_name": self.szPosRoadName,
      "navi_lat": self.vpPosPointLat,
      "navi_lon": self.vpPosPointLon,
      "navi_angle": self.nPosAngle,
      "navi_speed_mps": self.nPosSpeed,
      "phone_lat": self.phone_latitude,
      "phone_lon": self.phone_longitude,
      "phone_heading": self.phone_heading,
      "phone_accuracy": self.phone_accuracy,
    }

  def to_carrot_man(self, msg, active: bool | None = None):
    """把状态写进 CarrotMan capnp 消息。

    active 决定 activeCarrot（carrot 用它表示"导航数据还有效"）：不传就按消息
    时间自己判；App 断了就是 0。
    """
    fresh = self.is_fresh() if active is None else bool(active)
    msg.activeCarrot = 1 if fresh else 0
    msg.nRoadLimitSpeed = int(self.nRoadLimitSpeed)
    msg.xSpdType = int(self.xSpdType)
    msg.xSpdLimit = int(self.xSpdLimit)
    msg.xSpdDist = int(self.xSpdDist)
    msg.xTurnInfo = int(self.xTurnInfo)
    msg.xDistToTurn = int(self.xDistToTurn)
    msg.szTBTMainText = self.szTBTMainText
    msg.szPosRoadName = self.szPosRoadName
    msg.nGoPosDist = int(self.nGoPosDist)
    msg.nGoPosTime = int(self.nGoPosTime)
    msg.carrotCmdIndex = int(self.carrotCmdIndex)
    msg.carrotCmd = self.carrotCmd
    msg.carrotArg = self.carrotArg
    msg.xPosLat = float(self.vpPosPointLat)
    msg.xPosLon = float(self.vpPosPointLon)
    msg.xPosAngle = float(self.nPosAngle)
    msg.xPosSpeed = float(self.nPosSpeed)
    msg.vehicleNaviActive = bool(fresh)
    return msg


class CarrotManBridge:
  """UDP 7706 接收 + 7705 广播 + carrotMan cereal 发布。"""

  def __init__(self, state: NaviState | None = None):
    import openpilot.cereal.messaging as messaging
    from openpilot.common.params import Params

    self._messaging = messaging
    self.state = state or NaviState()
    self.params = Params()
    self.pm = messaging.PubMaster(['carrotMan'])
    # deviceState 用来判 onroad：本分支没有 IsOnroad 参数（get_bool 会直接抛），
    # 用 deviceState.started 才拿得到真实状态，否则车速永远发 0。
    self.sm = messaging.SubMaster(['carState', 'selfdriveState', 'deviceState'])

    # 收发统计：写进 param memory，方便现场排查 App 到底有没有在发/收
    self.rx_frames = 0
    self.tx_frames = 0
    self.last_remote = ""
    self.last_target = ""

    self.remote_addr = None          # (ip, port) 最近的 App 地址
    self.ip_address = "0.0.0.0"
    self._lock = threading.Lock()

    # V2（7714，phone_navi）转来的 SDI：{type, limit, dist}，见 _set_v2_sdi。
    # V2 的 speed 项带距离，而 navInstruction 没有这个字段，所以走本桥接发到
    # carrotMan.xSpd*，plannerd 的 NavTurnSpeedLimiter 用它做 SDI 提前减速。
    self.v2_sdi = None
    self.v2_sdi_rx = 0.0
    self._stop = threading.Event()

  # ------------------------------------------------------------------ 接收
  def _recv_thread(self):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
      sock.bind(("0.0.0.0", MAN_PORT))
    except OSError as e:
      print(f"[carrot_man] bind {MAN_PORT} failed: {e}")
      return

    print(f"[carrot_man] listening on UDP {MAN_PORT}")
    sock.settimeout(1.0)
    while not self._stop.is_set():
      try:
        data, addr = sock.recvfrom(65535)
      except socket.timeout:
        continue
      except OSError:
        break
      if not data:
        continue
      try:
        obj = json.loads(data.decode("utf-8", "replace"))
      except (UnicodeDecodeError, json.JSONDecodeError):
        continue
      if not isinstance(obj, dict):
        continue
      if "v2Sdi" in obj:
        # phone_navi 转来的 V2 SDI：不进 NaviState（那是 7706 导航正文的状态机，
        # 进来会把 last_rx 刷新成"导航仍在发"，把 nRoadLimitSpeed 的默认 30 当成
        # 真实限速）。单独存，发布时覆盖 xSpd*。
        with self._lock:
          self._set_v2_sdi(obj.get("v2Sdi"))
        continue
      with self._lock:
        self.state.update(obj)
        self.rx_frames += 1
        if self.remote_addr is None:
          print(f"[carrot_man] app connected from {addr[0]}:{addr[1]}")
        self.remote_addr = addr
        self.last_remote = f"{addr[0]}:{addr[1]}"

    sock.close()

  # ------------------------------------------------------------------ 广播
  def _local_ip(self):
    try:
      with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
      return None

  def _broadcast_ip(self):
    try:
      import psutil
      addrs = [a for infos in psutil.net_if_addrs().values() for a in infos
               if a.family == socket.AF_INET and not a.address.startswith("127.")]
      for a in addrs:
        if a.broadcast:
          return a.broadcast
    except Exception:
      pass
    ip = self.ip_address
    if ip and ip != "0.0.0.0":
      parts = ip.split(".")
      if len(parts) == 4:
        return ".".join(parts[:3] + ["255"])
    return "255.255.255.255"

  def _is_onroad(self) -> bool:
    """判断是否在行驶状态。

    IsOnroad 不是 openpilot 的系统参数（不在 params_keys.h 里），
    它由 amapnavi 写进自己的 nav_params.json，用 Params() 读会抛
    UnknownKeyName。这里优先用 deviceState.started（实时、无跨进程延迟），
    再退到 unified_params 读 amapnavi 维护的那份。
    """
    if self.sm.alive['deviceState']:
      return bool(self.sm['deviceState'].started)
    try:
      from openpilot.selfdrive.carrot.amapnavi.config import unified_params
      return bool(unified_params.get_bool("IsOnroad"))
    except Exception:
      return False

  def _payload(self):
    """对齐 carrot 的 make_send_message，只带本分支拿得到的字段。"""
    is_onroad = self._is_onroad()

    v_ego_kph = 0
    v_cruise_kph = 0
    active = False
    # 车速不依赖 is_onroad：只要 carState 活着就给真实值，
    # 否则 offroad 判定一旦失败（参数缺失）就会永远发 0，App 看不到速度。
    if self.sm.alive['carState']:
      cs = self.sm['carState']
      v_ego_kph = int(cs.vEgo * 3.6 + 0.5)
      # vCruise 用 255 表示"未设置"
      v_cruise_kph = 0 if cs.vCruise >= 255 else int(cs.vCruise)
    if self.sm.alive['selfdriveState']:
      active = bool(self.sm['selfdriveState'].active)

    with self._lock:
      tbt_dist = int(self.state.xDistToTurn)
      sdi_dist = int(self.state.xSpdDist)

    return json.dumps({
      "Carrot2": self.params.get("Version") or "",
      "IsOnroad": is_onroad,
      "CarrotRouteActive": False,     # 本分支不做 carrot 的路线点
      "ip": self.ip_address,
      "port": MAN_PORT,
      "navi_debug": 0,
      "navi_http_port": 0,            # 本分支没有 carrot_navi 的 HTTP 服务
      "log_carrot": "",
      "v_cruise_kph": v_cruise_kph,
      "carcruiseSpeed": v_cruise_kph,
      "v_ego_kph": v_ego_kph,
      "tbt_dist": tbt_dist,
      "sdi_dist": sdi_dist,
      "active": active,
      "xState": 0,                    # carrot 的状态机，本分支没有
      "trafficState": 0,
    })

  # ------------------------------------------------------- V2 SDI（phone_navi）
  def _set_v2_sdi(self, payload):
    """记录 phone_navi 转来的 V2 SDI。payload 为 None/非法时视为"没有 SDI"。"""
    sdi = None
    if isinstance(payload, dict):
      try:
        sdi_type = int(payload.get("type", -1))
        limit_kph = int(payload.get("limit", 0) or 0)
        distance_m = int(payload.get("dist", 0) or 0)
      except (TypeError, ValueError):
        sdi_type, limit_kph, distance_m = -1, 0, 0
      if sdi_type >= 0:
        sdi = {"type": sdi_type, "limit": limit_kph, "dist": max(0, distance_m)}
    self.v2_sdi = sdi
    self.v2_sdi_rx = time.monotonic()

  def _v2_x_spd(self):
    """V2 SDI → (xSpdType, xSpdLimit, xSpdDist)；没有/过期/类型不参与时为 None。"""
    sdi = self.v2_sdi
    if not isinstance(sdi, dict):
      return None
    if (time.monotonic() - self.v2_sdi_rx) > V2_SDI_STALE_S:
      return None
    if sdi["type"] not in V2_SDI_TYPES or sdi["limit"] <= 0:
      return None
    return sdi["type"], min(sdi["limit"], LIMIT_MAX_KPH), sdi["dist"]

  def _publish(self):
    msg = self._messaging.new_message('carrotMan')
    msg.valid = True
    with self._lock:
      fresh = self.state.is_fresh()
      if not fresh:
        # App 断了：心跳照发，但导航字段清空（见 clear_navigation 的说明）。
        self.state.clear_navigation()
      self.state.to_carrot_man(msg.carrotMan, active=fresh)
      # V2 场景下 7706 没有数据（xSpd* 被清成 0/-1），这里用 V2 的 SDI 覆盖，
      # 让 carrotMan 始终带着"测速点类型/限速/距离"。
      v2 = self._v2_x_spd()
      if v2 is not None:
        msg.carrotMan.xSpdType = int(v2[0])
        msg.carrotMan.xSpdLimit = int(v2[1])
        msg.carrotMan.xSpdDist = int(v2[2])
    self.pm.send('carrotMan', msg)

  def _write_stats(self):
    """把收发统计和最后一次广播内容写到 /tmp/carrot_man_stat.json，现场排查用。

    不用 param memory：统计键不在 params_keys.h 里，写不进去。
    """
    with self._lock:
      fresh = self.state.is_fresh()
      age = round(time.monotonic() - self.state.last_rx, 2) if self.state.valid else -1.0
      v2_sdi = self.v2_sdi
      v2_sdi_age = round(time.monotonic() - self.v2_sdi_rx, 2) if self.v2_sdi_rx else -1.0
    stat = {
      "rx_frames": self.rx_frames,
      "tx_frames": self.tx_frames,
      "app_addr": self.last_remote,
      "tx_target": self.last_target,
      "navi_fresh": fresh,
      "navi_age_s": age,
      "v2_sdi": v2_sdi,
      "v2_sdi_age_s": v2_sdi_age,
      "onroad": self._is_onroad(),
      "last_payload": getattr(self, "_last_payload", ""),
      # App 下发的原始 JSON（截断），排查"App 到底发了哪些字段"用
      "raw": json.dumps(self.state.raw, ensure_ascii=False)[:800],
    }
    try:
      with open(STAT_FILE, "w") as f:
        f.write(json.dumps(stat, ensure_ascii=False))
    except OSError:
      pass

  def run(self):
    threading.Thread(target=self._recv_thread, daemon=True).start()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)

    next_broadcast = 0.0
    next_publish = 0.0
    next_stats = 0.0
    while not self._stop.is_set():
      self.sm.update(0)
      now = time.monotonic()

      if now >= next_stats:
        next_stats = now + 1.0
        self._write_stats()

      if now >= next_publish:
        next_publish = now + 0.1
        self._publish()

      if now >= next_broadcast:
        with self._lock:
          remote = self.remote_addr
        next_broadcast = now + (REMOTE_INTERVAL if remote is not None else BROADCAST_INTERVAL)

        ip = self._local_ip()
        if ip is None:
          time.sleep(0.2)
          continue
        if ip != self.ip_address:
          self.ip_address = ip
          with self._lock:
            self.remote_addr = None

        target = remote[0] if remote is not None else self._broadcast_ip()
        payload = self._payload()
        self._last_payload = payload
        try:
          sock.sendto(payload.encode("utf-8"), (target, APP_PORT))
          self.tx_frames += 1
          self.last_target = f"{target}:{APP_PORT}"
        except OSError as e:
          print(f"[carrot_man] broadcast failed: {e}")

      time.sleep(0.02)

    sock.close()

  def stop(self):
    self._stop.set()


def main():
  CarrotManBridge().run()


if __name__ == "__main__":
  main()
