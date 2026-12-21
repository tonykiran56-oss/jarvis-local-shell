"""Защищённое хранилище секретов Джарвиса (токен Telegram, пароль приложения Gmail).

Шифрование Windows DPAPI: файл расшифровывает только ваша учётная запись Windows на этом ПК.
Лежит в %APPDATA%\\Jarvis\\secrets.bin, то есть вне папки C:\\jarvis (не попадёт в архивы, копии и файлы,
которые вы пересылаете). В settings.json секреты не пишутся.
Порядок поиска: хранилище -> переменная среды с тем же именем (старый способ setx продолжает работать).
"""
import json
import os

APP_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Jarvis")
FILE = os.path.join(APP_DIR, "secrets.bin")
ALLOWED = ("TG_BOT_TOKEN", "TG_CHAT_ID", "MAIL_ADDRESS", "MAIL_APP_PASSWORD", "PC_AGENT_TOKEN")
ENTROPY = b"jarvis-secrets-v1"
MAX_LEN = 500


def _protect(data: bytes) -> bytes:
    import win32crypt
    return win32crypt.CryptProtectData(data, "jarvis", ENTROPY, None, None, 0)


def _unprotect(blob: bytes) -> bytes:
    import win32crypt
    return win32crypt.CryptUnprotectData(blob, ENTROPY, None, None, 0)[1]


def _check(name):
    if name not in ALLOWED:
        raise ValueError(f"неизвестное имя секрета: {name}")


def _read() -> dict:
    try:
        with open(FILE, "rb") as f:
            raw = f.read()
    except OSError:
        return {}
    try:
        data = json.loads(_unprotect(raw).decode("utf-8"))
        return {k: v for k, v in data.items() if k in ALLOWED and isinstance(v, str)}
    except Exception:
        return {}   # чужой пользователь Windows или повреждён: считаем пустым


def _write(data: dict) -> None:
    os.makedirs(APP_DIR, exist_ok=True)
    tmp = FILE + ".tmp"
    with open(tmp, "wb") as f:
        f.write(_protect(json.dumps(data, ensure_ascii=False).encode("utf-8")))
    os.replace(tmp, FILE)


def set(name: str, value: str) -> None:      # noqa: A001
    _check(name)
    value = (value or "").strip()
    if not value or len(value) > MAX_LEN or "\n" in value or "\r" in value:
        raise ValueError("пустое или слишком длинное значение")
    data = _read()
    data[name] = value
    _write(data)


def delete(name: str) -> None:
    _check(name)
    data = _read()
    if data.pop(name, None) is not None:
        _write(data)


def get(name: str, default: str = "") -> str:
    _check(name)
    return _read().get(name) or os.environ.get(name, default)


def source(name: str):
    """'хранилище' / 'переменная среды' / None. Само значение не возвращается."""
    _check(name)
    if _read().get(name):
        return "хранилище"
    return "переменная среды" if os.environ.get(name) else None


ENV_EXPORT = ("TG_BOT_TOKEN", "TG_CHAT_ID")   # только то, что читает старый код; пароль почты в среду НЕ кладём


def load_env() -> None:
    """Положить токен и chat id Telegram в os.environ, чтобы os.environ.get("TG_BOT_TOKEN") в tg_control.py и
    work_mode.py работал как раньше. Пароль почты в переменные среды не попадает (их наследуют дочерние процессы)."""
    for k, v in _read().items():
        if k in ENV_EXPORT:
            os.environ[k] = v
