r"""Пути и параметры внешних программ (Speccy, scrcpy, WPS, Chrome, Telegram) вынесены из commands.py.

Приоритет: apps_config.json (рядом с этим файлом, в .gitignore, ваши значения) > значения по умолчанию ниже
(типовые пути установки, ничего личного). Переменные Windows (%APPDATA%, %LOCALAPPDATA%) раскрываются.
При импорте ничего не пишется на диск; битый JSON не ломает запуск (берутся значения по умолчанию, сообщение в консоль).

  python apps_config.py --show     что получилось после слияния
  python apps_config.py --init     создать apps_config.json из значений по умолчанию (если его ещё нет)
"""
import json
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "apps_config.json")

DEFAULTS = {
    "speccy": {"exe_path": r"C:\Program Files\Speccy\Speccy64.exe"},
    "scrcpy": {"dir": r"C:\Program Files\scrcpy",
               "args": ["--video-bit-rate", "8M", "--turn-screen-off", "--max-size", "1920"]},
    "wps_office": {
        "exe_path": r"C:\Program Files\WPS Office\ksolaunch.exe",
        "search_dirs": [r"C:\Program Files\WPS Office", r"C:\Program Files (x86)\WPS Office",
                        r"%LOCALAPPDATA%\Kingsoft\WPS Office"],
        "executables": ["ksolaunch.exe", "wps.exe", "wpsoffice.exe"]},
    "chrome": {
        "paths": [r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                  r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                  r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"],
        "args": ["--profile-directory=Default"]},
    "telegram": {"paths": [r"%APPDATA%\Telegram Desktop\Telegram.exe",
                           r"%LOCALAPPDATA%\Telegram Desktop\Telegram.exe",
                           r"C:\Program Files\Telegram Desktop\Telegram.exe",
                           r"C:\Program Files (x86)\Telegram Desktop\Telegram.exe"]},
}


def _expand(v):
    if isinstance(v, str):
        return os.path.expandvars(v)
    if isinstance(v, list):
        return [_expand(x) for x in v]
    if isinstance(v, dict):
        return {k: _expand(x) for k, x in v.items()}
    return v


def _merge(base, over):
    """Секция целиком не заменяется: ключи из файла перекрывают только свои значения."""
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in base.items()}
    for sec, vals in (over or {}).items():
        if isinstance(vals, dict) and isinstance(out.get(sec), dict):
            for k, v in vals.items():
                if k in out[sec] and type(v) is type(out[sec][k]):      # неверный тип значения игнорируется
                    out[sec][k] = v
    return out


def load(path=None):
    path = path or CONFIG_FILE
    user = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                user = json.load(f)
            if not isinstance(user, dict):
                raise ValueError("ожидался объект JSON")
        except Exception as e:
            print(f"apps_config.json не прочитан ({e}); использую значения по умолчанию")
            user = {}
    return _expand(_merge(DEFAULTS, user))


_cfg = load()

SPECCY_PATH = _cfg["speccy"]["exe_path"]
SCRCPY_DIR = _cfg["scrcpy"]["dir"]
SCRCPY_ARGS = _cfg["scrcpy"]["args"]
WPS_EXE = _cfg["wps_office"]["exe_path"]
WPS_DIRS = _cfg["wps_office"]["search_dirs"]
WPS_EXES = tuple(_cfg["wps_office"]["executables"])
CHROME_PATHS = _cfg["chrome"]["paths"]
CHROME_ARGS = _cfg["chrome"]["args"]
TELEGRAM_PATHS = _cfg["telegram"]["paths"]


if __name__ == "__main__":
    if "--init" in sys.argv:
        if os.path.exists(CONFIG_FILE):
            print("Уже есть:", CONFIG_FILE)
        else:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(DEFAULTS, f, ensure_ascii=False, indent=2)
            print("Создан:", CONFIG_FILE)
    else:
        print(json.dumps(_cfg, ensure_ascii=False, indent=2))
