import contextlib
import importlib
import os
import signal
import time
import subprocess
import traceback
from collections.abc import Callable, ValuesView
from abc import ABC, abstractmethod
from multiprocessing import Process, get_context

from setproctitle import setproctitle

from openpilot.cereal import car, log
import openpilot.cereal.messaging as messaging
import openpilot.system.sentry as sentry
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.system.manager.process_crash import enable_fault_handler, flush_crash_reports, report_process_exit

# 停止进程的两段超时：
#   STOP_JOIN_SEC     — 发 SIGINT 后礼貌等待多久，超时升级 SIGKILL
#   STOP_KILL_JOIN_SEC — 发 SIGKILL 后再等待多久，超时也不无限等
# 卡在内核态（如 USB/GPU 传输）的进程，SIGKILL 也要等 IO 返回才生效，
# 所以任何 join 都必须有上限，否则会把 manager 主循环拖死。
STOP_JOIN_SEC = 5.0
STOP_KILL_JOIN_SEC = 10.0


@contextlib.contextmanager
def blocked_wakeup_signal():
  """fork 期间屏蔽 msgq 的 SIGUSR2 唤醒信号。

  msgq 每发一条消息都会 tkill(tid, SIGUSR2) 唤醒订阅线程，manager 订阅
  carState(100Hz) 时每秒可被唤醒上百次。fork 在这么密的信号下会反复被中断
  返回 ERESTARTNOINTR，永远拿不到完成窗口（实测 strace：4 秒内 85 次 clone
  无一完成），manager 主循环就此卡死——既不发布 managerState，也轮不到停止
  该停的进程（例如切设置模式时停不掉 modeld）。fork 只需屏蔽这一个信号。
  """
  prev = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGUSR2})
  try:
    yield
  finally:
    signal.pthread_sigmask(signal.SIG_SETMASK, prev)


def launcher(proc: str, name: str) -> None:
  # fork 期间父进程为防 SIGUSR2 打断而屏蔽了该信号，子进程会继承这份掩码；
  # 必须在这里解除，否则本进程的 msgq 订阅永远等不到唤醒。
  signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGUSR2})
  enable_fault_handler()
  try:
    # import the process
    mod = importlib.import_module(proc)

    # rename the process
    setproctitle(proc)

    # create new context since we forked
    messaging.reset_context()

    # add daemon name tag to logs
    cloudlog.bind(daemon=name)
    sentry.set_tag("daemon", name)

    # exec the process
    mod.main()
  except KeyboardInterrupt:
    cloudlog.warning(f"child {proc} got SIGINT")
  except Exception:
    # Print before Sentry/Params/network handling, which can itself wait or fail.
    traceback.print_exc()
    # can't install the crash handler because sys.excepthook doesn't play nice
    # with threads, so catch it here.
    sentry.capture_exception()
    raise


def nativelauncher(pargs: list[str], cwd: str, name: str) -> None:
  # fork 期间父进程为防 SIGUSR2 打断而屏蔽了该信号，子进程会继承这份掩码；
  # exec 之前必须解除，否则被拉起的本机进程（msgq 订阅者）永远等不到唤醒。
  signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGUSR2})
  os.environ['MANAGER_DAEMON'] = name

  # exec the process
  os.chdir(cwd)
  os.execvp(pargs[0], pargs)


def join_process(process: Process, timeout: float) -> None:
  # Process().join(timeout) will hang due to a python 3 bug: https://bugs.python.org/issue28382
  # We have to poll the exitcode instead
  t = time.monotonic()
  while time.monotonic() - t < timeout and process.exitcode is None:
    time.sleep(0.001)


class ManagerProcess(ABC):
  daemon = False
  sigkill = False
  should_run: Callable[[bool, Params, car.CarParams], bool]
  proc: Process | None = None
  enabled = True
  name = ""
  shutting_down = False
  restart_if_crash = False
  stop_requested_at: float | None = None

  @abstractmethod
  def prepare(self) -> None:
    pass

  @abstractmethod
  def start(self) -> None:
    pass

  def restart(self) -> None:
    self.stop(sig=signal.SIGKILL)
    self.start()

  def stop(self, retry: bool = True, block: bool = True, sig: signal.Signals | None = None) -> int | None:
    if self.proc is None:
      return None

    if self.proc.exitcode is None:
      if not self.shutting_down:
        cloudlog.info(f"killing {self.name}")
        if sig is None:
          sig = signal.SIGKILL if self.sigkill else signal.SIGINT
        self.signal(sig)
        self.shutting_down = True
        self.stop_requested_at = time.monotonic()

        if not block:
          return None

      if block:
        join_process(self.proc, STOP_JOIN_SEC)

        # If process failed to die send SIGKILL
        if self.proc.exitcode is None and retry:
          cloudlog.info(f"killing {self.name} with SIGKILL")
          self.signal(signal.SIGKILL)
          join_process(self.proc, STOP_KILL_JOIN_SEC)
      else:
        # 非阻塞路径（ensure_running 每轮都会调用）：
        # 有些进程收到 SIGINT 后会在内核态阻塞（实测 modeld 卡在 USB GPU 传输里时，
        # 信号要等 IO 返回才能生效，SIGKILL 同样如此）。此处绝对不能等待——
        # 上游原来在这里无条件 join_process(proc, 5)，紧接着又 self.proc.join() 无限等，
        # 会让整个 manager 主循环被单个赖着不退的进程拖死几十秒甚至无限，
        # 连带所有进程的起停全部停摆。改为只按间隔升级一次 SIGKILL，始终不等待。
        now = time.monotonic()
        if retry and self.stop_requested_at is not None and (now - self.stop_requested_at) >= STOP_JOIN_SEC:
          cloudlog.info(f"killing {self.name} with SIGKILL (non-blocking)")
          self.signal(signal.SIGKILL)
          self.stop_requested_at = now

    ret = self.proc.exitcode
    if ret not in (None, 0) and not self.shutting_down:
      report_process_exit(self.name, self.proc.pid, ret)
    cloudlog.info(f"{self.name} is dead with {ret}")

    if self.proc.exitcode is not None:
      self.shutting_down = False
      self.stop_requested_at = None
      self.proc = None

    return ret

  def signal(self, sig: int) -> None:
    if self.proc is None:
      return

    # Don't signal if already exited
    if self.proc.exitcode is not None and self.proc.pid is not None:
      return

    # Can't signal if we don't have a pid
    if self.proc.pid is None:
      return

    cloudlog.info(f"sending signal {sig} to {self.name}")
    os.kill(self.proc.pid, sig)

  def get_process_state_msg(self):
    state = log.ManagerState.ProcessState.new_message()
    state.name = self.name
    if self.proc:
      state.running = self.proc.is_alive()
      state.shouldBeRunning = self.proc is not None and not self.shutting_down
      state.pid = self.proc.pid or 0
      state.exitCode = self.proc.exitcode or 0
    return state


class NativeProcess(ManagerProcess):
  def __init__(self, name, cwd, cmdline, should_run, enabled=True, sigkill=False):
    self.name = name
    self.cwd = cwd
    self.cmdline = cmdline
    self.should_run = should_run
    self.enabled = enabled
    self.sigkill = sigkill
    self.launcher = nativelauncher

  def prepare(self) -> None:
    pass

  def start(self) -> None:
    # In case we only tried a non blocking stop we need to stop it before restarting
    if self.shutting_down:
      self.stop()

    if self.proc is not None:
      return

    cwd = os.path.join(BASEDIR, self.cwd)
    cloudlog.info(f"starting process {self.name}")
    # 与 PythonProcess.start() 一致：fork 期间屏蔽 msgq 的 SIGUSR2 唤醒信号。
    # 不屏蔽时 fork 会被 100Hz 的 SIGUSR2 唤醒反复打断（ERESTARTNOINTR），os.fork 无限
    # 重试 → manager 主循环永久卡死（2026-12-22 00:0x 实测：NativeProcess 重启
    # carrot_vision_encoderd 时 manager 陷入 clone 死循环，strace 4 秒内 41 次 clone
    # 全部 ERESTARTNOINTR，之后再也没能发布 managerState / 停止任何进程）。
    with blocked_wakeup_signal():
      self.proc = Process(name=self.name, target=self.launcher, args=(self.cmdline, cwd, self.name))
      self.proc.start()
    self.shutting_down = False


class PythonProcess(ManagerProcess):
  def __init__(self, name, module, should_run, enabled=True, sigkill=False, restart_if_crash=False, spawn=False):
    self.name = name
    self.module = module
    self.should_run = should_run
    self.enabled = enabled
    self.sigkill = sigkill
    self.launcher = launcher
    self.process_factory = get_context('spawn').Process if spawn else Process
    self.restart_if_crash = restart_if_crash

  def prepare(self) -> None:
    if self.enabled:
      cloudlog.info(f"preimporting {self.module}")
      try:
        importlib.import_module(self.module)
      except Exception as e:
        print(f"failed to import {self.module}: {e}")

  def start(self) -> None:
    # In case we only tried a non blocking stop we need to stop it before restarting
    if self.shutting_down:
      self.stop()

    if self.proc is not None:
      return

    # TODO: this is just a workaround for this tinygrad check:
    # https://github.com/tinygrad/tinygrad/blob/ac9c96dae1656dc220ee4acc39cef4dd449aa850/tinygrad/device.py#L26
    name = self.name if "modeld" not in self.name else "MainProcess"

    cloudlog.info(f"starting python {self.module}")
    with blocked_wakeup_signal():
      self.proc = self.process_factory(name=name, target=self.launcher, args=(self.module, self.name))
      self.proc.start()
    self.shutting_down = False


class DaemonProcess(ManagerProcess):
  """Python process that has to stay running across manager restart.
  This is used for athena so you don't lose SSH access when restarting manager."""
  def __init__(self, name, module, param_name, enabled=True):
    self.name = name
    self.module = module
    self.param_name = param_name
    self.enabled = enabled
    self.params = None

  @staticmethod
  def should_run(started, params, CP):
    return True

  def prepare(self) -> None:
    pass

  def start(self) -> None:
    if self.params is None:
      self.params = Params()

    pid = self.params.get(self.param_name)
    if pid is not None:
      try:
        os.kill(int(pid), 0)
        with open(f'/proc/{pid}/cmdline') as f:
          if self.module in f.read():
            # daemon is running
            return
      except (OSError, FileNotFoundError):
        # process is dead
        pass

    cloudlog.info(f"starting daemon {self.name}")
    proc = subprocess.Popen(['python', '-m', self.module],
                               stdin=open('/dev/null'),
                               stdout=open('/dev/null', 'w'),
                               stderr=open('/dev/null', 'w'),
                               preexec_fn=os.setpgrp)

    self.params.put(self.param_name, proc.pid)

  def stop(self, retry=True, block=True, sig=None) -> None:
    pass


def ensure_running(procs: ValuesView[ManagerProcess], started: bool, params=None, CP: car.CarParams=None,
                   not_run: list[str] | None=None) -> list[ManagerProcess]:
  flush_crash_reports()
  if not_run is None:
    not_run = []

  running = []
  for p in procs:
    if p.proc is not None and p.proc.exitcode is not None:
      p.stop(block=False)

    if p.enabled and p.name not in not_run and p.should_run(started, params, CP):
      if p.restart_if_crash and p.proc is not None and not p.proc.is_alive():
        cloudlog.error(f'Restarting {p.name} (exitcode {p.proc.exitcode})')
        p.restart()
      running.append(p)
    else:
      p.stop(block=False)

  for p in running:
    p.start()

  return running
