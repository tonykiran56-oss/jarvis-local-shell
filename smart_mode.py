"""Умный режим: KoboldCpp + Qwen3. Модель запускается по требованию и выгружается после простоя.
Два профиля:
  chat — Qwen3 4B (обычные вопросы, быстро);
  code — Qwen3 8B из models\\work (код и «подумай глубже»; медленнее, ест около 6 ГБ памяти).
Режим «кластер» (необязательный, cluster.json): «подумай глубже» считает llama-server на главном ПК
вместе с rpc-server на втором ПК (только частная сеть); при любой неполадке откат на локальную 8B.
Безопасность: ответ модели только озвучивается, пишется в лог/файл и уходит в Telegram как текст.
Он никогда не исполняется как команда или программа."""
import atexit
import glob
import ipaddress
import json
import os
import re
import socket
import subprocess
import threading
import time
from datetime import datetime

import requests

try:
    import settings  # settings.json: модели, потоки, промпт и т.д. (меняются в окне настроек)
except Exception:
    settings = None

from procutil import (BELOW_NORMAL, MODEL_LOCK, NO_WINDOW, attach_to_job, available_ram_gb,
                      kill_tree, lock_active)

def _s(key, default):
    """Значение из settings.json; если файла или модуля нет — запасное из констант ниже."""
    try:
        return settings.get(key) if settings else default
    except Exception:
        return default


try:
    import dispatcher as _disp_mod   # быстрый диспетчер (Qwen2.5-1.5B); без файла работает как раньше
except Exception as _e:
    _disp_mod = None
    print("[диспетчер] модуль недоступен:", type(_e).__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
KOBOLD_EXE = ""            # пусто = искать koboldcpp*.exe рядом со скриптом (подойдёт и koboldcpp-nocuda.exe)
MODELS_DIR = os.path.join(BASE_DIR, "models")
MODEL_FILE = ""            # пусто = искать в папке models (сначала файл с qwen3 и 4b в имени)
CODE_MODEL_FILE = ""       # пусто = искать файл с 8b в models\work, затем в models
PORT = 5001
URL = f"http://127.0.0.1:{PORT}"
GENKEY = "JARVIS_SMART"
THREADS = settings.auto_threads() if settings and hasattr(settings, "auto_threads") else 4   # запасное значение: физические ядра
CONTEXT = 3072             # обычный профиль
CODE_CONTEXT = 6144        # профиль кода: места хватает и на длинные рассуждения
MAX_TOKENS = 120           # длина обычного ответа (≈ 2–3 предложения)
LONG_MAX_TOKENS = 380      # рецепты, инструкции и «расскажи подробно»
LONG_CLEAN_LIMIT = 1200
CODE_MAX_TOKENS = 800      # ответ с кодом (на 8B это около 4–5 минут)
DEEP_THINK_TOKENS = 1500   # сколько токенов даём «размышлению»
DEEP_ANSWER_TOKENS = 500   # и сколько итоговому ответу
SPOKEN_LIMIT = 600         # сколько символов длинного ответа Джарвис произнесёт вслух
MIN_FREE_RAM_GB_CODE = 7   # 8B Q4 занимает около 6 ГБ: меньше свободной памяти не стартуем
LONG_HINTS = ("рецепт", "как приготов", "как сделать", "как испечь", "как установ", "как настро",
              "расскажи", "объясни", "подробн", "инструкц", "пошагов", "что делать")
EXTRA_ARGS = []            # например ["--usevulkan"], если хотите считать на видеокарте AMD
LOAD_TIMEOUT = 180
CODE_LOAD_TIMEOUT = 300    # 8B с HDD грузится дольше
GEN_TIMEOUT = 240
CODE_GEN_TIMEOUT = 900
DEEP_GEN_TIMEOUT = 1800
IDLE_TIMEOUT = 600         # через сколько секунд простоя выгружать модель из памяти
CHAT_LOG = os.path.join(BASE_DIR, "chat.log")
OUT_DIR = os.path.join(BASE_DIR, "output")
SEND_LONG_TO_TELEGRAM = True   # полные ответы режима кода и «подумай глубже» дублировать в Telegram

IDENTITY = ("Ты Джарвис, голосовой помощник и умный собеседник. Обращайся к пользователю «сэр»: "
            "это только стиль общения, на самом деле ты универсальный ассистент и отвечаешь на любые "
            "вопросы: быт, кулинария и рецепты, техника, программирование, наука, здоровье, деньги. "
            "Никогда не отказывайся отвечать, ссылаясь на свою роль или «специализацию». "
            "Пиши по-русски, без иероглифов и китайского текста. "
            "Ты работаешь локально на компьютере пользователя. У тебя нет текущих данных: погоды, "
            "времени, курсов валют, новостей. Не называй их цифры. Если спрашивают такое, скажи, что "
            "не знаешь, и предложи спросить напрямую, например «какая погода». "
            "Если не знаешь ответа, так и скажи, ничего не выдумывай.")
CHAT_FORMAT = "Отвечай связным текстом, без списков, markdown и эмодзи."
SHORT_STYLE = "Отвечай коротко: 1–3 предложения."
LONG_STYLE = ("Ответь подробно, но для голосового ответа: до 8 предложений связным текстом. "
              "Если это рецепт, назови основные ингредиенты и шаги по порядку.")
CODE_STYLE = ("Сейчас ты помогаешь с программированием. Сначала одно-два предложения по сути, затем рабочий код "
              "в блоке ``` с указанием языка, затем коротко, как запускать. Код только безопасный: "
              "ничего не удаляет, не отправляет данные наружу и не скачивает программы.")
DEEP_STYLE = ("Реши задачу тщательно и проверь себя. В конце дай итог: сначала вывод в 2–3 предложениях, "
              "затем при необходимости подробности. Если нужен код, пиши его в блоке ```.")
# Ответы-отказы не запоминаем: иначе модель увидит свой отказ в истории и будет повторять его
REFUSAL_RE = re.compile(r"^(я не |не могу|к сожалению|извин|простите|как (ии|искусственный))", re.I)

# Китайские, японские, корейские символы: маленькая модель иногда «съезжает» на них в конце ответа
_FOREIGN = re.compile("[　-〿぀-ヿ㐀-䶿一-鿿가-힯＀-￯]")


# ---------- режим «кластер» ----------
CLUSTER_FILE = os.path.join(BASE_DIR, "cluster.json")
CLUSTER_DEFAULTS = {
    "enabled": False,
    "exe": r"C:\llama_vulkan\llama-server.exe",
    "model": r"E:\jarvis_models\gemma-4-26B-A4B-it-UD-Q4_K_M.gguf",
    "rpc": "",                 # адрес rpc-server второго ПК, например "ip pc 2" (только частная сеть)
    "port": 5002,              # локальный порт llama-server (слушает только 127.0.0.1)
    "ctx": 8192,
    "threads": 14,
    "device": "",              # необязательно: имя из «llama-cli --rpc ... --list-devices»
    "ngl": "",                 # необязательно: число слоёв на устройствах (пусто = решает сама сборка)
    "ts": "",                  # необязательно: пропорции между устройствами, например "9,11"
    "max_tokens": 2500,
    "temperature": 0.6,
    "load_timeout": 900,       # загрузка 17 ГБ с передачей части по сети
    "gen_timeout": 1800,
    "idle_minutes": 5,         # выгрузка кластера по простою (память тяжёлая)
    "min_free_ram_gb": 7,
}
_RPC_RE = re.compile(r"^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3}):(\d{2,5})$")
_TS_RE = re.compile(r"^[0-9.,]{1,40}$")
_DEV_RE = re.compile(r"^[A-Za-z0-9_\[\]:.,-]{1,80}$")
_TAILSCALE = ipaddress.ip_network("100.64.0.0/10")


def _cluster_raw():
    cfg = dict(CLUSTER_DEFAULTS)
    try:
        with open(CLUSTER_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if k in CLUSTER_DEFAULTS})
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        print("cluster.json не читается:", e)
    return cfg


def cluster_config():
    """(настройки, None) или (None, причина). Все значения проверяются: в команду попадает только проверенное."""
    cfg = _cluster_raw()
    if not cfg["enabled"]:
        return None, "режим кластер выключен"
    m = _RPC_RE.match(str(cfg["rpc"]).strip())
    if not m:
        return None, "в cluster.json не указан rpc (пример:ip pc 2)"
    try:
        ip = ipaddress.ip_address(".".join(m.group(i) for i in range(1, 5)))
    except ValueError:
        return None, "rpc: неверный IP-адрес"
    if not (ip.is_private or ip in _TAILSCALE):
        return None, "rpc: разрешены только адреса частной сети (LAN или Tailscale)"
    port = int(m.group(5))
    if not 1024 <= port <= 65535:
        return None, "rpc: порт 1024–65535"
    cfg["rpc"] = f"{ip}:{port}"
    for key in ("exe", "model"):
        if not os.path.isfile(str(cfg[key])):
            return None, f"не найден файл {key}: {cfg[key]}"
    try:
        for key, lo, hi in (("port", 1024, 65535), ("ctx", 1024, 65536), ("threads", 1, 128),
                            ("max_tokens", 64, 8000), ("load_timeout", 30, 3600),
                            ("gen_timeout", 60, 7200), ("idle_minutes", 1, 240), ("min_free_ram_gb", 1, 64)):
            cfg[key] = int(cfg[key])
            if not lo <= cfg[key] <= hi:
                return None, f"{key}: допустимо {lo}–{hi}"
        cfg["temperature"] = min(max(float(cfg["temperature"]), 0.0), 1.5)
    except (TypeError, ValueError):
        return None, "числовые поля cluster.json заданы неверно"
    cfg["ngl"] = str(cfg["ngl"]).strip()
    cfg["ts"] = str(cfg["ts"]).strip()
    cfg["device"] = str(cfg["device"]).strip()
    if cfg["ngl"] and not cfg["ngl"].isdigit():
        return None, "ngl: только число или пусто"
    if cfg["ts"] and not _TS_RE.match(cfg["ts"]):
        return None, "ts: например 9,11"
    if cfg["device"] and not _DEV_RE.match(cfg["device"]):
        return None, "device: недопустимые символы"
    return cfg, None


def rpc_reachable(addr: str, timeout: float = 2.0) -> bool:
    host, port = addr.rsplit(":", 1)
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def set_cluster_enabled(flag: bool) -> bool:
    cfg = _cluster_raw()
    cfg["enabled"] = bool(flag)
    try:
        tmp = CLUSTER_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CLUSTER_FILE)
        return True
    except OSError as e:
        print("cluster.json: не удалось записать:", e)
        return False


def cluster_status() -> str:
    cfg, why = cluster_config()
    if not cfg:
        return f"Кластер недоступен: {why}."
    if not rpc_reachable(cfg["rpc"]):
        return "Кластер включён, но второй ПК не отвечает."
    state = "загружена" if smart.cluster_running() else "не загружена"
    return f"Кластер готов, второй ПК отвечает, модель {state}."


# ---------- поиск файлов ----------
# ---------- ускорение на видеокарте (llama-server с Vulkan вместо KoboldCpp на процессоре) ----------
GPU_FILE = os.path.join(BASE_DIR, "gpu.json")
GPU_DEFAULTS = {
    "enabled": False,
    "exe": r"C:\llama_vulkan\llama-server.exe",
    "port": 5003,              # локальный порт (слушает только 127.0.0.1)
    "threads": 14,             # потоки процессора для слоёв, оставшихся не на видеокарте
    "ngl_chat": [99, 30, 0],   # сколько слоёв отдать видеокарте для лёгкой модели; при нехватке видеопамяти пробуется следующее
    "ngl_code": [20, 14, 0],   # то же для 8B (RX 550 4 ГБ: целиком 8B не влезает)
    "ctx_cap": 4096,           # потолок контекста на GPU (KV-кэш занимает видеопамять)
    "load_timeout": 400,
}


def _gpu_raw():
    cfg = dict(GPU_DEFAULTS)
    try:
        with open(GPU_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if k in GPU_DEFAULTS})
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        print("gpu.json не читается:", e)
    return cfg


def gpu_config():
    """Проверенные настройки или None (выключено или что-то не так: тогда работает KoboldCpp на процессоре)."""
    cfg = _gpu_raw()
    if not cfg["enabled"]:
        return None
    if not os.path.isfile(str(cfg["exe"])):
        print("[gpu] не найден llama-server:", cfg["exe"])
        return None
    try:
        for key, lo, hi in (("port", 1024, 65535), ("threads", 1, 128), ("ctx_cap", 1024, 65536),
                            ("load_timeout", 30, 3600)):
            cfg[key] = int(cfg[key])
            if not lo <= cfg[key] <= hi:
                raise ValueError(key)
        for key in ("ngl_chat", "ngl_code"):
            lst = [int(x) for x in cfg[key]]
            if not lst or any(not 0 <= x <= 200 for x in lst):
                raise ValueError(key)
            cfg[key] = lst
    except (TypeError, ValueError) as e:
        print("[gpu] gpu.json: неверное значение:", e)
        return None
    return cfg


def set_gpu_enabled(flag: bool) -> bool:
    cfg = _gpu_raw()
    cfg["enabled"] = bool(flag)
    try:
        tmp = GPU_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, GPU_FILE)
        return True
    except OSError as e:
        print("gpu.json: не удалось записать:", e)
        return False


def find_kobold():
    if KOBOLD_EXE and os.path.isfile(KOBOLD_EXE):
        return KOBOLD_EXE
    exact = os.path.join(BASE_DIR, "koboldcpp.exe")
    if os.path.isfile(exact):
        return exact
    hits = sorted(glob.glob(os.path.join(BASE_DIR, "koboldcpp*.exe")))
    return hits[0] if hits else None


def _ggufs(*folders):
    out = []
    for folder in folders:
        out += [f for f in sorted(glob.glob(os.path.join(folder, "*.gguf")))
                if "mmproj" not in os.path.basename(f).lower()]
    return out


def find_model(profile: str = "chat"):
    if profile == "code":
        chosen = _s("big_model", "") or CODE_MODEL_FILE
        if chosen and os.path.isfile(chosen):
            return chosen
        for f in _ggufs(os.path.join(MODELS_DIR, "work"), MODELS_DIR):
            if "8b" in os.path.basename(f).lower():
                return f
        return None
    chosen = _s("small_model", "") or MODEL_FILE
    if chosen and os.path.isfile(chosen):
        return chosen
    files = _ggufs(MODELS_DIR, os.path.join(BASE_DIR, "model"), BASE_DIR)  # model — папка Vosk, но проверим и её
    for f in files:
        n = os.path.basename(f).lower()
        if "qwen3" in n and "4b" in n:
            return f
    small = [f for f in files if "8b" not in os.path.basename(f).lower()]  # 8B обычному режиму не отдаём
    return (small or files or [None])[0]


# ---------- очистка текста ----------
def strip_think(text: str) -> str:
    """Убирает блок рассуждений. Открывающего <think> может не быть: он уже стоит в запросе."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    if "</think>" in text:
        text = text.rsplit("</think>", 1)[1]
    return text.replace("<|im_end|>", "").strip()


def clean(text: str, limit: int = 420) -> str:
    text = strip_think(text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"[*_`#>~]+", "", text)
    m = _FOREIGN.search(text)
    if m:  # всё с первого иероглифа отбрасываем вместе с оборванным предложением
        text = text[:m.start()].rstrip()
        if text and text[-1] not in ".!?…":
            end = max(text.rfind(c) for c in ".!?…")
            if end > 40:
                text = text[:end + 1]
    text = " ".join(text.split())
    if len(text) > limit:
        cut = text[:limit]
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        text = cut[:end + 1] if end > 100 else cut
    elif text and text[-1] not in ".!?…":
        # ответ оборвался на лимите токенов: убираем недоговорённое предложение
        end = max(text.rfind(". "), text.rfind("! "), text.rfind("? "))
        if end > 60:
            text = text[:end + 1]
    return text.strip()


def _memory_context(question: str) -> str:
    """Известные факты о пользователе из памяти (смысловой поиск). Пусто, если памяти нет или нечего добавить."""
    try:
        import memory_db
        if hasattr(memory_db, "context_for_question"):
            return memory_db.context_for_question(question)
    except Exception:
        pass
    try:
        import memory_vec
        return memory_vec.context_for_prompt(question)
    except Exception:
        return ""


TPS_FILE = os.path.join(OUT_DIR, "tps.json")   # читает панель (sensors.py)


def _note_tps(data):
    """llama-server кладёт скорость в timings последнего куска ответа."""
    try:
        tps = float(data["timings"]["predicted_per_second"])
        if tps > 0:
            os.makedirs(OUT_DIR, exist_ok=True)
            with open(TPS_FILE, "w", encoding="utf-8") as f:
                json.dump({"tps": tps}, f)
    except (KeyError, TypeError, ValueError, OSError):
        pass


def _send_telegram(text: str):
    token, chat = os.environ.get("TG_BOT_TOKEN", ""), os.environ.get("TG_CHAT_ID", "")
    if not (token and chat):
        return
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          data={"chat_id": chat, "text": text[:3900], "disable_web_page_preview": "true"},
                          timeout=30)
        print("[+] Telegram: ответ отправлен" if r.ok else f"[!] Telegram: ошибка {r.status_code}")
    except requests.RequestException as e:
        print(f"[!] Telegram: не удалось отправить ({type(e).__name__})")


class SmartMode:
    def __init__(self):
        self.proc = None
        self.proc_profile = None      # какая модель сейчас загружена: "chat" или "code"
        self.proc_key = None          # с какими настройками она запущена (модель, контекст, потоки)
        self.profile = "chat"         # какая нужна
        self.enabled = False          # включён ли умный режим командой
        self.last_used = 0.0
        self.history = []             # последние реплики (память короткая)
        self.last_engine = ""          # какая модель ответила последней (видно в консоли и в файле ответа)
        self.error = ""
        self.blocked = False          # True, если запуск запрещён из-за рабочего режима (нужна память)
        self.last_question = ""       # чистый текст последнего вопроса («подумай глубже» без повтора вопроса)
        self.last_file = ""           # файл последнего длинного ответа
        self._abort = False           # запрошено прерывание текущего ответа
        self.stream = None            # потоковая озвучка (streamtts.SentenceStreamer) или None
        self._streaming = False
        self.cproc = None             # llama-server режима «кластер»
        self.backend = "kobold"       # чем сейчас считает локальная модель: "kobold" (процессор) или "llama" (видеокарта)
        self.llama_port = 0
        self.last_ngl = None          # сколько слоёв реально ушло на видеокарту при последней загрузке
        self._llog = None
        self.ckey = None
        self._clog = None
        self.disp = _disp_mod.Dispatcher() if _disp_mod else None   # диспетчер FAST/SMART
        self.lock = threading.RLock()
        self._watcher = None

    # ---------- запуск и остановка ----------
    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _ctx(self, profile) -> int:
        return _s("code_context", CODE_CONTEXT) if profile == "code" else _s("context", CONTEXT)

    def _key(self, profile):
        return (find_model(profile), self._ctx(profile), _s("threads", THREADS), bool(gpu_config()))

    def ready(self) -> bool:
        """Загружена именно та модель с теми настройками, которые нужны сейчас (сменили в окне — перезапустится)."""
        return self.is_running() and self.proc_profile == self.profile and self.proc_key == self._key(self.profile)

    def route_for(self, question: str):
        """("FAST"|"SMART", причина) для обычного вопроса. Для режима кода, глубокого рассуждения и рабочего режима всегда SMART."""
        if self.disp is None or self.profile != "chat" or lock_active(MODEL_LOCK):
            return "SMART", "диспетчер не применяется"
        return self.disp.classify(question)

    def ready_for(self, question: str) -> bool:
        """Не нужно ли сначала загружать умный режим (для фразы «Загружаю…»): FAST отвечает диспетчер, 4B не грузится."""
        return self.ready() or self.route_for(question)[0] == "FAST"

    def _fast_answer(self, question):
        """Ответ диспетчера на болтовню или None (тогда вопрос идёт в 4B)."""
        dcfg = _disp_mod.config() or {}
        system = (dcfg.get("prompt") or "").strip()      # короткий промпт диспетчера из dispatcher.json
        if not system:                                   # пусто: общий промпт умного режима
            about = _s("user_profile", "").strip()
            character = _s("character", "").strip()
            base = settings.prompt_short() if settings else IDENTITY
            if "иероглиф" not in base.lower():
                base += " Пиши по-русски, без иероглифов и китайского текста."
            system = (base + (" Дополнительно о манере общения: " + character if character else "")
                      + (" Сведения о пользователе: " + about if about else "")
                      + " " + CHAT_FORMAT + " " + SHORT_STYLE)
        raw = self.disp.reply(system, self.history, question, should_stop=lambda: self._abort)
        if raw is None:
            return None
        if self._abort:
            return ""
        spoken = clean(raw, 300)
        if len(spoken) < 2 or REFUSAL_RE.match(spoken):
            return None
        return spoken

    def set_profile(self, name: str):
        self.profile = name if name in ("chat", "code") else "chat"

    def start(self) -> bool:
        with self.lock:
            if self.ready():
                return True
            if self.cluster_running():  # тяжёлая модель кластера и KoboldCpp вместе в память не помещаются
                self._cluster_kill()
            if self.is_running():  # загружена другая модель: выгружаем её
                self._kill()
                self.history.clear()
            if lock_active(MODEL_LOCK):
                self.blocked = True
                self.error = "Рабочий режим занимает память, подождите."
                return False
            self.blocked = False
            profile = self.profile
            model, exe = find_model(profile), find_kobold()
            if not exe:
                self.error = "Не найден koboldcpp*.exe рядом со скриптом."
                return False
            if not model:
                self.error = ("Не найдена модель Qwen3 8B (.gguf) в папке models\\work." if profile == "code"
                              else "Не найдена модель .gguf в папке models.")
                return False
            if profile == "code":
                free = available_ram_gb()
                if free is not None and free < MIN_FREE_RAM_GB_CODE:
                    self.error = f"Свободно {free:.0f} ГБ памяти, для режима кода нужно {MIN_FREE_RAM_GB_CODE}. Закройте браузеры."
                    return False
            ctx = self._ctx(profile)
            gcfg = gpu_config()
            if gcfg:
                if self._llama_start(profile, model, ctx, gcfg):
                    self.proc_profile = profile
                    self.proc_key = self._key(profile)
                    self.last_used = time.time()
                    self.error = ""
                    if profile == "chat":
                        self._load_digest()
                    return True
                print("[gpu] llama-server не запустился, считаю на процессоре (KoboldCpp)")
            cmd = [exe, "--model", model, "--port", str(PORT), "--host", "127.0.0.1",
                   "--contextsize", str(ctx), "--threads", str(_s("threads", THREADS)), "--quiet", *EXTRA_ARGS]
            # BELOW_NORMAL: пока модель считает, распознавание голоса («хватит») не должно «голодать»
            self.proc = subprocess.Popen(cmd, cwd=BASE_DIR, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, creationflags=NO_WINDOW | BELOW_NORMAL)
            attach_to_job(self.proc.pid)
            for _ in range(CODE_LOAD_TIMEOUT if profile == "code" else LOAD_TIMEOUT):
                if self.proc.poll() is not None:
                    break
                try:
                    if requests.get(URL + "/api/v1/model", timeout=1).ok:
                        self.proc_profile = profile
                        self.proc_key = self._key(profile)
                        self.backend = "kobold"
                        self.last_used = time.time()
                        self.error = ""
                        if profile == "chat":
                            self._load_digest()
                        return True
                except requests.RequestException:
                    pass
                time.sleep(1)
            self.error = "Модель не загрузилась за отведённое время."
            self._kill()
            return False

    def _llama_start(self, profile, model, ctx, gcfg):
        """llama-server (Vulkan): пробует по очереди число слоёв на видеокарте. True, если поднялся."""
        ctx = min(ctx, gcfg["ctx_cap"])
        ladder = gcfg["ngl_code"] if profile == "code" else gcfg["ngl_chat"]
        url = f"http://127.0.0.1:{gcfg['port']}"
        os.makedirs(OUT_DIR, exist_ok=True)
        for ngl in ladder:
            if self._llog:
                try:
                    self._llog.close()
                except OSError:
                    pass
            try:
                self._llog = open(os.path.join(OUT_DIR, "llama_local.log"), "w", encoding="utf-8", errors="replace")
            except OSError:
                self._llog = None
            cmd = [gcfg["exe"], "-m", model, "--host", "127.0.0.1", "--port", str(gcfg["port"]),
                   "-c", str(ctx), "-t", str(gcfg["threads"]), "-np", "1", "-ngl", str(ngl)]
            try:
                proc = subprocess.Popen(cmd, cwd=os.path.dirname(gcfg["exe"]), stdout=self._llog or subprocess.DEVNULL,
                                        stderr=subprocess.STDOUT, creationflags=NO_WINDOW | BELOW_NORMAL)
            except OSError as e:
                print(f"[gpu] не запустился llama-server ({type(e).__name__})")
                return False
            attach_to_job(proc.pid)
            end = time.time() + gcfg["load_timeout"]
            ok = False
            while time.time() < end:
                if proc.poll() is not None:
                    break
                try:
                    if requests.get(url + "/health", timeout=2).status_code == 200:
                        ok = True
                        break
                except requests.RequestException:
                    pass
                time.sleep(1)
            if ok:
                self.proc, self.backend, self.llama_port, self.last_ngl = proc, "llama", gcfg["port"], ngl
                print(f"[gpu] {os.path.basename(model)}: {ngl} слоёв на видеокарте, контекст {ctx}")
                return True
            kill_tree(proc)
            print(f"[gpu] {ngl} слоёв не вышло (память?), пробую меньше; см. output\\llama_local.log")
        return False

    def local_unload(self):
        with self.lock:
            self._kill()
            self.history.clear()

    def gpu_status(self) -> str:
        cfg = _gpu_raw()
        if not cfg["enabled"]:
            return "Ускорение на видеокарте выключено, сэр. Считаю на процессоре."
        if gpu_config() is None:
            return "Ускорение включено в настройках, но не готово: проверьте gpu.json и llama-server."
        if self.is_running() and self.backend == "llama":
            return f"Ускорение включено, сэр. Модель на видеокарте: {self.last_ngl} слоёв."
        return "Ускорение включено, сэр. Модель сейчас не загружена."

    def _load_digest(self):
        """Свежая сводка новостей попадает в память разговора (только после успешной загрузки модели)."""
        digest_dir = os.path.join(BASE_DIR, "output")
        if not os.path.isdir(digest_dir):
            return
        files = [f for f in os.listdir(digest_dir) if f.startswith("digest_")]
        if not files:
            return
        latest = max(files)
        try:
            with open(os.path.join(digest_dir, latest), "r", encoding="utf-8") as f:
                self.history = [("Прочитай сводку новостей на сегодня", f.read()[:1500])]
            print(f"[Умный режим] Загружен контекст из {latest}")
        except Exception as e:
            print("Ошибка чтения дайджеста:", e)

    def _kill(self):
        kill_tree(self.proc)
        self.proc = None
        self.proc_profile = None
        self.proc_key = None

    def stop(self):
        with self.lock:
            self._kill()
            self._cluster_kill()
            if self.disp:
                self.disp.stop()
            self.history.clear()
            self.profile = "chat"

    def abort(self):
        """Прервать идущую генерацию («Джарвис, хватит»). Замок не берём: ask() ещё держит его."""
        self._abort = True  # недописанный ответ не попадёт в историю
        if not self.is_running() or self.backend == "llama":
            return  # llama-server: цикл чтения потока увидит флаг и закроет соединение, генерация остановится
        try:
            requests.post(URL + "/api/extra/abort", json={"genkey": GENKEY}, timeout=3)
        except requests.RequestException:
            pass

    def forget_last(self):
        """Выбросить последнюю пару вопрос-ответ из памяти (ответ был неверный, его прервали)."""
        with self.lock:
            if self.history:
                self.history.pop()

    # ---------- кластер ----------
    def cluster_running(self) -> bool:
        return self.cproc is not None and self.cproc.poll() is None

    def _cluster_kill(self):
        if self.cproc is not None:
            kill_tree(self.cproc)
        self.cproc = None
        self.ckey = None
        if self._clog:
            try:
                self._clog.close()
            except OSError:
                pass
            self._clog = None

    def cluster_unload(self):
        with self.lock:
            self._cluster_kill()

    def _cluster_start(self, cfg):
        """(успех, причина). llama-server слушает только 127.0.0.1; веса частично уходят на rpc-server."""
        key = (cfg["model"], cfg["rpc"], cfg["ctx"], cfg["ts"], cfg["ngl"], cfg["device"])
        if self.cluster_running() and self.ckey == key:
            return True, ""
        self._cluster_kill()
        if self.disp:                  # диспетчеру тоже нужна память: на время кластера выгружаем
            self.disp.stop()
        if self.is_running():          # локальная модель освобождает память
            self._kill()
            self.history.clear()
        if lock_active(MODEL_LOCK):
            return False, "Рабочий режим занимает память."
        free = available_ram_gb()
        if free is not None and free < cfg["min_free_ram_gb"]:
            return False, f"свободно {free:.0f} ГБ памяти, нужно {cfg['min_free_ram_gb']}"
        cmd = [cfg["exe"], "-m", cfg["model"], "--host", "127.0.0.1", "--port", str(cfg["port"]),
               "-c", str(cfg["ctx"]), "-t", str(cfg["threads"]), "-np", "1", "--rpc", cfg["rpc"]]
        if cfg["device"]:
            cmd += ["--device", cfg["device"]]
        if cfg["ngl"]:
            cmd += ["-ngl", cfg["ngl"]]
        if cfg["ts"]:
            cmd += ["-ts", cfg["ts"]]
        try:
            os.makedirs(OUT_DIR, exist_ok=True)
            self._clog = open(os.path.join(OUT_DIR, "llama_server.log"), "w", encoding="utf-8", errors="replace")
        except OSError:
            self._clog = None
        try:
            self.cproc = subprocess.Popen(cmd, cwd=os.path.dirname(cfg["exe"]),
                                          stdout=self._clog or subprocess.DEVNULL, stderr=subprocess.STDOUT,
                                          creationflags=NO_WINDOW | BELOW_NORMAL)
        except OSError as e:
            self._cluster_kill()
            return False, f"не запустился llama-server ({type(e).__name__})"
        attach_to_job(self.cproc.pid)
        url = f"http://127.0.0.1:{cfg['port']}/health"
        end = time.time() + cfg["load_timeout"]
        while time.time() < end:
            if self.cproc.poll() is not None:
                break
            try:
                if requests.get(url, timeout=2).status_code == 200:  # 503 = ещё грузится
                    self.ckey = key
                    self.last_used = time.time()
                    return True, ""
            except requests.RequestException:
                pass
            time.sleep(2)
        code = self.cproc.poll() if self.cproc else None
        reason = (f"llama-server завершился сам, код {code}" if code is not None
                  else f"llama-server не успел загрузиться за {cfg['load_timeout']} с")
        try:
            self._clog.flush()
            with open(os.path.join(OUT_DIR, "llama_server.log"), encoding="utf-8", errors="replace") as f:
                tail = f.read().splitlines()[-6:]
            print("[кластер] последние строки лога:\n  " + "\n  ".join(tail))
        except Exception:
            pass
        self._cluster_kill()
        return False, reason + " (подробности в output\\llama_server.log)"

    def _cluster_chat(self, cfg, messages):
        """Потоковый запрос. Закрытие соединения останавливает генерацию («хватит»). Текст или None."""
        body = {"model": "local", "messages": messages, "max_tokens": cfg["max_tokens"],
                "temperature": cfg["temperature"], "top_p": 0.95, "stream": True}
        deadline = time.time() + cfg["gen_timeout"]
        parts = []
        try:
            with requests.post(f"http://127.0.0.1:{cfg['port']}/v1/chat/completions", json=body,
                               stream=True, timeout=(10, 600)) as r:
                if not r.ok:
                    print(f"[кластер] llama-server ответил {r.status_code}")
                    return None
                r.encoding = "utf-8"
                for line in r.iter_lines(decode_unicode=True):
                    if self._abort or time.time() > deadline:
                        break
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                        _note_tps(chunk)
                        piece = chunk["choices"][0]["delta"].get("content")
                    except (ValueError, KeyError, IndexError, AttributeError):
                        continue
                    if piece:
                        parts.append(piece)
        except requests.RequestException as e:
            print("[кластер] ошибка запроса:", type(e).__name__)
            if not parts:
                return None
        return "".join(parts)

    def _system_prompt(self, question, style):
        about = _s("user_profile", "").strip()
        character = _s("character", "").strip()
        base = settings.prompt_full() if settings else IDENTITY
        if "иероглиф" not in base.lower():
            base += " Пиши по-русски, без иероглифов и китайского текста."
        memory = _memory_context(question)
        return (base + (" Дополнительно о манере общения: " + character if character else "")
                + (" Сведения о пользователе: " + about if about else "")
                + (" " + memory if memory else "") + " " + style)

    def _ask_cluster(self, question):
        """(успех, текст) или None, если кластер не подходит и нужно считать локально."""
        cfg, why = cluster_config()
        if not cfg:
            if why != "режим кластер выключен":
                print("[кластер] пропуск:", why)
            return None
        if not rpc_reachable(cfg["rpc"]):
            print("[кластер] второй ПК не отвечает, считаю локально")
            return None
        ok, err = self._cluster_start(cfg)
        if not ok:
            print("[кластер] не запустился:", err, "— считаю локально")
            return None
        if self._abort:
            return False, "Ответ прерван."
        messages = [{"role": "system", "content": self._system_prompt(question, DEEP_STYLE)}]
        for q, a in self.history:
            messages += [{"role": "user", "content": q}, {"role": "assistant", "content": a}]
        messages.append({"role": "user", "content": question})
        raw = self._cluster_chat(cfg, messages)
        if raw is None:
            print("[кластер] нет ответа, считаю локально")
            self._cluster_kill()
            return None
        self.last_used = time.time()
        if self._abort:
            return False, "Ответ прерван."
        self.last_engine = f"кластер: {os.path.basename(str(cfg['model']))} (2 ПК)"
        spoken = self._finish_long(question, strip_think(raw))
        if not spoken:
            return True, "Не нашёлся, что ответить, сэр."
        if not REFUSAL_RE.match(spoken):
            self.history = (self.history + [(question, spoken[:300])])[-4:]
        return True, spoken

    # ---------- вопрос ----------
    def _generate_llama(self, prompt, max_length, timeout, temperature, top_p):
        """То же через llama-server (/completion, поток). Прерывание: закрываем соединение."""
        body = {"prompt": prompt, "n_predict": max_length, "temperature": temperature, "top_p": top_p,
                "top_k": 20, "repeat_penalty": 1.05, "cache_prompt": True, "stream": True,
                "stop": ["<|im_end|>", "<|im_start|>"]}
        deadline = time.time() + timeout
        parts = []
        try:
            with requests.post(f"http://127.0.0.1:{self.llama_port}/completion", json=body,
                               stream=True, timeout=(10, 180)) as r:
                if not r.ok:
                    print(f"[gpu] llama-server ответил {r.status_code}")
                    return None
                r.encoding = "utf-8"
                for line in r.iter_lines(decode_unicode=True):
                    if self._abort or time.time() > deadline:
                        break
                    if not line or not line.startswith("data:"):
                        continue
                    try:
                        data = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    _note_tps(data)
                    piece = data.get("content") or ""
                    parts.append(piece)
                    if piece and self._streaming and self.stream is not None:
                        self.stream.feed(piece)
                    if data.get("stop"):
                        break
        except requests.RequestException:
            return "".join(parts) if parts else None
        return "".join(parts)

    def _generate(self, prompt, max_length, ctx, timeout, temperature=0.7, top_p=0.8):
        """Текст от модели или None при сбое."""
        if self.backend == "llama":
            return self._generate_llama(prompt, max_length, timeout, temperature, top_p)
        try:
            r = requests.post(URL + "/api/v1/generate", json={
                "prompt": prompt, "max_context_length": ctx, "max_length": max_length,
                "temperature": temperature, "top_p": top_p, "top_k": 20, "rep_pen": 1.05,
                "genkey": GENKEY,  # по этому ключу генерацию можно прервать (abort)
                "stop_sequence": ["<|im_end|>", "<|im_start|>"],
            }, timeout=timeout)
            return r.json()["results"][0]["text"]
        except (requests.RequestException, KeyError, IndexError, ValueError):
            return None

    def ask(self, question: str, deep: bool = False, cluster_only: bool = False):
        """Возвращает (успех, текст для озвучки). deep=True: рассуждение (долго): кластер, если включён и доступен, иначе локальная 8B.
        cluster_only=True: только кластер, без отката на локальную модель (если он недоступен, вернёт причину)."""
        with self.lock:
            self._abort = False  # сбрасываем уже под блокировкой: прерывание старого вопроса не должно задеть новый
            if not deep and not cluster_only:
                label, why = self.route_for(question)
                if label == "FAST":
                    spoken = self._fast_answer(question)
                    if self._abort:
                        return False, "Ответ прерван."
                    if spoken:
                        self.last_engine = "диспетчер Qwen2.5-1.5B (FAST, процессор)"
                        print(f"[диспетчер] FAST ({why}) -> ответил сам")
                        self.last_used = time.time()
                        self.history = (self.history + [(question, spoken[:300])])[-4:]
                        return True, spoken
                    print("[диспетчер] FAST не получился, передаю модели")
                elif self.disp is not None and why != "диспетчер не применяется":
                    print(f"[диспетчер] SMART ({why})")
            if deep:
                res = self._ask_cluster(question)   # None = кластер выключен или недоступен
                if res is not None:
                    print("[модель]", self.last_engine)
                    return res
                if cluster_only:
                    cfg, why = cluster_config()
                    why = why or "второй ПК не отвечает или сервер не запустился (см. output\\llama_server.log)"
                    return False, f"Кластер недоступен, сэр: {why}."
                self.profile = "code"
            if not self.start():
                return False, self.error or "Умный режим не запустился."
            if self._abort:  # прервали, пока модель грузилась
                return False, "Ответ прерван."
            code = self.proc_profile == "code"
            where = f"видеокарта, {self.last_ngl} слоёв" if self.backend == "llama" else "процессор"
            self.last_engine = (("локальная Qwen3-8B, рассуждение" if deep else
                                 "локальная Qwen3-8B, код" if code else "локальная Qwen3-4B, чат") + f" ({where})")
            print("[модель]", self.last_engine)
            is_long = (not code) and (any(h in question.lower() for h in LONG_HINTS) or _s("reply_style", "short") == "long")
            ctx = self._ctx(self.proc_profile)
            memory = _memory_context(question)  # факты о пользователе, если есть подходящие
            if deep:
                style = DEEP_STYLE
            elif code:
                style = CODE_STYLE
            else:
                style = CHAT_FORMAT + " " + (LONG_STYLE if is_long else SHORT_STYLE)
            about = _s("user_profile", "").strip()
            character = _s("character", "").strip()
            base = (settings.prompt_full() if (code or deep) else settings.prompt_short()) if settings else IDENTITY
            if "иероглиф" not in base.lower():  # технический минимум: голос не должен читать китайский текст
                base += " Пиши по-русски, без иероглифов и китайского текста."
            system = (base
                      + (" Дополнительно о манере общения: " + character if character else "")
                      + (" Сведения о пользователе: " + about if about else "")
                      + (" " + memory if memory else "") + " " + style)
            prompt = f"<|im_start|>system\n{system}<|im_end|>\n"
            for q, a in self.history:
                prompt += f"<|im_start|>user\n{q}<|im_end|>\n<|im_start|>assistant\n{a}<|im_end|>\n"
            # пустой блок think отключает «размышления» Qwen3 (быстро); для deep блок оставляем открытым
            opener = "<think>\n" if deep else "<think>\n\n</think>\n\n"
            prompt += f"<|im_start|>user\n{question}<|im_end|>\n<|im_start|>assistant\n{opener}"

            if deep:
                raw = self._generate(prompt, DEEP_THINK_TOKENS + DEEP_ANSWER_TOKENS, ctx,
                                     DEEP_GEN_TIMEOUT, temperature=0.6, top_p=0.95)
                if raw is not None and not self._abort and "</think>" not in raw:
                    # рассуждение упёрлось в лимит: закрываем его и просим итог
                    more = self._generate(prompt + raw + "\n</think>\n\n", DEEP_ANSWER_TOKENS, ctx,
                                          CODE_GEN_TIMEOUT, temperature=0.6, top_p=0.95)
                    raw = raw + "\n</think>\n\n" + (more or "")
            else:
                self._streaming = (not code) and self.backend == "llama" and self.stream is not None
                if self._streaming:
                                     self.stream.limit = LONG_CLEAN_LIMIT if is_long else 420
                try:
                    raw = self._generate(prompt, CODE_MAX_TOKENS if code else (LONG_MAX_TOKENS if is_long else MAX_TOKENS),
                                         ctx,
                                         CODE_GEN_TIMEOUT if code else GEN_TIMEOUT,
                                         temperature=0.3 if code else 0.7)
                finally:
                    self._streaming = False
            if not deep and not self._abort and (raw is None or not clean(raw, 420)):
                # холодный старт мог вернуть пустоту: один повтор, прежде чем сдаваться
                print("[Умный режим] пустой ответ, повторяю запрос один раз")
                raw = self._generate(prompt, CODE_MAX_TOKENS if code else (LONG_MAX_TOKENS if is_long else MAX_TOKENS),
                                     ctx, CODE_GEN_TIMEOUT if code else GEN_TIMEOUT,
                                     temperature=0.3 if code else 0.7)
            if raw is None:
                return False, "Модель не ответила: возможно, не хватает памяти или мощности процессора."
            self.last_used = time.time()
            if self._abort:  # частичный ответ после «хватит» не сохраняем
                return False, "Ответ прерван."

            if deep or code:
                spoken = self._finish_long(question, strip_think(raw))
            else:
                spoken = clean(raw, LONG_CLEAN_LIMIT if is_long else 420)
            if not spoken:
                return True, "Не нашёлся, что ответить, сэр."
            if not REFUSAL_RE.match(spoken):
                # в историю кладём укороченную копию, чтобы контекст не переполнялся
                self.history = (self.history + [(question, spoken[:300])])[-4:]
            return True, spoken

    def _finish_long(self, question: str, full: str) -> str:
        """Полный ответ (с кодом) уходит в файл и в Telegram, вслух читается только суть."""
        if not full:
            return ""
        has_code = "```" in full
        talk = re.sub(r"```.*?(```|$)", " ", full, flags=re.S)
        spoken = clean(talk, SPOKEN_LIMIT)
        path = self._save_long(question, full)
        if _s("send_long_tg", SEND_LONG_TO_TELEGRAM):
            threading.Thread(target=_send_telegram, args=(f"Вопрос: {question}\n\n{full}",), daemon=True).start()
        if has_code:
            spoken = (spoken + " Код сохранён в файл, сэр.").strip() if spoken else "Код готов, сэр, он в файле."
        elif path and len(full) > len(spoken) + 80:
            spoken += " Полный ответ в файле."
        return spoken

    def _save_long(self, question: str, full: str) -> str:
        try:
            os.makedirs(OUT_DIR, exist_ok=True)
            path = os.path.join(OUT_DIR, f"think_{datetime.now():%Y-%m-%d_%H%M%S}.md")
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"# Вопрос\n\n{question}\n\n# Модель\n\n{self.last_engine or '—'}\n\n# Ответ\n\n{full}\n")
            self.last_file = path
            print("[Умный режим] Полный ответ:", path)
            return path
        except OSError as e:
            print("[!] Не удалось сохранить ответ:", type(e).__name__)
            return ""

    # ---------- чат ----------
    def log_chat(self, question: str, answer: str):
        stamp = datetime.now().strftime("%d.%m %H:%M")
        with open(CHAT_LOG, "a", encoding="utf-8") as f:
            f.write(f"[{stamp}] Вы: {question}\n[{stamp}] Джарвис: {answer}\n\n")

    def chat_path(self) -> str:
        if not os.path.exists(CHAT_LOG):
            open(CHAT_LOG, "a", encoding="utf-8").close()
        return CHAT_LOG

    # ---------- выгрузка по простою ----------
    def start_watcher(self):
        if self._watcher:
            return

        def loop():
            while True:
                time.sleep(15)
                if self.disp:
                    if lock_active(MODEL_LOCK):
                        self.disp.stop()
                    else:
                        self.disp.idle_check()
                with self.lock:
                    if self.cluster_running():
                        cfg = _cluster_raw()
                        try:
                            mins = max(1, int(cfg["idle_minutes"]))
                        except (TypeError, ValueError):
                            mins = 5
                        if lock_active(MODEL_LOCK) or time.time() - self.last_used > mins * 60:
                            self._cluster_kill()
                            print("[кластер выгружен из памяти]")
                    if not self.is_running():
                        continue
                    if lock_active(MODEL_LOCK):  # рабочему режиму нужна память: уступаем
                        self._kill()
                        self.history.clear()
                        self.profile = "chat"
                        print("[умный режим выгружен: рабочий режим занимает память]")
                    elif time.time() - self.last_used > _s("idle_minutes", IDLE_TIMEOUT // 60) * 60:
                        self._kill()
                        self.history.clear()
                        self.profile = "chat"  # следующий вопрос загрузит лёгкую модель
                        print("[умный режим выгружен из памяти по простою]")

        self._watcher = threading.Thread(target=loop, daemon=True)
        self._watcher.start()


smart = SmartMode()
atexit.register(smart.stop)
