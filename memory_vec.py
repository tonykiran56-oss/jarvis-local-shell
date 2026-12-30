"""
Смысловая память Джарвиса v2 (контекстный индекс + гибридный поиск): надстройка рядом с memory_db.py.

Что нового по сравнению с v1 (идея Contextual Retrieval от Anthropic, но без облака и без модели):
  * Контекстный индекс. Перед индексацией к каждой записи добавляется короткий контекст: «Факт о пользователе (семья, питомцы): ...».
    Категория определяется правилами по словам, поэтому «кот Барсик» находится по вопросу «какие у меня животные?».
    Сам текст записи и структура базы не меняются (синхронизация с телефоном работает как раньше).
  * Гибридный поиск. Смысловой поиск (косинус) и поиск по словам (BM25) объединяются по рангам (RRF):
    редкое слово, имя или число находится по буквам, перефразированный вопрос по смыслу.
  * Кэш сам обновляется, если файл memory_vec.db изменил другой процесс (например, sync_to_phone.py).
  * Секреты (пароли, seed-фразы, ключи) не попадают в подсказку модели и не читаются вслух (is_secret).
  * Для подсказки модели записи выдаются с датой: «(запомнено 2026-11-09)».
  * Первый запуск после обновления один раз пересчитывает смыслы всех записей (минуты на сотнях записей; поиск по словам работает сразу).

Смысловая память Джарвиса: надстройка рядом с memory_db.py, ничего в нём не меняет.

Зачем. Обычный поиск в SQLite ищет совпадение слов: на вопрос «что я люблю есть?» запись
«я люблю пиццу» не найдётся. Здесь каждая фраза превращается в набор чисел (смысловые «координаты»),
и ищется то, что ближе по смыслу, а не по буквам.

Почему не Chroma, FAISS и sentence-transformers. Для сотен и тысяч заметок хватает numpy.
sentence-transformers тянет PyTorch (около 2 ГБ диска и сотни МБ ОЗУ), а fastembed работает на лёгком
ONNX: модель около 220 МБ, в памяти 150–300 МБ, и она выгружается через 10 минут простоя.

Установка:  pip install fastembed numpy
(первая работа скачает модель из интернета, дальше всё офлайн; без fastembed работает
 запасной поиск по словам, но уже без «понимания смысла»)

Данные лежат в memory_vec.db рядом со скриптом. Это копия текстов: исходная база не трогается.

Как подключить к memory_db.py (3 места):
  1. Когда Джарвис запоминает фразу:        memory_vec.add(текст)
  2. «Что ты помнишь [про ...]»:             memory_vec.recall_text(запрос)      -> фраза для озвучки
  3. Умный режим (по желанию):              memory_vec.context_for_prompt(вопрос) -> блок для промпта
  Один раз перенести уже сохранённое:       python memory_vec.py sync <файл.db> <таблица> <колонка_с_текстом>
Проверка из консоли:  python memory_vec.py search "что я люблю есть"
"""

import hashlib
import math
import os
import re
import sqlite3
import sys
import threading
import time
from collections import Counter
from datetime import datetime

import numpy as np

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "memory_vec.db")
EMBED_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"  # русский поддерживает
MODEL_DIR = os.path.join(os.environ.get("LOCALAPPDATA", BASE_DIR), "SovereignShell", "embed")
MIN_SCORE = 0.35          # косинус ниже этого не считается совпадением по смыслу; подстройте по опыту
PROMPT_MIN_SCORE = 0.45   # для подсказок модели берём только более уверенные совпадения по смыслу
KW_MIN = 0.5              # по словам: доля слов вопроса, которая должна встретиться в записи
PROMPT_KW_MIN = 0.6       # то же для подсказок модели (чуть строже)
IDLE_UNLOAD_SEC = 600     # столько простоя, и модель смыслов выгружается из памяти
MAX_TEXT = 500            # длиннее запись обрезается
CTX_VERSION = "ctx1"      # версия правил контекста: при смене все смыслы пересчитываются
RRF_K = 60                # сглаживание объединения рангов
CANDIDATES = 20           # сколько кандидатов берём от каждого из двух поисков
BM25_K1, BM25_B = 1.5, 0.75

_lock = threading.RLock()
_model = None
_model_used = 0.0
_watch_started = False
_cache = None             # {'rows', 'mat', 'ready', 'tokens', 'sig'}; сбрасывается при изменениях
_embed_override = None    # для тестов: функция список_строк -> массив чисел
_warned = False


# ---------- контекст записи (без модели) ----------
# категория: (слова целиком, начала слов). Начала длиннее 3 букв, чтобы «муж» не ловило «мужчину».
CATEGORIES = [
    ("семья", ({"муж", "сын", "дочь", "мама", "папа", "брат", "дети", "жена"},
               ("жену", "жены", "жене", "женой", "мужа", "мужу", "мужем", "сына", "сыну", "дочк", "доче", "мамы", "маму",
                "маме", "папы", "папу", "папе", "сестр", "ребён", "ребен", "бабушк", "дедушк", "родител", "внук", "племянн",
                "тёщ", "тещ", "свекр"))),
    ("питомцы", ({"кот", "кошка", "пёс", "пес"}, ("кота", "коту", "котом", "кошк", "собак", "щенок", "щенк", "хомяк",
                                                  "попуга", "питомц"))),
    ("здоровье", (set(), ("аллерг", "таблетк", "лекарств", "врач", "давлен", "болезн", "диагноз", "здоровь", "витамин",
                          "диет", "операци"))),
    ("работа", ({"бизнес"}, ("работ", "проект", "клиент", "начальник", "коллег", "встреч", "дедлайн", "зарплат", "офис",
                            "заказчик"))),
    ("крипто", ({"ton", "usdt", "btc", "eth", "тон"}, ("крипт", "биткоин", "биткойн", "эфир", "токен", "airdrop", "аирдроп",
                                                       "кошел", "блокчейн", "майнин", "defi", "депин", "depin"))),
    ("техника", ({"пк", "gpu", "ram"}, ("компьютер", "ноутбук", "телефон", "смартфон", "модел", "python", "питон", "сервер",
                                        "программ", "скрипт", "джарвис", "роутер", "принтер"))),
    ("еда", ({"еда", "еду", "еды", "едой", "суп", "борщ", "чай"},
             ("пицц", "кофе", "рецепт", "готовк", "готовлю", "завтрак", "обед", "ужин", "вкусн", "кушат"))),
    ("деньги", ({"долг", "цена", "цены"}, ("деньг", "бюджет", "кредит", "ипотек", "налог", "инвест", "накопл", "стоимост"))),
    ("планы", (set(), ("планиру", "собираюсь", "завтра", "на неделе", "купить", "напомни", "поездк", "отпуск"))),
    ("предпочтения", (set(), ("люблю", "нравит", "обожаю", "предпочит", "не люблю", "ненавиж", "привык"))),
    ("место", (set(), ("живу", "адрес", "город", "улиц", "район", "дом ", "квартир", "переезд"))),
]


def categories(text):
    """Категории записи по словам (до трёх). Без модели и без интернета."""
    low = " " + text.lower() + " "
    words = set(re.findall(r"\w+", low))
    out = []
    for name, (exact, prefixes) in CATEGORIES:
        if words & exact or any((" " + p in low) if " " in p else any(w.startswith(p) for w in words) for p in prefixes):
            out.append(name)
        if len(out) == 3:
            break
    return out


SECRET_RE = re.compile(r"(парол|passw|\bpin\b|пин-?код|\bseed\b|сид-?фраз|мнемоник|секретн\w* фраз|"
                       r"приватн\w* ключ|private key|\bcvv\b|\bcvc\b|api[ _-]?key|токен доступа|ключ доступа)", re.I)


def is_secret(text):
    """Похоже ли на секрет (пароль, seed-фраза, ключ). Такие записи не уходят в подсказку модели и не читаются вслух."""
    return bool(SECRET_RE.search(text))


def index_text(text, kind="fact"):
    """Текст для индексации: контекст + запись. В базе и в ответах остаётся только сама запись."""
    label = "Заметка пользователя" if kind == "note" else "Факт о пользователе"
    cats = categories(text)
    return f"{label} ({', '.join(cats)}): {text}" if cats else f"{label}: {text}"


STOP = set("""что как кто где когда какой какая какое какие мне меня мой моя моё мои мое мною тебя тебе твой свой это этот эта эти
мою моего моему моей моим моих моём моем твою твоего твоей свою своего своей своих
для при про или все всё еще ещё был была были было есть быть ли же бы так тоже очень можно нужно надо уже только вот
там тут здесь вам вас нас нам они она оно его ему них ней нем про над под без из за от до по на не ни но да нет
помнишь помни вспомни скажи расскажи напомни пожалуйста джарвис""".split())


def _tok(text):
    """Слова для поиска по словам: без служебных, «основа» = первые 5 букв (грубо, зато без словарей)."""
    return [w[:5] for w in re.findall(r"\w+", text.lower()) if len(w) >= 3 and w not in STOP]


# ---------- модель смыслов ----------
def _normalize(m):
    m = np.asarray(m, dtype=np.float32)
    if m.ndim == 1:
        m = m[None, :]
    n = np.linalg.norm(m, axis=1, keepdims=True)
    n[n == 0] = 1.0
    return m / n


def _unload_later():
    global _model
    while True:
        time.sleep(60)
        with _lock:
            if _model is not None and time.time() - _model_used > IDLE_UNLOAD_SEC:
                _model = None
                print("[memory_vec] модель смыслов выгружена из памяти")


def _embed(texts):
    """Возвращает массив (n, d) или None, если модель недоступна."""
    global _model, _model_used, _watch_started, _warned
    if _embed_override is not None:
        return _normalize(_embed_override(texts))
    with _lock:
        try:
            if _model is None:
                from fastembed import TextEmbedding  # pip install fastembed
                _model = TextEmbedding(model_name=EMBED_MODEL, cache_dir=MODEL_DIR, local_files_only=True)
                if not _watch_started:
                    _watch_started = True
                    threading.Thread(target=_unload_later, daemon=True).start()
            vecs = list(_model.embed(list(texts)))
            _model_used = time.time()
            return _normalize(np.array(vecs))
        except ImportError:
            reason = "не установлен fastembed (pip install fastembed)"
        except Exception as e:
            reason = f"не удалось загрузить модель ({type(e).__name__})"
        if not _warned:
            _warned = True
            print(f"[memory_vec] смысловой поиск недоступен: {reason}. Работает поиск по словам.")
        return None


def available():
    """True, если смысловой поиск работает (модель загружается)."""
    return _embed(["проверка"]) is not None


# ---------- база ----------
def _connect():
    global _cache
    db = sqlite3.connect(DB_PATH)
    db.execute("""CREATE TABLE IF NOT EXISTS vec (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        h TEXT UNIQUE NOT NULL,
        text TEXT NOT NULL,
        kind TEXT NOT NULL DEFAULT 'fact',
        created REAL NOT NULL,
        emb BLOB)""")
    db.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
    row = db.execute("SELECT v FROM meta WHERE k='ctx_version'").fetchone()
    if row is None or row[0] != CTX_VERSION:
        # смыслы посчитаны по-старому (без контекста): сбрасываем, их досчитает reindex_missing()
        db.execute("UPDATE vec SET emb=NULL")
        db.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('ctx_version', ?)", (CTX_VERSION,))
        db.commit()
        _cache = None
    return db


def _clean(text):
    return " ".join(str(text).split())[:MAX_TEXT]


def _hash(text):
    return hashlib.sha1(text.lower().encode("utf-8")).hexdigest()


def _to_epoch(created):
    """Дата записи: число (секунды), строка «ГГГГ-ММ-ДД ЧЧ:ММ» из memory_db или None (= сейчас)."""
    if created is None:
        return time.time()
    if isinstance(created, (int, float)):
        return float(created)
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(str(created).strip(), fmt).timestamp()
        except ValueError:
            continue
    return time.time()


def count():
    with _lock, _connect() as db:
        return db.execute("SELECT COUNT(*) FROM vec").fetchone()[0]


def add(text, kind="fact", created=None):
    """Запомнить фразу. False, если такая уже есть или текст пустой. created: дата исходной записи (необязательно).
    Если модель сейчас недоступна, фраза всё равно сохраняется, смысл досчитает reindex_missing()."""
    global _cache
    text = _clean(text)
    if not text:
        return False
    emb = _embed([index_text(text, kind)])
    blob = emb[0].astype(np.float32).tobytes() if emb is not None else None
    with _lock:
        db = _connect()
        try:
            db.execute("INSERT INTO vec (h, text, kind, created, emb) VALUES (?, ?, ?, ?, ?)",
                       (_hash(text), text, kind, _to_epoch(created), blob))
            db.commit()
            _cache = None
            return True
        except sqlite3.IntegrityError:
            return False
        finally:
            db.close()


def reindex_missing(batch=32):
    """Досчитать смысл для записей без него (сохранены без модели или после смены правил контекста). Возвращает число."""
    global _cache
    done = 0
    with _lock:
        db = _connect()
        try:
            rows = db.execute("SELECT id, text, kind FROM vec WHERE emb IS NULL").fetchall()
            for i in range(0, len(rows), batch):
                part = rows[i:i + batch]
                emb = _embed([index_text(t, kind) for _, t, kind in part])
                if emb is None:
                    break
                for (rid, _t, _k), vec in zip(part, emb):
                    db.execute("UPDATE vec SET emb=? WHERE id=?", (vec.astype(np.float32).tobytes(), rid))
                    done += 1
            db.commit()
        finally:
            db.close()
        _cache = None
    return done


def recontext():
    """Принудительно пересчитать смыслы всех записей (после правки CATEGORIES). Возвращает число записей."""
    with _lock:
        db = _connect()
        try:
            db.execute("UPDATE vec SET emb=NULL")
            db.commit()
        finally:
            db.close()
    return reindex_missing()


def remove(fragment):
    """Забыть все записи, содержащие фрагмент текста («забудь про пиццу»). Возвращает число удалённых."""
    global _cache
    frag = _clean(fragment).lower()
    if len(frag) < 3:
        return 0
    with _lock:
        db = _connect()
        try:
            rows = db.execute("SELECT id, text FROM vec").fetchall()
            ids = [rid for rid, t in rows if frag in t.lower()]
            db.executemany("DELETE FROM vec WHERE id=?", [(i,) for i in ids])
            db.commit()
            _cache = None
            return len(ids)
        finally:
            db.close()


def remove_exact(*texts):
    """Убрать из индекса именно эти записи (в отличие от remove, без поиска по части текста)."""
    global _cache
    hashes = [(_hash(_clean(t)),) for t in texts if _clean(t)]
    with _lock:
        db = _connect()
        try:
            n = db.executemany("DELETE FROM vec WHERE h=?", hashes).rowcount
            db.commit()
            _cache = None
            return n
        finally:
            db.close()


def sync_from_sqlite(db_file, table, column, kind="fact"):
    """Разово перенести тексты из существующей базы (только чтение). Возвращает (добавлено, всего)."""
    for name in (table, column):
        if not re.fullmatch(r"\w+", name):
            raise ValueError("имя таблицы и колонки: только буквы, цифры и _")
    src = sqlite3.connect(f"file:{os.path.abspath(db_file)}?mode=ro", uri=True)
    try:
        texts = [r[0] for r in src.execute(f"SELECT {column} FROM {table}") if r[0]]
    finally:
        src.close()
    added = sum(1 for t in texts if add(t, kind))
    return added, len(texts)


# ---------- поиск ----------
def _file_sig():
    try:
        return os.path.getmtime(DB_PATH)
    except OSError:
        return 0.0


def _load():
    """Все записи, матрица смыслов, слова для BM25. Перечитывается, если файл базы изменил другой процесс."""
    global _cache
    with _lock:
        sig = _file_sig()
        if _cache is None or _cache["sig"] != sig:
            db = _connect()
            try:
                rows = db.execute("SELECT text, kind, created, emb FROM vec").fetchall()
            finally:
                db.close()
            ready = [i for i, r in enumerate(rows) if r[3] is not None]
            mat = (np.vstack([np.frombuffer(rows[i][3], dtype=np.float32) for i in ready])
                   if ready else np.zeros((0, 1), dtype=np.float32))
            tokens = [_tok(index_text(r[0], r[1])) for r in rows]
            _cache = {"rows": rows, "mat": mat, "ready": ready, "tokens": tokens, "sig": _file_sig()}
        return _cache


def _bm25(qstems, tokens):
    """Для каждой записи: (оценка BM25, сколько разных слов запроса встретилось)."""
    n = len(tokens)
    avgdl = (sum(len(t) for t in tokens) / n) or 1.0
    df = Counter()
    for t in tokens:
        df.update(set(t))
    out = []
    for toks in tokens:
        tf = Counter(toks)
        score, matched = 0.0, 0
        for s in qstems:
            f = tf.get(s, 0)
            if not f:
                continue
            matched += 1
            idf = math.log(1 + (n - df[s] + 0.5) / (df[s] + 0.5))
            score += idf * f * (BM25_K1 + 1) / (f + BM25_K1 * (1 - BM25_B + BM25_B * len(toks) / avgdl))
        out.append((score, matched))
    return out


def search(query, k=5, min_score=MIN_SCORE, kw_min=KW_MIN, kind=None):
    """Лучшие записи: смысл (косинус) и слова (BM25), объединённые по рангам. kind: только «fact» или только «note».
    Список {'text', 'kind', 'created', 'score', 'cos', 'bm25'}; score = косинус (или доля совпавших слов без модели)."""
    query = _clean(query)
    if not query:
        return []
    c = _load()
    if not c["rows"]:
        return []
    if len(c["ready"]) < len(c["rows"]):  # есть записи без смысла: пробуем досчитать (пока нет модели, ищем по словам)
        if reindex_missing():
            c = _load()
    rows = c["rows"]

    qstems = list(dict.fromkeys(_tok(query)))
    bm = _bm25(qstems, c["tokens"]) if qstems else [(0.0, 0)] * len(rows)
    kw_rank = sorted((i for i, (s, m) in enumerate(bm)
                      if m and m / len(qstems) >= kw_min and (kind is None or rows[i][1] == kind)),
                     key=lambda i: -bm[i][0])[:CANDIDATES]

    cos = {}
    q = _embed([query]) if len(c["ready"]) else None
    if q is not None and c["mat"].shape[1] == q.shape[1]:
        scores = c["mat"] @ q[0]
        order = np.argsort(-scores)[:CANDIDATES]
        for j in order:
            i = c["ready"][int(j)]
            if scores[j] >= min_score and (kind is None or rows[i][1] == kind):
                cos[i] = float(scores[j])
    cos_rank = sorted(cos, key=lambda i: -cos[i])

    rrf = {}
    for ranking in (kw_rank, cos_rank):
        for pos, i in enumerate(ranking):
            rrf[i] = rrf.get(i, 0.0) + 1.0 / (RRF_K + pos + 1)
    best = sorted(rrf, key=lambda i: (-rrf[i], -rows[i][2]))[:k]
    out = []
    for i in best:
        frac = bm[i][1] / len(qstems) if qstems else 0.0
        out.append({"text": rows[i][0], "kind": rows[i][1], "created": rows[i][2], "secret": is_secret(rows[i][0]),
                    "score": cos.get(i, frac), "cos": cos.get(i), "bm25": bm[i][0] if bm[i][1] else None})
    return out


def recent(k=5):
    with _lock:
        db = _connect()
        try:
            rows = db.execute("SELECT text, kind, created FROM vec ORDER BY created DESC LIMIT ?", (k,)).fetchall()
        finally:
            db.close()
    return [{"text": t, "kind": kind, "created": c, "score": 1.0, "secret": is_secret(t)} for t, kind, c in rows]


def recall_text(query="", k=4):
    """Фраза для озвучки на «что ты помнишь». Без запроса: последние записи, с запросом: найденные по смыслу и словам."""
    query = _clean(query)
    generic = query.lower() in ("", "всё", "все", "меня", "обо мне", "про меня", "что-нибудь")
    found = recent(k) if generic else search(query, k)
    if not found:
        return "Ничего подходящего не помню." if count() else "Память пока пуста."
    spoken = [("секретная запись, скрыта" if f.get("secret") else f["text"]) for f in found]  # вслух секреты не читаем
    return ("Вот что я помню: " if generic else "По этому вопросу я помню: ") + "; ".join(spoken) + "."


def context_for_prompt(question, k=3, min_score=PROMPT_MIN_SCORE, kind=None):
    """Блок с известными фактами для системной подсказки умного режима (с датами). Пустая строка, если нечего добавить."""
    if not count():
        return ""
    found = [f for f in search(question, k + 3, min_score, kw_min=PROMPT_KW_MIN, kind=kind) if not f.get("secret")][:k]
    if not found:
        return ""
    lines = []
    for f in found:
        day = datetime.fromtimestamp(f["created"]).strftime("%Y-%m-%d")
        lines.append(f"- {f['text']} (запомнено {day})")
    return ("Известные факты о пользователе, сказанные им самим (даты указаны; учитывай, только если уместно, "
            "и не додумывай то, чего здесь нет):\n" + "\n".join(lines))


# ---------- командная строка ----------
def _main(argv):
    if len(argv) >= 3 and argv[1] == "add":
        print("добавлено" if add(" ".join(argv[2:])) else "уже было или пусто")
    elif len(argv) >= 3 and argv[1] == "search":
        res = search(" ".join(argv[2:]), k=5, min_score=0.0)
        for r in res:
            cos = "  -  " if r["cos"] is None else f"{r['cos']:.2f}"
            bm = "  -  " if r["bm25"] is None else f"{r['bm25']:.1f}"
            print(f"смысл {cos}  слова {bm}  {r['text']}")
        if not res:
            print("(ничего)")
    elif len(argv) >= 3 and argv[1] == "explain":
        t = " ".join(argv[2:])
        print("категории:", categories(t) or "нет")
        print("индексируется как:", index_text(t))
    elif len(argv) == 5 and argv[1] == "sync":
        added, total = sync_from_sqlite(argv[2], argv[3], argv[4])
        print(f"перенесено {added} из {total}; всего в смысловой памяти {count()}")
    elif len(argv) == 2 and argv[1] == "reindex":
        print("досчитано записей:", reindex_missing())
    elif len(argv) == 2 and argv[1] == "recontext":
        print("пересчитано записей:", recontext())
    elif len(argv) == 2 and argv[1] == "count":
        print(count())
    else:
        print("Команды: add <текст> | search <запрос> | explain <текст> | sync <файл.db> <таблица> <колонка> | "
              "reindex | recontext | count")


if __name__ == "__main__":
    _main(sys.argv)
