"""Контекст диалога (EDI): что говорили и делали последние минуты. Только в памяти, на диск не пишется.
Общий для голоса, окна, Telegram и телефона: источник запоминается в реплике.
Секреты (memory_db.is_secret) и текст, похожий на них, в контекст не попадают.
API: note_user(text, source), note_action(func, text), note_answer(text), last_answer(), last_question(),
     last_action() -> (func, text) или None, recent(n), forget()."""
import re
import threading
import time

TTL = 15 * 60        # реплики старше 15 минут не считаются контекстом («это» уже ни к чему не относится)
MAX_TURNS = 8
_SECRET = re.compile(r"парол|password|token|токен|seed|сид.?фраз|private key|секрет|\bpin\b|пин.?код|\bcvv\b|api.?key", re.I)

_SERVICE = re.compile(r"^(запомнил|заметка добавлена|напомню|выполняю|готово|отменил|нажал|принято|сэр, (пока|повторять|когда|о чём|что|не получилось|уточните))", re.I)

_lock = threading.RLock()
_turns = []              # {"t", "source", "user", "action", "action_text", "answer"}
source = "голос"         # кто сейчас говорит (cmdworker ставит перед выполнением)


def _secret(text):
    if _SECRET.search(text or ""):
        return True
    try:
        import memory_db
        return bool(memory_db.is_secret(text))
    except Exception:
        return False


def _fresh(now=None):
    now = now or time.time()
    return [t for t in _turns if now - t["t"] <= TTL]


def note_user(text, src=None):
    text = (text or "").strip()
    if not text or _secret(text):
        return
    with _lock:
        _turns.append({"t": time.time(), "source": src or source, "user": text, "action": None,
                       "action_text": "", "answer": ""})
        del _turns[:-MAX_TURNS]


def note_action(func, text=""):
    """Последнее выполненное действие (функция и фраза), чтобы можно было сказать «то же самое»."""
    with _lock:
        if _turns:
            _turns[-1]["action"], _turns[-1]["action_text"] = func, text or ""
        else:
            _turns.append({"t": time.time(), "source": source, "user": text or "", "action": func,
                           "action_text": text or "", "answer": ""})


def note_answer(text):
    text = (text or "").strip()
    if len(text) < 12 or _SERVICE.match(text) or _secret(text):   # короткие и служебные фразы контекстом не считаем
        return
    with _lock:
        if _turns:
            _turns[-1]["answer"] = text
        else:
            _turns.append({"t": time.time(), "source": source, "user": "", "action": None,
                           "action_text": "", "answer": text})


def last_answer(skip=()):
    """Последняя фраза Джарвиса; реплики, где выполнялись функции из skip (команды-мосты), не считаются."""
    with _lock:
        for t in reversed(_fresh()):
            if t["answer"] and t["action"] not in skip:
                return t["answer"]
    return ""


def last_question(skip=()):
    with _lock:
        for t in reversed(_fresh()):
            if t["user"] and t["action"] not in skip:
                return t["user"]
    return ""


def last_action(skip=None):
    """(func, text) последнего действия, кроме функций из skip (сами команды-мосты не повторяем)."""
    skip = skip or ()
    with _lock:
        for t in reversed(_fresh()):
            if t["action"] is not None and t["action"] not in skip:
                return t["action"], t["action_text"]
    return None


def recent(n=3):
    with _lock:
        return [dict(t) for t in _fresh()[-n:]]


def forget():
    with _lock:
        _turns.clear()
