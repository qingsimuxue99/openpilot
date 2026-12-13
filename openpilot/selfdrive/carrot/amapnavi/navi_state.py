#!/usr/bin/env python3
"""amapnavi 的实时 onroad 判断。

不再依赖 IsOnroad 参数：param 是持久化镜像，writer 停摆或 deviceState
短暂无 alive 时会卡在旧值，导致下发帧退化、App 视觉车道输入冻结。

四个实时条件任一成立即认为 onroad：
  1. selfdriveState.active   —— openpilot 正在实际控制
  2. selfdriveState.enabled  —— openpilot 已 engage（含 preEnabled）
  3. deviceState.started     —— onroad 进程已启动
     或系统 IsOffroad=False  —— manager 维护的镜像，仅作第 3 条的补充，
                                1 秒最多读一次，避免高频参数访问
  4. carState.vEgo > 0.3     —— 车在动（回放/台架兜底）

不逐条判断 alive：SubMaster 在消息 stale 时保留最后一次的值，天然实现
“无新数据时保持上次状态”。只有全部相关消息都从未到达时，才显式返回
上次的结论，避免 onroad/offroad 在回放数据边界来回抖动。

系统 IsOffroad 是 manager 从 deviceState.started 派生的低频镜像
（见 system/manager/manager.py），与第 3 条同源；这里只把它当补充来源，
不替代实时消息判断。
"""

import time

# 上次 onroad 结论：所有相关消息都 stale 时保持，避免来回抖动
_last_onroad = False

# 系统 IsOffroad 的低频缓存（默认 offroad=True，安全侧）
_isoffroad_cache = True
_isoffroad_check_ts = 0.0
_ISOFFROAD_TTL_S = 1.0

_TRACKED = ("selfdriveState", "deviceState", "carState")


def current_onroad(sm, params=None) -> bool:
    """四条件实时判断是否 onroad。

    params: 可选，UnifiedParams 或 Params，用于低频读取系统 IsOffroad。
            不传则只用消息判断。
    """
    global _last_onroad, _isoffroad_cache, _isoffroad_check_ts

    alive = getattr(sm, "alive", {}) or {}
    if not any(alive.get(k) for k in _TRACKED):
        # 所有相关消息都没到过：保持上次结论，避免在边界来回翻转
        return _last_onroad

    onroad = False

    # 1 + 2. selfdriveState.active / enabled
    try:
        state = sm["selfdriveState"]
        if bool(state.active) or bool(state.enabled):
            onroad = True
    except Exception:
        pass

    # 3. deviceState.started
    if not onroad:
        try:
            if bool(sm["deviceState"].started):
                onroad = True
        except Exception:
            pass

    # 3b. 系统 IsOffroad=False 作为补充（1 秒最多读一次）
    if not onroad and params is not None:
        now = time.monotonic()
        if now - _isoffroad_check_ts >= _ISOFFROAD_TTL_S:
            _isoffroad_check_ts = now
            try:
                _isoffroad_cache = bool(params.get_bool("IsOffroad"))
            except Exception:
                pass
        if not _isoffroad_cache:
            onroad = True

    # 4. carState.vEgo
    if not onroad:
        try:
            if abs(float(sm["carState"].vEgo)) > 0.3:
                onroad = True
        except Exception:
            pass

    _last_onroad = onroad
    return onroad
