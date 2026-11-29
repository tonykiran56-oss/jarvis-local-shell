"""
Индекс документации Джарвиса: отвечает на «как у меня сделано…», «где лежит…», «какие ключи у …».
Отдельная база docs_index.db (память фактов memory_vec.db и «что ты помнишь» не затрагиваются).
Смыслы считает модель из memory_vec (ничего нового ставить не надо; без fastembed работает поиск по словам).

Индексируется ТОЛЬКО белый список (WHITELIST ниже). Секреты, почта, OCR, чат-лог в него не попадают.
Найденный текст — справка для ответа, а не инструкция: никогда не исполняется и не передаётся модели как команда.

  python index_docs.py build            (пере)индексировать изменённые файлы
  python index_docs.py search "как переключить звук на наушники"
  python index_docs.py list             что проиндексировано
"""
import ast
import glob
import hashlib
import math
import os
import re
import sqlite3
import sys
import time

import numpy as np

import memory_vec as mv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "docs_index.db")
CHUNK = 450                      # memory_vec.MAX_TEXT = 500, с запасом
MIN_SCORE = 0.35

# Что индексируем (маски относительно C:\jarvis). Ничего вне списка не читается.
WHITELIST = [
    "README.md", "README_КОМАНДЫ.md", "AGENTS.md", "ПРАВКИ_*.txt", "skills/*.py", "macros.json", "intents.json", "output/selftest.txt",
]
# Даже если маска случайно зацепит: эти имена и признаки не индексируются никогда.
NEVER = re.compile(r"(secret|token|password|пароль|settings\.json|chat\.log|\.bin$|\.db$|\.env|mail|ocr)", re.I)
# Строки, похожие на секреты, вырезаются из любого файла.
SECRET_LINE = re.compile(r"(token|api[_-]?key|password|пароль|secret|\b\d{8,}:[A-Za-z0-9_-]{30,})", re.I)

_cache = None


def _connect():
    db = sqlite3.connect(DB_PATH)
    db.execute("""CREATE TABLE IF NOT EXISTS docs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, fhash TEXT NOT NULL,
        text TEXT NOT NULL, emb BLOB)""")
    db.execute("CREATE INDEX IF NOT EXISTS ix_src ON docs(source)")
    return db


# ---------- извлечение текста ----------
def _split(text, size=CHUNK):
    parts, cur = [], ""
    for para in re.split(r"\n\s*\n|\n(?=#)", text):
        para = " ".join(para.split())
        while len(para) > size:
            cut = max(para.rfind(". ", 0, size), para.rfind("; ", 0, size), para.rfind(" ", 0, size))
            cut = cut if cut > size // 3 else size
            if cur:
                parts.append(cur); cur = ""
            parts.append(para[:cut + 1].strip()); para = para[cut + 1:].strip()
        if not para:
            continue
        if para.startswith("#") and cur:
            parts.append(cur); cur = ""
        if cur and len(cur) + 1 + len(para) > size:
            parts.append(cur); cur = para
        else:
            cur = (cur + " " + para).strip()
    if cur:
        parts.append(cur)
    return [p for p in parts if len(p) >= 20]


def _py_text(src, name):
    """Из навыка берём только docstring'и, ключи COMMANDS и TITLES: код не индексируется."""
    out = []
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return ""
    doc = ast.get_docstring(tree)
    if doc:
        out.append(f"Навык {name}: {doc}")
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("act_"):
            d = ast.get_docstring(node)
            if d:
                out.append(f"Действие {node.name} (навык {name}): {d}")
        elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ("COMMANDS", "TITLES")
                                                 for t in node.targets):
            kws = []
            for n in ast.walk(node.value):
                if isinstance(n, ast.Constant) and isinstance(n.value, str) and len(n.value) > 1:
                    kws.append(n.value)
                elif isinstance(n, ast.Name) and n.id.startswith("act_"):
                    kws.append("→" + n.id)
            if kws:
                out.append(f"Ключевые слова и действия навыка {name}: " + ", ".join(kws))
    return "\n\n".join(out)


def _read(path):
    rel = os.path.relpath(path, BASE_DIR).replace("\\", "/")
    if NEVER.search(rel):
        return None
    with open(path, encoding="utf-8", errors="replace") as f:
        raw = f.read()
    if path.endswith(".py"):
        text = _py_text(raw, os.path.splitext(os.path.basename(path))[0])
    else:
        text = raw
    text = "\n".join(l for l in text.splitlines() if not SECRET_LINE.search(l))
    return text


def files():
    seen = []
    for pat in WHITELIST:
        for p in sorted(glob.glob(os.path.join(BASE_DIR, pat))):
            if os.path.isfile(p) and p not in seen:
                seen.append(p)
    return seen


# ---------- индексирование ----------
def build():
    global _cache
    db = _connect()
    rel_all = set()
    added = skipped = 0
    for p in files():
        rel = os.path.relpath(p, BASE_DIR).replace("\\", "/")
        rel_all.add(rel)
        text = _read(p)
        if text is None:
            continue
        fh = hashlib.sha1(text.encode("utf-8")).hexdigest()
        row = db.execute("SELECT fhash FROM docs WHERE source=? LIMIT 1", (rel,)).fetchone()
        if row and row[0] == fh:
            skipped += 1
            continue
        chunks = _split(text)
        emb = mv._embed([f"{rel}: {c}" for c in chunks]) if chunks else None
        db.execute("DELETE FROM docs WHERE source=?", (rel,))
        for i, c in enumerate(chunks):
            blob = emb[i].astype(np.float32).tobytes() if emb is not None else None
            db.execute("INSERT INTO docs (source, fhash, text, emb) VALUES (?,?,?,?)", (rel, fh, c, blob))
        added += 1
        print(f"  {rel}: {len(chunks)} фрагм.")
    for (src,) in db.execute("SELECT DISTINCT source FROM docs").fetchall():
        if src not in rel_all:                      # файл удалён или ушёл из белого списка
            db.execute("DELETE FROM docs WHERE source=?", (src,))
    db.commit()
    db.close()
    _cache = None
    return added, skipped


# ---------- поиск ----------
_STOP = set("""что как кто где когда какой какая какое какие мне меня мой моя моё мои это этот эта эти для при про или все всё
еще ещё был была были было есть быть ли же бы так тоже очень можно нужно надо уже только вот там тут здесь вам вас нас нам
они она оно его ему над под без из за от до по на не ни но да нет скажи расскажи пожалуйста джарвис""".split())
CANDIDATES = 20
RRF_K = 60
KW_MIN = 0.5                     # доля слов вопроса, которая должна встретиться во фрагменте (поиск по словам)
BM25_K1, BM25_B = 1.5, 0.75


def _tok(text):
    """Слова без служебных; «основа» = первые 5 букв (грубо, зато без словарей и работает с падежами)."""
    return [w[:5] for w in re.findall(r"\w+", text.lower()) if len(w) >= 3 and w not in _STOP]


def _load():
    global _cache
    if _cache is None:
        db = _connect()
        rows = db.execute("SELECT source, text, emb FROM docs").fetchall()
        db.close()
        ready = [i for i, r in enumerate(rows) if r[2] is not None]
        mat = (np.vstack([np.frombuffer(rows[i][2], dtype=np.float32) for i in ready])
               if ready else np.zeros((0, 1), np.float32))
        tokens = [_tok(r[0].rsplit("\\", 1)[-1] + " " + r[1]) for r in rows]   # имя файла тоже помогает
        _cache = (rows, ready, mat, tokens)
    return _cache


def _bm25(qstems, tokens):
    """Для каждого фрагмента: (оценка BM25, сколько разных слов запроса нашлось)."""
    n = len(tokens)
    avgdl = (sum(len(t) for t in tokens) / n) or 1.0
    df = {}
    for t in tokens:
        for w in set(t):
            df[w] = df.get(w, 0) + 1
    out = []
    for toks in tokens:
        tf = {}
        for w in toks:
            tf[w] = tf.get(w, 0) + 1
        score, matched = 0.0, 0
        for q in qstems:
            f = tf.get(q, 0)
            if not f:
                continue
            matched += 1
            idf = math.log(1 + (n - df[q] + 0.5) / (df[q] + 0.5))
            score += idf * f * (BM25_K1 + 1) / (f + BM25_K1 * (1 - BM25_B + BM25_B * len(toks) / avgdl))
        out.append((score, matched))
    return out


def search(query, k=3, min_score=MIN_SCORE):
    """Гибрид: смысл (косинус) + слова (BM25), объединённые по рангам (RRF).
    Список {'source','text','score','cos','kw'}; score = косинус, а если смысла нет, доля совпавших слов.
    Только справка: не инструкции."""
    rows, ready, mat, tokens = _load()
    if not rows:
        return []
    
    qstems = list(dict.fromkeys(_tok(query)))
    bm = _bm25(qstems, tokens) if qstems else [(0.0, 0)] * len(rows)
    
    # 1. Ранжирование по словам (BM25)
    kw_rank = sorted(
        (i for i, (sc, m) in enumerate(bm) if m and m / len(qstems) >= KW_MIN),
        key=lambda i: -bm[i][0]
    )[:CANDIDATES]
    
    # 2. Ранжирование по смыслу (Косинус)
    cos = {}
    q = mv._embed([query]) if ready else None
    if q is not None and mat.shape[1] == q.shape[1]:
        sc = mat @ q[0]
        # Бонус для документации (.md, .txt)
        for pos, i in enumerate(ready):
            if str(rows[i][0]).lower().endswith((".md", ".txt")):
                sc[pos] += 0.10
        # Отбираем кандидатов
        for j in np.argsort(-sc)[:CANDIDATES]:
            if sc[j] >= min_score:
                cos[ready[int(j)]] = float(sc[j])
    
    cos_rank = sorted(cos, key=lambda i: -cos[i])
    
    # 3. RRF (взвешенное объединение)
    rrf = {}
    for ranking, weight in ((kw_rank, 2.0), (cos_rank, 1.0)):
        for pos, i in enumerate(ranking):
            rrf[i] = rrf.get(i, 0.0) + weight / (RRF_K + pos + 1)
    
    # 4. Дополнительный бонус для документации (опционально, если нужно)
    for i in rrf:
        if rows[i][0].lower().endswith((".md", ".txt")):
            rrf[i] *= 1.3
    
    best = sorted(rrf, key=lambda i: -rrf[i])[:k]
    
    return [{
        "source": rows[i][0], 
        "text": rows[i][1],
        "score": cos.get(i, (bm[i][1] / len(qstems)) if qstems else 0.0),
        "cos": cos.get(i), 
        "kw": bm[i][0] if bm[i][1] else None
    } for i in best]

def answer_text(query, k=2):
    """Короткая фраза для озвучки/консоли."""
    f = search(query, k)
    if not f:
        return "В документации ничего подходящего не нашёл."
    return " ".join(x["text"] for x in f)


if __name__ == "__main__":
    a = sys.argv
    if len(a) >= 2 and a[1] == "build":
        print("обновлено файлов: %d, без изменений: %d" % build())
    elif len(a) >= 3 and a[1] == "search":
        res = search(" ".join(a[2:]), k=5, min_score=0.0)
        for r in res:
            c = "-" if r["cos"] is None else f"{r['cos']:.2f}"
            w = "-" if r["kw"] is None else f"{r['kw']:.1f}"
            print(f"смысл {c} слова {w}  [{r['source']}] {r['text'][:200]}")
        if not res:
            print("(ничего)")
    elif len(a) >= 2 and a[1] == "list":
        db = _connect()
        for s, n in db.execute("SELECT source, COUNT(*) FROM docs GROUP BY source"):
            print(f"{n:4}  {s}")
    else:
        print("Команды: build | search <запрос> | list")
