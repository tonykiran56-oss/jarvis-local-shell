r"""Разбор памяти («ночной цикл» без права на самовольные правки).

Читает memory.db (факты и заметки), ищет:
  дубликаты   точные повторы (после очистки регистра/знаков): единственное, что можно применить командой
  похожие     почти одинаковые записи (≥80% общих слов)
  обновления  один и тот же предмет с разными данными («я живу в …», «мой вес …»): возможное противоречие
  устаревшие  «сегодня/завтра/сейчас/на этой неделе», старше 7 дней
  пустые      слишком короткие записи
Секретные записи (is_secret) не читаются и не попадают в отчёт. Модель в разборе не участвует.
Предложения: output\memory_review.md и memory_review.json. Голосом называются только числа.

Команды: «разбор памяти» · «что по памяти» · «ночной разбор памяти» (тихий, для планировщика) ·
«утренняя сводка памяти» (говорит только если есть новое) · «примени разбор памяти» (подтверждаю; удаляются
ТОЛЬКО точные дубликаты, остаётся самая ранняя запись) · «отмени разбор памяти» (возвращает удалённое).
Перед применением копия базы в memory_backup\, удалённые строки в output\memory_review_deleted.json.
Планировщик: 03:30 «ночной разбор памяти», 09:00 «утренняя сводка памяти».
"""
import json
import os
import re
import shutil
import sqlite3
import threading
from contextlib import closing
import time
from datetime import datetime

try:
    from jarvis_audio import say_text
except Exception:
    def say_text(t, *a, **k):
        print("Джарвис:", t)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(BASE_DIR, "output")
REPORT_MD = os.path.join(OUT, "memory_review.md")
REPORT_JSON = os.path.join(OUT, "memory_review.json")
DELETED = os.path.join(OUT, "memory_review_deleted.json")
BACKUPS = os.path.join(BASE_DIR, "memory_backup")
TABLES = {"facts": "fact", "notes": "text"}
TIME_WORDS = ("сегодня", "завтра", "сейчас", "на этой неделе", "в эти выходные", "вечером", "на днях")
STALE_DAYS = 7
NEAR = 0.8
SAME_SUBJECT = 0.3
LONG_OK = ()


def _db_path():
    try:
        import memory_db
        return memory_db.DB_PATH
    except Exception:
        return os.path.join(BASE_DIR, "memory.db")


def _is_secret(t):
    try:
        import memory_db
        return memory_db.is_secret(t)
    except Exception:
        return bool(re.search(r"парол|passw|\bpin\b|seed|токен|token", t, re.I))


def _norm(s):
    return " ".join(re.findall(r"\w+", str(s).lower()))


def _stems(s):
    return [w[:5] for w in re.findall(r"\w+", str(s).lower()) if len(w) >= 3]


def _jacc(a, b):
    a, b = set(a), set(b)
    return len(a & b) / len(a | b) if a and b else 0.0


def _age_days(stamp, now):
    try:
        return (now - datetime.strptime(stamp, "%Y-%m-%d %H:%M")).days
    except Exception:
        return 0


def read_rows(path=None):
    """[(table, id, text, created)] без секретов."""
    path = path or _db_path()
    rows = []
    if not os.path.exists(path):
        return rows
    with closing(sqlite3.connect(path)) as c:
        for table, col in TABLES.items():
            try:
                for i, t, s in c.execute(f"SELECT id, {col}, created_at FROM {table} ORDER BY id"):
                    if not _is_secret(t):
                        rows.append((table, i, t, s))
            except sqlite3.Error:
                pass
    return rows


def analyze(rows, now=None):
    """-> список предложений {"kind","table","ids","keep","text"}; kind=dup единственный применимый."""
    now = now or datetime.now()
    out, used = [], set()
    for table in TABLES:
        part = [r for r in rows if r[0] == table]
        # точные дубликаты
        groups = {}
        for r in part:
            groups.setdefault(_norm(r[2]), []).append(r)
        for key, g in groups.items():
            if len(g) > 1 and key:
                g.sort(key=lambda r: r[1])
                out.append({"kind": "dup", "table": table, "keep": g[0][1], "ids": [r[1] for r in g[1:]],
                            "text": g[0][2][:120]})
                used.update((table, r[1]) for r in g[1:])
        rest = [r for r in part if (table, r[1]) not in used]
        for r in rest:
            if len(_norm(r[2])) < 4:
                out.append({"kind": "tiny", "table": table, "ids": [r[1]], "text": r[2][:60]})
            elif any(w in r[2].lower() for w in TIME_WORDS) and _age_days(r[3], now) > STALE_DAYS:
                out.append({"kind": "stale", "table": table, "ids": [r[1]], "text": r[2][:120]})
        for a in range(len(rest)):
            for b in range(a + 1, len(rest)):
                ra, rb = rest[a], rest[b]
                sa, sb = _stems(ra[2]), _stems(rb[2])
                j = _jacc(sa, sb)
                if j >= NEAR:
                    out.append({"kind": "near", "table": table, "ids": [ra[1], rb[1]],
                                "text": f"{ra[2][:70]} / {rb[2][:70]}"})
                elif table == "facts" and j >= SAME_SUBJECT and _norm(ra[2]).split()[:2] == _norm(rb[2]).split()[:2] and len(sa) >= 2:
                    newer = rb if rb[1] > ra[1] else ra
                    out.append({"kind": "update", "table": table, "ids": [ra[1], rb[1]], "keep": newer[1],
                                "text": f"{ra[2][:70]} / {rb[2][:70]}"})
    return out


LABELS = {"dup": "Точные дубликаты (можно удалить командой)", "near": "Почти одинаковые (решаете вы)",
          "update": "Возможное обновление/противоречие (решаете вы)",
          "stale": "Похоже на устаревшее (решаете вы)", "tiny": "Слишком короткие (решаете вы)"}


def write_report(props, now=None):
    now = now or datetime.now()
    os.makedirs(OUT, exist_ok=True)
    lines = [f"# Разбор памяти {now:%Y-%m-%d %H:%M}", "",
             "Только предложения. Применяется голосом лишь «примени разбор памяти» (точные дубликаты).",
             "Остальное правьте вручную: «удали заметку N», «забудь …» или через окно памяти.", ""]
    for kind in ("dup", "near", "update", "stale", "tiny"):
        items = [p for p in props if p["kind"] == kind]
        if not items:
            continue
        lines += [f"## {LABELS[kind]}: {len(items)}", ""]
        for p in items:
            ids = ", ".join(f"{p['table']}#{i}" for i in p["ids"])
            keep = f" (оставить #{p['keep']})" if "keep" in p else ""
            lines.append(f"- {ids}{keep}: {p['text']}")
        lines.append("")
    if not props:
        lines.append("Предложений нет.")
    with open(REPORT_MD, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    with open(REPORT_JSON, "w", encoding="utf-8") as f:
        json.dump({"time": f"{now:%Y-%m-%d %H:%M}", "announced": False, "counts": counts(props)}, f,
                  ensure_ascii=False)


def counts(props):
    c = {}
    for p in props:
        c[p["kind"]] = c.get(p["kind"], 0) + 1
    return c


def _read_state():
    try:
        with open(REPORT_JSON, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def run_review(path=None, now=None):
    props = analyze(read_rows(path), now)
    write_report(props, now)
    return props


def _summary(c):
    if not c:
        return "в памяти всё чисто"
    names = {"dup": "точных дубликатов", "near": "почти одинаковых", "update": "возможных обновлений",
             "stale": "устаревших", "tiny": "коротких"}
    return ", ".join(f"{n} {names[k]}" for k, n in c.items() if n)


def apply_dups(path=None, now=None):
    """Удаляет точные дубликаты. -> число удалённых строк."""
    path = path or _db_path()
    props = [p for p in analyze(read_rows(path), now) if p["kind"] == "dup"]
    if not props:
        return 0
    os.makedirs(BACKUPS, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    shutil.copy2(path, os.path.join(BACKUPS, f"memory_{stamp}.db"))
    removed = []
    with closing(sqlite3.connect(path)) as c:
        for p in props:
            col = TABLES[p["table"]]
            for i in p["ids"]:
                row = c.execute(f"SELECT {col}, created_at FROM {p['table']} WHERE id=?", (i,)).fetchone()
                if row:
                    removed.append({"table": p["table"], "id": i, "text": row[0], "created_at": row[1]})
                    c.execute(f"DELETE FROM {p['table']} WHERE id=?", (i,))
        c.commit()
    batches = []
    try:
        with open(DELETED, encoding="utf-8") as f:
            batches = json.load(f)
    except Exception:
        pass
    batches.append({"stamp": stamp, "rows": removed, "undone": False})
    os.makedirs(OUT, exist_ok=True)
    with open(DELETED, "w", encoding="utf-8") as f:
        json.dump(batches[-20:], f, ensure_ascii=False)
    return len(removed)


def undo_last(path=None):
    """Возвращает строки последнего применения. -> число или None, если нечего возвращать."""
    path = path or _db_path()
    try:
        with open(DELETED, encoding="utf-8") as f:
            batches = json.load(f)
    except Exception:
        return None
    for b in reversed(batches):
        if not b.get("undone"):
            n = 0
            with closing(sqlite3.connect(path)) as c:
                for r in b["rows"]:
                    col = TABLES[r["table"]]
                    if not c.execute(f"SELECT 1 FROM {r['table']} WHERE id=?", (r["id"],)).fetchone():
                        c.execute(f"INSERT INTO {r['table']} (id, {col}, created_at) VALUES (?,?,?)",
                                  (r["id"], r["text"], r["created_at"]))
                        n += 1
                c.commit()
            b["undone"] = True
            with open(DELETED, "w", encoding="utf-8") as f:
                json.dump(batches, f, ensure_ascii=False)
            return n
    return None


# ---------- команды ----------
def _bg(fn):
    threading.Thread(target=fn, daemon=True).start()


def act_memory_review(cmd=""):
    def work():
        say_text("Сэр, " + _summary(counts(run_review())) + ". Подробности в файле memory_review.")
    _bg(work)


def act_memory_review_quiet(cmd=""):
    _bg(run_review)


def act_memory_status(cmd=""):
    st = _read_state()
    if not st:
        say_text("Сэр, разбор памяти ещё не запускался. Скажите: разбор памяти.")
        return
    say_text(f"Сэр, по состоянию на {st['time']}: {_summary(st['counts'])}.")


def act_memory_morning(cmd=""):
    st = _read_state()
    if not st or st.get("announced") or not st["counts"]:
        return
    st["announced"] = True
    try:
        with open(REPORT_JSON, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
    except Exception:
        pass
    say_text(f"Сэр, ночной разбор памяти: {_summary(st['counts'])}. Скажите «что по памяти» или откройте memory_review.")


def act_memory_apply(cmd=""):
    def work():
        n = apply_dups()
        say_text(f"Удалено дубликатов: {n}. Копия базы сохранена. Можно сказать: отмени разбор памяти."
                 if n else "Сэр, точных дубликатов нет.")
        run_review()
    _bg(work)


def act_memory_undo(cmd=""):
    def work():
        n = undo_last()
        say_text("Нечего возвращать." if n is None else f"Вернул записей: {n}.")
        if n:
            run_review()
    _bg(work)


COMMANDS = [
    (["ночной разбор памяти"], act_memory_review_quiet),
    (["утренняя сводка памяти"], act_memory_morning),
    (["примени разбор памяти", "удали дубликаты памяти"], act_memory_apply),
    (["отмени разбор памяти"], act_memory_undo),
    (["разбор памяти", "проверь память на дубликаты"], act_memory_review),
    (["что по памяти", "предложения по памяти"], act_memory_status),
]
CONFIRM = {act_memory_apply: "Удалить точные дубликаты из памяти? Скажите: подтверждаю."}
TITLES = {act_memory_review: "Разбор памяти", act_memory_review_quiet: "Ночной разбор памяти",
          act_memory_status: "Что по памяти", act_memory_morning: "Утренняя сводка памяти",
          act_memory_apply: "Удаление дубликатов памяти", act_memory_undo: "Возврат удалённого из памяти"}
