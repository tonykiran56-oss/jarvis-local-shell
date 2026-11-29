"""Пользовательские макросы из macros.json — только белый список действий, без shell.

Типы действий (поле "do"):
  powerplan: min|balanced|max      open_url: http(s)://, steam://, tg://
  open_app: полный путь к exe      keys: "ctrl+shift+m"
  say: текст                       wait: секунды (до 10)
  lock | sleep | monitor_off | mute | unmute | minimize_all
"""
import json
import os
import re
import subprocess
import threading
import time
import webbrowser

try:
    from jarvis_audio import say_text
except Exception:
    def say_text(t, *a, **k):
        print("Джарвис:", t)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MACROS_FILE = os.path.join(BASE_DIR, "macros.json")

PLANS = {"min": "SCHEME_MIN", "balanced": "SCHEME_BALANCED", "max": "SCHEME_MAX"}
URL_OK = re.compile(r"^(https?|steam|tg)://", re.I)
ID_OK = re.compile(r"^[a-z0-9_]{1,40}$")
KEYS_OK = re.compile(r"^[a-z0-9+_ ]{1,40}$", re.I)
SIMPLE = ("lock", "sleep", "monitor_off", "mute", "unmute", "minimize_all")
MAX_ACTIONS = 10


class Backend:
    """Исполнитель действий (подменяется в тестах)."""

    def powerplan(self, scheme):
        subprocess.run(["powercfg", "/setactive", scheme], check=False,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def open_url(self, url):
        if url.lower().startswith(("http://", "https://")):
            webbrowser.open(url)
        else:
            os.startfile(url)

    def open_app(self, path):
        os.startfile(path)

    def keys(self, combo):
        import keyboard
        keyboard.send(combo)

    def say(self, text):
        say_text(text)

    def wait(self, sec):
        time.sleep(sec)

    def simple(self, name):
        from skills import security as sec
        b = sec.backend
        {"lock": b.lock, "sleep": b.sleep, "monitor_off": b.monitor_off,
         "mute": lambda: b.mute(True), "unmute": lambda: b.mute(False),
         "minimize_all": b.minimize_all}[name]()


backend = Backend()


def load(path=None):
    """Возвращает (макросы, ошибки). Некорректные макросы пропускаются с сообщением."""
    path = path or MACROS_FILE
    errors, good = [], []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return [], []
    except Exception as e:
        return [], [f"macros.json не читается: {e}"]
    seen = set()
    for m in data.get("macros", []):
        mid = m.get("id", "?")
        err = validate(m)
        if mid in seen:
            err = err or "повтор id"
        if err:
            errors.append(f"{mid}: {err}")
            continue
        seen.add(mid)
        good.append(m)
    return good, errors


def validate(m):
    if not isinstance(m, dict) or not ID_OK.match(str(m.get("id", ""))):
        return "id: a-z, 0-9, _ (до 40)"
    trig = m.get("triggers")
    if not trig or not all(isinstance(t, str) and len(t.strip()) >= 4 for t in trig):
        return "нужны triggers (строки от 4 символов)"
    acts = m.get("actions")
    if not acts or len(acts) > MAX_ACTIONS:
        return f"actions: от 1 до {MAX_ACTIONS}"
    for a in acts:
        do = a.get("do") if isinstance(a, dict) else None
        if do == "powerplan":
            if a.get("value") not in PLANS:
                return "powerplan: min|balanced|max"
        elif do == "open_url":
            if not URL_OK.match(str(a.get("value", ""))):
                return "open_url: только http(s)/steam/tg"
        elif do == "open_app":
            v = str(a.get("value", ""))
            if not os.path.isabs(v) or not v.lower().endswith(".exe"):
                return "open_app: полный путь к .exe"
        elif do == "keys":
            if not KEYS_OK.match(str(a.get("value", ""))):
                return "keys: например ctrl+shift+m"
        elif do == "say":
            if not str(a.get("value", "")).strip():
                return "say: пустой текст"
        elif do == "wait":
            try:
                if not 0 < float(a.get("value")) <= 10:
                    return "wait: 0..10 с"
            except (TypeError, ValueError):
                return "wait: число"
        elif do in SIMPLE:
            pass
        else:
            return f"неизвестное действие: {do!r}"
    return None


def run_actions(m, be=None):
    be = be or backend
    for a in m["actions"]:
        do = a["do"]
        try:
            if do == "powerplan":
                be.powerplan(PLANS[a["value"]])
            elif do == "open_url":
                be.open_url(a["value"])
            elif do == "open_app":
                if os.path.exists(a["value"]):
                    be.open_app(a["value"])
                else:
                    be.say(f"Не нахожу программу {os.path.basename(a['value'])}.")
            elif do == "keys":
                be.keys(a["value"])
            elif do == "say":
                be.say(a["value"])
            elif do == "wait":
                be.wait(float(a["value"]))
            else:
                be.simple(do)
        except Exception as e:
            print(f"Макрос {m['id']}: шаг {do} не удался:", repr(e))


def _make_action(m):
    def act():
        threading.Thread(target=run_actions, args=(m,), daemon=True).start()
    act.__name__ = f"act_macro_{m['id']}"
    return act


def build(path=None):
    """(COMMANDS, HARD, CONFIRM, TITLES, ошибки) для commands.py."""
    macros, errors = load(path)
    cmds, hard, confirm, titles = [], set(), {}, {}
    for m in macros:
        act = _make_action(m)
        cmds.append(([t.lower() for t in m["triggers"]], act))
        titles[act] = m.get("title", m["id"])
        if m.get("hard"):
            hard.add(act)
        if m.get("confirm"):
            confirm[act] = f"{m.get('title', m['id'])}? Скажите: подтверждаю."
    for e in errors:
        print("macros.json:", e)
    return cmds, hard, confirm, titles, errors
