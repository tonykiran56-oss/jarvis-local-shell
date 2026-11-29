"""Планировщик задач Джарвиса: хранение (tasks.json) и запуск по времени.

Задача: {"id", "title", "time": "HH:MM", "days": [0..6] (0 = понедельник), "command", "enabled", "last", "once"}.
"once": true: разовая задача (напоминание из голоса), удаляется после запуска.
command — то, что вы сказали бы голосом («рабочий режим», «напомни про воду», «погода»).
Если command начинается с «say:», текст просто озвучивается («say: Пора на созвон»).

Подключение к ядру (main.py, после start_reminders()):
    import planner
    planner.start(lambda text: handle("джарвис " + text), say=say_text)
Запускается отдельным потоком, панель управления только редактирует tasks.json.
"""
import json
import os
import threading
import time
import uuid
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TASKS_FILE = os.path.join(BASE_DIR, "tasks.json")
DAY_NAMES = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
GRACE_MINUTES = 15  # если ПК был выключен или занят в нужную минуту, задача выполнится в течение 15 минут


def valid_time(text: str) -> bool:
    try:
        datetime.strptime(text.strip(), "%H:%M")
        return True
    except ValueError:
        return False


def days_label(days) -> str:
    days = sorted(set(days))
    if len(days) == 7:
        return "Ежедневно"
    if days == [0, 1, 2, 3, 4]:
        return "Будни"
    if days == [5, 6]:
        return "Выходные"
    return " ".join(DAY_NAMES[d] for d in days) if days else "—"


class TaskStore:
    def __init__(self, path: str = TASKS_FILE):
        self.path = path
        self.lock = threading.RLock()

    def load(self) -> list:
        with self.lock:
            try:
                with open(self.path, encoding="utf-8") as f:
                    data = json.load(f)
                return [t for t in data if isinstance(t, dict) and "id" in t]
            except (OSError, ValueError):
                return []

    def save(self, tasks: list) -> None:
        with self.lock:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(tasks, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)  # запись целиком: Джарвис и панель не увидят половину файла

    def add(self, title: str, time_text: str, days, command: str):
        """Возвращает (успех, сообщение)."""
        title, time_text, command = title.strip(), time_text.strip(), command.strip()
        if not title or not command:
            return False, "Нужны название и команда."
        if not valid_time(time_text):
            return False, "Время в формате ЧЧ:ММ, например 07:30."
        days = sorted({int(d) for d in days if 0 <= int(d) <= 6}) or list(range(7))
        with self.lock:
            tasks = self.load()
            tasks.append({"id": uuid.uuid4().hex[:8], "title": title, "time": time_text, "days": days,
                          "command": command, "enabled": True, "last": ""})
            self.save(tasks)
        return True, "Добавлено."

    def remove(self, task_id: str) -> None:
        with self.lock:
            self.save([t for t in self.load() if t["id"] != task_id])

    def set_enabled(self, task_id: str, enabled: bool) -> None:
        with self.lock:
            tasks = self.load()
            for t in tasks:
                if t["id"] == task_id:
                    t["enabled"] = bool(enabled)
            self.save(tasks)

    def mark_run(self, task_id: str, stamp: str) -> None:
        with self.lock:
            tasks = self.load()
            for t in tasks:
                if t["id"] == task_id:
                    t["last"] = stamp
            self.save(tasks)


def due_tasks(tasks: list, now: datetime) -> list:
    """Задачи, которые пора выполнить сейчас (с учётом дней, окна GRACE_MINUTES и отметки «уже выполнено»)."""
    out = []
    today = now.strftime("%Y-%m-%d")
    for t in tasks:
        if not t.get("enabled", True) or now.weekday() not in t.get("days", range(7)):
            continue
        try:
            hh, mm = map(int, t["time"].split(":"))
        except (KeyError, ValueError):
            continue
        planned = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        late = (now - planned).total_seconds() / 60.0
        if 0 <= late <= GRACE_MINUTES and t.get("last") != f"{today} {t['time']}":
            out.append(t)
    return out


_thread = None


def start(handler, say=None, store: TaskStore = None, interval: float = 20.0):
    """Запускает фоновую проверку. handler(text) выполняет команду как голосом, say(text) озвучивает фразу."""
    global _thread
    if _thread is not None:
        return
    store = store or TaskStore()

    def run_task(t):
        stamp = f"{datetime.now():%Y-%m-%d} {t['time']}"
        store.mark_run(t["id"], stamp)  # сначала отметка: сбой команды не должен повторять её каждые 20 секунд
        cmd = t.get("command", "")
        print(f"[планировщик] {t.get('title')}: {cmd}")
        try:
            if cmd.lower().startswith("say:"):
                if say:
                    say(cmd[4:].strip())
            else:
                handler(cmd)
        except Exception as e:
            print("[планировщик] ошибка задачи:", repr(e))
        if t.get("once"):   # разовое напоминание («напомни через час…»): после запуска удаляем
            store.remove(t["id"])

    def loop():
        while True:
            try:
                for t in due_tasks(store.load(), datetime.now()):
                    run_task(t)
            except Exception as e:
                print("[планировщик] ошибка проверки:", repr(e))
            time.sleep(interval)

    _thread = threading.Thread(target=loop, daemon=True)
    _thread.start()
