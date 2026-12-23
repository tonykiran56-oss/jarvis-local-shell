"""Дублирует вывод консоли в console.log, чтобы его показывала панель."""
import os
import sys
import threading

_BASE = os.path.dirname(os.path.abspath(
    sys.executable if getattr(sys, "frozen", False) else __file__))
LOG_PATH = os.path.join(_BASE, "console.log")
MAX_BYTES = 1_000_000

_lock = threading.Lock()
_installed = False


class _Tee:
    def __init__(self, stream, log):
        self._stream = stream  # None под pythonw
        self._log = log

    def write(self, text):
        if self._stream is not None:
            try:
                self._stream.write(text)
            except (OSError, ValueError):
                pass
        with _lock:
            try:
                self._log.write(text)
                self._log.flush()
            except (OSError, ValueError):
                pass
        return len(text)

    def flush(self):
        if self._stream is not None:
            try:
                self._stream.flush()
            except (OSError, ValueError):
                pass

    def __getattr__(self, name):
        if self._stream is None:
            raise AttributeError(name)
        return getattr(self._stream, name)


def install(path=LOG_PATH):
    """Включить дублирование. Повторный вызов ничего не делает."""
    global _installed
    if _installed:
        return
    try:
        if os.path.exists(path) and os.path.getsize(path) > MAX_BYTES:
            os.replace(path, path + ".old")
    except OSError:
        pass
    try:
        log = open(path, "a", encoding="utf-8", errors="replace")
    except OSError:
        return  # без лога ассистент всё равно должен запуститься
    sys.stdout = _Tee(sys.stdout, log)
    sys.stderr = _Tee(sys.stderr, log)
    _installed = True
