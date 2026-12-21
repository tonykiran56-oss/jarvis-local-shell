"""Самопроверка Джарвиса: команда «самопроверка». Только чтение: ничего не меняет и не удаляет.

Проверяет: зависимости Python, пути и модели (в т.ч. битые ссылки), JSON-файлы, записанные фразы (sounds),
микрофон, порты (LibreHardwareMonitor, кластер), свободное место, память, реестр навыков и контрольные фразы
(какая команда на какую фразу срабатывает). Результат: консоль, output\\selftest.txt и короткая фраза голосом.
Свои контрольные фразы: selftest_phrases.json {"фраза": "act_имя"}.
"""
import importlib.util
import json
import os
import random
import re
import shutil
import socket
import sqlite3
import threading
import time

try:
    from jarvis_audio import say_text
except Exception:
    def say_text(t, *a, **k):
        print("Ассистент:", t)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OK, WARN, FAIL, INFO = "OK", "WARN", "FAIL", "INFO"   # INFO: не ошибка (необязательное не установлено)

CORE_MODULES = ("vosk", "sounddevice", "numpy", "requests", "psutil")
OPTIONAL_MODULES = ("pycaw", "comtypes", "keyboard", "win32api", "PySide6", "rapidocr_onnxruntime", "huggingface_hub")
JSON_FILES = ("settings.json", "macros.json", "sites.json", "processes.json", "tasks.json", "cluster.json", "intents.json")
SOUND_EXT = (".wav", ".mp3", ".ogg", ".flac")
# фраза -> имя действия, которое ДОЛЖНО сработать (ловит поломку порядка навыков)
PHRASE_TESTS = {
    "режим паранойи": "act_paranoia_on",
    "отбой паранойи": "act_paranoia_off",
    "какое число": "act_date",
    "который час": "act_time",
    "диспетчер задач": "act_taskmgr",
    "наушники": "act_audio_headphones",
    "колонки": "act_audio_speakers",
    "кластер статус": "act_cluster_status",
    "таймер на пять минут": "act_timer",
}


def _res(status, name, text=""):
    return (status, name, text)


def _json_ok(path):
    try:
        with open(path, encoding="utf-8") as f:
            json.load(f)
        return None
    except FileNotFoundError:
        return "нет файла"
    except Exception as e:
        return f"не читается: {e}"


# ---------------- отдельные проверки ----------------
def check_modules():
    out = []
    for m in CORE_MODULES:
        out.append(_res(OK if importlib.util.find_spec(m) else FAIL, f"модуль {m}"))
    for m in OPTIONAL_MODULES:
        if not importlib.util.find_spec(m):
            out.append(_res(INFO, f"модуль {m}", "не установлен (необязательный: часть навыков недоступна)"))
    return out


def check_json(base=BASE_DIR):
    out = []
    for name in JSON_FILES:
        path = os.path.join(base, name)
        err = _json_ok(path)
        if err == "нет файла":
            if name in ("settings.json", "macros.json"):
                out.append(_res(INFO, name, "нет файла (создаётся при первом сохранении настроек)"))
        elif err:
            out.append(_res(FAIL, name, err))
    return out


def check_paths(base=BASE_DIR, find_model=None, find_kobold=None):
    out = []
    vosk = os.path.join(base, "model")
    out.append(_res(OK if os.path.isdir(os.path.join(vosk, "am")) else FAIL, "модель Vosk (папка model)"))
    for label, prof in (("быстрая модель (chat)", "chat"), ("модель кода/глубокая (code)", "code")):
        if find_model:
            path = find_model(prof)
            if not path:
                out.append(_res(INFO, label, "не установлена (необязательно): Настройки → Системные → «Модели»"))
            elif not os.path.isfile(path):   # у битой ссылки isfile = False
                out.append(_res(FAIL, label, f"путь не существует или ссылка битая: {path}"))
            else:
                out.append(_res(OK, label, f"{os.path.basename(path)}, {os.path.getsize(path) / 1e9:.1f} ГБ"))
    if find_kobold:
        out.append(_res(OK, "KoboldCpp (exe)") if find_kobold() else
                    _res(INFO, "KoboldCpp (exe)", "не установлен (нужен для умного режима): Настройки → Системные → «Модели»"))
    try:
        os.makedirs(os.path.join(base, "output"), exist_ok=True)
        probe = os.path.join(base, "output", ".selftest_probe")
        with open(probe, "w") as f:
            f.write("x")
        os.remove(probe)
        out.append(_res(OK, "папка output доступна для записи"))
    except OSError as e:
        out.append(_res(FAIL, "папка output", str(e)))
    return out


def check_disk(paths, warn_gb=5.0):
    out, seen = [], set()
    for p in paths:
        drive = os.path.splitdrive(os.path.abspath(p))[0] or "/"
        if drive in seen or not os.path.exists(p):
            continue
        seen.add(drive)
        free = shutil.disk_usage(p).free / 1e9
        out.append(_res(WARN if free < warn_gb else OK, f"диск {drive}", f"свободно {free:.1f} ГБ"))
    return out


def check_sounds(base=BASE_DIR):
    """Какие записанные фразы вызываются в коде (say_file("имя", ...)), но файла нет: в этих местах будет тишина."""
    sdir = os.path.join(base, "sounds")
    if not os.path.isdir(sdir):
        return [_res(WARN, "папка sounds", "нет папки")]
    have = {os.path.splitext(f)[0].lower() for f in os.listdir(sdir) if f.lower().endswith(SOUND_EXT)}
    pat = re.compile(r"say_file\(\s*[\"']([^\"']+)[\"']")
    used = {}
    for folder in (base, os.path.join(base, "skills")):
        if not os.path.isdir(folder):
            continue
        for fn in os.listdir(folder):
            if fn.endswith(".py") and fn not in ("selftest.py", "gen_voice.py"):   # там только примеры
                try:
                    with open(os.path.join(folder, fn), encoding="utf-8", errors="replace") as f:
                        for name in pat.findall(f.read()):
                            used.setdefault(name, fn)
                except OSError:
                    pass
    used = {n: f for n, f in used.items() if n not in ("имя", "имя_файла")}
    missing = sorted((n, f) for n, f in used.items() if n.lower() not in have)
    if missing and not (have & {n.lower() for n in used}):
        return [_res(INFO, "записанные фразы", "в этой сборке их нет: ответы озвучивает голос Piper")]
    if missing:
        shown = ", ".join(f"{n} ({f})" for n, f in missing[:8])
        return [_res(WARN, "записанные фразы", f"нет файлов для {len(missing)} из {len(used)}: {shown}")]
    return [_res(OK, "записанные фразы", f"{len(used)} используется, все файлы есть")]


def check_mic(mic_name="USB"):
    if not importlib.util.find_spec("sounddevice"):
        return []
    try:
        import sounddevice as sd
        names = [d["name"] for d in sd.query_devices() if d["max_input_channels"] > 0]
    except Exception as e:
        return [_res(FAIL, "микрофон", f"не удалось опросить устройства: {e}")]
    hit = [n for n in names if mic_name.lower() in n.lower()]
    return [_res(OK if hit else FAIL, "микрофон", hit[0] if hit else f"нет устройства с «{mic_name}» в названии")]


def _port_open(host, port, timeout=1.5):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def check_services(cluster_config=None, rpc_reachable=None):
    out = []
    out.append(_res(OK if _port_open("127.0.0.1", 8085) else INFO, "LibreHardwareMonitor (localhost:8085)",
                    "" if _port_open("127.0.0.1", 8085) else "не запущен: температуры недоступны"))
    if cluster_config:
        cfg, why = cluster_config()
        if cfg is None:
            out.append(_res(OK, "кластер", why))
        elif rpc_reachable and not rpc_reachable(cfg["rpc"]):
            out.append(_res(WARN, "кластер", f"второй ПК {cfg['rpc']} не отвечает"))
        else:
            out.append(_res(OK, "кластер", f"настроен, второй ПК отвечает ({cfg['rpc']})"))
    return out


def check_memory(base=BASE_DIR):
    path = os.path.join(base, "memory.db")
    if not os.path.exists(path):
        return [_res(INFO, "memory.db", "нет файла (создаётся, когда ассистент что-то запомнит)")]
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        n = con.execute("select count(*) from sqlite_master where type='table'").fetchone()[0]
        con.close()
        return [_res(OK, "memory.db", f"открывается, таблиц: {n}")]
    except sqlite3.Error as e:
        return [_res(FAIL, "memory.db", str(e))]


def check_registry(cmd_mod, extra_phrases_path=None):
    """cmd_mod: модуль commands (reg, COMMANDS, find_action, ACTION_TITLES)."""
    out = []
    reg = getattr(cmd_mod, "reg", None)
    if reg is not None:
        if reg.errors:
            out += [_res(FAIL, "реестр", e) for e in reg.errors]
        if reg.notes:
            out += [_res(WARN, "реестр", n) for n in reg.notes]
        out.append(_res(OK, "реестр навыков", f"команд: {len(reg.commands)}"))
    bad = [a for _, a in cmd_mod.COMMANDS if not callable(a)]
    if bad:
        out.append(_res(FAIL, "COMMANDS", f"{len(bad)} записей с неисполняемым действием"))
    tests = dict(PHRASE_TESTS)
    if extra_phrases_path and os.path.exists(extra_phrases_path):
        try:
            with open(extra_phrases_path, encoding="utf-8") as f:
                tests.update(json.load(f))
        except Exception as e:
            out.append(_res(WARN, "selftest_phrases.json", f"не читается: {e}"))
    names = {a.__name__ for _, a in cmd_mod.COMMANDS if callable(a)}
    wrong, skipped = [], 0
    for phrase, want in tests.items():
        if want not in names:
            skipped += 1      # такого навыка нет в этой сборке
            continue
        got = cmd_mod.find_action(phrase)
        if got is None or got.__name__ != want:
            wrong.append(f"«{phrase}» -> {getattr(got, '__name__', None)} (ожидалось {want})")
    if wrong:
        out += [_res(WARN, "контрольные фразы", w) for w in wrong]
    else:
        out.append(_res(OK, "контрольные фразы", f"{len(tests) - skipped} верно, пропущено {skipped}"))
    return out


# ---------------- запуск ----------------
def _safe(label, fn, *args):
    """Сбой самой проверки не должен ронять самопроверку: он сам становится ошибкой в отчёте."""
    try:
        return fn(*args)
    except Exception as e:
        return [_res(FAIL, f"проверка «{label}» сломалась", f"{type(e).__name__}: {e}")]


def run_all(cmd_mod=None, smart_mod=None, base=BASE_DIR, mic_name="USB"):
    results = []
    find_model = getattr(smart_mod, "find_model", None)
    results += _safe("модули", check_modules)
    results += _safe("json", check_json, base)
    results += _safe("пути", check_paths, base, find_model, getattr(smart_mod, "find_kobold", None))
    drives = [base]
    if find_model:
        try:
            drives += [p for p in (find_model("chat"), find_model("code")) if p]
        except Exception:
            pass
    results += _safe("диски", check_disk, drives)
    results += _safe("sounds", check_sounds, base)
    results += _safe("микрофон", check_mic, mic_name)
    results += _safe("сервисы", check_services, getattr(smart_mod, "cluster_config", None),
                     getattr(smart_mod, "rpc_reachable", None))
    results += _safe("память", check_memory, base)
    if cmd_mod is not None:
        results += _safe("реестр", check_registry, cmd_mod, os.path.join(base, "selftest_phrases.json"))
    return results


def format_report(results):
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    lines = [f"Самопроверка, {stamp}", ""]
    for status, name, text in results:
        lines.append(f"[{status:4}] {name}" + (f": {text}" if text else ""))
    n_warn = sum(1 for r in results if r[0] == WARN)
    n_fail = sum(1 for r in results if r[0] == FAIL)
    n_info = sum(1 for r in results if r[0] == INFO)
    lines += ["", f"Итого: проверок {len(results)}, предупреждений {n_warn}, ошибок {n_fail}"
                  + (f", сведений {n_info}" if n_info else "")]
    return "\n".join(lines), n_warn, n_fail


def _run_and_say():
    try:
        import commands as cmd_mod
    except Exception:
        cmd_mod = None
    try:
        import smart_mode as smart_mod
    except Exception:
        smart_mod = None
    mic = "USB"
    try:
        import settings
        mic = settings.get("mic_name") or "USB"
    except Exception:
        pass
    results = run_all(cmd_mod, smart_mod, BASE_DIR, mic)
    text, n_warn, n_fail = format_report(results)
    print(text)
    path = os.path.join(BASE_DIR, "output", "selftest.txt")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    except OSError:
        pass
    if not n_fail and not n_warn:
        _say_random(SELFTEST_END_PHRASES)       # «Проверка завершена.» и всё
        return
    worst = [name for s, name, _ in results if s == FAIL][:2] or [name for s, name, _ in results if s == WARN][:2]
    _say_random(SELFTEST_END_PHRASES)
    say_text(f"Ошибок {n_fail}, предупреждений {n_warn}. Главное: {', '.join(worst)}. "
             f"Подробности в файле selftest.")


# Записанные фразы (sounds\*.wav). Если файла нет, говорится запасной текст голосом Piper.
SELFTEST_START_PHRASES = [
    ("Начинаю диагностику системы (второй)", "Начинаю диагностику системы, сэр."),
    ("Отключаю питание, начинаю диагностику системы", "Начинаю диагностику системы, сэр."),
    ("Начинаю автоматическую сборку", "Начинаю самопроверку, сэр."),
]
SELFTEST_END_PHRASES = [
    ("Проверка завершена", "Проверка завершена."),
]


def _say_random(pairs):
    name, backup = random.choice(pairs)
    try:
        from jarvis_audio import say_file
        say_file(name, backup)
    except Exception:
        say_text(backup)


def act_selftest():
    _say_random(SELFTEST_START_PHRASES)
    threading.Thread(target=_run_and_say, daemon=True).start()


COMMANDS = [
    # Vosk слышит «самопроверка» как «сама/само/сам проверка»
    (["самопроверк", "самотест", "сама проверк", "само проверк", "сам проверк",
      "убедись что все работает", "убедись что всё работает"], act_selftest),
    (("проверь", "систему"), act_selftest),
    (("проверь", "навыки"), act_selftest),
]
TITLES = {act_selftest: "самопроверка"}

if __name__ == "__main__":
    text, _, _ = format_report(run_all(None, None, BASE_DIR))
    print(text)
