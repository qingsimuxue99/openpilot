#!/usr/bin/env python3
"""
统一的参数管理模块
提供统一的接口访问系统参数和自定义参数，支持fallback机制
"""

import json
import os
from openpilot.common.params import Params, UnknownKeyName

class UnifiedParams:
    """统一的参数管理类，同时处理系统参数和自定义参数"""

    _instance = None
    _initialized = False

    def __new__(cls, nav_json_file=None):
        if cls._instance is None:
            cls._instance = super(UnifiedParams, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self, nav_json_file=None):
        """初始化统一的参数管理器"""
        if self._initialized:
            return

        self.system_params = Params()

        if nav_json_file is None:
            current_dir = os.path.dirname(os.path.abspath(__file__))
            nav_json_file = os.path.join(current_dir, "nav_params.json")

        self.nav_json_file = os.path.realpath(nav_json_file)

        self.nav_data = {}
        self._load_nav_params()

        self._initialized = True

    def _match_system_param(self):
      # -----------------------------
      # 检查 system_params是否已有参数，有则使用系统参数
      # -----------------------------
      for key in list(self.nav_data.keys()):
        try:
          # 尝试从 system_params 读取，依类型猜测
          sys_val = None
          # 按 JSON 类型尝试读取
          if isinstance(self.nav_data[key], int):
            sys_val = self.system_params.get_int(key)
          elif isinstance(self.nav_data[key], float):
            sys_val = self.system_params.get_float(key)
          elif self.nav_data[key] in (0, 1):  # 布尔型（int表示）
            sys_val = self.system_params.get_bool(key)

          if sys_val is not None:
            self.nav_data[key] = sys_val  # 使用系统值覆盖 JSON 值
        except Exception:
          pass

    def _save_system_param(self):
      """
      尝试将 nav_data 中的参数写入 system_params。
      如果 system_params 中存在对应的 key，则覆盖系统参数。
      如果 system_params 中不存在该 key，则忽略（说明它是自定义参数）。
      """
      for key, value in list(self.nav_data.items()):
        try:
          # 根据 nav_data 的类型选择正确的 put 方法
          if isinstance(value, bool) or value in (0, 1):
            # bool（在 JSON 中通常表现为 0/1）
            self.system_params.put_bool(key, bool(value))
          elif isinstance(value, int):
            self.system_params.put_int(key, int(value))
          elif isinstance(value, float):
            self.system_params.put_float(key, float(value))
          else:
            # 原始值（字符串等）
            self.system_params.put(key, str(value))

        except (KeyError, AttributeError, UnknownKeyName):
          # system_params 不认识这个 key → 忽略
          pass
        except Exception:
          # 其他未知异常也忽略，避免影响主流程
          pass

    def _load_nav_params(self):
        """加载自定义参数数据。

        以 ``_get_default_nav_data()`` 为底稿，用文件里的值覆盖——这样以后
        新增参数（旧 JSON 里没有的键）也能拿到代码里的默认值，
        不会因为读不到而退化成 0。
        """
        defaults = self._get_default_nav_data()
        try:
            if os.path.exists(self.nav_json_file):
                with open(self.nav_json_file, 'r', encoding='utf-8') as f:
                    self.nav_data = json.load(f)
                for key, value in defaults.items():
                    self.nav_data.setdefault(key, value)
                self._match_system_param()
            else:
                self.nav_data = self._get_default_nav_data()
                self._match_system_param()
                self._save_nav_data()
        except json.JSONDecodeError as e:
            print(f"⚠️ 自定义配置文件格式错误，使用默认配置并重新创建: {e}")
            self.nav_data = self._get_default_nav_data()
            self._match_system_param()
            self._save_nav_data()
        except (OSError, IOError) as e:
            print(f"⚠️ 加载自定义参数{self.nav_json_file}失败: {e}")
            self.nav_data = self._get_default_nav_data()
            self._match_system_param()

    def _save_nav_data(self):
        """保存自定义参数到文件"""
        try:
            os.makedirs(os.path.dirname(self.nav_json_file), exist_ok=True)
            with open(self.nav_json_file, 'w', encoding='utf-8') as f:
                json.dump(self.nav_data, f, indent=2, ensure_ascii=False)
        except (OSError, IOError) as e:
            print(f"❌ 保存自定义参数失败: {e}")

    def _get_default_nav_data(self):
        """获取默认的自定义参数数据

        amapnavi(外部激光雷达/摄像头BSD模块)使用的配置项。
        其它参数由 openpilot Params(params_keys.h) 直接管理。
        """
        return {
            "ShowDebugLog": 0,
            "LogDebugData": 0,            # 1 = 把雷达原始量与判定结果写 /data/amapnavi_debug/（默认关，实测复盘时再开）
            "StockBlinkerCtrl": 0,
            "DynamicBlindRange": 0,
            "DynamicBlindDistance": 0,
            # 静止（车速为 0）时是否保留激光盲区。
            # 1 = 保留（默认）：停车/等灯时侧方来车照样报
            # 0 = 屏蔽：静止时四角盲区一律清掉
            "LidarKeepStandstillBlind": 1,
            "DisableBlindSpot": 0,
            "EnableCruiseStateShow": 0,

            # 盲区合并来源：选择哪些 amapnavi 盲区源并入 carState（位掩码之和）
            #   1 摄像头 / 2 激光侧方 / 4 激光前角 / 8 激光后角 / 16 车身 / 64 原车前雷达前侧
            #   默认 95 = 上述全部
            #   注：位 32(车道实线) 已废弃、不再参与合并 —— 实线由
            #       xiaogeLeftLine/xiaogeRightLine 走 LaneLineCheck 判据，
            #       不并入盲区(见 amap_navi.public_amap_navi 的说明)
            "XiaogeBlindSources": 95,

            "LidarBsdDelayTime": 5,           # x0.1s -> 0.5s
            "LidarFrontVDistTime": -30,        # x0.1m -> 绝对距离 3.0m
            "LidarFrontVRelDistTime": 30,      # x0.1s -> 3.0s
            "LidarBehindVDistTime": -80,       # x0.1m -> 绝对距离 8.0m
            "LidarBehindVRelDistTime": 30,     # x0.1s -> 3.0s
            "LaneLineDelayTime": 10,

            # 风险评估阈值不在这里配：最小间距 4.0m、TTC 阈值 2.5s 固定写在
            # protocol.BlindSpotPacketHandler 里。原来有 LidarMinClearance /
            # LidarTtcThreshold / LidarRiskHorizon 三个参数，经核实都不影响结果
            # ——前者被 LidarFrontVDistTime 的绝对值压过、中者被判据数学上完全
            # 覆盖（horizon 4.0s > TTC 2.5s，永不先触发）、后者从未被读取。

            # 让行速度规划（decel_advisor）
            "BsdTimeHeadway": 12,      # x0.1s -> 1.2s
            "BsdMinGap": 80,           # x0.1m -> 8.0m
            "BsdMergeMargin": 30,      # x0.1m -> 3.0m
            "BsdRearDangerGap": 60,    # x0.1m -> 6.0m
            "BsdSpeedMargin": 6,       # km/h
            "BsdMaxSpeedup": 12,       # km/h
            "BsdMaxSlowdown": 18,      # km/h
            "BsdAccelLimit": 15,       # x0.1 km/h/s -> 1.5
            "BsdDecelLimit": 25,       # x0.1 km/h/s -> 2.5
            "BsdCommitTime": 25,       # x0.1s -> 2.5s

            # 原车前雷达的「前侧盲区」(stock_front_blind)
            # 横向筛选不在这里配：leadLeft/leadRight 由 controls/lib/side_leads.py
            # 产出，那里已经用 dPath 限定 |dPath| ∈ [1.8, 3.5) m 并滤掉 dRel <= 5.0
            # 的目标，本模块再判一遍是重复的。原 StockFrontLatMin/LatMax/
            # LatLaneFactor 门槛比上游宽（直路上永不触发）、StockFrontDrelMin
            # 更是不可能命中，四个一并移除。
            "StockFrontBlindEnable": 1,
            "StockFrontDrelMax": 800,     # x0.1m -> 80m（纵向窗口：前方）
            "StockFrontTimeHeadway": 0,   # x0.1s -> 0s（0 = 不启用时距判据，只用绝对距离）
            "StockFrontMinClearance": 40, # x0.1m -> 4.0m
            "StockFrontTtc": 25,          # x0.1s -> 2.5s
            "StockFrontHorizon": 30,      # x0.1s -> 3.0s
            "StockFrontOnTime": 3,        # x0.1s -> 0.3s（置位延时）
            "StockFrontOffTime": 8,       # x0.1s -> 0.8s（清除延时）

            # Carrot Web 导航搜索（carrot_server 直接读 nav_params.json）。
            #   NavSearchProvider: auto / amap / baidu / mapbox
            #   auto = 有高德 key 用高德，其次百度，最后 Mapbox
            #   AmapWebKey 需要「Web服务」类型的 key；BaiduWebAk 是服务端 AK。
            "NavSearchProvider": "auto",
            "AmapWebKey": "",
            "BaiduWebAk": "",

            # navd 路线规划服务（navd 直接读 nav_params.json）。
            #   NavRouteProvider: auto / amap / mapbox
            #   auto = 有高德 Web 服务 key 用高德，否则 Mapbox
            "NavRouteProvider": "auto",

            # 下坡/跟停制动辅助（selfdrive/carrot/braking_assist.py 直接读本文件）。
            #   BrakingAssistEnable: 0/1  整体开关；0 = 完全回到原车纵向，用于对比
            #   GradeCompEnable:     0/1  只关坡度前馈，保留前车提前量与减速度放宽
            #   GradeCompMax:        百分之一个 m/s^2；150 = 1.5（约 8.6° 下坡）
            "BrakingAssistEnable": 0,
            "GradeCompEnable": 0,
            "GradeCompMax": 150,
        }

    def get_bool(self, key, default=False):
        """获取布尔值参数 - 统一接口"""
        # 优先尝试系统参数
        try:
            value = self.system_params.get_bool(key)
            if value is not None:
                return value
        except (KeyError, AttributeError, UnknownKeyName):
            pass

        # 系统参数不存在，尝试自定义参数
        if key in self.nav_data:
            value = self.nav_data[key]
            try:
                return bool(int(value))
            except (ValueError, TypeError):
                return default

        return default

    def get_int(self, key, default=0):
        """获取整数值参数 - 统一接口"""
        try:
            value = self.system_params.get_int(key)
            if value is not None:
                return value
        except (KeyError, AttributeError, UnknownKeyName):
            pass

        if key in self.nav_data:
            value = self.nav_data[key]
            try:
                return int(value)
            except (ValueError, TypeError):
                return default

        return default

    def get_float(self, key, default=0.0):
        """获取浮点数值参数 - 统一接口"""
        try:
            value = self.system_params.get_float(key)
            if value is not None:
                return value
        except (KeyError, AttributeError, UnknownKeyName):
            pass

        if key in self.nav_data:
            value = self.nav_data[key]
            try:
                return float(value)
            except (ValueError, TypeError):
                return default

        return default

    def put_bool(self, key, value):
      """设置布尔值参数 - 统一接口"""
      bool_value = bool(value)
      int_value = int(bool_value)

      json_need_save = False

      # 先尝试保存系统参数
      try:
        self.system_params.put_bool(key, bool_value)
      except (KeyError, AttributeError, UnknownKeyName):
        # 系统参数没有 → 写入 nav_data
        self.nav_data[key] = int_value
        json_need_save = True
      else:
        # 系统参数写成功，但如果 key 存在于 nav_data，也要同步更新
        if key in self.nav_data:
          self.nav_data[key] = int_value
          json_need_save = True

      if json_need_save:
        try:
          self._save_nav_data()
        except (OSError, IOError):
          pass

    def put_int(self, key, value):
      """设置整数值参数 - 统一接口"""
      int_value = int(value)

      json_need_save = False

      try:
        self.system_params.put_int(key, int_value)
      except (KeyError, AttributeError, UnknownKeyName):
        self.nav_data[key] = int_value
        json_need_save = True
      else:
        if key in self.nav_data:
          self.nav_data[key] = int_value
          json_need_save = True

      if json_need_save:
        try:
          self._save_nav_data()
        except (OSError, IOError):
          pass

    def put_float(self, key, value):
      """设置浮点数值参数 - 统一接口"""
      float_value = float(value)

      json_need_save = False

      try:
        self.system_params.put_float(key, float_value)
      except (KeyError, AttributeError, UnknownKeyName):
        self.nav_data[key] = float_value
        json_need_save = True
      else:
        if key in self.nav_data:
          self.nav_data[key] = float_value
          json_need_save = True

      if json_need_save:
        try:
          self._save_nav_data()
        except (OSError, IOError):
          pass

    def put(self, key, dat):
      """设置原始数据 - 系统参数专用"""
      json_need_save = False

      try:
        self.system_params.put(key, dat)
      except (KeyError, AttributeError, UnknownKeyName):
        self.nav_data[key] = dat
        json_need_save = True
      else:
        if key in self.nav_data:
          self.nav_data[key] = dat
          json_need_save = True

      if json_need_save:
        try:
          self._save_nav_data()
        except (OSError, IOError):
          pass

    # 为了保持兼容性，也提供原始的 get/put 方法
    def get(self, key, encoding='utf-8'):
        """获取原始数据 - 系统参数专用"""
        return self.system_params.get(key, encoding=encoding)

# 全局实例，便于导入使用
unified_params = UnifiedParams()
