"""调试截图钩子。

C3 上没有 scrot / ffmpeg / fbgrab，无法从 shell 抓屏。这里借用 UI 自己的
渲染循环：执行 ``touch /tmp/shoot``，下一帧会把整屏写入 ``/tmp/shot.png``。

注意：必须在 ``rl.end_drawing()`` 之后、整帧画完时调用，否则只能拿到
相机那一层（HUD 还没画上去）。
"""

import os

import pyray as rl

SHOOT_FLAG = "/tmp/shoot"
SHOT_PATH = "/tmp/shot.png"
ERR_PATH = "/tmp/shot_err.txt"


def maybe_take_screenshot() -> None:
  """存在 /tmp/shoot 时抓一帧到 /tmp/shot.png，并删除触发文件。"""
  if not os.path.exists(SHOOT_FLAG):
    return

  try:
    os.remove(SHOOT_FLAG)
  except OSError:
    pass

  try:
    img = rl.load_image_from_screen()
    rl.export_image(img, SHOT_PATH)
    rl.unload_image(img)
  except Exception as e:
    try:
      with open(ERR_PATH, "w", encoding="utf-8") as f:
        f.write(f"{type(e).__name__}: {e}")
    except OSError:
      pass
