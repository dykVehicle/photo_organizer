"""全局中断标志 — 支持 Ctrl+C 优雅停止，并提供测试复位能力。"""

import threading

_interrupted = threading.Event()


def set_interrupted() -> None:
    _interrupted.set()


def reset_interrupted() -> None:
    _interrupted.clear()


def is_interrupted() -> bool:
    return _interrupted.is_set()
