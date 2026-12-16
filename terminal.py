"""终端指令调度层：清屏、读单个按键。

操作系统类型只在脚本启动时由 ``init_terminal()`` 判断一次，选定对应的后端函数。
之后 ``clear_screen()`` / ``read_key()`` 直接调用已选好的后端，内部不再判断平台。

每个交互式脚本（transit_shell.py、oobe.py）的 main() 开头都要先调用一次
``init_terminal()``，否则调用清屏或读键会直接报错，而不是悄悄用错误的后端。
"""

import os
import sys

_clear = None
_read_key = None


def _clear_windows():
    os.system("cls")


def _clear_posix():
    os.system("clear")


def _check_interrupt(ch):
    """Ctrl+C 在 raw 模式下是一个普通字符 \\x03，这里把它转回 KeyboardInterrupt。"""
    if ch == "\x03":
        raise KeyboardInterrupt
    return ch


def _read_key_windows():
    import msvcrt
    return _check_interrupt(msvcrt.getwch())


def _read_key_posix():
    import termios
    import tty
    fd = sys.stdin.fileno()
    try:
        old_settings = termios.tcgetattr(fd)
    except termios.error:
        # 不是终端（比如管道输入），退化为等待一行回车
        input()
        return "\n"
    try:
        tty.setraw(fd)
        ch = sys.stdin.read(1)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
    return _check_interrupt(ch)


def init_terminal(os_name=None):
    """在脚本开头调用一次：根据操作系统类型选定清屏和读键的后端。

    os_name 默认取 os.name；只在测试里才需要显式传入。
    """
    global _clear, _read_key
    if (os_name or os.name) == "nt":
        _clear, _read_key = _clear_windows, _read_key_windows
    else:
        _clear, _read_key = _clear_posix, _read_key_posix


def _ensure_initialized():
    if _clear is None or _read_key is None:
        raise RuntimeError("terminal not initialized: call init_terminal() at the start of the script")


def clear_screen():
    _ensure_initialized()
    _clear()


def read_key():
    _ensure_initialized()
    return _read_key()


def run_child(cmd):
    """启动子脚本并等待它结束，返回退出码。

    父进程在等待期间忽略 Ctrl+C：Ctrl+C 只交给子脚本处理。否则
    subprocess.run/call 会在父进程收到 KeyboardInterrupt 时先把子进程杀掉。
    子进程恢复默认的 Ctrl+C 行为（POSIX 上通过 preexec_fn，Windows 不继承信号设置）。
    """
    import signal
    import subprocess

    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    kwargs = {}
    if os.name != "nt":
        kwargs["preexec_fn"] = lambda: signal.signal(signal.SIGINT, signal.SIG_DFL)
    try:
        return subprocess.call(cmd, **kwargs)
    finally:
        signal.signal(signal.SIGINT, previous)
