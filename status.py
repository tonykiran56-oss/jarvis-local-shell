"""Единый реестр состояния Джарвиса: «что грузится, что занято, что тормозило». Только стандартная библиотека (+psutil, если есть).

  with status.busy("smart", "загрузка 4B"): ...      блок занят; медленные (>= slow_after c) попадают в slow.log
  status.set("disp", "ready")                         ручное состояние: ready | loading | busy | error | off
  status.instrument(obj, "метод", "имя", "подпись")   обернуть метод без правки его кода
  status.caption("текст")                             бегущие «титры» (то, что говорит Джарвис)
  status.ticker_text()   status.active()   status.slow_recent()   status.history("cpu")

В подписи НЕ класть текст команд пользователя (там бывают пароли): только имена действий и компонентов."""
import functools
import json
import os
import threading
import time
from collections import deque

_HERE = os.path.dirname(os.path.abspath(__file__))
CFG = {"bar": True, "slow_after": 20, "log": os.path.join(_HERE, "slow.log"), "history": 90}

LABELS = {"cmd": "команда", "smart": "4B", "disp": "диспетчер", "tts": "озвучка", "mem": "память", "ocr": "OCR"}
_lock = threading.RLock()
_items = {}                     # имя -> {"state","detail","since"}
_slow = deque(maxlen=20)        # [(время, имя, подпись, секунд)]
_hist = {}                      # метрика -> deque
_metric_fns = {}                # метрика -> функция() -> float
_caption = {"text": "", "until": 0.0}
_started = {"sampler": False, "watch": False}
_flagged = set()


def load_config(path=None):
    path = path or os.path.join(_HERE, "status.json")
    try:
        with open(path, encoding="utf-8") as f:
            CFG.update({k: v for k, v in json.load(f).items() if k in CFG})
    except Exception:
        pass
    return CFG


def _label(name):
    return LABELS.get(name.split(":")[0], name)


def set(name, state, detail=""):          # noqa: A001  (имя set осознанное)
    with _lock:
        if state == "idle":
            _items.pop(name, None)
            _flagged.discard(name)
            return
        cur = _items.get(name)
        since = cur["since"] if cur and cur["state"] == state else time.time()
        _items[name] = {"state": state, "detail": detail, "since": since, "n": 0}
        if state not in ("loading", "busy"):
            _flagged.discard(name)


def clear(name):
    with _lock:
        _items.pop(name, None)
        _flagged.discard(name)


class busy:
    """Контекст и декоратор: пометить блок занятым; если шёл дольше slow_after — записать в slow.log.
    Вложенные и параллельные блоки с одним именем считаются счётчиком: пометка снимается, когда вышел последний."""
    def __init__(self, name, detail="", state="busy"):
        self.name, self.detail, self.state = name, detail, state

    def __enter__(self):
        self.t0 = time.time()
        with _lock:
            cur = _items.get(self.name)
            if cur and cur.get("n", 0) > 0:
                cur["n"] += 1
            else:
                base = cur if cur and cur["state"] in ("ready", "off") else None
                _items[self.name] = {"state": self.state, "detail": self.detail, "since": self.t0,
                                     "n": 1, "base": base}
        return self

    def __exit__(self, et, ev, tb):
        sec = time.time() - self.t0
        with _lock:
            cur = _items.get(self.name)
            if cur and cur.get("n", 0) > 0:
                cur["n"] -= 1
                if cur["n"] == 0:
                    base = cur.get("base")
                    if base:
                        _items[self.name] = base
                    else:
                        _items.pop(self.name, None)
                    _flagged.discard(self.name)
        if sec >= CFG["slow_after"]:
            _log_slow(self.name, self.detail, sec, "завершено" + (" с ошибкой" if et else ""))
        return False

    def __call__(self, fn):
        @functools.wraps(fn)
        def w(*a, **k):
            with busy(self.name, self.detail or fn.__name__, self.state):
                return fn(*a, **k)
        return w


def instrument(obj, method, name, detail="", state="busy"):
    """Обернуть obj.method (повторно не оборачивает). False, если метода нет."""
    fn = getattr(obj, method, None)
    if fn is None or getattr(fn, "_status_wrapped", False):
        return False

    @functools.wraps(fn)
    def w(*a, **k):
        with busy(name, detail or method, state):
            return fn(*a, **k)
    w._status_wrapped = True
    try:
        setattr(obj, method, w)
    except Exception:
        return False
    return True


def snapshot():
    now = time.time()
    with _lock:
        return [(n, d["state"], d["detail"], now - d["since"]) for n, d in _items.items()]


def active():
    return [x for x in snapshot() if x[1] in ("busy", "loading")]


def ticker_text():
    """Строка статуса. Пусто, если ничего не занято."""
    parts = []
    for n, st, det, sec in sorted(active(), key=lambda x: -x[3]):
        verb = "загрузка" if st == "loading" else "занят"
        d = f": {det}" if det else ""
        parts.append(f"{_label(n)} {verb}{d} {int(sec)} с")
    return "   •   ".join(parts)

def _sec(n):
    n = int(n)
    if 11 <= n % 100 <= 14:
        return f"{n} секунд"
    return f"{n} " + {1: "секунда", 2: "секунды", 3: "секунды", 4: "секунды"}.get(n % 10, "секунд")

def describe():
    """Фраза для голоса: что сейчас занято."""
    act = sorted(active(), key=lambda x: -x[3])
    if not act:
        return "Сэр, всё свободно."
    bits = []
    for n, st, det, sec in act[:4]:
        bits.append(f"{_label(n)} {'загружается' if st == 'loading' else 'занят'}, уже {_sec(sec)} секунд")
    return "Сэр, " + "; ".join(bits) + "."


# ---- титры ----
def caption(text, seconds=None):
    text = " ".join(str(text or "").split())
    if not text:
        return
    with _lock:
        _caption["text"] = text
        _caption["until"] = time.time() + (seconds or max(4.0, min(30.0, len(text) / 12)))


def get_caption():
    with _lock:
        return _caption["text"] if time.time() < _caption["until"] else ""


def clear_caption():
    with _lock:
        _caption["until"] = 0.0


# ---- медленные операции ----
def _log_slow(name, detail, sec, note):
    row = (time.strftime("%Y-%m-%d %H:%M:%S"), name, detail, int(sec))
    with _lock:
        _slow.append(row + (note,))
    try:
        os.makedirs(os.path.dirname(CFG["log"]) or ".", exist_ok=True)
        with open(CFG["log"], "a", encoding="utf-8") as f:
            f.write(f"{row[0]}  {name}  {detail}  {int(sec)} c  ({note})\n")
    except Exception:
        pass


def slow_recent(n=3):
    with _lock:
        return list(_slow)[-n:]


def describe_slow():
    rows = slow_recent(3)
    if not rows:
        return "Сэр, медленных операций не было."
    return "Сэр, дольше всего: " + "; ".join(f"{_label(r[1])} {r[2]}, {_sec(r[3])}" for r in rows) + "."


def _watch_loop():
    while True:
        time.sleep(2.0)
        for n, st, det, sec in active():
            if sec >= CFG["slow_after"] and n not in _flagged:
                _flagged.add(n)
                _log_slow(n, det, sec, "всё ещё идёт")
                print(f"[статус] {_label(n)}: {det or st} уже {int(sec)} с")


# ---- метрики для графика ----
def add_metric(name, fn):
    with _lock:
        _metric_fns[name] = fn
        _hist.setdefault(name, deque(maxlen=CFG["history"]))


def history(name):
    with _lock:
        return list(_hist.get(name, ()))


def last(name):
    h = history(name)
    return h[-1] if h else None


def record(name, value):
    with _lock:
        _hist.setdefault(name, deque(maxlen=CFG["history"])).append(float(value))


def _sample_loop():
    while True:
        for name, fn in list(_metric_fns.items()):
            try:
                v = fn()
                if v is not None:
                    record(name, v)
            except Exception:
                pass
        time.sleep(1.0)


def start(metrics=True):
    """Запустить сторож медленных операций и (если есть psutil) сбор CPU/RAM. Повторный вызов безопасен."""
    load_config()
    if not _started["watch"]:
        _started["watch"] = True
        threading.Thread(target=_watch_loop, daemon=True, name="status-watch").start()
    if metrics and not _started["sampler"]:
        _started["sampler"] = True
        try:
            import psutil
            psutil.cpu_percent(None)
            add_metric("cpu", lambda: psutil.cpu_percent(None))
            add_metric("ram", lambda: psutil.virtual_memory().percent)
        except Exception:
            pass
        threading.Thread(target=_sample_loop, daemon=True, name="status-sample").start()
