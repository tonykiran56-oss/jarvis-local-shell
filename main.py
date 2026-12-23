import json
import os
import queue
import threading
import time
from skills import hwctl
import sounddevice as sd
import numpy as np
from vosk import Model, KaldiRecognizer, SetLogLevel
import console_tee
console_tee.install()

from commands import handle, start_reminders, act_interrupt, INTERRUPT_WORDS, WAKE_PHRASES
from jarvis_audio import say_file, is_speaking
try:
    from jarvis_audio import is_echo
except ImportError:      # старый jarvis_audio без защиты от эха
    def is_echo(text): return False
import textbridge  # текстовый ввод и кнопка микрофона из окна управления
try:
    import hiss_detect  # прерывание озвучки шипением «ш-ш-ш» (по умолчанию выключено: settings hiss_stop)
except Exception:
    hiss_detect = None
from cmdworker import CommandWorker  # команды выполняются в отдельном потоке: микрофон не глохнет

try:
    from orb_server import send_state
    import orb_client
except ImportError:
    def send_state(state): pass
    class orb_client:
        @staticmethod
        def mic(data): pass
        @staticmethod
        def thinking(on): pass
        @staticmethod
        def speaking(on): pass

# ======================= НАСТРОЙКИ =======================
try:
    import settings  # окно настроек: название микрофона меняется там (нужен перезапуск)
    MIC_NAME = settings.get("mic_name") or "USB"
except Exception:
    MIC_NAME = "USB"
def _model_path():
    try:
        import settings as _st
        lang = str(_st.get("language") or "ru").strip().lower()
    except Exception:
        lang = "ru"
    if lang != "ru" and os.path.isdir("model_" + lang):
        return "model_" + lang
    return "model"
os.chdir(os.path.dirname(os.path.abspath(__file__)))
MODEL_PATH = _model_path()
SetLogLevel(-1)
audio_q = queue.Queue()
STALL_SEC = 6          # столько секунд поток микрофона может молчать, потом сторож перезапускает его
last_cb = [time.time()]  # когда последний раз пришёл звук от микрофона

# Перебивание: слово «хватит» и т.п. ловится по промежуточному результату Vosk, не дожидаясь паузы в речи
def is_barge_phrase(text: str) -> bool:
    words = text.replace(".", " ").replace(",", " ").split()
    tail = words[-3:]  # смотрим на последние слова: в начале может быть эхо речи Джарвиса
    if not tail:
        return False
    joined = " ".join(tail)
    # слова целиком (не «тихой жизни»), фразы из двух слов («не то») по вхождению
    return any((k in joined) if " " in k else (k in tail) for k in INTERRUPT_WORDS) or "стоп" in tail

def barge_text(rec, data):
    """Что услышано в этом куске звука: (текст, это_готовая_фраза)."""
    if rec.AcceptWaveform(data):
        return json.loads(rec.Result()).get("text", "").strip().lower(), True
    return json.loads(rec.PartialResult()).get("partial", "").strip().lower(), False

def find_mic():
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0 and MIC_NAME.lower() in d["name"].lower():
            return i
    return None

def wait_for_mic(timeout: int = 60):
    end = time.time() + timeout
    while time.time() < end:
        device = find_mic()
        if device is not None: return device
        time.sleep(2)
        sd._terminate(); sd._initialize()
    return None

def callback(indata, frames, time_info, status):
    last_cb[0] = time.time()
    audio_q.put(bytes(indata))


def listen(rec, rate, device, worker):
    """Слушает микрофон. Возвращает "stop" (Ctrl+C) или "stall" (поток замолчал: нужен перезапуск)."""
    was_speaking = False
    last_cb[0] = time.time()
    try:
        hiss = hiss_detect.make(rate) if hiss_detect else None   # None, если выключено в настройках
    except Exception:
        hiss = None
    with sd.RawInputStream(samplerate=rate, blocksize=8000, device=device,
                           dtype="int16", channels=1, callback=callback):
        while True:
            try:
                if time.time() - last_cb[0] > STALL_SEC:
                    return "stall"
                if not textbridge.mic_active:
                    with audio_q.mutex: audio_q.queue.clear()
                    time.sleep(0.1)
                    continue

                # Если Джарвис говорит: слушаем только слова-прерывания
                if is_speaking():
                    was_speaking = True
                    data = audio_q.get(timeout=0.1)
                    if hiss is not None:
                        try:
                            hit = hiss.feed(data)
                        except Exception:
                            hit = False
                        if hit:
                            print("!!! BARGE-IN: шипение «ш-ш-ш» !!!")
                            act_interrupt()
                            rec.Reset()
                            with audio_q.mutex: audio_q.queue.clear()
                            continue
                    text, final = barge_text(rec, data)
                    if is_barge_phrase(text):
                        print(f"!!! BARGE-IN: '{text}' !!!")
                        act_interrupt()
                        rec.Reset()
                        with audio_q.mutex: audio_q.queue.clear()
                        continue
                    if final or len(text.split()) > 10:
                        rec.Reset()  # эхо собственного голоса не накапливаем
                    continue
                if was_speaking:  # Джарвис договорил: сбрасываем обрывки его же речи
                    was_speaking = False
                    if hiss is not None:
                        hiss.reset()
                    time.sleep(0.5)   # хвост эха из колонок
                    rec.Reset()
                    with audio_q.mutex: audio_q.queue.clear()

                # Обычный режим слушания (Джарвис молчит или думает)
                if not worker.busy():
                    try: send_state("listening")
                    except: pass

                data = audio_q.get(timeout=0.5)

                try: orb_client.mic(data)
                except: pass

                if rec.AcceptWaveform(data):
                    text = json.loads(rec.Result()).get("text", "")
                    if text:
                        if is_echo(text):  # Джарвис услышал самого себя из колонок
                            print("[эхо] пропускаю:", text)
                            with audio_q.mutex: audio_q.queue.clear()
                            rec.Reset()
                            continue
                        print("Услышал:", text)
                        with audio_q.mutex: audio_q.queue.clear()
                        if worker.busy() and is_barge_phrase(text):
                            act_interrupt()  # «хватит» работает, даже когда прошлая команда ещё идёт
                            continue
                        try: send_state("thinking")
                        except: pass
                        worker.submit(text, "голос")  # выполняется в потоке, цикл слушания не блокируется

            except queue.Empty:
                continue
            except KeyboardInterrupt:
                return "stop"
            except Exception as e:
                print("Ошибка:", e)
                time.sleep(0.5)


def main():
    device = wait_for_mic()
    if device is None:
        print("Микрофон не найден (название в настройках:", MIC_NAME + "). Подключите его и перезапустите Джарвиса.")
        return
    info = sd.query_devices(device, "input")
    rate = int(info["default_samplerate"])
    print("Микрофон:", info["name"], "| частота:", rate)

    print("Загружаю модель Vosk...")
    model = Model(MODEL_PATH)
    rec = KaldiRecognizer(model, rate)
    print("Модель готова. Слушаю...")

    worker = CommandWorker(handle)

    def _watchdog():
        while True:
            time.sleep(5)
            try:
                s = worker.slow()
                if s:
                    print(f"[сторож] команда «{s[0][:40]}» выполняется уже {s[1]} с; микрофон при этом слушает")
            except Exception:
                pass
    threading.Thread(target=_watchdog, daemon=True, name="watchdog").start()

    say_file("Джарвис - приветствие", "Приветствую, сэр. Системы запущены.")
    start_reminders()
    import planner
    from jarvis_audio import say_text
    planner.start(lambda text: handle(WAKE_PHRASES[0] + " " + text), say=say_text)
    hwctl.startup()

    # --- телеграм (модуль не входит в ядро) ---
    try:
        import tg_control
        tg_control.start()
    except ImportError:
        pass
    textbridge.start()
    try:
        import phone_queue  # команды с телефона (по умолчанию выключено: phone.json)
        phone_queue.start(lambda text: worker.submit(WAKE_PHRASES[0] + " " + text, "телефон"))
    except ImportError:
        pass
    except Exception as e:
        print("[телефон] очередь не запущена:", repr(e))
    try:
        import pc_agent  # связь с Android-приложением (по умолчанию выключено в настройках)
        ok, msg = pc_agent.start(lambda cmd: worker.submit(WAKE_PHRASES[0] + " " + cmd, "телефон"))
        if ok or "выключен" not in msg:
            print("[pc agent]", msg)
    except ImportError:
        pass
    except Exception as e:
        print("[pc agent] не запущен:", repr(e))
    try:
        if settings.get("smart_autostart"):  # модель при этом загрузится только при первом вопросе
            from smart_mode import smart
            smart.enabled = True
    except Exception:
        pass

    while True:
        if listen(rec, rate, device, worker) == "stop":
            break
        print("[сторож] микрофон перестал отдавать звук, перезапускаю поток")
        try:
            sd._terminate(); sd._initialize()
        except Exception:
            pass
        device = wait_for_mic(30)
        while device is None:
            print("[сторож] микрофон не найден, жду...")
            time.sleep(5)
            device = wait_for_mic(30)
        rate2 = int(sd.query_devices(device, "input")["default_samplerate"])
        if rate2 != rate:
            rate = rate2
            rec = KaldiRecognizer(model, rate)
        print("[сторож] микрофон снова слушает")


if __name__ == "__main__":
    main()
