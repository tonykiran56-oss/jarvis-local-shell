"""Блокировка ПК, сон, монитор и «режим паранойи».

Пароль Windows Джарвис НЕ запрашивает и НЕ хранит: подтверждением возврата служит
экран блокировки Windows. Фраза «отбой паранойи» работает только когда сеанс разблокирован.
Аварийный выход: удалить paranoia.json и перезапустить Джарвиса.
"""
import ctypes
import json
import os
import time

try:
    from jarvis_audio import say_text
except Exception:
    def say_text(t, *a, **k):
        print("Джарвис:", t)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(BASE_DIR, "paranoia.json")
MONITOR_DELAY = 1.5


class WinBackend:
    """Обёртка над Windows API (подменяется в тестах)."""

    def minimize_all(self):
        import winctl
        winctl.show_desktop()

    def mute(self, on=True):
        import winctl
        winctl.set_mute(bool(on))

    def lock(self):
        ctypes.windll.user32.LockWorkStation()

    def monitor_off(self):
        # SC_MONITORPOWER, 2 = выключить. Шлём реальному окну (активному, затем консоли, затем рабочему столу), не всем сразу.
        u = ctypes.windll.user32
        u.GetForegroundWindow.restype = ctypes.c_void_p
        u.GetDesktopWindow.restype = ctypes.c_void_p
        ctypes.windll.kernel32.GetConsoleWindow.restype = ctypes.c_void_p
        u.SendMessageTimeoutW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t,
                                          ctypes.c_ssize_t, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p]
        res = ctypes.c_size_t()
        for name, hwnd in (("активное окно", u.GetForegroundWindow()),
                           ("консоль", ctypes.windll.kernel32.GetConsoleWindow()),
                           ("рабочий стол", u.GetDesktopWindow())):
            if hwnd and u.SendMessageTimeoutW(hwnd, 0x0112, 0xF170, 2, 0x0002, 1500, ctypes.byref(res)):
                print(f"[монитор] команда отправлена: {name}")
                return
        print("[монитор] не удалось отправить")

    def sleep(self):
        ctypes.windll.powrprof.SetSuspendState(0, 1, 0)

    def session_locked(self):
        """True, если сейчас экран блокировки (рабочий стол ввода недоступен)."""
        u = ctypes.windll.user32
        DESKTOP_SWITCHDESKTOP = 0x0100
        h = u.OpenInputDesktop(0, False, DESKTOP_SWITCHDESKTOP)
        if not h:
            return True
        try:
            return not u.SwitchDesktop(h)
        finally:
            u.CloseDesktop(h)


backend = WinBackend()
_say = say_text
_sleep = time.sleep


# ---------------- состояние ----------------
def paranoia_active():
    return os.path.exists(STATE_FILE)


def _save_state():
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"since": time.strftime("%Y-%m-%d %H:%M:%S")}, f)


def _clear_state():
    try:
        os.remove(STATE_FILE)
    except OSError:
        pass


# ---------------- действия ----------------
def act_lock():
    _say("Блокирую компьютер.")
    backend.lock()


def act_sleep():
    _say("Перевожу компьютер в сон.")
    _sleep(1)
    backend.sleep()


def act_monitor_off():
    _say("Выключаю монитор.")
    _sleep(0.5)
    backend.monitor_off()


def act_paranoia_on():
    if paranoia_active():
        _say("Режим паранойи уже включён.")
        return
    _say("Режим паранойи включён.")  # говорим ДО отключения звука
    _save_state()
    try:
        backend.minimize_all()
        backend.mute(True)
        backend.lock()
    finally:
        _sleep(MONITOR_DELAY)
        backend.monitor_off()


def act_paranoia_off():
    if not paranoia_active():
        _say("Режим паранойи не включён.")
        return
    if backend.session_locked():
        return  # на экране блокировки молча игнорируем: пароль Windows решает всё
    backend.mute(False)
    _clear_state()
    _say("Режим паранойи отключён. С возвращением, сэр.")


# ---------------- охранник ----------------
OFF_STEMS = ("отбой", "отключ", "выключ", "отмен", "сним", "заверш")


def is_off_phrase(cmd):
    c = cmd.lower()
    return "параной" in c and any(s in c for s in OFF_STEMS)


def guard(cmd):
    """True — команда проглочена. Вставить в начало handle() после нормализации cmd."""
    if not paranoia_active():
        return False
    if is_off_phrase(cmd):
        return False  # пропускаем к act_paranoia_off
    return True


# ---------------- таблицы для commands.py ----------------
COMMANDS = [
    # «выключ… параной» раньше «включ… параной»
    (("параной", "отбой"), act_paranoia_off),
    (("параной", "отключ"), act_paranoia_off),
    (("параной", "выключ"), act_paranoia_off),
    (("параной", "отмен"), act_paranoia_off),
    (("параной", "сним"), act_paranoia_off),
    (("параной", "заверш"), act_paranoia_off),
    (["параной"], act_paranoia_on),
    (["заблокируй", "блокировка", "заблокировать"], act_lock),
    (["спящий режим", "в сон", "усыпи"], act_sleep),
    (["выключи монитор", "выключи экран", "погаси экран", "монитор выключи"], act_monitor_off),
]

HARD = {act_lock, act_sleep, act_monitor_off, act_paranoia_on, act_paranoia_off}
CONFIRM = {act_sleep: "Перевести компьютер в сон? Скажите: подтверждаю."}
TITLES = {
    act_lock: "Блокировка",
    act_sleep: "Сон",
    act_monitor_off: "Монитор выкл.",
    act_paranoia_on: "Режим паранойи",
    act_paranoia_off: "Отбой паранойи",
}

if __name__ == "__main__":
    import sys
    if "selftest" in sys.argv:
        print("Сеанс заблокирован:", backend.session_locked())
        print("Паранойя активна:", paranoia_active())
