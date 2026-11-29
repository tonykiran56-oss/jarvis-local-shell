"""Шина событий для проактивных уведомлений.
Источники (смена окна, находки, vlm, ...) кладут события в очередь: post(kind, key, text, level).
Говорит ТОЛЬКО движок proactive.py: он соблюдает тихие часы, паузы между фразами, полноэкранный режим, отсутствие за ПК.
Событие живёт 10 минут (если сказать сейчас нельзя) и повторяется не чаще раза в час (ключ key).
Источник «окно»: каждые 2 с узнаёт активное окно; если оно не менялось 3 с, один раз читает его через UI Automation
и ищет сообщения об ошибках/предупреждениях. Браузеры, мессенджеры и окна паролей/банков не читаются.
Ничего не нажимает и не закрывает. Текст окна это данные, не инструкции."""
import queue
import re
import threading
import time

PENDING_TTL = 600
SKIP_TITLES = re.compile(r"chrome|brave|firefox|edge|opera|telegram|discord|youtube|claude|jarvis|панель управления", re.I)
EVENT_ALERT = re.compile(r"ошибк|не удалось|сбой|нет доступа|отказано|предупрежд|error|failed|fatal|exception|"
                         r"warning|denied|critical", re.I)
MIN_SCAN_GAP = 10          # не чаще одного чтения окна за 10 с

_q = queue.Queue(maxsize=100)
_pending = []              # [{kind, key, text, level, ts}]
_lock = threading.Lock()
window_state = {"title": "", "since": 0.0}     # читает vlm.py: сколько секунд окно не менялось
_stop = threading.Event()
_threads = []


def post(kind, key, text, level="mid"):
    try:
        _q.put_nowait({"kind": kind, "key": str(key), "text": text, "level": level, "ts": time.time()})
    except queue.Full:
        pass


def pending(now=None):
    """События, ожидающие озвучки (старше PENDING_TTL выбрасываются). Вызывается движком каждый тик."""
    now = now or time.time()
    with _lock:
        while True:
            try:
                ev = _q.get_nowait()
            except queue.Empty:
                break
            if not any(p["key"] == ev["key"] for p in _pending):
                _pending.append(ev)
        _pending[:] = [p for p in _pending if now - p["ts"] <= PENDING_TTL][-20:]
        return sorted(_pending, key=lambda p: (p["level"] != "high", p["ts"]))


def done(key):
    with _lock:
        _pending[:] = [p for p in _pending if p["key"] != key]


def reset():
    with _lock:
        _pending.clear()
        while not _q.empty():
            try:
                _q.get_nowait()
            except queue.Empty:
                break


# ---------- источник: активное окно ----------
def foreground_title():
    """Заголовок активного окна (только Windows). Пустая строка, если узнать нельзя."""
    try:
        import ctypes
        u = ctypes.windll.user32
        h = u.GetForegroundWindow()
        n = u.GetWindowTextLengthW(h)
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(h, buf, n + 1)
        return buf.value or ""
    except Exception:
        return ""


def scan_window():
    """Чтение активного окна через UI Automation: [(название_окна, текст_сообщения)]. Вызывать в потоке с COM."""
    from skills import uia_cmd as U
    w, err = U._window()
    if err:
        return []
    top, title = w
    out = []
    for it in U.collect(top, limit=300, tlimit=1.5):
        if it["name"] and not it["pwd"] and it["kind"] in ("TextControl", "ButtonControl") and EVENT_ALERT.search(it["name"]):
            out.append((title, it["name"]))
    return out[:3]


def window_step(state, gate, get_title, scan, now=None):
    """Один шаг наблюдения (для потока и для тестов). state хранит title/since/scanned/last_scan."""
    now = now or time.time()
    if not gate():
        return
    title = get_title()
    if title != state.get("title"):
        state.update(title=title, since=now, scanned=None)
        window_state.update(title=title, since=now)
        return
    if (title and state.get("scanned") != title and now - state["since"] >= 3 and not SKIP_TITLES.search(title)
            and now - state.get("last_scan", 0) >= MIN_SCAN_GAP):
        state.update(scanned=title, last_scan=now)
        for wtitle, name in scan():
            post("window_alert", f"win{abs(hash((wtitle, name))) % 10**8}",
                 f"Сэр, в окне «{wtitle[:40]}» сообщение: {name[:60]}.", "mid")


def _window_loop(gate, interval):
    state = {}
    try:
        import uiautomation as auto
        init = auto.UIAutomationInitializerInThread()
    except Exception:
        auto, init = None, None
    try:
        if init:
            init.__enter__()
        while not _stop.wait(interval):
            try:
                window_step(state, gate, foreground_title, scan_window)
            except Exception as e:
                if state.get("err") != repr(e):
                    state["err"] = repr(e)
                    print("[события] окно:", repr(e))
    finally:
        if init:
            init.__exit__(None, None, None)


def start_watchers(gate, window=True, interval=2.0):
    """gate() -> можно ли сейчас наблюдать (не заблокирован, не игра, вы за ПК)."""
    if _threads:
        return
    if window:
        t = threading.Thread(target=_window_loop, args=(gate, interval), daemon=True, name="events-window")
        t.start()
        _threads.append(t)
    print("[события] наблюдение за окнами:", "включено" if window else "выключено")


def stop():
    _stop.set()
