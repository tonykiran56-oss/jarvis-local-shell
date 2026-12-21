"""Диспетчер: маленькая быстрая модель (Qwen2.5-1.5B, на процессоре) решает, нужна ли для реплики «большая» модель.

  FAST  — приветствие, благодарность, болтовня, вопрос о самом помощнике: отвечает сам диспетчер, 4B не загружается.
  SMART — всё остальное (факты, объяснения, вычисления, код, новости, память о пользователе): уходит в 4B/8B.

Что диспетчер НЕ делает: не выполняет команды, не вызывает навыки, не видит письма и текст с экрана.
Он только выбирает одно из двух слов (ответ ограничен грамматикой) и коротко отвечает на болтовню.
При любом сомнении, ошибке или таймауте выбирается SMART. Команды по-прежнему идут через белый список.
Настройки: dispatcher.json рядом со скриптом (по умолчанию выключено).
"""
import json
import os
import re
import subprocess
import threading
import time

import requests

from procutil import BELOW_NORMAL, NO_WINDOW, attach_to_job, kill_tree

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CFG_FILE = os.path.join(BASE_DIR, "dispatcher.json")
OUT_DIR = os.path.join(BASE_DIR, "output")

DEFAULTS = {
    "enabled": False,
    "exe": os.path.join(BASE_DIR, "llama", "llama-server.exe"),   # свой llama-server кладётся в папку llama (в сборку не входит)
    "model": os.path.join(BASE_DIR, "models", "Qwen2.5-1.5B-Q4_K_M.gguf"),
    "port": 5004,              # только 127.0.0.1
    "threads": 4,              # не больше: остальное нужно распознаванию голоса и озвучке
    "ctx": 1536,
    "idle_minutes": 15,        # потом выгружается (около 1 ГБ ОЗУ)
    "fast_max_words": 10,      # длиннее: сразу SMART, диспетчер даже не спрашиваем
    "fast_facts": False,       # True: отвечать сам и на простые вопросы о фактах (1,5B может ошибаться)
    "load_timeout": 90,
    "prompt": "Ты локальный голосовой ассистент на компьютере пользователя. Отвечай по-русски, коротко: одно-два предложения, без списков, markdown и эмодзи.",
}

GREET_RE = re.compile(
    r"^(привет|приветствую|здравствуй|добрый\s+(день|вечер)|доброе\s+утро|доброй\s+ночи|хай|салют|"
    r"спасибо|благодарю|пока|до\s+свидания|как\s+(дела|ты|жизнь|поживаешь)|кто\s+ты|как\s+тебя\s+зовут|"
    r"ты\s+(тут|здесь|меня\s+слышишь)|молодец|умница|отлично|ладно|хорошо|понятно|пошути|"
    r"(расскажи|скажи)\s+(шутку|анекдот|что[- ]нибудь\s+(весёл|смешн|интересн)))", re.I)
FACT_RE = re.compile(
    r"(кто\s+так|что\s+так|сколько|когда|где\s|почему|зачем|как\s+(работает|сделать|установить|настроить|"
    r"приготовить|написать|исправить)|объясни|расскажи\s+(про|о|об|как|почему|подробн)|перевед|посчитай|реши|напиши|"
    r"код|программ|\d)", re.I)
PERSONAL_RE = re.compile(r"\b(меня|мне|мой|моя|моё|мои|моих|помнишь|запомни)\b", re.I)

CLASSIFY_PROMPT = """Определи тип реплики пользователю голосового помощника.
FAST: приветствие, благодарность, болтовня, шутка, мнение, вопрос о самом помощнике.
SMART: факты, объяснения, советы, вычисления, код, новости, планы, всё сложное или неясное.

Реплика: привет как твои дела
Тип: FAST
Реплика: сколько лететь до луны
Тип: SMART
Реплика: расскажи что-нибудь весёлое
Тип: FAST
Реплика: как исправить ошибку в питоне
Тип: SMART
Реплика: ты сегодня молодец
Тип: FAST
Реплика: чем отличается ssd от hdd
Тип: SMART
Реплика: что ты думаешь о музыке
Тип: FAST
Реплика: составь план на неделю
Тип: SMART
Реплика: %s
Тип:"""
GRAMMAR = 'root ::= " "? ("FAST" | "SMART")'


def _raw():
    cfg = dict(DEFAULTS)
    try:
        with open(CFG_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        print("dispatcher.json не читается:", e)
    return cfg


def config():
    """Проверенные настройки или None (выключено или что-то не так)."""
    cfg = _raw()
    if not cfg["enabled"]:
        return None
    for key in ("exe", "model"):
        if not os.path.isfile(str(cfg[key])):
            print(f"[диспетчер] не найден файл {key}: {cfg[key]}")
            return None
    try:
        for key, lo, hi in (("port", 1024, 65535), ("threads", 1, 32), ("ctx", 512, 8192),
                            ("idle_minutes", 1, 240), ("fast_max_words", 1, 30), ("load_timeout", 10, 600)):
            cfg[key] = int(cfg[key])
            if not lo <= cfg[key] <= hi:
                raise ValueError(key)
        cfg["fast_facts"] = bool(cfg["fast_facts"])
        cfg["prompt"] = str(cfg["prompt"]).strip()[:600]    # пусто = общий промпт умного режима
    except (TypeError, ValueError) as e:
        print("[диспетчер] dispatcher.json: неверное значение:", e)
        return None
    return cfg


def set_enabled(flag: bool) -> bool:
    cfg = _raw()
    cfg["enabled"] = bool(flag)
    try:
        tmp = CFG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CFG_FILE)
        return True
    except OSError as e:
        print("dispatcher.json: не удалось записать:", e)
        return False


def _complete(port, body, timeout, should_stop=lambda: False):
    """Запрос к /completion; текст или None. stream=True читается кусками (можно прервать)."""
    parts, deadline = [], time.time() + timeout
    try:
        with requests.post(f"http://127.0.0.1:{port}/completion", json=body, stream=bool(body.get("stream")),
                           timeout=(5, timeout)) as r:
            if not r.ok:
                return None
            if not body.get("stream"):
                return r.json().get("content", "")
            r.encoding = "utf-8"
            for line in r.iter_lines(decode_unicode=True):
                if should_stop() or time.time() > deadline:
                    break
                if not line or not line.startswith("data:"):
                    continue
                try:
                    data = json.loads(line[5:].strip())
                except ValueError:
                    continue
                parts.append(data.get("content") or "")
                if data.get("stop"):
                    break
    except (requests.RequestException, ValueError):
        return "".join(parts) if parts else None
    return "".join(parts)


class Dispatcher:
    def __init__(self):
        self.proc = None
        self.port = 0
        self.fail_until = 0.0
        self.last_used = 0.0
        self.last_route = ("", "")        # (вопрос, ("FAST"/"SMART", причина)) для _answer_worker и ask без повторного запроса
        self.lock = threading.RLock()
        self._log = None
        self.variant = ""

    # ---------- процесс ----------
    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def stop(self):
        with self.lock:
            if self.proc is not None:
                kill_tree(self.proc)
            self.proc = None

    def start(self, cfg):
        """Поднимает llama-server на процессоре. Пробует варианты запуска: --device none, затем отключение выгрузки операций на GPU."""
        with self.lock:
            if self.running():
                return True
            if time.time() < self.fail_until:
                return False
            base = [cfg["exe"], "-m", cfg["model"], "--host", "127.0.0.1", "--port", str(cfg["port"]),
                    "-c", str(cfg["ctx"]), "-t", str(cfg["threads"]), "-np", "1"]
            variants = (("--device none", ["--device", "none", "-ngl", "0"]),
                        ("-ngl 0 --no-op-offload", ["-ngl", "0", "--no-op-offload"]),
                        ("-ngl 0", ["-ngl", "0"]))
            os.makedirs(OUT_DIR, exist_ok=True)
            for name, extra in variants:
                try:
                    if self._log:
                        self._log.close()
                    self._log = open(os.path.join(OUT_DIR, "llama_dispatcher.log"), "w", encoding="utf-8", errors="replace")
                except OSError:
                    self._log = None
                try:
                    proc = subprocess.Popen(base + extra, cwd=os.path.dirname(cfg["exe"]),
                                            stdout=self._log or subprocess.DEVNULL, stderr=subprocess.STDOUT,
                                            creationflags=NO_WINDOW | BELOW_NORMAL)
                except OSError as e:
                    print(f"[диспетчер] не запустился ({type(e).__name__})")
                    break
                attach_to_job(proc.pid)
                end, ok = time.time() + cfg["load_timeout"], False
                while time.time() < end and proc.poll() is None:
                    try:
                        if requests.get(f"http://127.0.0.1:{cfg['port']}/health", timeout=2).status_code == 200:
                            ok = True
                            break
                    except requests.RequestException:
                        pass
                    time.sleep(0.5)
                if ok:
                    self.proc, self.port, self.variant = proc, cfg["port"], name
                    self.last_used = time.time()
                    print(f"[диспетчер] загружен ({name}), порт {cfg['port']}")
                    return True
                kill_tree(proc)
            self.fail_until = time.time() + 600       # не пытаться при каждом вопросе
            print("[диспетчер] не запустился, 10 минут работаю без него; см. output\\llama_dispatcher.log")
            return False

    def idle_check(self):
        cfg = _raw()
        try:
            mins = max(1, int(cfg["idle_minutes"]))
        except (TypeError, ValueError):
            mins = 15
        with self.lock:
            if self.running() and time.time() - self.last_used > mins * 60:
                kill_tree(self.proc)
                self.proc = None
                print("[диспетчер выгружен из памяти по простою]")

    # ---------- решение ----------
    def classify(self, question):
        """("FAST"|"SMART", причина). Кэш на последний вопрос; любое сомнение = SMART."""
        if self.last_route[0] == question:
            return self.last_route[1]
        res = self._classify(question)
        self.last_route = (question, res)
        return res

    def _classify(self, question):
        cfg = config()
        if cfg is None:
            return "SMART", "диспетчер выключен"
        q = " ".join(question.lower().split())
        if len(q.split()) > cfg["fast_max_words"]:
            return "SMART", "длинная реплика"
        if PERSONAL_RE.search(q):
            return "SMART", "про пользователя (нужна память)"
        if GREET_RE.match(q):
            return "FAST", "правило"
        if FACT_RE.search(q) and not cfg["fast_facts"]:
            return "SMART", "факт или задача"
        if not self.start(cfg):
            return "SMART", "диспетчер не запущен"
        out = _complete(self.port, {"prompt": CLASSIFY_PROMPT % q, "n_predict": 4, "temperature": 0.0,
                                    "grammar": GRAMMAR, "cache_prompt": True, "stream": False}, 8)
        self.last_used = time.time()
        if out is not None and "FAST" in out and "SMART" not in out:
            return "FAST", "модель"
        return "SMART", "модель" if out is not None else "нет ответа диспетчера"

    def reply(self, system, history, question, should_stop=lambda: False, max_tokens=80):
        """Короткий ответ на болтовню или None (тогда вопрос уходит в SMART)."""
        cfg = config()
        if cfg is None or not self.start(cfg):
            return None
        prompt = f"<|im_start|>system\n{system}<|im_end|>\n"
        for q, a in history[-2:]:
            prompt += f"<|im_start|>user\n{q}<|im_end|>\n<|im_start|>assistant\n{a}<|im_end|>\n"
        prompt += f"<|im_start|>user\n{question}<|im_end|>\n<|im_start|>assistant\n"
        out = _complete(self.port, {"prompt": prompt, "n_predict": max_tokens, "temperature": 0.7, "top_p": 0.8,
                                    "top_k": 20, "repeat_penalty": 1.05, "cache_prompt": True, "stream": True,
                                    "stop": ["<|im_end|>", "<|im_start|>"]}, 30, should_stop)
        self.last_used = time.time()
        return out

    def status(self):
        cfg = _raw()
        if not cfg["enabled"]:
            return "Диспетчер выключен, сэр."
        if config() is None:
            return "Диспетчер включён в настройках, но не готов: проверьте dispatcher.json, llama-server и модель."
        return ("Диспетчер включён и загружен, сэр." if self.running() else
                "Диспетчер включён, сэр. Загрузится при первом вопросе.")
