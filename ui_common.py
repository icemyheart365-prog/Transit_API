"""交互式入口共用的终端小工具：只管协议，不管翻译。

和 PyDeepseek 的 ``ui/common.py`` 一个思路：这里的函数只认识已经翻译好的字符串，
不认识语言包——``confirm`` 的问题文本必须是调用方已经拼好的完整句子。
真正读键盘（按任意键继续）的写法来自 ``School_Printer_Calculator-i18n.py`` 草稿。
"""

import os
import sys

YES = ("y", "yes")
# 空行不在这里面：它的含义由 confirm() 的 default 参数决定，不能写死成"否"。
NO = ("n", "no")


def clear_screen():
    os.system("cls" if os.name == "nt" else "clear")


def read_key():
    """读取一个按键；按 Ctrl+C 会转换成 KeyboardInterrupt 抛出。"""
    if os.name == "nt":
        import msvcrt
        ch = msvcrt.getwch()
    else:
        import termios
        import tty
        fd = sys.stdin.fileno()
        try:
            old_settings = termios.tcgetattr(fd)
        except termios.error:
            # 非终端环境（比如管道输入），退化为等待一行回车
            input()
            return "\n"
        try:
            tty.setraw(fd)
            ch = sys.stdin.read(1)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
    if ch == "\x03":
        raise KeyboardInterrupt
    return ch


def press_any_key(prompt):
    print(prompt, end="", flush=True)
    read_key()
    print()


def safe_pause(prompt):
    """按任意键继续；这期间按 Ctrl+C 或触发 EOF 都只当作继续，不会让程序崩溃。"""
    try:
        press_any_key(prompt)
    except (EOFError, KeyboardInterrupt):
        print()


def ask_choice(prompt, accept, default=None, on_invalid=None):
    """循环读取输入，直到答案在 accept 里，返回 accept 映射出的值。

    accept 把小写化后的答案映射到返回值；空行返回 default（为 None 时视为无效输入）。
    """
    while True:
        answer = input(prompt).strip().casefold()
        if answer in accept:
            return accept[answer]
        if not answer and default is not None:
            return default
        if on_invalid is not None:
            on_invalid()


def confirm(question, default=False, invalid_message=None):
    """问一个完整的是非问题。question 必须已经是拼好的句子，不是半句模板。"""
    accept = {a: True for a in YES}
    accept.update({a: False for a in NO})

    def _invalid():
        if invalid_message is not None:
            print(invalid_message)

    return ask_choice(question, accept, default, on_invalid=_invalid)
