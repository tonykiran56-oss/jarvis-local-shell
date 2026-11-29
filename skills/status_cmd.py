"""Панель состояния: «что занято / что тормозило / покажи нагрузку», бегущая строка.
При загрузке навыка запускает сбор метрик, сторож медленных операций и полосу поверх экрана.
Подписи берутся только из имён компонентов; текст команд пользователя сюда не попадает."""
import os
import sys
import threading
import time

try:
    from jarvis_audio import say_text
except Exception:
    def say_text(t, *a, **k):
        print("Джарвис:", t)

import status
import statusbar

# (объект, метод, имя, подпись, состояние)
_TARGETS = [("smart_mode", "smart", "start", "smart", "загрузка 4B", "loading"),
            ("smart_mode", "smart", "_generate", "smart", "ответ", "busy"),
            ("smart_mode", "smart.disp", "start", "disp", "загрузка", "loading"),
            ("smart_mode", "smart.disp", "reply", "disp", "быстрый ответ", "busy"),
            ("memory_vec", "", "search", "mem", "поиск", "busy")]


def _resolve(mod, path):
    obj = sys.modules.get(mod)
    for part in [p for p in path.split(".") if p]:
        obj = getattr(obj, part, None) if obj is not None else None
    return obj


def instrument_all():
    """Обернуть методы моделей, если они уже созданы. Повтор безопасен. -> сколько обёрнуто сейчас."""
    n = 0
    for mod, path, meth, name, detail, state in _TARGETS:
        obj = _resolve(mod, path)
        if obj is not None and status.instrument(obj, meth, name, detail, state):
            n += 1
    return n


def _init():
    status.start()
    if status.CFG.get("bar", True):
        statusbar.start()
    instrument_all()

    def retry():                    # диспетчер и модели создаются позже: дообернуть в первые 2 минуты
        for _ in range(12):
            time.sleep(10)
            instrument_all()
    threading.Thread(target=retry, daemon=True, name="status-instr").start()


try:
    _init()
except Exception as e:
    print("[статус] не запустилось:", repr(e))


def act_busy(text=""):
    instrument_all()
    say_text(status.describe())


def act_slow(text=""):
    say_text(status.describe_slow())


def act_graph(text=""):
    if not status.history("cpu"):
        say_text("Сэр, метрик нет: не установлен psutil.")
        return
    statusbar.show_graph(15)
    c, r = status.last("cpu"), status.last("ram")
    say_text(f"Процессор {c:.0f} процентов, память {r:.0f} процентов.")


def act_bar_on(text=""):
    statusbar.set_enabled(True)
    statusbar.start()
    say_text("Строка состояния включена.")


def act_bar_off(text=""):
    statusbar.set_enabled(False)
    say_text("Строка состояния выключена.")


COMMANDS = [
    (["покажи нагрузку", "график нагрузки", "покажи график нагрузки", "нагрузка системы"], act_graph),
    (["что занято", "что грузится", "что сейчас делаешь", "чем занят", "что ты делаешь"], act_busy),
    (["что тормозило", "что зависало", "медленные операции", "почему завис", "почему тормозит"], act_slow),
    (("включи", "строку состояния"), act_bar_on),
    (("включи", "бегущую строку"), act_bar_on),
    (("покажи", "строку состояния"), act_bar_on),
    (("выключи", "строку состояния"), act_bar_off),
    (("выключи", "бегущую строку"), act_bar_off),
    (("убери", "бегущую строку"), act_bar_off),
]
TITLES = {act_graph: "показал нагрузку", act_busy: "сказал, что занято", act_slow: "назвал медленное",
          act_bar_on: "включил строку состояния", act_bar_off: "выключил строку состояния"}
