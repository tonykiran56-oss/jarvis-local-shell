"""Управление Windows: громкость, звук, сворачивание окон."""
import ctypes
import os

user32 = ctypes.windll.user32 if os.name == "nt" else None

VK_LWIN, VK_D = 0x5B, 0x44
VK_VOLUME_MUTE, VK_VOLUME_DOWN, VK_VOLUME_UP = 0xAD, 0xAE, 0xAF
KEYEVENTF_KEYUP = 0x0002
SW_MINIMIZE = 6


def _tap(*keys):
    for k in keys:
        user32.keybd_event(k, 0, 0, 0)
    for k in reversed(keys):
        user32.keybd_event(k, 0, KEYEVENTF_KEYUP, 0)


# ---------- окна ----------
def show_desktop():
    """Свернуть все окна (Win+D)."""
    _tap(VK_LWIN, VK_D)


def minimize_current():
    """Свернуть активное окно. Рабочий стол и панель задач не трогаем."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    if buf.value in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
        return False
    user32.ShowWindow(hwnd, SW_MINIMIZE)
    return True


# ---------- громкость ----------
_vol = None


def _endpoint():
    """Интерфейс громкости через pycaw (pip install pycaw). Работает со старыми и новыми версиями."""
    global _vol
    if _vol is None:
        from ctypes import POINTER, cast
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        dev = AudioUtilities.GetSpeakers()
        if hasattr(dev, "EndpointVolume"):
            _vol = dev.EndpointVolume
        else:
            iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            _vol = cast(iface, POINTER(IAudioEndpointVolume))
    return _vol


def change_volume(delta_percent: int):
    """Изменить громкость на delta_percent %. Возвращает новый уровень или None (если сработали клавиши)."""
    try:
        v = _endpoint()
        new = min(1.0, max(0.0, v.GetMasterVolumeLevelScalar() + delta_percent / 100))
        v.SetMasterVolumeLevelScalar(new, None)
        return round(new * 100)
    except Exception as e:
        print("pycaw недоступен, использую клавиши громкости:", repr(e))
        key = VK_VOLUME_UP if delta_percent > 0 else VK_VOLUME_DOWN
        for _ in range(max(1, round(abs(delta_percent) / 2))):  # одно нажатие = 2%
            _tap(key)
        return None


def set_mute(muted: bool) -> bool:
    try:
        _endpoint().SetMute(1 if muted else 0, None)
        return True
    except Exception as e:
        print("pycaw недоступен, жму клавишу Mute (переключатель):", repr(e))
        _tap(VK_VOLUME_MUTE)
        return False


# ---------- размытие рабочего стола под окном ----------
def set_blur(hwnd: int, mode: int, tint=(10, 16, 30, 90)) -> bool:
    """mode: 0 выкл, 1 акрил (размытие и тонировка), 2 обычное размытие (Aero blur).
    Использует недокументированный, но давно работающий вызов SetWindowCompositionAttribute (Windows 10).
    tint = (R, G, B, прозрачность тонировки 0..255)."""
    if os.name != "nt" or not hwnd:
        return False
    try:
        class ACCENT_POLICY(ctypes.Structure):
            _fields_ = [("AccentState", ctypes.c_int), ("AccentFlags", ctypes.c_int),
                        ("GradientColor", ctypes.c_uint), ("AnimationId", ctypes.c_int)]

        class WCA_DATA(ctypes.Structure):
            _fields_ = [("Attribute", ctypes.c_int), ("Data", ctypes.c_void_p), ("SizeOfData", ctypes.c_size_t)]

        r, g, b, a = tint
        accent = ACCENT_POLICY({0: 0, 1: 4, 2: 3}.get(mode, 0), 0, (a << 24) | (b << 16) | (g << 8) | r, 0)
        data = WCA_DATA(19, ctypes.cast(ctypes.pointer(accent), ctypes.c_void_p), ctypes.sizeof(accent))  # 19 = WCA_ACCENT_POLICY
        fn = user32.SetWindowCompositionAttribute
        fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(WCA_DATA)]
        fn.restype = ctypes.c_int
        return bool(fn(ctypes.c_void_p(hwnd), ctypes.byref(data)))
    except Exception as e:
        print("Размытие окна недоступно:", repr(e))
        return False
