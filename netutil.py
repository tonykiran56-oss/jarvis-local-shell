"""Есть ли интернет: быстрая проверка (до 1,5 с) с кэшем на 15 секунд. Ничего не отправляет, только открывает TCP-соединение."""
import socket
import threading
import time

_lock = threading.Lock()
_state = (0.0, True)
TTL = 15.0
HOSTS = (("1.1.1.1", 443), ("8.8.8.8", 443))


def online(timeout=1.5, force=False):
    global _state
    with _lock:
        if not force and time.time() - _state[0] < TTL:
            return _state[1]
    ok = False
    for host in HOSTS:
        try:
            with socket.create_connection(host, timeout=timeout):
                ok = True
                break
        except OSError:
            continue
    with _lock:
        _state = (time.time(), ok)
    return ok
