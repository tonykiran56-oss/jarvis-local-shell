import sqlite3
import os
import re
import threading
from datetime import datetime

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "memory.db")

# Смысловой поиск (memory_vec.py). Без него или без fastembed всё работает как раньше.
try:
    import memory_vec
except Exception as _e:
    memory_vec = None
    print("[memory] смысловой поиск недоступен:", type(_e).__name__)

_indexed = False
_index_lock = threading.Lock()
_WAKE_RESIDUE = ("джарвис", "джарви", "джары", "джарвиз", "джарвес")  # обрывки обращения, которые слышит Vosk
_SECRET_FALLBACK = re.compile(r"(парол|passw|\bpin\b|пин-?код|\bseed\b|сид-?фраз|мнемоник|секретн\w* фраз|"
                              r"приватн\w* ключ|private key|\bcvv\b|\bcvc\b|api[ _-]?key|токен доступа|ключ доступа)", re.I)
SECRET_MASK = "секретная запись, скрыта"


# ---------- вспомогательное ----------
def is_secret(text: str) -> bool:
    """Похоже на пароль, seed-фразу или ключ. Такое не читаем вслух и не подсказываем модели."""
    if memory_vec is not None and hasattr(memory_vec, "is_secret"):
        return memory_vec.is_secret(text)
    return bool(_SECRET_FALLBACK.search(text))


def _clean_fact(text: str) -> str:
    """Убирает лишние пробелы, обрывки «Джарвис» и вводное «что» («запомни, что я люблю пиццу»)."""
    words = str(text).split()
    while words and words[0].lower().strip(",.") in _WAKE_RESIDUE:
        words.pop(0)
    if len(words) > 1 and words[0].lower().strip(",") == "что":
        words.pop(0)
    return " ".join(words)


def _to_epoch(stamp: str):
    try:
        return datetime.strptime(stamp, "%Y-%m-%d %H:%M").timestamp()
    except (TypeError, ValueError):
        return None


def _index(text: str, kind: str):
    """Добавить запись в смысловой индекс. Сбой индекса никогда не ломает запоминание."""
    if memory_vec is None:
        return
    try:
        memory_vec.add(text, kind)
    except Exception as e:
        print("[memory] индекс:", type(e).__name__)


def _ensure_indexed():
    """Один раз за запуск: внести в смысловой индекс то, что уже лежит в базе (дубли пропускаются)."""
    global _indexed
    if memory_vec is None or _indexed:
        return
    with _index_lock:
        if _indexed:
            return
        init_db()
        try:
            with sqlite3.connect(DB_PATH) as conn:
                facts = conn.execute("SELECT fact, created_at FROM facts ORDER BY id").fetchall()
                notes = conn.execute("SELECT text, created_at FROM notes ORDER BY id").fetchall()
            for kind, rows in (("fact", facts), ("note", notes)):
                for text, stamp in rows:
                    memory_vec.add(_clean_fact(text) if kind == "fact" else text, kind, _to_epoch(stamp))
        except Exception as e:
            print("[memory] перенос в индекс:", type(e).__name__)
            return
        _indexed = True


# ---------- база ----------
def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute('''CREATE TABLE IF NOT EXISTS facts (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            fact TEXT NOT NULL,
                            created_at TEXT NOT NULL
                        )''')
        cursor.execute('''CREATE TABLE IF NOT EXISTS notes (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            text TEXT NOT NULL,
                            created_at TEXT NOT NULL
                        )''')
        conn.commit()


def add_fact(fact: str):
    init_db()
    fact = _clean_fact(fact)
    if not fact:
        return "Что именно запомнить?"
    secret = is_secret(fact)
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        known = {_clean_fact(r[0]).lower() for r in cursor.execute("SELECT fact FROM facts")}
        if fact.lower() in known:
            return "Это я уже помню." if secret else f"Это я уже помню: {fact}"
        cursor.execute("INSERT INTO facts (fact, created_at) VALUES (?, ?)",
                       (fact, datetime.now().strftime("%Y-%m-%d %H:%M")))
        conn.commit()
    _index(fact, "fact")
    if secret:  # ответ произносится вслух: сам секрет не повторяем
        return ("Запомнил. Похоже на секрет: вслух повторять и подсказывать модели не буду. "
                "Пароли и seed-фразы надёжнее хранить в менеджере паролей.")
    return f"Запомнил: {fact}"


def get_facts(limit=5, include_secrets=False) -> list:
    """Последние факты. По умолчанию без секретов (результат читается вслух и уходит в Telegram)."""
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        rows = [r[0] for r in conn.execute("SELECT fact FROM facts ORDER BY id DESC")]
    if not include_secrets:
        rows = [r for r in rows if not is_secret(r)]
    return rows[:limit]


def add_note(text: str):
    init_db()
    text = " ".join(str(text).split())
    if not text:
        return "Что записать в заметки?"
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("INSERT INTO notes (text, created_at) VALUES (?, ?)",
                       (text, datetime.now().strftime("%Y-%m-%d %H:%M")))
        conn.commit()
    _index(text, "note")
    if is_secret(text):
        return "Заметка добавлена. Похоже на секрет: вслух читать не буду."
    return f"Заметка добавлена: {text}"


def get_notes(limit=5, include_secrets=False) -> list:
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        try:
            rows = conn.execute("SELECT text, created_at FROM notes WHERE COALESCE(done, 0) = 0 ORDER BY id DESC").fetchall()
        except sqlite3.OperationalError:      # колонки done ещё нет (её создаёт tidy_cmd при первом обращении)
            rows = conn.execute("SELECT text, created_at FROM notes ORDER BY id DESC").fetchall()
    out = [f"{stamp}: {SECRET_MASK if (is_secret(text) and not include_secrets) else text}" for text, stamp in rows]
    return out[:limit]


def delete_entry(table: str, rowid: int) -> bool:
    """Удалить один факт или заметку (кнопка в панели) вместе с записью в смысловом индексе."""
    column = {"facts": "fact", "notes": "text"}[table]     # только эти две таблицы
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute(f"SELECT {column} FROM {table} WHERE id=?", (rowid,)).fetchone()
        if not row:
            return False
        conn.execute(f"DELETE FROM {table} WHERE id=?", (rowid,))
        rest = [r[0] for r in conn.execute("SELECT fact FROM facts UNION ALL SELECT text FROM notes")]
    text = row[0]
    same = {_clean_fact(text).lower(), " ".join(text.split()).lower()}
    still_there = any(_clean_fact(r).lower() in same for r in rest)   # дубликат остался: индекс не трогаем
    if memory_vec is not None and not still_there:
        memory_vec.remove_exact(text, _clean_fact(text))
    return True


# ---------- смысловой поиск ----------
def _search_raw(query: str, limit=4) -> list:
    """Записи с пометкой secret (для внутреннего использования)."""
    _ensure_indexed()
    if memory_vec is None:
        return []
    try:
        return memory_vec.search(query, limit)
    except Exception as e:
        print("[memory] поиск:", type(e).__name__)
        return []


def search_memory(query: str, limit=4) -> list:
    """Тексты записей, близких к запросу. Секреты не возвращаются (результат читается вслух)."""
    return [r["text"] for r in _search_raw(query, limit + 3) if not r.get("secret")][:limit]


def recall_text(query: str = "", limit=4) -> str:
    """Фраза для ответа на «что ты помнишь [про ...]».
    Без запроса: последние факты (без повторов и без секретов). С запросом: найденное по смыслу и словам."""
    q = re.sub(r"^(про|о|об|обо|насчёт|насчет)\s+", "", " ".join(str(query).split()).strip(" ?!.,"), flags=re.I)
    if q.lower() in ("", "всё", "все", "меня", "обо мне", "про меня"):
        seen, facts = set(), []
        for f in get_facts(limit * 4):
            key = _clean_fact(f).lower()
            if key not in seen:
                seen.add(key)
                facts.append(_clean_fact(f))
        facts = facts[:limit]
        return ("Вот что я помню: " + "; ".join(facts) + ".") if facts else "Память пока пуста."
    raw = _search_raw(q, limit + 3)
    found = [r["text"] for r in raw if not r.get("secret")][:limit]
    hidden = any(r.get("secret") for r in raw)
    if found:
        tail = " Есть ещё секретная запись, вслух не читаю." if hidden else ""
        return "По этому вопросу я помню: " + "; ".join(found) + "." + tail
    if hidden:
        return "По этому вопросу есть секретная запись, вслух не читаю."
    return "По этому вопросу ничего не помню."


def context_for_question(question: str) -> str:
    """Блок известных фактов для подсказки умному режиму (пусто, если подходящих нет)."""
    if memory_vec is None:
        return ""
    _ensure_indexed()
    try:
        return memory_vec.context_for_prompt(question, kind="fact")
    except Exception as e:
        print("[memory] подсказка для модели:", type(e).__name__)
        return ""
