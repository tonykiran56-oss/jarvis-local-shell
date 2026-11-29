"""Яркость монитора и микрофон (mute/unmute). Без новых пакетов: ctypes + pycaw + keyboard (уже стоят).

ЯРКОСТЬ: сначала DDC/CI через dxva2 (внешние мониторы; в меню монитора должен быть включён DDC/CI),
         затем WMI через PowerShell (ноутбучные панели). Все мониторы сразу.
МИКРОФОН: системное отключение глушит и самого Джарвиса! Поэтому:
  - «выключи микрофон» всегда с автовозвратом (по умолчанию 5 минут, максимум 60);
  - горячая клавиша Ctrl+Alt+M включает/выключает микрофон без голоса;
  - при запуске Джарвиса микрофон возвращается, если он остался выключенным нами.
"""
from skill_registry import background
import ctypes
import json
import os
import re
import subprocess
import threading
import time

try:
    from jarvis_audio import say_text
except Exception:
    def say_text(t, *a, **k):
        print("Джарвис:", t)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(BASE_DIR, "mic_mute.json")
HOTKEY = "ctrl+alt+m"
STEP = 10             # шаг «прибавь/убавь» в процентах
MIN_BRIGHT = 5        # ниже не опускаем: чёрный экран нечем вернуть
MIC_DEFAULT_MIN, MIC_MAX_MIN = 5, 60


def _number(cmd):
    """Число из фразы (слова -> цифры через parse_russian_number из commands.py)."""
    try:
        from commands import parse_russian_number
        cmd = parse_russian_number(cmd)
    except Exception:
        pass
    m = re.search(r"\d+", cmd)
    return int(m.group(0)) if m else None


# =============================== ЯРКОСТЬ ===============================
def to_percent(cur, lo, hi):
    return 0 if hi <= lo else round((cur - lo) * 100 / (hi - lo))


def from_percent(p, lo, hi):
    return round(lo + max(0, min(100, p)) * (hi - lo) / 100)


class Brightness:
    """get() -> средняя яркость в % или None; set(p) -> True, если хоть один монитор принял."""

    def _ddc_monitors(self):
        import win32api
        from ctypes import wintypes

        class PM(ctypes.Structure):
            _fields_ = [("h", wintypes.HANDLE), ("desc", wintypes.WCHAR * 128)]

        d = ctypes.windll.dxva2
        res = []
        for hmon, _, _ in win32api.EnumDisplayMonitors():
            n = wintypes.DWORD()
            if not d.GetNumberOfPhysicalMonitorsFromHMONITOR(wintypes.HANDLE(int(hmon)), ctypes.byref(n)) or not n.value:
                continue
            arr = (PM * n.value)()
            if d.GetPhysicalMonitorsFromHMONITOR(wintypes.HANDLE(int(hmon)), n.value, arr):
                res.append((arr, n.value))
        return d, res

    def _ddc_get(self):
        from ctypes import wintypes
        d, mons = self._ddc_monitors()
        vals = []
        for arr, n in mons:
            for m in arr:
                lo, cur, hi = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
                if d.GetMonitorBrightness(m.h, ctypes.byref(lo), ctypes.byref(cur), ctypes.byref(hi)):
                    vals.append(to_percent(cur.value, lo.value, hi.value))
            d.DestroyPhysicalMonitors(n, arr)
        return round(sum(vals) / len(vals)) if vals else None

    def _ddc_set(self, p):
        from ctypes import wintypes
        d, mons = self._ddc_monitors()
        ok = 0
        for arr, n in mons:
            for m in arr:
                lo, cur, hi = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
                if d.GetMonitorBrightness(m.h, ctypes.byref(lo), ctypes.byref(cur), ctypes.byref(hi)):
                    if d.SetMonitorBrightness(m.h, from_percent(p, lo.value, hi.value)):
                        ok += 1
            d.DestroyPhysicalMonitors(n, arr)
        return ok > 0

    def _ps(self, script):
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                           capture_output=True, text=True, timeout=8,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.stdout.strip()

    def _wmi_get(self):
        out = self._ps("(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness).CurrentBrightness")
        nums = [int(x) for x in re.findall(r"\d+", out)]
        return round(sum(nums) / len(nums)) if nums else None

    def _wmi_set(self, p):
        p = int(max(0, min(100, p)))   # только целое: в PowerShell попадает число, не текст пользователя
        self._ps("Invoke-CimMethod -InputObject (Get-CimInstance -Namespace root/WMI -ClassName "
                 f"WmiMonitorBrightnessMethods) -MethodName WmiSetBrightness -Arguments @{{Timeout=1;Brightness={p}}}")
        return self._wmi_get() is not None

    def get(self):
        for f in (self._ddc_get, self._wmi_get):
            try:
                v = f()
                if v is not None:
                    return v
            except Exception:
                continue
        return None

    def set(self, p):
        for f in (self._ddc_set, self._wmi_set):
            try:
                if f(p):
                    return True
            except Exception:
                continue
        return False


bright = Brightness()
NO_DDC = "Не могу управлять яркостью. Включите DDC/CI в меню монитора."
UP = ("прибав", "увелич", "повыш", "ярче", "добав", "больше", "подним")
DOWN = ("убав", "уменьш", "пониз", "темн", "меньше", "приглуш", "сниз")


@background
def act_brightness(cmd=""):
    low = cmd.lower()
    if any(w in low for w in ("какая", "сколько", "покажи", "узнай")):
        cur = bright.get()
        say_text(f"Яркость {cur} процентов." if cur is not None else NO_DDC)
        return
    n = _number(low)
    if "максим" in low or "полн" in low:
        target = 100
    elif "миним" in low:
        target = MIN_BRIGHT
    elif any(w in low for w in UP) or any(w in low for w in DOWN):
        cur = bright.get()
        if cur is None:
            say_text(NO_DDC)
            return
        delta = n if n else STEP
        target = cur + delta if any(w in low for w in UP) else cur - delta
    elif n is not None:
        target = n
    else:
        say_text("На сколько процентов поставить яркость?")
        return
    target = max(MIN_BRIGHT, min(100, int(target)))
    if bright.set(target):
        say_text(f"Яркость {target} процентов.")
    else:
        say_text(NO_DDC)


# =============================== МИКРОФОН ===============================
class Mic:
    def _vol(self):
        from ctypes import POINTER, cast
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        dev = AudioUtilities.GetMicrophone()
        if hasattr(dev, "EndpointVolume"):
            return dev.EndpointVolume
        return cast(dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))

    def is_muted(self):
        return bool(self._vol().GetMute())

    def set_muted(self, on):
        self._vol().SetMute(1 if on else 0, None)


mic = Mic()
_timer = None
_lock = threading.Lock()


def _write_state(until):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"until": until}, f)
    except OSError:
        pass


def _clear_state():
    try:
        os.remove(STATE_FILE)
    except OSError:
        pass


def mic_unmute(silent=False):
    global _timer
    with _lock:
        if _timer:
            _timer.cancel()
            _timer = None
        try:
            mic.set_muted(False)
        except Exception as e:
            print("[микрофон] не удалось включить:", repr(e))
            if not silent:
                say_text("Не удалось включить микрофон.")
            return False
        _clear_state()
    if not silent:
        say_text("Микрофон включён, сэр.")
    return True


def mic_mute(minutes):
    global _timer
    minutes = max(1, min(MIC_MAX_MIN, int(minutes)))
    with _lock:
        try:
            mic.set_muted(True)
        except Exception as e:
            print("[микрофон] не удалось выключить:", repr(e))
            say_text("Не удалось выключить микрофон.")
            return False
        if _timer:
            _timer.cancel()
        _write_state(time.time() + minutes * 60)
        _timer = threading.Timer(minutes * 60, lambda: mic_unmute(silent=False))
        _timer.daemon = True
        _timer.start()
    return True


@background
def act_mic_off(cmd=""):
    n = _number(cmd.lower())
    minutes = n if n and re.search(r"мин", cmd.lower()) else MIC_DEFAULT_MIN
    if mic_mute(minutes):
        minutes = max(1, min(MIC_MAX_MIN, minutes))
        say_text(f"Микрофон выключен на {minutes} мин. Я вас не услышу: вернуть можно клавишами "
                 f"{HOTKEY.replace('+', ' плюс ')}.")


@background
def act_mic_on():
    mic_unmute()


def toggle_mic():
    """Горячая клавиша: если микрофон выключен — включить, иначе выключить на значение по умолчанию."""
    try:
        muted = mic.is_muted()
    except Exception:
        return
    if muted:
        mic_unmute()
    else:
        mic_mute(MIC_DEFAULT_MIN)
        say_text(f"Микрофон выключен на {MIC_DEFAULT_MIN} мин.")


def startup():
    """Вызвать один раз при запуске Джарвиса: вернуть микрофон, если он остался выключенным нами,
    и повесить горячую клавишу."""
    if os.path.exists(STATE_FILE):
        mic_unmute(silent=True)
    try:
        import keyboard
        keyboard.add_hotkey(HOTKEY, toggle_mic)
    except Exception as e:
        print("[микрофон] горячая клавиша недоступна:", repr(e))


TITLES = {act_brightness: "яркость", act_mic_off: "микрофон выключен", act_mic_on: "микрофон включён"}

COMMANDS = [
    (("микрофон", "включ"), act_mic_on),
    (("микрофон", "верни"), act_mic_on),
    (("микрофон", "размут"), act_mic_on),
    (("микрофон", "выключ"), act_mic_off),
    (("микрофон", "отключ"), act_mic_off),
    (("микрофон", "заглуш"), act_mic_off),
    (["яркост", "ярче", "темнее"], act_brightness),
]
