"""Мост «окно -> Джарвис».
Окно управления (assistant1.py) запускается отдельным процессом (pythonw), поэтому раньше текст из него
выполнялся в СВОЕЙ копии Джарвиса: умный режим, режим кода и кнопка микрофона не влияли на настоящего.
Теперь окно шлёт текст сюда, по локальному сокету, и всё выполняется в main.py.
Только 127.0.0.1 и одноразовый ключ из ipc.token (его создаёт main.py при каждом запуске).

В main.py:  import textbridge; textbridge.start()   и   if not textbridge.mic_active: ...
В окне:     import textbridge; textbridge.send("code", "напиши функцию сортировки")
Режимы: cmd — как фраза голосом; ask — вопрос умному режиму; code — вопрос Qwen 8B (код);
        deep — «подумай глубже»; mic — on/off микрофон; reload — перечитать settings.json; say — произнести фразу;
        stop — прервать ответ и речь; tts — on/off озвучку;
        quit — выключить ассистента (как голосовая команда выключения)."""
import json
import os
import secrets
import socket
import sys
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HOST, PORT = "127.0.0.1", 5055
TOKEN_FILE = os.path.join(BASE_DIR, "ipc.token")
MAX_BYTES = 100_000
MODES = ("cmd", "ask", "code", "deep", "mic", "reload", "say", "stop", "tts", "quit")

mic_active = True   # главный цикл main.py смотрит сюда
_token = ""


def _addressed(text: str) -> str:
    """Текст из окна или с телефона всегда обращён к ассистенту: подставить его текущее имя
    (без имени handle() игнорирует команду вне открытой сессии)."""
    from commands import WAKE_PHRASES
    text = text.strip()
    if text.lower().startswith("джарвис "):   # имя, зашитое в старых вызовах
        text = text[len("джарвис "):].strip()
    if any(w in text.lower() for w in WAKE_PHRASES):
        return text
    return f"{WAKE_PHRASES[0]} {text}"


def _dispatch(mode: str, text: str):
    global mic_active
    if mode == "reload":
        import settings
        settings.reload()
        alerts = sys.modules.get("alerts")
        if alerts is not None:
            alerts.apply_settings()
        print("[окно] настройки применены")
        return
    if mode == "say":
        from jarvis_audio import say_text
        say_text(text)
        return
    if mode == "mic":
        mic_active = text.strip().lower() in ("on", "1", "true", "вкл")
        print("[окно] микрофон:", "включён" if mic_active else "выключен")
        return
    if mode == "stop":
        from commands import act_interrupt
        act_interrupt()
        return
    if mode == "quit":
        from commands import act_stop
        act_stop()
        return
    if mode == "tts":
        import jarvis_audio
        on = text.strip().lower() in ("on", "1", "true", "вкл")
        if on:
            if os.path.exists(jarvis_audio.MUTE_FILE):
                os.remove(jarvis_audio.MUTE_FILE)
        else:
            os.makedirs(os.path.dirname(jarvis_audio.MUTE_FILE), exist_ok=True)
            open(jarvis_audio.MUTE_FILE, "w").close()
            jarvis_audio.stop_speaking()
        print("[окно] озвучка:", "включена" if on else "выключена")
        return
    from commands import handle, ask_smart  # позже: окно импортирует этот файл и не должно грузить всего Джарвиса
    from smart_mode import smart
    if mode == "cmd":
        handle(_addressed(text))
        return
    smart.enabled = True
    if mode == "code":
        smart.set_profile("code")
    print(f"[окно] {mode}: {text[:80]}")
    ask_smart(text, deep=(mode == "deep"))


def _serve_conn(conn):
    try:
        conn.settimeout(5)
        data = b""
        while not data.endswith(b"\n") and len(data) < MAX_BYTES:
            chunk = conn.recv(4096)
            if not chunk:
                break
            data += chunk
        try:
            msg = json.loads(data.decode("utf-8"))
        except ValueError:
            conn.sendall(b"bad request\n")
            return
        if not secrets.compare_digest(str(msg.get("token", "")), _token):
            conn.sendall(b"denied\n")
            return
        mode, text = msg.get("mode"), str(msg.get("text", ""))[:20000]
        if mode not in MODES:
            conn.sendall(b"bad mode\n")
            return
        conn.sendall(b"ok\n")
        threading.Thread(target=_run, args=(mode, text), daemon=True).start()
    except OSError:
        pass
    finally:
        conn.close()


def _run(mode, text):
    try:
        _dispatch(mode, text)
    except Exception as e:  # ошибка одной команды не должна ронять Джарвиса
        print("[окно] ошибка:", repr(e))


BUSY_FILE = os.path.join(BASE_DIR, "output", "busy.flag")   # панель по нему показывает «Стоп»


def _busy_loop():
    """Пока ассистент думает или говорит, обновляем файл-метку."""
    while True:
        try:
            commands, audio = sys.modules.get("commands"), sys.modules.get("jarvis_audio")
            if getattr(commands, "_ask_state", "") or (audio is not None and audio.is_speaking()):
                os.makedirs(os.path.dirname(BUSY_FILE), exist_ok=True)
                with open(BUSY_FILE, "w") as f:
                    f.write("1")
            elif os.path.exists(BUSY_FILE):
                os.remove(BUSY_FILE)
        except OSError:
            pass
        time.sleep(0.3)


def _other_assistant() -> bool:
    """На порту уже отвечает ассистент? На пустой ключ он говорит denied."""
    try:
        with socket.create_connection((HOST, PORT), timeout=3) as s:
            s.sendall(b'{"token": "", "mode": "ping"}\n')
            return s.recv(64).strip() == b"denied"
    except OSError:
        return False


def start():
    """Запустить приём текста из окна. Безопасно вызывать один раз при старте main.py."""
    global _token
    _token = secrets.token_hex(16)
    try:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        # в Windows SO_REUSEADDR пускает второй экземпляр на тот же порт, поэтому порт занимаем монопольно
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR if exclusive is None else exclusive, 1)
        srv.bind((HOST, PORT))
        srv.listen(4)
        # ключ пишем только когда порт наш: иначе затрём ключ уже работающего ассистента
        with open(TOKEN_FILE, "w", encoding="utf-8") as f:
            f.write(_token)
    except OSError as e:
        if _other_assistant():
            print("[окно] ассистент уже запущен: второй экземпляр закрывается")
            sys.stdout and sys.stdout.flush()
            os._exit(0)
        print(f"[окно] мост не запущен ({type(e).__name__}): текстовый ввод из окна работать не будет")
        return False

    def loop():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=_serve_conn, args=(conn,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()
    threading.Thread(target=_busy_loop, daemon=True).start()
    print(f"[окно] текстовый ввод принимается на {HOST}:{PORT}")
    return True


def send(mode: str, text: str, timeout: float = 3.0):
    """Клиент для окна. Возвращает (успех, сообщение)."""
    try:
        with open(TOKEN_FILE, encoding="utf-8") as f:
            token = f.read().strip()
    except OSError:
        return False, "Джарвис (main.py) не запущен: нет файла ipc.token"
    try:
        with socket.create_connection((HOST, PORT), timeout=timeout) as s:
            s.sendall((json.dumps({"token": token, "mode": mode, "text": text}) + "\n").encode("utf-8"))
            reply = s.recv(64).decode("utf-8", "replace").strip()
    except OSError:
        return False, "Не удалось связаться с Джарвисом: main.py запущен?"
    return (reply == "ok"), ("" if reply == "ok" else f"Джарвис ответил: {reply}")
