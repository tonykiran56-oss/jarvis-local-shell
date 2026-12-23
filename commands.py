# Необязательные навыки (инструментарий) подключаются через _optional/_opt_module: если файла навыка нет,
# вместо его функций ставятся заглушки с теми же именами («навык не установлен»), остальное работает.
import glob
import importlib
import inspect
import json
import os
import random
import re
import re as _re
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime, timedelta


class _MissingModule:
    """Заглушка отсутствующего необязательного навыка: любое обращение к act_* даёт безопасную заглушку."""

    def __init__(self, name):
        self.__name__ = name

    def __getattr__(self, attr):
        if attr.startswith("__"):
            raise AttributeError(attr)
        return _missing_attr(attr)


def _missing_attr(name):
    if name.startswith("act_"):
        def act(*a, **k):
            try:
                from jarvis_audio import say_text
                say_text("Сэр, этот навык не установлен.")
            except Exception:
                print("Навык не установлен:", name)
        act.__name__ = name
        return act
    if name.isupper():
        return {}
    return lambda *a, **k: None


def _opt_module(name):
    """Модуль навыка или заглушка, если его нет в этой сборке."""
    try:
        return importlib.import_module(name)
    except ImportError as e:
        if getattr(e, "name", None) not in (name, name.split(".")[0], None) and e.name != name:
            raise                                   # нет СТОРОННЕГО пакета внутри навыка: это настоящая ошибка
        return _MissingModule(name)


def _optional(module, *names):
    m = _opt_module(module)
    return [getattr(m, n) if not isinstance(m, _MissingModule) and hasattr(m, n) else _missing_attr(n) for n in names]


# --- ядро (обязательно) ---
import winctl
import skills_manifest
import web_search
import memory_db
from procutil import INSTANCE_LOCK, NO_WINDOW, kill_pid_tree, lock_active, lock_pid
from jarvis_audio import is_speaking, say_file, say_text, stop_speaking, label
from smart_mode import smart
from smart_mode import _s as _setting
from router import Router
from skill_registry import SkillRegistry, Skill, make_action_logger
from intent import IntentLayer
from skills import macros
import context

try:
    import streamtts
except ImportError:
    streamtts = None

# --- визуализация (необязательно) ---
send_state, = _optional("orb_server", "send_state")
orb_client = _opt_module("orb_client")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
timer_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

# --- навыки как модули (необязательно) ---
status_cmd = _opt_module("skills.status_cmd")
dispatcher_cmd = _opt_module("skills.dispatcher_cmd")
gpu_cmd = _opt_module("skills.gpu_cmd")
cluster_cmd = _opt_module("skills.cluster_cmd")
docs_cmd = _opt_module("skills.docs_cmd")
audio_out = _opt_module("skills.audio_out")
vlm_cmd = _opt_module("skills.vlm_cmd")
proactive = _opt_module("skills.proactive")
winmgr = _opt_module("skills.winmgr")
procman = _opt_module("skills.procman")
tts_cmd = _opt_module("skills.tts_cmd")
screenshot = _opt_module("skills.screenshot")
browser = _opt_module("skills.browser")
sysinfo = _opt_module("skills.sysinfo")
security = _opt_module("skills.security")
selftest = _opt_module("skills.selftest")
hwctl = _opt_module("skills.hwctl")
mail = _opt_module("skills.mail")
vision = _opt_module("skills.vision")
ocr_cmd = _opt_module("skills.ocr_cmd")
uia_cmd = _opt_module("skills.uia_cmd")
look_cmd = _opt_module("skills.look_cmd")
uia_click = _opt_module("skills.uia_click")
ctx_cmd = _opt_module("skills.ctx_cmd")
tidy_cmd = _opt_module("skills.tidy_cmd")
about_cmd = _opt_module("skills.about_cmd")
more_cmd = _opt_module("skills.more_cmd")
followup_cmd = _opt_module("skills.followup_cmd")

# --- действия из навыков, которые стоят в базовом COMMANDS (необязательно) ---
(act_pause_music, act_next_track, act_prev_track, act_volume_up_media, act_volume_down_media
 ) = _optional("skills.media", "act_pause_music", "act_next_track", "act_prev_track",
               "act_volume_up_media", "act_volume_down_media")
(act_stretch, act_coffee, act_rest, act_water, act_eyes, act_air, act_food, current_meal, MEAL_TEXT
 ) = _optional("skills.health", "act_stretch", "act_coffee", "act_rest", "act_water", "act_eyes", "act_air",
               "act_food", "current_meal", "MEAL_TEXT")
(act_telegram, act_temperature, act_taskmgr, act_calc, act_notepad, act_office, act_phone, act_minimize_all,
 act_minimize, act_volume_up, act_volume_down, act_sound_on, act_sound_off, act_shutdown_pc, act_shutdown_cancel,
 act_close_window, act_fullscreen, act_devmgmt
 ) = _optional("skills.system", "act_telegram", "act_temperature", "act_taskmgr", "act_calc", "act_notepad",
               "act_office", "act_phone", "act_minimize_all", "act_minimize", "act_volume_up", "act_volume_down",
               "act_sound_on", "act_sound_off", "act_shutdown_pc", "act_shutdown_cancel", "act_close_window",
               "act_fullscreen", "act_devmgmt")
act_remember, act_recall, act_note, act_read_notes = _optional(
    "skills.memory", "act_remember", "act_recall", "act_note", "act_read_notes")
(act_music, act_weather, act_youtube, act_browser, act_film, act_market, act_news
 ) = _optional("skills.web", "act_music", "act_weather", "act_youtube", "act_browser", "act_film",
               "act_market", "act_news")
act_code_on, act_code_off, act_deep = _optional("skills.code_mode", "act_code_on", "act_code_off", "act_deep")
act_find_file, act_open_found = _optional("skills.files", "act_find_file", "act_open_found")
act_open_settings, = _optional("skills.settings_cmd", "act_open_settings")
# ===== конец блока =====
# ======================= НАСТРОЙКИ =======================
MUSIC_URLS = [
    "https://www.youtube.com/watch?v=LVbUNRwpXzw&list=PLiVejI-7fsMQjFvRDZ37LOcdxfy9i69oD",
    "https://www.youtube.com/watch?v=eUAd5f936Yg&list=RDeUAd5f936Yg&start_radio=1",
    "https://www.youtube.com/watch?v=jC-Xb4XNMlE&list=RDjC-Xb4XNMlE&start_radio=1",
]
WEATHER_URL = "https://www.google.com/search?q=%D0%BF%D0%BE%D0%B3%D0%BE%D0%B4%D0%B0+%D1%87%D0%B5%D1%80%D0%BD%D0%BE%D0%B2%D1%86%D1%8B"
FILM_URL = "https://www.youtube.com/feed/storefront"
MARKET_URLS = ["https://coinmarketcap.com/ru/", "https://cryptobubbles.net/en"]
NEWS_URL = "https://x.com/home"

VOLUME_STEP = 5

# ======================= ПАМОЩНИК ЧИСЕЛ =======================
def parse_russian_number(text):
    text = text.lower()
    words = {
        "ноль": 0, "один": 1, "одну": 1, "два": 2, "две": 2, "три": 3, "четыре": 4,
        "пять": 5, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10,
        "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14,
        "пятнадцать": 15, "шестнадцать": 16, "семнадцать": 17, "восемнадцать": 18,
        "девятнадцать": 19, "двадцать": 20, "двацать": 20, "тридцать": 30, "трицать": 30, "тритцать": 30,
        "сорок": 40, "пятьдесят": 50, "полчаса": 30, "полминуты": 30
    }
    for word in sorted(words.keys(), key=len, reverse=True):
        num = words[word]
        text = text.replace(word, str(num))
    if LANG != "ru":
        text = __import__("lang_pack")._en_numbers(text)
    return text

# ======================= ПРОГРАММЫ =======================
from apps_config import (SPECCY_PATH, SCRCPY_DIR, SCRCPY_ARGS, WPS_EXE, WPS_DIRS, WPS_EXES,
                         CHROME_PATHS, CHROME_ARGS, TELEGRAM_PATHS)

MEALS = {
    "breakfast": ((8, 0), (9, 0)),
    "lunch": ((13, 0), (14, 0)),
    "dinner": ((20, 0), (21, 0)),
}

SESSION_SECONDS = 120
_WAKE_DEFAULT = ["ассистент", "помощник", "ты тут", "ты здесь", "ты спишь"]
def _load_wake_words():
    """Слова пробуждения из settings.json (ключ wake_words, через запятую). При любой ошибке: значения по умолчанию."""
    try:
        import settings as _st
        raw = _st.get("wake_words")
        words = [w.strip().lower() for w in str(raw).split(",") if w.strip()]
        return words or list(_WAKE_DEFAULT)
    except Exception:
        return list(_WAKE_DEFAULT)


WAKE_PHRASES = _load_wake_words()   # WAKE_PHRASES[0] = основное имя

SMART_MIN_WORDS = 3
SMART_LONG_WORDS = 6

ACKS = [
    ("ack_vypolnyayu", "Выполняю, сэр."),
    ("ack_gotovo", "Готово, сэр."),
    ("Есть", "Есть."),
    ("Загружаю сэр", "Загружаю, сэр."),
    ("Запрос выполнен сэр", "Запрос выполнен, сэр."),
    ("Как пожелаете ", "Как пожелаете."),
    ("Всегда к вашим услугам сэр", "Всегда к вашим услугам, сэр."),
]

WAKE_REPLIES = [
    ("Да сэр", "Да, сэр."),
    ("Да сэр(второй)", "Да, сэр."),
    ("К вашим услугам сэр", "К вашим услугам, сэр."),
    ("Всегда к вашим услугам сэр", "Всегда к вашим услугам, сэр."),
]

_mode = "normal"
_until = 0.0
_last = {}

def _pick(key, options):
    choices = [o for o in options if o != _last.get(key)] or options
    _last[key] = random.choice(choices)
    return _last[key]

def ack():
    name, text = _pick("ack", ACKS)
    say_file(name, text)

def _first_existing(paths):
    return next((p for p in paths if os.path.exists(p)), None)

def _hidden():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)

_last_action_name = None
_last_action_func = None
_last_answer = None
_last_question = None

def set_last_action(name: str, func=None):
    global _last_action_name, _last_action_func
    _last_action_name = name
    _last_action_func = func

def set_last_answer(text: str):
    global _last_answer
    if text and text.strip():
        _last_answer = text.strip()

def set_last_question(text: str):
    global _last_question
    _last_question = text

def act_repeat():
    if _last_answer:
        say_text(_last_answer)
    else:
        say_file("ack_gotovo", "Пока нечего повторять, сэр.")

def act_what_did():
    if _last_action_name:
        say_text(f"Последнее действие: {_last_action_name}")
    elif _last_question:
        say_text(f"Последний вопрос был: {_last_question}")
    else:
        say_file("ack_gotovo", "Пока ничего не делал, сэр.")

# ======================= ЗДОРОВЬЕ =======================

# ======================= ПРИВЕТСТВИЯ =======================
def act_morning():
    say_file("morning_greet", "Доброе утро, сэр. Рад видеть вас в добром здравии.")

def act_protocol():
    say_file("wakeup_protocol", "Инициализирую протокол пробуждения.")

def act_systems():
    say_file("systems_online", "С возвращением, сэр. Энергосеть стабильна, терминалы готовы к работе.")

# ======================= САЙТЫ И БРАУЗЕРЫ =======================
def open_in_chrome(url):
    exe = _first_existing(CHROME_PATHS)
    if exe:
        subprocess.Popen([exe, *CHROME_ARGS, url])
        return True
    try:
        subprocess.Popen(["cmd", "/c", "start", "", "chrome", url], creationflags=_hidden())
        return True
    except OSError:
        print("Chrome не найден, открываю в браузере по умолчанию")
        webbrowser.open(url)
        return False
#========================== web search ===============================
def _web_tg_send(t):
    try:
        import tg_control
    except ImportError:
        return
    tg_control.send(t)   # <- имя вашей функции отправки в свой chat id

def act_web_search(text):
    say_text("Ищу, сэр.")
    r = web_search.handle_web(text, send_tg=_web_tg_send)
    say_text(r or "Не понял запрос, сэр.")


# ======================= ПРОГРАММЫ =======================

_wps_cache = None

def _find_wps():
    global _wps_cache
    if _wps_cache:
        return _wps_cache
    if os.path.exists(WPS_EXE):
        _wps_cache = WPS_EXE
        return _wps_cache
    for root in WPS_DIRS:
        for name in WPS_EXES:
            hits = glob.glob(os.path.join(root, "**", name), recursive=True)
            if hits:
                _wps_cache = hits[0]
                return _wps_cache
    return None


# ====================== в блок функций =====================
def act_open_orb():
    """Открывает сферу (визуализацию)"""
    try:
        subprocess.Popen([sys.executable, "orb_window.py"], cwd=BASE_DIR)
        say_text("Сэр, визуализация запущена.")
    except Exception as e:
        say_text("Не удалось запустить визуализацию.")
# ======================= ОКНА И ЗВУК =======================

# ======================= ВРЕМЯ И ДАТА =======================
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
          "августа", "сентября", "октября", "ноября", "декабря"]

# ===== ВСТАВИТЬ В commands.py ВМЕСТО старых act_time, act_date (act_date без изменений), act_timer, act_cancel_timer =====

def _ru_form(n, one, few, many):
    """Падеж по числу: 1 минута, 2 минуты, 5 минут, 11 минут, 21 минута."""
    n = abs(int(n))
    if 11 <= n % 100 <= 14:
        return many
    if n % 10 == 1:
        return one
    if 2 <= n % 10 <= 4:
        return few
    return many


def act_time():
    now = datetime.now()
    h, m = now.hour, now.minute
    if LANG != "ru":
        say_text(f"It is {h}:{m:02d}.")
        return
    words = ["seichas", str(h), _ru_form(h, "chas", "chasa", "chasov")]   # 21 час, 22 часа, 5 часов
    if m > 0:
        words += [str(m), _ru_form(m, "minuta", "minuty", "minut")]       # 21 минута, 32 минуты, 15 минут
    from jarvis_audio import say_assembled
    spoken = f"Сейчас {h} {_ru_form(h, 'час', 'часа', 'часов')}"
    if m > 0:
        spoken += f" {m} {_ru_form(m, 'минута', 'минуты', 'минут')}"
    say_assembled(words, spoken)
    print(f"{label()}:", f"Сейчас {h}:{m:02d}")    


_TIMER_CANCEL_STEMS = ("отмен", "отключ", "останов", "сброс", "убер", "убир")


def _implicit_timer_time(cmd):
    """«на минуту», «полчаса», «на час», «полтора часа»: время без числа. Возвращает (сколько, единица) или (None, None)."""
    if "полтора часа" in cmd or "полтора часов" in cmd:
        return 90, "мин"
    if "полчаса" in cmd:
        return 30, "мин"
    if "минуту" in cmd or "минутку" in cmd:
        return 1, "мин"
    if "секунду" in cmd:
        return 1, "сек"
    if re.search(r"\bчас\b", cmd):
        return 1, "час"
    return None, None


def _timer_stop_signal():
    try:
        timer_sock.sendto(b"stop", ("127.0.0.1", 47821))
    except Exception:
        pass


def act_timer(cmd: str):
    """Устанавливает таймер: «таймер на 5 минут», «на минуту», «на полчаса». Фразы с «отмени/отключи» отменяют."""
    global _current_timer_thread, _timer_cancel_flag

    # «отменить таймер» нельзя трактовать как «поставить таймер» (так был двойной эффект)
    if any(w.startswith(_TIMER_CANCEL_STEMS) for w in cmd.split()):
        act_cancel_timer()
        return

    cmd = parse_russian_number(cmd)
    match = re.search(r"(\d+)\s*(минут|мин|секунд|сек|час)", cmd)
    if match:
        amount, unit = int(match.group(1)), match.group(2)
    else:
        amount, unit = _implicit_timer_time(cmd)
    if not amount or amount <= 0:
        say_text("Сэр, уточните время. Например: 'таймер на 5 минут'.")  # прежний таймер не трогаем
        return

    if "час" in unit:
        seconds, label = amount * 3600, _ru_form(amount, "час", "часа", "часов")
    elif "сек" in unit:
        seconds, label = amount, _ru_form(amount, "секунду", "секунды", "секунд")
    else:
        seconds, label = amount * 60, _ru_form(amount, "минуту", "минуты", "минут")
    if LANG != "ru":
        label = ("hour" if "час" in unit else "second" if "сек" in unit else "minute") + ("" if amount == 1 else "s")
    # прежний таймер заменяем молча (раньше звучало «таймер отменён», и это путало)
    if _current_timer_thread and _current_timer_thread.is_alive():
        _timer_stop_signal()
        if _timer_cancel_flag is not None:
            _timer_cancel_flag.set()

    flag = threading.Event()          # у каждого таймера свой флаг: отмена старого не зависит от нового
    _timer_cancel_flag = flag
    try:
        timer_sock.sendto(f"timer {seconds}".encode(), ("127.0.0.1", 47821))
    except Exception as e:
        print("Не удалось отправить сигнал таймеру:", e)

    say_text(f"Таймер на {amount} {label} установлен.")

    def timer_task(my_flag=flag):
        for _ in range(seconds):
            if my_flag.is_set():
                return                # этот таймер отменён или заменён
            time.sleep(1)
        if not my_flag.is_set():
            say_text("Сэр, время вышло.")

    _current_timer_thread = threading.Thread(target=timer_task, daemon=True)
    _current_timer_thread.start()


def act_cancel_timer():
    """Отменяет текущий таймер."""
    global _timer_cancel_flag
    _timer_stop_signal()              # виджету таймера всегда
    if _timer_cancel_flag is not None and _current_timer_thread and _current_timer_thread.is_alive() \
            and not _timer_cancel_flag.is_set():
        _timer_cancel_flag.set()
        say_text("Сэр, таймер отменён.")
    else:
        say_text("Сэр, активных таймеров нет.")


def act_date():
    now = datetime.now()
    d = now.day
    m = now.month
    y = now.year
    if LANG != "ru":
        _MN = ["January","February","March","April","May","June","July","August",
               "September","October","November","December"]
        say_text(f"Today is {_MN[m-1]} {d}, {y}.")
        return
    
    # Месяцы у нас закодированы как m1...m12
    month_file = f"m{m}"
    
    words = ["seichas", str(d), month_file, str(y), "goda"]
    
    from jarvis_audio import say_assembled
    _gen = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
            "августа", "сентября", "октября", "ноября", "декабря"]
    spoken = f"Сегодня {d} {_gen[m - 1]} {y} года"
    say_assembled(words, spoken)
    print(f"{label()}:", f"Сегодня {d} числа, {m} месяца {y} года") 
    
# ======================= СВОДКА И СТАТУС =======================
def get_latest_digest():
    out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
    if not os.path.isdir(out_dir):
        return None
    files = [os.path.join(out_dir, f) for f in os.listdir(out_dir) if f.startswith("digest_") and f.endswith(".md")]
    if not files:
        return None
    return max(files, key=os.path.getctime)

def act_read_digest():
    path = get_latest_digest()
    if not path:
        say_file("ack_gotovo", "Сэр, свежих сводок пока нет. Запустите рабочий режим.")
        return

    ack()
    
    def read_task():
        try:
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
            
            lines = []
            for line in content.split('\n'):
                if line.startswith('**[') and ('[5/5]' in line or '[4/5]' in line):
                    clean_line = line.replace('**', '').strip()
                    lines.append(clean_line)
            
            if not lines:
                say_text("Сэр, важных новостей в сводке нет.")
                return
                
            top_news = lines[:3]
            text_to_say = "Сэр, главное из сводки. " + ". ".join(top_news)
            
            if len(text_to_say) > 500:
                text_to_say = text_to_say[:500] + "..."
                
            set_last_answer(text_to_say)
            say_text(text_to_say)
            
        except Exception as e:
            print("Ошибка чтения сводки:", e)
            say_file("smart_error", "Не удалось прочитать сводку.")
            
    threading.Thread(target=read_task, daemon=True).start()
    
def act_status():
    import json
    smart_status = "включён" if smart.enabled else "выключен"
    model_status = "загружена" if smart.is_running() else "не загружена"
    
    path = get_latest_digest()
    if path:
        mtime = datetime.fromtimestamp(os.path.getctime(path)).strftime("%d.%m %H:%M")
        digest_status = f"есть, от {mtime}"
    else:
        digest_status = "нет"
        
    seen_count = 0
    seen_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seen.json")
    if os.path.exists(seen_path):
        try:
            with open(seen_path, encoding="utf-8") as f:
                seen_count = len(json.load(f))
        except: pass

    text = f"Сэр. Умный режим {smart_status}, модель {model_status}. Сводка: {digest_status}. В памяти {seen_count} записей."
    set_last_answer(text)
    say_text(text)

# ======================= ПАМЯТЬ И ЗАМЕТКИ =======================

# ======================= ТАЙМЕР И БУДИЛЬНИК =======================
_current_timer_thread = None
_timer_cancel_flag = None



def start_alarm_task(hour, minute):
    """Вспомогательная функция для запуска потока будильника."""
    def alarm_task():
        while True:
            now = datetime.now()
            if now.hour == hour and now.minute == minute:
                say_file("Будильник", "Сэр, доброе утро. Время вставать.")
                break
            time.sleep(15)
            
    threading.Thread(target=alarm_task, daemon=True).start()

def act_alarm(cmd: str):
    """Устанавливает будильник на определенное время. Пример: 'будильник на 7:30' или 'на 14 30'."""
    match = re.search(r"(\d{1,2})[:\.](\d{2})", cmd)
    
    if not match:
        words = cmd.replace("будильник", "").replace("поставь", "").replace("на", "").strip().split()
        nums = []
        for w in words:
            if w.isdigit():
                nums.append(int(w))
            else:
                parsed = parse_russian_number(w)
                if parsed.isdigit():
                    nums.append(int(parsed))
                    
        if len(nums) >= 2:
            hour = nums[0]
            minute = nums[1]
            # Если час больше 23, значит, это не час, а что-то другое
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                say_text(f"Будильник на {hour:02d}:{minute:02d} установлен.")
                start_alarm_task(hour, minute)
                return
                
    if match:
        hour = int(match.group(1))
        minute = int(match.group(2))
        say_text(f"Будильник на {hour:02d}:{minute:02d} установлен.")
        start_alarm_task(hour, minute)
    else:
        say_text("Сэр, уточните время. Например: 'будильник на 14:30'.")

# ======================= ВЫКЛЮЧЕНИЕ ПК =======================


# ======================= УМНЫЙ РЕЖИМ =======================
def act_smart_on():
    smart.enabled = True
    if smart.is_running():
        say_file("smart_on_ready", "Умный режим активирован, сэр.")
        return
    say_file("Загружаю сэр", "Загружаю умный режим, это займёт немного времени.")

    def warmup():
        if smart.start():
            say_file("smart_on_ready", "Умный режим активирован, сэр.")
        else:
            if smart.blocked:
                say_file("work_busy", "Память занята рабочим режимом, подождите.")
            else:
                say_file("smart_error", "Умный режим не запустился: " + smart.error)

    threading.Thread(target=warmup, daemon=True).start()

def act_smart_off():
    smart.enabled = False
    smart.stop()
    say_file("smart_off", "Умный режим отключён, сэр.")

WORK_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "work_mode.py")

def act_work_mode():
    if lock_active(INSTANCE_LOCK):
        say_file("work_busy", "Рабочий режим уже выполняется, сэр.")
        return
    if not os.path.exists(WORK_SCRIPT):
        print("work_mode.py не найден:", WORK_SCRIPT)
        return
    ack()
    proc = subprocess.Popen([sys.executable, WORK_SCRIPT], cwd=os.path.dirname(WORK_SCRIPT),
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)

    def watch():
        code = proc.wait()
        if code == 0:
            say_file("work_done", "Сэр, рабочая сводка готова.")
        else:
            say_file("work_failed", "Рабочий режим завершился с ошибкой, смотрите output\\work_mode.log.")

    threading.Thread(target=watch, daemon=True).start()

def act_work_cancel():
    pid = lock_pid(INSTANCE_LOCK)
    if pid and lock_active(INSTANCE_LOCK):
        kill_pid_tree(pid)
        ack()
    else:
        print("Рабочий режим сейчас не запущен.")

def act_show_chat():
    ack()
    os.startfile(smart.chat_path())

_ask_epoch = 0
_ask_state = ""

INTERRUPT_WORDS = ("хватит", "тсс", "замолчи", "молчи", "помолчи", "перестань", "прекрати",
                   "отмена", "отмени", "тихо", "не то", "неправильно")
INTERRUPT_KEY = 0x13

def _is_interrupt(cmd: str) -> bool:
    words = cmd.split()
    if not words or len(words) > 4:
        return False
    return any((k in cmd) if " " in k else any(w.startswith(k) for w in words) for k in INTERRUPT_WORDS)

def act_interrupt():
    """Перебить ответ: замолчать сразу, прервать генерацию, забыть неверный ответ."""
    global _ask_epoch, _ask_state
    state = _ask_state
    _ask_epoch += 1
    _ask_state = ""
    st = _streamer
    if st is not None:
        st.cancel()
    stop_speaking() #<--- Эта функция останавливает pygame.mixer
    if state == "thinking":
        smart.abort()
    elif state == "speaking":
        smart.forget_last()
    print("(ответ прерван)")

def detect_emotion(text: str):
    text = text.lower()
    if any(word in text for word in ["устал", "тяжело", "плохо", "грустно", "устала", "болит"]):
        return "sad"
    if any(word in text for word in ["отлично", "супер", "рад", "хорошо", "класс", "круто"]):
        return "happy"
    return "neutral"

# Глобальная переменная для стримера (должна быть на уровне модуля, до функции)
_streamer = None

def _orb_think(flag):
    try:
        import orb_client
        orb_client.thinking(flag)
    except ImportError:
        pass


def _on_first_sentence():
    _orb_think(False)
    send_state("speaking")


def _answer_worker(question, epoch, deep=False):
    global _ask_state, _streamer
    emotion = detect_emotion(question)

    # 1. Если модель не запущена, сообщаем и загружаем
    if not smart.ready_for(question):
        say_file("Загружаю сэр", "Загружаю умный режим, подождите.")

    # 2. Сфера «думает»
    _orb_think(True)
    send_state("thinking")
    if deep:
        threading.Thread(target=say_text, args=("Думаю глубоко, сэр. Это займёт несколько минут.",),
                         daemon=True).start()

    # 3. Запрос к модели; обычный ответ озвучивается по предложениям, пока модель пишет
    streamer = None
    if not deep and streamtts is not None and _setting("stream_reply", True):
        streamer = streamtts.SentenceStreamer(lambda t: say_text(t, emotion), on_first=_on_first_sentence)
    _streamer = streamer
    smart.stream = streamer
    try:
        ok, answer = smart.ask(question, deep=deep)
    finally:
        smart.stream = None

    # 4. Перебили: молчим
    if epoch != _ask_epoch:
        if streamer:
            streamer.cancel()
        _orb_think(False)
        return

    if not ok:
        if streamer:
            streamer.cancel()
        _ask_state = ""
        _orb_think(False)
        if smart.blocked:
            say_file("work_busy", answer)
        else:
            say_file("smart_error", answer)
        return

    # 5. Дождаться конца уже начатой речи
    spoke = streamer.finish() if streamer else ""
    _streamer = None
    if epoch != _ask_epoch:          # перебили, пока договаривал
        _orb_think(False)
        return

    # 6. Ответ получен
    set_last_answer(answer)
    smart.log_chat(question, answer)
    _ask_state = "speaking"
    _orb_think(False)
    send_state("speaking")
    try:
        if spoke:                    # уже озвучено по предложениям; в контекст диалога кладём ответ целиком
            try:
                import context
                context.note_answer(answer)
            except Exception:
                pass
        else:
            say_text(answer, emotion)
    finally:
        send_state("idle")
        if epoch == _ask_epoch:
            _ask_state = ""

def ask_smart(question, deep=False):
    global _ask_epoch, _ask_state
    smart.last_question = question   # чистый вопрос: «подумай глубже» без повтора
    context.note_user(question)
    # Факты из памяти теперь добавляет сам smart_mode (в системную подсказку), здесь их не трогаем.
    emotion = detect_emotion(question)
    if emotion == "sad":
        question = question + " (Пользователь кажется расстроенным, ответь с сочувствием и поддержкой)."
    elif emotion == "happy":
        question = question + " (Пользователь в хорошем настроении, ответь с энтузиазмом)."

    print("Вы:", question)
    set_last_question(question)
    set_last_action(f"вопрос: {question[:70]}")

    if _ask_state:
        act_interrupt()
    _ask_epoch += 1
    _ask_state = "thinking"
    threading.Thread(target=_answer_worker, args=(question, _ask_epoch, deep), daemon=True).start()
    
def _hotkey_watch():
    if os.name != "nt":
        return
    import ctypes
    down = False
    while True:
        pressed = bool(ctypes.windll.user32.GetAsyncKeyState(INTERRUPT_KEY) & 0x8000)
        if pressed and not down and (_ask_state or is_speaking()):
            act_interrupt()
        down = pressed
        time.sleep(0.05)

# ======================= ОБЩЕНИЕ =======================
def act_hello():
    say_file("Джарвис - приветствие", "Приветствую, сэр.")

def act_thanks():
    say_file("Всегда к вашим услугам сэр", "Всегда к вашим услугам, сэр.")

def act_how_are_you():
    say_file("Мы подключены и готовы", "Мы подключены и готовы.")

# ======================= РЕЖИМЫ ПРОСЛУШИВАНИЯ =======================
def act_mode_tete():
    global _mode
    _mode = "tete"
    print("Режим: тет-а-тет (слушаю без обращения)")
    ack()

def act_mode_crowd():
    global _mode, _until
    _mode, _until = "crowd", 0.0
    print("Режим: многолюдно (обращение каждый раз)")
    ack()

def act_mode_normal():
    global _mode, _until
    _mode, _until = "normal", time.monotonic() + SESSION_SECONDS
    print("Режим: обычный")
    ack()

def act_end_session():
    global _mode, _until
    _mode, _until = "normal", 0.0
    print("Сессия закрыта, жду обращения")
    say_file("Всегда к вашим услугам сэр", "Всегда к вашим услугам, сэр.")

def act_stop():
    say_file("Отключаю питание", "Отключаю питание.")
    smart.stop()
    os._exit(0)

# ======================= СПИСОК КОМАНД =======================
COMMANDS = [
    # настройки
    (["настройк"], act_open_settings),
    #  режим кода про
    (["режим кода", "режим код", "включи код", "включить код"], act_code_on),
    (("выключ", "код"), act_code_off),
    (("отключ", "код"), act_code_off),
    (["найди файл", "найти файл", "поищи файл", "где файл"], act_find_file),
    (("открой", "найден"), act_open_found),
    (("открой", "файл"), act_open_found),
    (("подума", "глубж"), act_deep),
    (("подума", "лучш"), act_deep),
    (("подума", "хорош"), act_deep),
    (("подума", "тщател"), act_deep),
    # память и заметки
    (["запомни", "запомнить"], act_remember),
    (["что ты помнишь", "вспомни", "память"], act_recall),
    (["заметка", "запиши"], act_note),
    (["читай заметки", "мои заметки"], act_read_notes),
    # сводка и статус
    (["сводк", "дайджест", "что нового"], act_read_digest),
    (["=статус", "статус систем"], act_status),

    # 2. ОТМЕНА ТАЙМЕРА (должна быть ВЫШЕ, чем создание таймера!)
    # Добавили "подключи таймер", так как Vosk часто путает "отключи" и "подключи"
    (["отключи таймер", "отмени таймер", "стоп таймер", "отмена таймера", "подключи таймер"], act_cancel_timer),
    
    # таймеры и будильники
    (("отмен", "таймер"), act_cancel_timer),
    (("отключ", "таймер"), act_cancel_timer),
    (("останов", "таймер"), act_cancel_timer),
    (["таймер", "напомни через"], act_timer),
    (["будильник", "разбуди в"], act_alarm),
    
    # выключение
    # Добавили "чи компьютер" и "ключи компьютер", так как Vosk "съедает" первые буквы
    (["выключи компьютер", "отключи компьютер", "выключи пк", "отключи пк", "чи компьютер", "ключи компьютер", "shutdown"], act_shutdown_pc),
    (["отмена выключения", "отмени выключение", "отменить выключение"], act_shutdown_cancel),
    # умный режим
    (("умн", "выключ"), act_smart_off),
    (("умн", "отключ"), act_smart_off),
    (("умн", "включ"), act_smart_on),
    (["=чат", "переписк"], act_show_chat),
    # управление Джарвисом
    (["отключись", "выключись", "завершени", "отключение питания"], act_stop),
    (["спасибо за работу", "=отбой"], act_end_session),
    (["тет а тет", "тет-а-тет", "тэт а тэт", "наедине"], act_mode_tete),
    (["многолюдно", "много людей", "режим гостей"], act_mode_crowd),
    (["обычный режим", "нормальный режим"], act_mode_normal),
    # рабочий режим
    (("выключ", "рабочий"), act_work_cancel),
    (("отключ", "рабочий"), act_work_cancel),
    (("отмен", "рабочий"), act_work_cancel),
    (["рабочий режим", "сводк", "дайджест"], act_work_mode),
    # запасные варианты умного режима
    (("выключ", "интеллект"), act_smart_off),
    (("отключ", "интеллект"), act_smart_off),
    (("выключ", "мозг"), act_smart_off),
    (("отключ", "мозг"), act_smart_off),
    (("выключ", "режим"), act_smart_off),
    (("отключ", "режим"), act_smart_off),
    (("включ", "интеллект"), act_smart_on),
    (("включ", "мозг"), act_smart_on),
    (("включ", "режим"), act_smart_on),
    # приветствия
    (("доброе", "утро"), act_morning),
    (("протокол", "пробужден"), act_protocol),
    (("запуск", "систем"), act_systems),
    # звук и окна
    (("включ", "звук"), act_sound_on),
    (("выключ", "звук"), act_sound_off),
    (("отключ", "звук"), act_sound_off),
    (["громч"], act_volume_up),
    (["тише"], act_volume_down),
    (["закрой окно", "закрыть окно", "закрой"], act_close_window),
    (["на весь экран", "полный экран", "разверни"], act_fullscreen),
    (("сверн", "все"), act_minimize_all),
    (("рабочий", "стол"), act_minimize_all),
    (["сверн"], act_minimize),
    # управление музыкой
    (["пауза", "плей", "стоп музыка", "играть"], act_pause_music),
    (["следующий трек", "следующая песня", "переключи трек"], act_next_track),
    (["предыдущий трек", "предыдущая песня", "назад трек"], act_prev_track),
    # здоровье
    (["разминк", "зарядк", "разомнись"], act_stretch),
    (["кушать", "обед", "=еда", "ужин", "завтрак"], act_food),
    (["кофе", "=чай"], act_coffee),
    (["перерыв", "отдохнуть"], act_rest),
    (["вода", "воды", "попить"], act_water),
    (["глаз", "зрение"], act_eyes),
    (["проветри", "воздух", "духота"], act_air),
    # интернет
    (["погод"], act_weather),
    (["музык", "песн"], act_music),
    (["фильм", "кино", "сериал"], act_film),
    (["рынок", "рынк"], act_market),
    (["новост"], act_news),
    (["ютуб", "youtube"], act_youtube),
    (["браузер", "интернет", "гугл"], act_browser),
    # программы
    (["телеграм", "телега"], act_telegram),
    (("подключ", "смартфон"), act_phone),
    (("подключ", "телефон"), act_phone),
    (["офис", "wps"], act_office),
    (["температур", "speccy", "спекси"], act_temperature),
    (["диспетчер устройств", "устройства"], act_devmgmt),  # <--- Сначала проверяем устройства
    (["диспетчер задач", "диагностик", "=диспетчер"], act_taskmgr), # <--- Потом задачи
    (["калькулятор"], act_calc),
    (["блокнот"], act_notepad),
    # функций
    (["визуал", "=сфера", "=шар"], act_open_orb),
    # время
    (("который", "час"), act_time),
    (("сколько", "времени"), act_time),
    (["=время"], act_time),
    (("какое", "число"), act_date),
    (["=дата"], act_date),
    # общение
    (["привет"], act_hello),
    (["спасибо"], act_thanks),
    (["как дела"], act_how_are_you),
    # память: повтор ответа и «что ты сделал»
    (["повтори", "повторить", "ещё раз", "еще раз", "не понял"], act_repeat),
    (["что ты сделал", "что сделал", "последнее действие"], act_what_did),
    # Зрение (OCR)
    (["прочитай экран", "что на экране", "прочитай текст"], vision.act_read_screen),
]
reg = SkillRegistry()
_m_cmds, _m_hard, _m_confirm, _m_titles, _m_errors = macros.build()
# порядок = приоритет (кто выше, тот срабатывает первым)
_man = skills_manifest.apply(
    reg, os.path.join(BASE_DIR, "skills_enabled.json"),
    extra={"macros": Skill("macros", _m_cmds, _m_hard, _m_confirm, _m_titles)})
COMMANDS = reg.assemble(COMMANDS)
print(reg.report())   # при желании уберите после проверки
# Эти команды срабатывают даже без обращения и без открытой сессии
WAKE_ACTIONS = {act_morning, act_protocol, act_systems}
# Управляющие команды: выполняются всегда, даже если фраза длинная
CONTROL_ACTIONS = { act_smart_on, act_smart_off, act_stop, act_end_session,
                   act_mode_tete, act_mode_crowd, act_mode_normal, 
                   act_code_on, act_code_off, act_deep, act_find_file, act_open_found,
                   act_remember, act_recall, act_note }

# Как Джарвис называет команды, когда его спрашивают «что ты сделал»
ACTION_TITLES = {
    "stretch": "разминка", "coffee": "кофе", "rest": "перерыв", "water": "вода", "eyes": "отдых для глаз",
    "air": "проветривание", "food": "приём пищи", "morning": "приветствие", "protocol": "протокол пробуждения",
    "systems": "запуск систем", "music": "музыка", "weather": "погода", "youtube": "ютуб", "browser": "браузер",
    "film": "фильм", "market": "рынок", "news": "новости", "telegram": "телеграм", "temperature": "температура",
    "taskmgr": "диагностика", "calc": "калькулятор", "notepad": "блокнот", "office": "офис",
    "phone": "подключение смартфона", "minimize all": "свернуть все окна", "minimize": "свернуть окно",
    "volume up": "громче", "volume down": "тише", "sound on": "включить звук", "sound off": "выключить звук",
    "time": "время", "date": "дата", "smart on": "включение умного режима", "smart off": "выключение умного режима",
    "show chat": "показать чат", "work mode": "рабочий режим", "work cancel": "отмена рабочего режима",
    "hello": "приветствие", "thanks": "благодарность", "how are you": "как дела",
    "mode tete": "режим тет-а-тет", "mode crowd": "режим многолюдно", "mode normal": "обычный режим",
    "end session": "завершение сессии", "code on": "режим кода", "code off": "выключение режима кода",
    "deep": "глубокое размышление", "find file": "поиск файла",
    "open found": "открытие найденного файла",
}

try:
    import lang_pack
    COMMANDS = lang_pack.apply(COMMANDS)
    LANG = (lambda: __import__("lang_pack")._lang())()
except Exception as _e:
    print("Языковой пакет не загружен:", repr(_e))

def _titles(d):
    return {f.__name__.replace("act_", "").replace("_", " "): t for f, t in d.items()}

ACTION_TITLES.update(reg.titles())

def _kw_match(kw, words, text):
    if kw.startswith("="):
        return kw[1:] in words
    if " " in kw or "-" in kw:
        return kw in text
    return any(w.startswith(kw) for w in words)

def find_action(cmd: str):
    words = cmd.split()
    for kws, action in COMMANDS:
        if isinstance(kws, tuple):
            ok = all(_kw_match(k, words, cmd) for k in kws)
        else:
            ok = any(_kw_match(k, words, cmd) for k in kws)
        if ok:
            return action
    return None
# ======= router ==========
def _has_number(cmd: str) -> bool:
    """Есть ли в команде число или срок («на пять минут», «на минуту», «на полчаса»)."""
    try:
        cmd = parse_russian_number(cmd)  # у вас эта функция уже есть
    except Exception:
        pass
    return bool(_re.search(r"\d", cmd)) or any(
        w in cmd for w in ("минуту", "секунду", "полчаса", "полтора", "полдень", "полночь"))

_HARD = {act_stop, act_shutdown_pc} | reg.hard
_CONFIRM = {act_stop: "Завершить работу Джарвиса? Скажите: подтверждаю.",
            act_shutdown_pc: "Выключить компьютер? Скажите: подтверждаю.",
            **reg.confirm}
_SLOTS = {act_timer: "На сколько поставить таймер?",
          act_alarm: "На какое время поставить будильник?",
          act_shutdown_pc: "Через сколько минут выключить компьютер?"}
router = Router(
    find_action,
    # переспрашивать перед выполнением (ответ «подтверждаю», без ответа 15 секунд = отмена)
    hard=_HARD,
    confirm=_CONFIRM,
    # «закрой» срабатывает только в короткой фразе (до 3 слов), иначе «закрой дверь» нажмёт Alt+F4
    short_only={act_close_window, act_time, act_date},
    short_words=(5 if str(__import__("settings").get("language") or "ru").lower() == "en" else 3),
    # команды со свободным текстом: могут быть длинными, но только если команда в начале фразы
    long_ok={act_remember, act_recall, act_note, act_find_file, act_deep,
         act_timer, act_alarm, act_shutdown_pc, act_web_search, browser.act_site_search, docs_cmd.act_docs_help, 
         uia_cmd.act_uia_find, cluster_cmd.act_cluster_ask, uia_click.act_click, ctx_cmd.act_remind_this, tidy_cmd.act_note_done, 
         tidy_cmd.act_note_delete, tidy_cmd.act_plan_delete, about_cmd.act_about, look_cmd.act_look, ctx_cmd.act_remind_text, more_cmd.act_more} | _man.long_ok,         
    # без числа Джарвис задаёт один вопрос и дополняет команду ответом
    slots=_SLOTS,
    # эти команды не прерывают диалог с моделью
    keep_dialog={act_volume_up, act_volume_down, act_repeat, act_what_did, act_pause_music,
                 act_next_track, act_prev_track, act_sound_on, act_sound_off},
    has_number=_has_number,
    smart_long_words=SMART_LONG_WORDS,
    smart_min_words=SMART_MIN_WORDS,
    log_path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "output", "routing.log"),
) 
if LANG != "ru":
    router.CONFIRM_WORDS = set(router.CONFIRM_WORDS) | {"confirm", "confirmed", "yes", "proceed", "sure", "okay"}
    router.CANCEL_WORDS = set(router.CANCEL_WORDS) | {"no", "cancel", "abort", "nope"}
intent_layer = IntentLayer(
    find_action,
    {f.__name__: f for _, f in COMMANDS if callable(f)},
    blocked=_HARD | set(_CONFIRM) | {act_close_window},
    free_text={act_remember, act_recall, act_note, act_find_file, act_deep, act_web_search, uia_click.act_click,
               browser.act_site_search, cluster_cmd.act_cluster_ask, ctx_cmd.act_remind_this, tidy_cmd.act_note_done, 
               tidy_cmd.act_note_delete, tidy_cmd.act_plan_delete, about_cmd.act_about, look_cmd.act_look, ctx_cmd.act_remind_text, more_cmd.act_more},
    slots=set(_SLOTS),
    has_number=_has_number,
)
for _w in intent_layer.warnings:
    print("[intents]", _w)


def _run_action(action, text):
    err = None
    try:
        raw = action.__name__.replace("act_", "").replace("_", " ")
        set_last_action(ACTION_TITLES.get(raw, raw), action)
        context.note_action(action, text)
        if len(inspect.signature(action).parameters) > 0:
            action(text)
        else:
            action()
    except Exception as e:
        err = e
        print("Ошибка команды:", repr(e))
    reg.run_after(action, text, err)


reg.before(security.guard, critical=True)   # режим паранойи; если охранник сломался, команда глотается
reg.after(make_action_logger(os.path.join(BASE_DIR, "output", "actions.log")))
# ======================= ОБРАБОТКА ФРАЗЫ =======================
def _extend():
    global _until
    if _mode == "normal":
        _until = time.monotonic() + SESSION_SECONDS

def handle(text: str) -> None:
    text = text.strip().lower()
    if not text:
        return
    now = time.monotonic()

    woke = any(w in text for w in WAKE_PHRASES)
    cmd = text
    for w in WAKE_PHRASES:
        cmd = cmd.replace(w, " ")
    cmd = " ".join(cmd.split())
    if reg.run_before(cmd):
        return

    if _ask_state or is_speaking():
        if _is_interrupt(cmd):
            act_interrupt()
            return
        if is_speaking() or _ask_state == "speaking" or not woke:
            return
    
    # ждали подтверждения («подтверждаю») или уточнения («на десять минут»): разбираем ответ первым,
    # обращение «Джарвис» для ответа не нужно
    forced = None
    pend = router.resolve_pending(cmd, now) if cmd else None
    if pend:
        if pend[0] == "run":            # подтверждено: выполняем сохранённую команду
            forced, cmd, woke = pend[1], pend[2], True
        elif pend[0] == "redo":         # уточнили: разбираем «команда + ответ» заново
            cmd, woke = pend[1], True
        elif pend[0] == "cancel":
            say_text("Отменил, сэр.")
            return

    listening = _mode == "tete" or (_mode == "normal" and now < _until)
    dialog = smart.enabled and router.in_dialog(now)   # идёт разговор с моделью
    action = forced or (find_action(cmd) if cmd else None)
    if action is None and not forced and cmd and web_search.parse_query(cmd):
        action = act_web_search
    if not (woke or listening or dialog) and action not in WAKE_ACTIONS:
        if action is not None:
            print(f"(жду обращения: скажите «{WAKE_PHRASES[0].capitalize()}, {' '.join(cmd.split()[:3])}»)")
        return
    if not forced and cmd:
        plan = intent_layer.plan(cmd)
        if plan:
            if plan[0] == "compound":
                print("Составная команда:", " + ".join(a.__name__ for a, _ in plan[1]))
                for step_action, step_text in plan[1]:
                    _run_action(step_action, step_text)
                    time.sleep(0.4)
                _extend()
                return
            if plan[0] == "danger":
                say_text("Сэр, опасные команды я выполняю только по одной.")
                _extend()
                return
            if plan[0] == "fuzzy_ask":
                router.set_pending("confirm", plan[1], cmd, now)
                raw = plan[1].__name__.replace("act_", "").replace("_", " ")
                say_text(f"Вы имели в виду: {ACTION_TITLES.get(raw, plan[2])}? Скажите: подтверждаю.")
                _extend()
                return
            if plan[0] == "fuzzy_run":
                print(f"(синоним: «{plan[2]}»)")
                action = plan[1]
                
    verdict = ("run", forced) if forced else router.decide(cmd, action, woke, smart.enabled, now)
    router.log(cmd, verdict, woke)
    kind = verdict[0]

    if kind == "dialog_end":
        say_text("Хорошо, сэр. Слушаю команды.")
        _extend()
        return
    if kind in ("slot", "confirm"):
        router.set_pending(kind, verdict[1], cmd, now)
        say_text(verdict[2])
        _extend()
        return
    if kind == "ask":
        ask_smart(cmd)
        _extend()
        return
    if kind == "wake":
        name, reply = _pick("wake", WAKE_REPLIES)
        say_file(name, reply)
        _extend()
        return
    if kind == "unknown":
        print("(не понял команду:", cmd + ")")
        return

    action = verdict[1]
    print("Команда:", cmd)
    context.note_user(cmd)
    err = None
    try:
        if action not in (act_repeat, act_what_did, act_interrupt):
            raw = action.__name__.replace("act_", "").replace("_", " ")
            set_last_action(ACTION_TITLES.get(raw, raw), action)
            context.note_action(action, cmd)
        if len(inspect.signature(action).parameters) > 0:
            action(cmd)
        else:
            action()

    except Exception as e:
        err = e
        print("Ошибка команды:", repr(e))
    reg.run_after(action, cmd, err)

    if action not in (act_end_session, act_mode_crowd):
        _extend()

# ======================= АВТОНАПОМИНАНИЯ =======================
def smart_reminders():
    last_reminder_time = 0
    water_count = 0

    while True:
        time.sleep(60)
        now = datetime.now()
        current_hour = now.hour

        if not (8 <= current_hour < 23):
            continue

        if 8 <= current_hour < 14 and (time.time() - last_reminder_time > 3600 * 3):
            say_file("coffee", "Сэр, утренний кофе. Самое время взбодриться.")
            last_reminder_time = time.time()
            
        elif 14 <= current_hour < 20 and (time.time() - last_reminder_time > 3600 * 3):
            say_file("coffee", "Сэр, время вечернего чая. Можно немного расслабиться.")
            last_reminder_time = time.time()

        elif water_count < 8 and (time.time() - last_reminder_time > 3600 * 2):
            say_file("water", "Сэр, рекомендую выпить стакан воды.")
            last_reminder_time = time.time()
            water_count += 1

        if current_hour == 0:
            water_count = 0

def meal_scheduler():
    done = set()
    while True:
        now = datetime.now()
        meal = current_meal(now)
        key = (now.date(), meal)
        if meal and key not in done:
            done.add(key)
            say_file(meal, MEAL_TEXT[meal])
        time.sleep(20)

def start_reminders():
    proactive.start()
    threading.Thread(target=meal_scheduler, daemon=True).start()
    threading.Thread(target=_hotkey_watch, daemon=True).start()
    smart.start_watcher()
    # --- телеграм ---
    try:
        import tg_control
        tg_control.start()
    except ImportError:
        pass
    
   