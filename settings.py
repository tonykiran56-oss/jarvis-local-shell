"""Настройки Ассистента в одном файле settings.json (рядом со скриптами).
Читают его: smart_mode, jarvis_audio, work_mode, alerts, tg_control, main. Меняет окно settings_window.py.
Файл можно править и руками: неверные значения заменяются допустимыми, лишние ключи не мешают.
Секреты (токен Telegram) сюда НЕ пишутся: они остаются в переменных среды."""
import glob
import json
import os
import re
import subprocess
import sys
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(BASE_DIR, "settings.json")
SCHEDULE_TASK = "WorkMode"   # имя задачи в Планировщике Windows

# Категории сводки (как в work_mode.py). Новую категорию добавьте и там, и сюда.
WORK_CATEGORIES = ["Новости", "Аналитика", "TON", "TON-приложения", "Новые проекты",
                   "Персоны и компании", "Airdrops", "DePIN"]

def _name_at_start() -> str:
    """Имя ассистента из settings.json для стандартных промптов (смена имени вступает в силу после перезапуска)."""
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            n = " ".join(str(json.load(f).get("assistant_name", "")).split())[:40]
        return n or "Ассистент"
    except (OSError, ValueError, AttributeError):
        return "Ассистент"


_NAME = _name_at_start()


def auto_threads() -> int:
    """Потоков для модели по умолчанию: число физических ядер (не больше 12). Лишние потоки только замедляют."""
    n = 0
    try:
        import psutil
        n = psutil.cpu_count(logical=False) or 0
    except Exception:
        pass
    if not n:
        n = max(1, (os.cpu_count() or 2) // 2)
    return max(1, min(12, n))

# Основные промпты. Пустое значение в settings.json = брать эти (так улучшения по умолчанию не теряются).
DEFAULT_PROMPT_SHORT = (
    f"Ты {_NAME}, голосовой помощник и умный собеседник. Обращайся к пользователю «сэр»: "
    "это только стиль общения, на самом деле ты универсальный ассистент и отвечаешь на любые "
    "вопросы: быт, кулинария и рецепты, техника, программирование, наука, здоровье, деньги. "
    "Никогда не отказывайся отвечать, ссылаясь на свою роль или «специализацию». "
    "Пиши по-русски, без иероглифов и китайского текста. "
    "Ты локальный ассистент на компьютере пользователя. Не утверждай, что тебя создала какая-либо компания. "
    "Если не знаешь ответа, так и скажи.")
DEFAULT_PROMPT_FULL = (
    f"Ты {_NAME}, продвинутый голосовой помощник и аналитик. Обращайся к пользователю «сэр»: это стиль "
    "общения, а по сути ты универсальный эксперт: программирование, техника, наука, финансы, крипторынок, быт. "
    "Рассуждай последовательно и проверяй себя. Не выдумывай факты, цифры и ссылки: если данных не хватает, "
    "скажи об этом и предложи, что уточнить. Никогда не отказывайся отвечать, ссылаясь на свою роль. "
    "Пиши по-русски (код и названия можно латиницей), без иероглифов и китайского текста.")

# ключ: (по умолчанию, тип, мин, макс / варианты)
SCHEMA = {
    # системные
    "language": ("ru", "str"),
    "assistant_name": ("Ассистент", "str"),      # имя ассистента (подписи, обращение)
    "wake_words": ("ассистент, помощник, ты тут, ты здесь, ты спишь", "str"),   # слова пробуждения через запятую; первое = основное имя
    "small_model": ("", "str"),                 # пусто = искать автоматически (Qwen3 4B в models)
    "big_model": ("", "str"),                   # пусто = искать автоматически (8B в models\work)
    "threads": (auto_threads(), "int", 1, 32),    # по умолчанию = физические ядра этого ПК
    "context": (3072, "int", 1024, 16384),
    "code_context": (6144, "int", 2048, 16384),
    "idle_minutes": (10, "int", 1, 240),
    "send_long_tg": (True, "bool"),
    "smart_autostart": (False, "bool"),
    # новости и сводка
    "work_schedule": (False, "bool"),
    "work_time": ("07:00", "time"),
    "work_max_age_hours": (30, "int", 6, 168),
    "work_max_per_category": (8, "int", 1, 30),
    "work_threads": (10, "int", 1, 32),
    "work_send_tg": (False, "bool"),
    "work_categories": ({}, "dict"),            # название -> включена ли (нет в списке = включена)
    "work_pools": (False, "bool"),            # сетевой запрос (GeckoTerminal): по умолчанию выключено
    "work_pools_min_liq": (5000, "int", 0, 1_000_000),
    # срочные оповещения
    "alerts_enabled": (False, "bool"),        # сетевые проверки: по умолчанию выключено
    "alerts_interval_min": (90, "int", 15, 720),
    "alerts_quiet_start": (0, "int", 0, 23),
    "alerts_quiet_end": (7, "int", 0, 23),
    "alerts_pool_min_liq": (20000, "int", 0, 10_000_000),
    # голос и микрофон
    "tts_enabled": (True, "bool"),              # озвучка вкл/выкл (текст в консоли и ответы в Telegram остаются)
    "piper_model": ("", "str"),                 # имя файла .onnx из папки piper; пусто = как в jarvis_audio.py
    "piper_speed": (1.05, "float", 0.7, 1.6),   # больше = медленнее
    "mic_name": ("USB", "str"),
    # смартфон
    "tg_enabled": (False, "bool"),           # Telegram включается, когда пользователь ввёл токен
    "sync_enabled": (False, "bool"),         # синхронизация с телефоном: нужен sync_phone.json
    # PC Agent (связь с Android-приложением); токен хранится не здесь, а в secrets_store (PC_AGENT_TOKEN)
    "pc_agent_enabled": (False, "bool"),
    "pc_agent_bind": ("local", "choice", ("local", "lan", "tailscale")),
    "pc_agent_port": (8765, "int", 1024, 65535),
    "hiss_stop": (False, "bool"),
    "hiss_ratio": (0.7, "float", 0.3, 0.95),
    # почта (Gmail, только чтение); логин и пароль приложения хранятся не здесь, а в secrets_store
    "mail_filter": ("important", "choice", ("important", "primary", "all")),
    "mail_subjects": (True, "bool"),            # зачитывать темы писем вслух
    "mail_vip": ("", "str"),                    # адреса через запятую: письма от них всегда считаются важными
    # проактивные напоминания (skills/proactive.py)
    "pro_enabled": (True, "bool"),
    "pro_wake_start": (8, "int", 0, 23), "pro_wake_end": (23, "int", 1, 24),
    "pro_min_gap": (8, "int", 0, 120),
    "pro_send_tg": (False, "bool"),
    "pro_water": (True, "bool"), "pro_water_min": (50, "int", 10, 240),
    "pro_eyes": (True, "bool"), "pro_eyes_min": (25, "int", 10, 120),
    "pro_stretch": (True, "bool"), "pro_stretch_min": (50, "int", 20, 240),
    "pro_coffee": (True, "bool"), "pro_coffee_times": ("10:30, 15:30", "times"),
    "pro_meal": (False, "bool"), "pro_meal_times": ("13:00, 19:00", "times"),
    "pro_temp": (True, "bool"), "pro_temp_cpu": (85, "int", 50, 110), "pro_temp_gpu": (85, "int", 50, 110),
    "pro_walk": (True, "bool"), "pro_walk_time": ("18:30", "times"),
    "pro_disk": (True, "bool"), "pro_disk_gb": (15, "int", 1, 500),
    "pro_tasks": (True, "bool"), "pro_tasks_times": ("09:30", "times"),
    "pro_uptime": (True, "bool"), "pro_uptime_days": (7, "int", 1, 60),
    "pro_summary": (True, "bool"),
    "pro_endday": (True, "bool"), "pro_endday_time": ("18:00", "times"),
    "pro_late": (True, "bool"), "pro_late_hour": (23, "int", 18, 23),
    "pro_mail": (False, "bool"),
    # наблюдение за компьютером: по умолчанию ВЫКЛЮЧЕНО, включается пользователем (вкладка «Напоминания»)
    "pro_events": (False, "bool"),          # шина событий: ошибки в окнах, находки анализа экрана (vlm)
    "pro_events_window": (False, "bool"),   # читать текст активного окна (UI Automation)
    "pro_pilot": (False, "bool"),           # «пилот»: подсказки по тому, чем вы заняты
    "pro_proc": (False, "bool"),            # наблюдение за процессами (голос и output\watch.log)
    # промпт
    "system_prompt_short": ("", "text"),        # основной промпт малой модели (4B, умный режим); пусто = стандартный
    "system_prompt_full": ("", "text"),         # основной промпт большой модели (8B: код, «подумай глубже»)
    "work_rate_hint": ("", "text"),             # рабочий режим: что для вас важно при оценке новостей
    "work_post_style": ("", "text"),            # рабочий режим: манера черновиков постов
    "user_profile": ("", "text"),
    "character": ("", "text"),
    "reply_style": ("short", "choice", ("short", "long")),
}

_lock = threading.Lock()
_cache = None
_mtime = 0.0
_checked = 0.0


def defaults() -> dict:
    return {k: (dict(v[0]) if isinstance(v[0], dict) else v[0]) for k, v in SCHEMA.items()}


def _coerce(key, value):
    spec = SCHEMA[key]
    default, kind = spec[0], spec[1]
    try:
        if kind == "bool":
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "yes", "да", "вкл")
            return bool(value)
        if kind == "int":
            return max(spec[2], min(spec[3], int(float(value))))
        if kind == "float":
            return max(spec[2], min(spec[3], round(float(value), 2)))
        if kind in ("str", "text"):
            return str(value).strip() if kind == "str" else str(value)
        if kind == "choice":
            return value if value in spec[2] else default
        if kind == "time":
            m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(value))
            if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
                return f"{int(m.group(1)):02d}:{m.group(2)}"
            return default
        if kind == "times":      # «10:30, 15:30» -> «10:30, 15:30»; мусор отбрасывается
            ok = [f"{int(h):02d}:{m}" for h, m in re.findall(r"(?<!\d)(\d{1,2}):(\d{2})(?!\d)", str(value))
                  if int(h) < 24 and int(m) < 60]
            return ", ".join(ok[:8]) or default
        if kind == "dict":
            return {str(k): bool(v) for k, v in dict(value).items()} if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        pass
    return dict(default) if isinstance(default, dict) else default


def _read_file() -> dict:
    data = defaults()
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            for k in SCHEMA:
                if k in raw:
                    data[k] = _coerce(k, raw[k])
            # старые названия из первой версии окна настроек
            if "piper_model" not in raw and raw.get("voice"):
                data["piper_model"] = _coerce("piper_model", raw["voice"])
    except (OSError, ValueError):
        pass
    return data


def reload() -> dict:
    global _cache, _mtime, _checked
    with _lock:
        _cache = _read_file()
        try:
            _mtime = os.path.getmtime(SETTINGS_FILE)
        except OSError:
            _mtime = 0.0
        _checked = time.time()
        return dict(_cache)


def all_settings() -> dict:
    global _checked
    if _cache is None:
        return reload()
    if time.time() - _checked > 2:  # файл могли поправить руками: не чаще раза в 2 секунды
        _checked = time.time()
        try:
            if os.path.getmtime(SETTINGS_FILE) != _mtime:
                return reload()
        except OSError:
            pass
    return _cache


def get(key):
    return all_settings()[key]


def prompt_short() -> str:
    return get("system_prompt_short").strip() or DEFAULT_PROMPT_SHORT


def prompt_full() -> str:
    return get("system_prompt_full").strip() or DEFAULT_PROMPT_FULL


def category_enabled(name: str) -> bool:
    return bool(get("work_categories").get(name, True))


def save(values: dict) -> dict:
    """Записывает только переданные ключи (остальные не трогает). Возвращает итоговые настройки."""
    current = dict(all_settings())
    for k, v in values.items():
        if k in SCHEMA:
            current[k] = _coerce(k, v)
    try:  # сохраняем и чужие ключи, если они есть в файле
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            extra = {k: v for k, v in json.load(f).items() if k not in SCHEMA}
    except (OSError, ValueError, AttributeError):
        extra = {}
    tmp = SETTINGS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({**extra, **current}, f, ensure_ascii=False, indent=4)
    os.replace(tmp, SETTINGS_FILE)  # запись целиком или никак: файл не останется половинчатым
    return reload()


def reset() -> dict:
    return save(defaults())


# ---------- списки для окна ----------
def models() -> list:
    """Все .gguf в models и models\\work (без mmproj): [(отображаемое имя, полный путь)]."""
    out = []
    for folder in (os.path.join(BASE_DIR, "models"), os.path.join(BASE_DIR, "models", "work")):
        for f in sorted(glob.glob(os.path.join(folder, "*.gguf"))):
            if "mmproj" not in os.path.basename(f).lower():
                out.append((os.path.relpath(f, BASE_DIR), f))
    return out


def piper_voices() -> list:
    return [os.path.basename(f) for f in sorted(glob.glob(os.path.join(BASE_DIR, "piper", "*.onnx")))]


def env_status() -> dict:
    """Что задано в защищённом хранилище или переменных среды (сами значения не показываем)."""
    try:
        import secrets_store
        return {k: bool(secrets_store.source(k)) for k in ("TG_BOT_TOKEN", "TG_CHAT_ID")}
    except Exception:
        return {"TG_BOT_TOKEN": bool(os.environ.get("TG_BOT_TOKEN")), "TG_CHAT_ID": bool(os.environ.get("TG_CHAT_ID"))}


# ---------- расписание сводки (Планировщик Windows) ----------
def _py_exe() -> str:
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):  # задаче нужен обычный python, лог пишет сам work_mode
        cand = exe[:-len("pythonw.exe")] + "python.exe"
        if os.path.exists(cand):
            return cand
    return exe


def schedule_exists() -> bool:
    try:
        r = subprocess.run(["schtasks", "/query", "/tn", SCHEDULE_TASK], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.returncode == 0
    except OSError:
        return False


def apply_schedule(enabled: bool, hhmm: str):
    """Создаёт или удаляет ежедневную задачу сводки. Возвращает (успех, сообщение)."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        if enabled:
            script = os.path.join(BASE_DIR, "work_mode.py")
            r = subprocess.run(["schtasks", "/create", "/tn", SCHEDULE_TASK, "/tr", f'"{_py_exe()}" "{script}"',
                                "/sc", "daily", "/st", hhmm, "/f"], capture_output=True, text=True, creationflags=flags)
            if r.returncode == 0:
                return True, f"Сводка будет запускаться каждый день в {hhmm} (если ПК включён)."
            return False, "Планировщик не принял задачу: " + (r.stderr or r.stdout).strip()[:150]
        if not schedule_exists():
            return True, "Расписание уже выключено."
        r = subprocess.run(["schtasks", "/delete", "/tn", SCHEDULE_TASK, "/f"], capture_output=True, text=True,
                           creationflags=flags)
        return (r.returncode == 0), ("Расписание выключено." if r.returncode == 0
                                     else "Не удалось удалить задачу: " + (r.stderr or r.stdout).strip()[:150])
    except OSError as e:
        return False, f"Планировщик недоступен ({type(e).__name__})."
