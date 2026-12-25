import os
import queue
import re
import tempfile
import time
import threading
from pydub import AudioSegment
from pygame import mixer  # pip install pygame


def _init_mixer(retries: int = 30, delay: float = 2.0) -> None:
    """После включения ПК звуковое устройство бывает не готово: пробуем несколько раз.
    Сообщаем редко (не каждые 2 секунды). Устройства так и нет: работаем без звука, а не падаем."""
    err = None
    for i in range(retries):
        try:
            mixer.init()
            return
        except Exception as e:
            err = e
            if i % 10 == 0:
                print(f"Звуковое устройство не готово, жду... ({e})")
            time.sleep(delay)
    print("Звуковое устройство не найдено: продолжаю без звука (текст остаётся в консоли).", err)
    os.environ["SDL_AUDIODRIVER"] = "dummy"
    try:
        mixer.quit()
    except Exception:
        pass
    mixer.init()


_init_mixer()
_lock = threading.Lock()
_cancel = threading.Event()
_speaking = threading.Event()
_current_emotion = "neutral"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SOUNDS = os.path.join(BASE_DIR, "sounds")

# ======================= НАСТРОЙКИ (ТОЛЬКО ОФЛАЙН) =======================
# Убрали "auto" и сетевые движки. Теперь только локальные.
# "piper" = Piper, "local" = голос Windows (запасной)
TTS_BACKEND = "piper"  

# Голос Piper (можете попробовать ru_RU-dmitri-medium или ru_RU-ruslan-medium)
#PIPER_MODEL = os.path.join(BASE_DIR, "piper", "ru_RU-ruslan-medium.onnx")
PIPER_MODEL = os.path.join(BASE_DIR, "piper", "ru_RU-denis-medium.onnx")
#PIPER_MODEL = os.path.join(BASE_DIR, "piper", "ru_RU-dmitri-medium.onnx")

# Настройки для "солидности" голоса: 
# length_scale < 1.0 = быстрее, > 1.0 = медленнее (медленнее звучит солиднее)
PIPER_LENGTH_SCALE = 1.05  

def _setting(key, default):
    """Голос и скорость из settings.json (окно настроек); без него остаются значения выше."""
    try:
        import settings
        return settings.get(key) or default
    except Exception:
        return default


def label() -> str:
    """Имя ассистента для подписи в консоли (settings.json: assistant_name), без жёсткого «Джарвис»."""
    try:
        import settings
        return str(settings.get("assistant_name") or "").strip() or "Ассистент"
    except Exception:
        return "Ассистент"


MUTE_FILE = os.path.join(BASE_DIR, "output", "mute.flag")   # кнопка звука в панели


def tts_enabled() -> bool:
    """Озвучка включена? (кнопка в панели, затем settings.json: tts_enabled; при ошибке считаем, что включена)."""
    if os.path.exists(MUTE_FILE):
        return False
    try:
        import settings
        return bool(settings.get("tts_enabled"))
    except Exception:
        return True


FIRST_CHUNK_CHARS = 120
CHUNK_CHARS = 220
# =======================================================================


_said = []   # (момент, нормализованный текст) последних фраз Джарвиса: защита от эха из колонок


def _norm_words(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", (text or "").lower()).split())


def _note_said(text: str) -> None:
    n = _norm_words(text)
    if len(n) >= 8:
        _said.append((time.time(), n))
        del _said[:-8]


def is_echo(text: str, sec: float = 25.0) -> bool:
    """Распознанный текст — это то, что Джарвис только что сам сказал?"""
    n = _norm_words(text)
    if len(n) < 8:
        return False
    now = time.time()
    for t, s in _said:
        if now - t > sec:
            continue
        short, long_ = (n, s) if len(n) <= len(s) else (s, n)
        if short in long_ and len(short) >= 0.7 * len(long_):   # почти вся фраза, а не одно слово из неё
            return True
    return False


def is_speaking() -> bool:
    return _speaking.is_set()


def stop_speaking() -> None:
    _cancel.set()
    try:
        mixer.music.stop()
    except Exception:
        pass
    if _engine is not None:
        try:
            _engine.stop()
        except Exception:
            pass


def _play(path: str) -> None:
    mixer.music.load(path)
    mixer.music.play()
    while mixer.music.get_busy():
        if _cancel.is_set():
            mixer.music.stop()
            break
        time.sleep(0.05)
    try:
        mixer.music.unload()
    except Exception:
        pass


def say_file(name: str, text_backup: str = "") -> None:
    if not tts_enabled():
        print(f"{label()}:", text_backup or name)
        return
    if _non_ru() and text_backup and text_backup.strip():
        say_text(text_backup)      # записанные .wav русские: в английском режиме говорим текстом
        return
    path = next(
        (p for ext in (".wav", ".mp3")
         if os.path.exists(p := os.path.join(SOUNDS, name + ext))),
        None,
    )
    if path is None:
        # Записанного файла нет: говорим запасной текст голосом Piper (раньше была тишина).
        if text_backup and text_backup.strip():
            say_text(text_backup)          # say_text сам печатает и озвучивает
        else:
            print(f"{label()}:", name)
            print(f"[звук] нет файла {name}.wav и нет запасного текста")
        return
    print(f"{label()}:", text_backup or name)
    _note_said(text_backup or name)
    with _lock:
        _cancel.clear()
        _speaking.set()   # записанная фраза тоже «говорит»: микрофон не примет её за команду
        
        # 1. Включаем зеленый цвет
        try:
            import orb_client
            orb_client.speaking(True)
        except ImportError:
            pass
            
        try:
            _play(path)
        finally:
            # 2. Держим зеленый цвет чуть дольше; флаг «говорит» снимаем тоже с запасом (эхо из колонок)
            time.sleep(0.5)
            _speaking.clear()
            try:
                import orb_client
                orb_client.speaking(False)
            except ImportError:
                pass

# ---------- подготовка текста ----------
_FOREIGN = re.compile("[　-〿぀-ヿ㐀-䶿一-鿿가-힯＀-￯]")
_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️‍]")


def prepare_text(text: str) -> str:
    m = _FOREIGN.search(text)
    if m:
        text = text[:m.start()].rstrip()
        if text and text[-1] not in ".!?…":
            end = max(text.rfind(c) for c in ".!?…")
            if end > 40:
                text = text[:end + 1]
    text = _EMOJI.sub("", text)
    text = re.sub(r"[*_`#~>|]+", "", text)
    return " ".join(text.split())


def _split(text: str) -> list:
    chunks, cur = [], ""
    for s in re.split(r"(?<=[.!?…])\s+", text):
        while len(s) > CHUNK_CHARS:
            cut = max(s.rfind(", ", 0, CHUNK_CHARS), s.rfind(" ", 0, CHUNK_CHARS))
            if cut < 40:
                cut = CHUNK_CHARS
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(s[:cut + 1].strip())
            s = s[cut + 1:].strip()
        if not s:
            continue
        limit = FIRST_CHUNK_CHARS if not chunks else CHUNK_CHARS
        if cur and len(cur) + 1 + len(s) > limit:
            chunks.append(cur)
            cur = s
        else:
            cur = (cur + " " + s).strip()
    if cur:
        chunks.append(cur)
    return chunks


# ---------- синтез ----------
def _tmp(suffix: str) -> str:
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as f:
        return f.name


def _rm(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


_engine = None


def _local_voice(text: str) -> None:
    """Голос Windows (SAPI) напрямую: новый объект на каждую фразу, COM в потоке, прерывание по _cancel.
    pyttsx3 на Windows замолкает после первой фразы, поэтому он здесь не используется."""
    try:
        import pythoncom
        import win32com.client
    except ImportError as e:
        print("Озвучка Windows недоступна (нужен pywin32):", repr(e))
        return
    try:
        pythoncom.CoInitialize()
    except Exception:
        pass
    v = None
    try:
        v = win32com.client.Dispatch("SAPI.SpVoice")
        is_ru = any(("а" <= ch.lower() <= "я") or ch in "ёЁ" for ch in text)
        keys = (("russian", "ru-ru", "ru_ru", "irina", "pavel") if is_ru
                else ("english", "en-us", "en_us", "en-gb", "david", "zira", "hazel"))
        for tok in v.GetVoices():
            s = (tok.Id + " " + tok.GetDescription()).lower()
            if any(k in s for k in keys):
                v.Voice = tok
                break
        else:
            print("Внимание: голос Windows для нужного языка не найден.")
        v.Rate = 1
        v.Speak(text, 1)                  # асинхронно
        while not v.WaitUntilDone(50):
            if _cancel.is_set():
                v.Speak("", 3)            # прервать речь
                break
    except Exception as e:
        print("Озвучка Windows недоступна:", repr(e))
    finally:
        v = None
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass


_piper = None
_piper_path = None


def _piper_synth(text: str):
    global _piper, _piper_path, _current_emotion
    model_path = PIPER_MODEL
    chosen = _setting("piper_model", "")
    if chosen and os.path.isfile(os.path.join(BASE_DIR, "piper", chosen)):
        model_path = os.path.join(BASE_DIR, "piper", chosen)
    if not os.path.isfile(model_path):
        return None
    path = None
    try:
        import wave
        from piper import PiperVoice
        try:
            from piper import SynthesisConfig
        except ImportError:
            try:
                from piper.voice import SynthesisConfig
            except ImportError:
                SynthesisConfig = None
                
        if _piper is None or _piper_path != model_path:  # сменили голос в настройках: загружаем новый
            _piper = PiperVoice.load(model_path)
            _piper_path = model_path
            
        path = _tmp(".wav")
        
        # Настройка скорости в зависимости от эмоции
        speed = float(_setting("piper_speed", PIPER_LENGTH_SCALE))
        if _current_emotion == "sad":
            speed *= 1.19  # Говорит медленнее
        elif _current_emotion == "happy":
            speed *= 0.90  # Говорит быстрее
        elif _current_emotion == "angry":
            speed *= 0.86  # Говорит резко и быстро
            
        with wave.open(path, "wb") as wav:
            if SynthesisConfig is not None:
                _piper.synthesize_wav(text, wav, syn_config=SynthesisConfig(length_scale=speed))
            else:
                _piper.synthesize_wav(text, wav)
        return path
    except Exception as e:
        print("Piper недоступен:", repr(e))
        if path:
            _rm(path)
        return None


_SYNTH = {"piper": _piper_synth}


def _engine_order() -> list:
    # Всегда Piper. Если он упадет, сработает локальный голос Windows.
    return ["piper"]


def _speak(text: str) -> None:
    chunks = _split(text)
    order = _engine_order()
    ready = queue.Queue(maxsize=2)

    def producer():
        idx = 0
        try:
            for ch in chunks:
                if _cancel.is_set():
                    break
                path = None
                while idx < len(order):
                    path = _SYNTH[order[idx]](ch)
                    if path or _cancel.is_set():
                        break
                    idx += 1
                ready.put((path, ch))
        except Exception as e:
            print("Озвучка: ошибка синтеза:", repr(e))
        finally:
            ready.put(None)

    threading.Thread(target=producer, daemon=True).start()
    while True:
        item = ready.get()
        if item is None:
            break
        path, ch = item
        if _cancel.is_set():
            if path:
                _rm(path)
            continue
        try:
            if path:
                _play(path)
            else:
                _local_voice(ch)  # Запасной вариант
        except Exception as e:
            print("Озвучка: ошибка воспроизведения:", repr(e))
        finally:
            if path:
                _rm(path)


_REC_FILE = os.path.join(SOUNDS, "phrases.json")
_rec_cache = (None, {})


def _norm_phrase(t: str) -> str:
    return re.sub(r"\W+", " ", str(t).lower()).strip()


def _recorded_for(text: str):
    """Имя записанного файла для готовой постоянной фразы (sounds\\phrases.json, делает gen_voice.py --index) или None.
    Фразы с подставленными числами и именами в индекс не попадают: их говорит Piper."""
    global _rec_cache
    try:
        m = os.path.getmtime(_REC_FILE)
    except OSError:
        return None
    if _rec_cache[0] != m:
        try:
            import json
            with open(_REC_FILE, encoding="utf-8") as f:
                _rec_cache = (m, json.load(f))
        except (OSError, ValueError):
            _rec_cache = (m, {})
    name = _rec_cache[1].get(_norm_phrase(text))
    if name and any(os.path.exists(os.path.join(SOUNDS, name + e)) for e in (".wav", ".mp3")):
        return name
    return None

def _tr(t):
    try:
        import lang_pack
        return lang_pack.tr(t)
    except Exception:
        return t

def _non_ru():
    try:
        import lang_pack
        return lang_pack._lang() != "ru"
    except Exception:
        return False

def say_text(text: str, emotion: str = "neutral") -> None:
    global _current_emotion
    text = prepare_text(_tr(text.strip()))
    if not text:
        return
    try:                          # контекст диалога: последняя фраза Джарвиса («запомни это», «напомни об этом»)
        import context as _ctx
        _ctx.note_answer(text)
    except Exception:
        pass
    rec = _recorded_for(text)
    if rec:                      # постоянная фраза есть в записи: играем запись пользователя, а не Piper
        say_file(rec, text)
        return
    print(f"{label()}:", text)
    _note_said(text)
    if not tts_enabled():
        return

    # Сохраняем эмоцию для синтезатора
    _current_emotion = emotion
    
    with _lock:
        _cancel.clear()
        _speaking.set()
        
        global _speak_start_time
        _speak_start_time = time.time()

        try:
            import orb_client
            orb_client.speaking(True)
        except ImportError:
            pass
            
        try:
            _speak(text)
        finally:
            _speaking.clear()
            try:
                import orb_client
                import time as t
                t.sleep(0.6)
                orb_client.speaking(False)
            except ImportError:
                pass
def say_assembled(words_list: list, fallback_text: str = ""):
    """Собирает фразу из готовых файлов и играет её.
    Если каких-то файлов нет, читает fallback_text обычным голосом (TTS)."""
    if not tts_enabled():
        return
    if _non_ru() and fallback_text:
        say_text(fallback_text)
        return
    
    combined = AudioSegment.empty()
    base_path = os.path.join(SOUNDS, "base")
    missing = []

    for word in words_list:
        path = os.path.join(base_path, f"{word}.wav")
        if os.path.exists(path):
            sound = AudioSegment.from_wav(path)
            # Добавляем небольшую паузу между словами (50 мс)
            combined += sound + AudioSegment.silent(duration=50)
        else:
            missing.append(word)

    if missing:
        print("Внимание: нет файлов:", ", ".join(missing))
        if fallback_text:
            say_text(fallback_text)
            return

    if len(combined) == 0:
        return
        
    tmp_path = _tmp(".wav")
    combined.export(tmp_path, format="wav")
    
    # Включаем сферу и играем
    with _lock:
        _cancel.clear()
        _speaking.set()
        try:
            import orb_client
            orb_client.speaking(True)
        except ImportError:
            pass
            
        try:
            _play(tmp_path)
        finally:
            _speaking.clear()
            try:
                import orb_client
                import time
                time.sleep(0.5)
                orb_client.speaking(False)
            except ImportError:
                pass
            _rm(tmp_path)            