"""Полоса состояния поверх экрана (Windows, ctypes): бегущая строка и мини-график.
Данные берёт только из status.py. Окно полупрозрачное, прозрачно для мыши, фокус не забирает.

  статус  : «4B загрузка 12 с • диспетчер занят 3 с», показывается, пока что-то занято
  титры   : status.caption(текст), бегущая строка того, что говорит Джарвис
  график  : statusbar.show_graph(15)  CPU и RAM за последние ~90 секунд
Когда показывать нечего, окно скрыто. Выключатель: statusbar.set_enabled(False)."""
import ctypes
import threading
import time
from ctypes import wintypes as w

import status

_CLASS = "JarvisStatusBar"
BG = (8, 16, 24)
COL = {"text": (0, 229, 255), "caption": (230, 240, 255), "cpu": (0, 229, 255), "ram": (255, 190, 0),
       "grid": (40, 60, 80), "warn": (255, 64, 64)}
BAR_H, GRAPH_H = 30, 110
SPEED_PX = 3            # пикселей за кадр (кадр ~33 мс)
GAP_PX = 120
_state = {"on": True, "graph_until": 0.0, "thread": None}


# ---------- чистая логика (проверяется без Windows) ----------
def marquee_x(text_w, view_w, tick, pad=12):
    """Позиции x для двух копий текста; (x1, x2|None). Короткий текст стоит на месте."""
    if text_w <= view_w - 2 * pad:
        return pad, None
    period = text_w + GAP_PX
    x1 = pad - (tick * SPEED_PX) % period
    return x1, x1 + period


def graph_points(values, x0, y0, width, height, vmax=100.0, n=90):
    """Значения (0..vmax) -> точки (x, y) в пикселях; y вверх = больше."""
    vals = list(values)[-n:]
    if len(vals) < 2:
        return []
    step = width / (n - 1)
    start = x0 + width - step * (len(vals) - 1)
    return [(int(start + i * step), int(y0 + height - max(0.0, min(v, vmax)) / vmax * height))
            for i, v in enumerate(vals)]


def mode(now=None):
    """'graph' | 'caption' | 'status' | None, что показывать сейчас."""
    now = now or time.time()
    if not _state["on"]:
        return None
    if now < _state["graph_until"]:
        return "graph"
    if status.get_caption():
        return "caption"
    if status.ticker_text():
        return "status"
    return None


def set_enabled(on):
    _state["on"] = bool(on)


def is_enabled():
    return _state["on"]


def show_graph(seconds=15):
    _state["graph_until"] = time.time() + seconds


def hide_graph():
    _state["graph_until"] = 0.0


# ---------- окно ----------
def start():
    """Запустить поток окна. Повторный вызов безопасен. False, если не Windows."""
    if _state["thread"] and _state["thread"].is_alive():
        return True
    try:
        ctypes.WinDLL
    except AttributeError:
        return False
    t = threading.Thread(target=_run, daemon=True, name="status-bar")
    _state["thread"] = t
    t.start()
    return True


def _rgb(c):
    return c[0] | (c[1] << 8) | (c[2] << 16)


def _run():
    try:
        _loop()
    except Exception as e:
        print("[статус-полоса] остановлена:", repr(e))


def _loop():
    u = ctypes.WinDLL("user32", use_last_error=True)
    g = ctypes.WinDLL("gdi32", use_last_error=True)
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", w.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", w.HINSTANCE), ("hIcon", w.HANDLE),
                    ("hCursor", w.HANDLE), ("hbrBackground", w.HANDLE), ("lpszMenuName", w.LPCWSTR),
                    ("lpszClassName", w.LPCWSTR)]

    class PAINTSTRUCT(ctypes.Structure):
        _fields_ = [("hdc", w.HDC), ("fErase", w.BOOL), ("rcPaint", w.RECT), ("fRestore", w.BOOL),
                    ("fIncUpdate", w.BOOL), ("rgbReserved", ctypes.c_byte * 32)]

    u.DefWindowProcW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    u.DefWindowProcW.restype = LRESULT
    u.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
    u.CreateWindowExW.restype = w.HWND
    u.BeginPaint.argtypes = [w.HWND, ctypes.POINTER(PAINTSTRUCT)]
    u.BeginPaint.restype = w.HDC
    u.EndPaint.argtypes = [w.HWND, ctypes.POINTER(PAINTSTRUCT)]
    u.FillRect.argtypes = [w.HDC, ctypes.POINTER(w.RECT), w.HBRUSH]
    u.GetClientRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
    u.SetLayeredWindowAttributes.argtypes = [w.HWND, w.COLORREF, w.BYTE, w.DWORD]
    u.SetWindowPos.argtypes = [w.HWND, w.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.UINT]
    u.ShowWindow.argtypes = [w.HWND, ctypes.c_int]
    u.InvalidateRect.argtypes = [w.HWND, ctypes.c_void_p, w.BOOL]
    u.PeekMessageW.argtypes = [ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT]
    u.DispatchMessageW.argtypes = [ctypes.POINTER(w.MSG)]
    u.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    g.CreateSolidBrush.argtypes = [w.COLORREF]
    g.CreateSolidBrush.restype = w.HBRUSH
    g.CreateFontW.argtypes = [ctypes.c_int] * 5 + [w.DWORD] * 8 + [w.LPCWSTR]
    g.CreateFontW.restype = w.HANDLE
    g.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, w.COLORREF]
    g.CreatePen.restype = w.HANDLE
    g.SelectObject.argtypes = [w.HDC, w.HANDLE]
    g.SelectObject.restype = w.HANDLE
    g.SetBkMode.argtypes = [w.HDC, ctypes.c_int]
    g.SetTextColor.argtypes = [w.HDC, w.COLORREF]
    g.TextOutW.argtypes = [w.HDC, ctypes.c_int, ctypes.c_int, w.LPCWSTR, ctypes.c_int]
    g.GetTextExtentPoint32W.argtypes = [w.HDC, w.LPCWSTR, ctypes.c_int, ctypes.POINTER(w.SIZE)]
    g.MoveToEx.argtypes = [w.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
    g.LineTo.argtypes = [w.HDC, ctypes.c_int, ctypes.c_int]
    g.DeleteObject.argtypes = [w.HANDLE]
    k.GetModuleHandleW.argtypes = [w.LPCWSTR]
    k.GetModuleHandleW.restype = w.HINSTANCE
    try:
        u.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass

    vx, vy, vw = u.GetSystemMetrics(76), u.GetSystemMetrics(77), u.GetSystemMetrics(78)
    width = int(vw * 0.6)
    x = vx + (vw - width) // 2
    bg = g.CreateSolidBrush(_rgb(BG))
    font = g.CreateFontW(-18, 0, 0, 0, 600, 0, 0, 0, 1, 0, 0, 4, 0, "Segoe UI")
    pens = {n: g.CreatePen(0, 2, _rgb(COL[n])) for n in ("cpu", "ram")}
    grid_pen = g.CreatePen(0, 1, _rgb(COL["grid"]))
    cur = {"mode": None, "tick": 0}

    def paint(hdc, rc):
        u.FillRect(hdc, ctypes.byref(rc), bg)
        m = cur["mode"]
        old = g.SelectObject(hdc, font)
        g.SetBkMode(hdc, 1)
        if m in ("status", "caption"):
            text = status.get_caption() if m == "caption" else status.ticker_text()
            sz = w.SIZE()
            g.GetTextExtentPoint32W(hdc, text or " ", len(text or " "), ctypes.byref(sz))
            g.SetTextColor(hdc, _rgb(COL["caption" if m == "caption" else "text"]))
            x1, x2 = marquee_x(sz.cx, rc.right - rc.left, cur["tick"])
            ty = (rc.bottom - sz.cy) // 2
            g.TextOutW(hdc, x1, ty, text, len(text))
            if x2 is not None:
                g.TextOutW(hdc, x2, ty, text, len(text))
        elif m == "graph":
            pw, ph = rc.right - rc.left - 24, rc.bottom - rc.top - 44
            old_pen = g.SelectObject(hdc, grid_pen)
            for frac in (0.0, 0.5, 1.0):
                yy = 34 + int(ph * frac)
                g.MoveToEx(hdc, 12, yy, None)
                g.LineTo(hdc, 12 + pw, yy)
            for name in ("cpu", "ram"):
                pts = graph_points(status.history(name), 12, 34, pw, ph)
                if len(pts) >= 2:
                    g.SelectObject(hdc, pens[name])
                    g.MoveToEx(hdc, pts[0][0], pts[0][1], None)
                    for px, py in pts[1:]:
                        g.LineTo(hdc, px, py)
            g.SelectObject(hdc, old_pen)
            c, r = status.last("cpu"), status.last("ram")
            label = "нагрузка:  ЦП " + (f"{c:.0f}%" if c is not None else "—") + "   ОЗУ " + \
                    (f"{r:.0f}%" if r is not None else "—")
            g.SetTextColor(hdc, _rgb(COL["text"]))
            g.TextOutW(hdc, 12, 6, label, len(label))
        g.SelectObject(hdc, old)

    def proc(hwnd, msg, wp, lp):
        if msg == 0x000F:
            ps = PAINTSTRUCT()
            hdc = u.BeginPaint(hwnd, ctypes.byref(ps))
            rc = w.RECT()
            u.GetClientRect(hwnd, ctypes.byref(rc))
            paint(hdc, rc)
            u.EndPaint(hwnd, ctypes.byref(ps))
            return 0
        if msg == 0x0014:
            return 1
        return u.DefWindowProcW(hwnd, msg, wp, lp)

    cb = WNDPROC(proc)
    hinst = k.GetModuleHandleW(None)
    wc = WNDCLASSW()
    wc.lpfnWndProc = cb
    wc.hInstance = hinst
    wc.lpszClassName = _CLASS
    u.RegisterClassW(ctypes.byref(wc))
    ex = 0x00080000 | 0x00000008 | 0x00000020 | 0x00000080 | 0x08000000   # LAYERED TOPMOST TRANSPARENT TOOLWINDOW NOACTIVATE
    hwnd = u.CreateWindowExW(ex, _CLASS, "JarvisStatus", 0x80000000, x, vy, width, BAR_H, None, None, hinst, None)
    if not hwnd:
        raise OSError(f"CreateWindowEx: {ctypes.get_last_error()}")
    u.SetLayeredWindowAttributes(hwnd, 0, 215, 0x2)       # LWA_ALPHA: полупрозрачная панель
    msg = w.MSG()
    shown = None
    while True:
        while u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            u.DispatchMessageW(ctypes.byref(msg))
        m = mode()
        if m != cur["mode"]:
            cur["mode"] = m
            if m is None:
                u.ShowWindow(hwnd, 0)                      # SW_HIDE
                shown = None
            else:
                h = GRAPH_H if m == "graph" else BAR_H
                if shown != h:
                    u.SetWindowPos(hwnd, w.HWND(-1), x, vy + 4, width, h, 0x0010 | 0x0040)
                    shown = h
                u.ShowWindow(hwnd, 4)                      # SW_SHOWNOACTIVATE
        if m is not None:
            cur["tick"] += 1
            u.InvalidateRect(hwnd, None, True)
        time.sleep(0.033 if m in ("status", "caption") else 0.5 if m == "graph" else 0.2)
