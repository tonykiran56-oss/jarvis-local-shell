"""Конструктор команд для Джарвиса: безопасно дописывает ваши JSON-файлы (sites.json, intents.json, macros.json).
Никакого кода: только белые списки действий и проверка схемой. Модель и голос сюда не подключены.

Запуск (из C:\\jarvis, venv активен):
  python jarvis_cfg.py                 меню (режим ПОЛЬЗОВАТЕЛЬ: только безопасное)
  python jarvis_cfg.py --dev           режим РАЗРАБОТЧИК (спросит подтверждение): все действия макросов, новые синонимы
Режим действует только на этот запуск и не переключается ни голосом, ни из Telegram, ни кем-либо из Джарвиса.
Честно: это защита от ошибок и от чужих команд, а не от человека у вашей клавиатуры (он может запустить --dev сам).

Что можно добавить
  сайт            «открой <имя>»                              -> sites.json (читается на лету, перезапуск не нужен)
  синоним         ещё одна фраза к существующей команде      -> intents.json (нужен перезапуск)
  макрос          «фраза» -> цепочка шагов                     -> macros.json (нужен перезапуск)
Режим ПОЛЬЗОВАТЕЛЬ: сайты только https; синонимы только к командам, которые уже есть в intents.json; макросы только из шагов
  say, open_url (https), wait (до 5 с), не более 3 шагов, без hard/confirm. Фраза не должна совпадать с уже существующей командой.
Режим РАЗРАБОТЧИК: все шаги, которые разрешает skills\\macros.py (powerplan, open_app, keys, lock, ...), до 10 шагов, любые
  существующие действия в intents.json (опасные, с цифрой и со свободным текстом loader всё равно отвергнет), конфликт фраз можно подтвердить.
Каждая запись: копия файлов перед правкой (cfg_backup\\), атомарная запись, журнал cfg_changes.log, откат командой undo.
Удалять можно только то, что добавил конструктор (cfg_added.json); ваши ручные записи не трогаются."""
import argparse
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = {"sites": "sites.json", "intents": "intents.json", "macros": "macros.json"}
SIDE = "cfg_added.json"
LOG = "cfg_changes.log"
BACKUPS = "cfg_backup"
DEV_CONFIRM = "я разработчик"

PHRASE_RE = re.compile(r"^[a-zа-яё0-9][a-zа-яё0-9 \-]{2,59}$")
USER_URL = re.compile(r"^https://[^\s/@]+\.[^\s/@]+(/\S*)?$", re.I)
DEV_URL = re.compile(r"^https?://[^\s/@]+(/\S*)?$", re.I)
USER_DO = ("say", "open_url", "wait")
TRANSLIT = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                    ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s", "t", "u",
                     "f", "h", "c", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya"]))


class CfgError(Exception):
    pass


# ---------- файлы ----------
def _p(base, name):
    return os.path.join(base, name)


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception as e:
        raise CfgError(f"{os.path.basename(path)} не читается: {e}")


def write_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def side(base):
    d = read_json(_p(base, SIDE), {})
    return {"sites": list(d.get("sites", [])), "synonyms": [list(x) for x in d.get("synonyms", [])],
            "macros": list(d.get("macros", []))}


def backup(base, names):
    """Копия существующих файлов перед правкой: cfg_backup\\ГГГГММДД-ЧЧММСС\\. Возвращает имя папки."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    d = os.path.join(base, BACKUPS, stamp)
    n = 0
    while os.path.exists(d):
        n += 1
        d = os.path.join(base, BACKUPS, f"{stamp}-{n}")
    os.makedirs(d)
    for name in names:
        src = _p(base, name)
        if os.path.exists(src):
            with open(src, "rb") as f, open(os.path.join(d, name), "wb") as g:
                g.write(f.read())
        else:
            open(os.path.join(d, name + ".absent"), "w").close()      # файла не было: при откате удалить
    return os.path.basename(d)


def log(base, mode, op, summary, bak):
    row = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "mode": mode, "op": op, "summary": summary, "backup": bak}
    with open(_p(base, LOG), "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def log_rows(base):
    rows = []
    try:
        with open(_p(base, LOG), encoding="utf-8") as f:
            for line in f:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    pass
    except FileNotFoundError:
        pass
    return rows


# ---------- проверки ----------
def norm_phrase(text):
    return " ".join((text or "").lower().split())


def check_phrase(text, what="фраза"):
    t = norm_phrase(text)
    if not PHRASE_RE.match(t):
        raise CfgError(f"{what}: 3-60 знаков, только буквы, цифры, пробел и дефис")
    if len(t.split()) > 6:
        raise CfgError(f"{what}: не больше 6 слов")
    if "джарвис" in t:
        raise CfgError(f"{what}: без слова «джарвис» (обращение добавляется само)")
    return t


def make_id(title, taken):
    slug = "".join(TRANSLIT.get(c, c) for c in norm_phrase(title))
    slug = re.sub(r"[^a-z0-9]+", "_", slug).strip("_")[:30] or "cmd"
    base, n, cand = "u_" + slug, 1, "u_" + slug
    while cand in taken:
        n += 1
        cand = f"{base}_{n}"
    return cand


def _taken_triggers(macros):
    out = []
    for m in macros:
        for t in m.get("triggers", []):
            out.append(norm_phrase(t))
    return out


def macros_module():
    """skills\\macros.py: его validate() единственный источник правды о допустимых шагах."""
    sys.path.insert(0, HERE)
    from skills import macros
    return macros


def validate_macro_user(m):
    acts = m.get("actions", [])
    if len(acts) > 3:
        return "в режиме пользователя не больше 3 шагов"
    for a in acts:
        do = a.get("do")
        if do not in USER_DO:
            return f"шаг «{do}» только в режиме разработчика (пользователю: {', '.join(USER_DO)})"
        v = str(a.get("value", ""))
        if do == "open_url" and not USER_URL.match(v):
            return "open_url: только https://адрес"
        if do == "wait" and not 0 < float(v) <= 5:
            return "wait: до 5 секунд"
        if do == "say" and len(v) > 200:
            return "say: не длиннее 200 знаков"
    if m.get("hard") or m.get("confirm"):
        return "hard/confirm только в режиме разработчика"
    if len(m.get("title", "")) > 40:
        return "название: до 40 знаков"
    return None


# ---------- операции ----------
class Cfg:
    def __init__(self, base=HERE, dev=False, find_action=None, confirm=None):
        self.base, self.dev = base, bool(dev)
        self.find_action = find_action          # фраза -> имя действия или None (проверка занятости)
        self.confirm = confirm or (lambda q: False)
        self.mode = "разработчик" if dev else "пользователь"

    def _conflict(self, phrase, own=()):
        """Фраза уже занята существующей командой? Вернёт имя действия или None."""
        if self.find_action is None:
            return None
        name = self.find_action(phrase)
        return None if (name is None or name in own) else name

    def _guard_conflict(self, phrase, own=()):
        name = self._conflict(phrase, own)
        if name:
            msg = f"фраза «{phrase}» уже занята командой {name}"
            if not self.dev:
                raise CfgError(msg + ". Придумайте другую.")
            if not self.confirm(msg + ". Всё равно добавить?"):
                raise CfgError(msg + " (отменено)")

    def _commit(self, files, op, summary, side_data):
        bak = backup(self.base, list(files) + [SIDE])
        for name, data in files.items():
            write_atomic(_p(self.base, name), data)
        write_atomic(_p(self.base, SIDE), side_data)
        log(self.base, self.mode, op, summary, bak)

    # --- сайт ---
    def add_site(self, name, url):
        key = check_phrase(name, "имя сайта")
        url = (url or "").strip()
        if not (DEV_URL if self.dev else USER_URL).match(url):
            raise CfgError("адрес: " + ("http:// или https://" if self.dev else "только https://домен.зона"))
        sites = read_json(_p(self.base, FILES["sites"]), {})
        if not isinstance(sites, dict):
            raise CfgError("sites.json: ожидается объект {имя: адрес}")
        if key in sites:
            raise CfgError(f"сайт «{key}» уже есть в sites.json")
        sites[key] = url
        sd = side(self.base)
        sd["sites"].append(key)
        self._commit({FILES["sites"]: sites}, "add-site", f"{key} -> {url}", sd)
        return f"Сайт «{key}» добавлен. Перезапуск не нужен: «открой {key}»."

    # --- синоним ---
    def add_synonym(self, action, phrase):
        action = (action or "").strip()
        ph = check_phrase(phrase, "фраза")
        if not re.match(r"^act_[a-z0-9_]+$", action):
            raise CfgError("действие: имя вида act_volume_up")
        data = read_json(_p(self.base, FILES["intents"]), {})
        if not isinstance(data, dict):
            raise CfgError("intents.json: ожидается объект {действие: [фразы]}")
        if action not in data:
            if not self.dev:
                raise CfgError(f"{action}: пользователю доступны только команды, которые уже есть в intents.json "
                               f"({', '.join(k for k in data if not k.startswith('_')) or 'пусто'})")
            data[action] = []
        known = [norm_phrase(p) for k, v in data.items() if not k.startswith("_") and isinstance(v, list) for p in v]
        if ph in known:
            raise CfgError(f"фраза «{ph}» уже есть в intents.json")
        self._guard_conflict(ph, own=(action,))
        data[action].append(ph)
        sd = side(self.base)
        sd["synonyms"].append([action, ph])
        self._commit({FILES["intents"]: data}, "add-synonym", f"{action}: {ph}", sd)
        return f"Фраза «{ph}» теперь вызывает {action}. Нужен перезапуск Джарвиса."

    # --- макрос ---
    def add_macro(self, title, triggers, actions, mid=None, hard=False, confirm=False):
        title = " ".join((title or "").split())
        if not title:
            raise CfgError("нужно название")
        trig = [check_phrase(t, "фраза запуска") for t in triggers]
        if not 1 <= len(trig) <= (3 if not self.dev else 6):
            raise CfgError("фраз запуска: от 1 до " + ("3" if not self.dev else "6"))
        for t in trig:
            if len(t) < 4:
                raise CfgError(f"«{t}»: фраза запуска от 4 знаков")
        data = read_json(_p(self.base, FILES["macros"]), {"macros": []})
        if not isinstance(data, dict) or not isinstance(data.get("macros", []), list):
            raise CfgError("macros.json: ожидается {\"macros\": [...]}")
        macros = data.setdefault("macros", [])
        taken = _taken_triggers(macros)
        for t in trig:
            for other in taken:
                if t in other or other in t:
                    raise CfgError(f"фраза «{t}» пересекается с макросом, где есть «{other}»")
        ids = {m.get("id") for m in macros}
        mid = mid or make_id(title, ids)
        if mid in ids:
            raise CfgError(f"макрос с id {mid} уже есть")
        m = {"id": mid, "title": title, "triggers": trig, "actions": actions}
        if self.dev and hard:
            m["hard"] = True
        if self.dev and confirm:
            m["confirm"] = True
        err = macros_module().validate(m)
        if err:
            raise CfgError(err)
        if not self.dev:
            err = validate_macro_user(m)
            if err:
                raise CfgError(err)
        for t in trig:
            self._guard_conflict(t)
        macros.append(m)
        sd = side(self.base)
        sd["macros"].append(mid)
        self._commit({FILES["macros"]: data}, "add-macro", f"{mid}: {', '.join(trig)}", sd)
        return f"Макрос «{title}» ({mid}) добавлен. Нужен перезапуск Джарвиса."

    # --- список / удаление / откат ---
    def listing(self):
        sd = side(self.base)
        out = []
        sites = read_json(_p(self.base, FILES["sites"]), {})
        for k in sd["sites"]:
            out.append(("site", k, f"{k} -> {sites.get(k, '(нет в файле)')}"))
        for a, p in sd["synonyms"]:
            out.append(("synonym", f"{a}|{p}", f"{a}: «{p}»"))
        macros = {m.get("id"): m for m in read_json(_p(self.base, FILES["macros"]), {"macros": []}).get("macros", [])}
        for mid in sd["macros"]:
            m = macros.get(mid)
            out.append(("macro", mid, f"{mid}: " + (", ".join(m["triggers"]) if m else "(нет в файле)")))
        return out

    def remove(self, kind, ident):
        sd = side(self.base)
        if kind == "site":
            if ident not in sd["sites"]:
                raise CfgError("такой сайт конструктор не добавлял")
            sites = read_json(_p(self.base, FILES["sites"]), {})
            sites.pop(ident, None)
            sd["sites"].remove(ident)
            files = {FILES["sites"]: sites}
        elif kind == "synonym":
            a, _, p = ident.partition("|")
            if [a, p] not in sd["synonyms"]:
                raise CfgError("такой синоним конструктор не добавлял")
            data = read_json(_p(self.base, FILES["intents"]), {})
            if p in data.get(a, []):
                data[a].remove(p)
            if a in data and not data[a]:
                data.pop(a)
            sd["synonyms"].remove([a, p])
            files = {FILES["intents"]: data}
        elif kind == "macro":
            if ident not in sd["macros"]:
                raise CfgError("такой макрос конструктор не добавлял")
            data = read_json(_p(self.base, FILES["macros"]), {"macros": []})
            data["macros"] = [m for m in data.get("macros", []) if m.get("id") != ident]
            sd["macros"].remove(ident)
            files = {FILES["macros"]: data}
        else:
            raise CfgError("тип: site, synonym или macro")
        self._commit(files, "remove", f"{kind} {ident}", sd)
        return f"Удалено: {kind} {ident}."

    def undo(self):
        rows = log_rows(self.base)
        undone = {r.get("of") for r in rows if r.get("op") == "undo"}
        todo = [r for r in rows if r.get("op") != "undo" and r.get("backup") not in undone]
        if not todo:
            raise CfgError("откатывать нечего")
        row = todo[-1]
        d = os.path.join(self.base, BACKUPS, row["backup"])
        if not os.path.isdir(d):
            raise CfgError("копия для отката не найдена: " + row["backup"])
        for fn in os.listdir(d):
            if fn.endswith(".absent"):
                try:
                    os.remove(_p(self.base, fn[:-7]))
                except FileNotFoundError:
                    pass
            else:
                with open(os.path.join(d, fn), "rb") as f:
                    raw = f.read()
                tmp = _p(self.base, fn) + ".tmp"
                with open(tmp, "wb") as g:
                    g.write(raw)
                os.replace(tmp, _p(self.base, fn))
        with open(_p(self.base, LOG), "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "mode": self.mode, "op": "undo",
                                "of": row["backup"], "summary": "откат: " + row["summary"]}, ensure_ascii=False) + "\n")
        return f"Откат: {row['summary']}. Перезапустите Джарвиса, если это были синонимы или макросы."

    def check(self):
        """Проверка файлов: читаются ли, проходят ли макросы validate. -> список проблем (пустой = всё хорошо)."""
        problems = []
        try:
            sites = read_json(_p(self.base, FILES["sites"]), {})
            for k, v in sites.items():
                if not (isinstance(v, str) and DEV_URL.match(v)):
                    problems.append(f"sites.json: «{k}» без адреса http/https")
            intents = read_json(_p(self.base, FILES["intents"]), {})
            if not isinstance(intents, dict):
                problems.append("intents.json: ожидается объект")
            data = read_json(_p(self.base, FILES["macros"]), {"macros": []})
            ids = set()
            for m in data.get("macros", []):
                err = macros_module().validate(m)
                if err or m.get("id") in ids:
                    problems.append(f"macros.json {m.get('id', '?')}: {err or 'повтор id'}")
                ids.add(m.get("id"))
        except CfgError as e:
            problems.append(str(e))
        return problems


# ---------- командная строка ----------
def parse_do(items):
    """['say=Привет', 'wait=2', 'lock'] -> [{'do':'say','value':'Привет'}, ...]."""
    out = []
    for it in items or []:
        name, eq, val = it.partition("=")
        step = {"do": name.strip()}
        if eq:
            step["value"] = val.strip()
        out.append(step)
    return out


def lazy_find_action():
    """find_action из commands: тяжёлый импорт, поэтому только здесь. None, если не получилось (проверка занятости пропускается)."""
    try:
        sys.path.insert(0, HERE)
        import commands
        return lambda ph: getattr(commands.find_action(ph), "__name__", None)
    except Exception as e:
        print("(проверка занятости фраз пропущена: commands не импортируется:", repr(e)[:80] + ")")
        return None


def ask(prompt, default=""):
    s = input(prompt + (f" [{default}]" if default else "") + ": ").strip()
    return s or default


def wizard(cfg):
    menu = ["1  добавить сайт", "2  добавить фразу к команде", "3  добавить макрос", "4  что добавлено",
            "5  удалить добавленное", "6  отменить последнее изменение", "7  проверить файлы", "0  выход"]
    while True:
        print(f"\nРежим: {cfg.mode}\n" + "\n".join(menu))
        c = ask("Выбор")
        try:
            if c == "1":
                print(cfg.add_site(ask("Как называть («открой …»)"), ask("Адрес https://…")))
            elif c == "2":
                print(cfg.add_synonym(ask("Команда (например act_volume_up)"), ask("Новая фраза")))
            elif c == "3":
                title = ask("Название")
                trig = [t.strip() for t in ask("Фразы запуска через «;»").split(";") if t.strip()]
                acts = []
                print("Шаги по одному: say=текст | open_url=https://… | wait=2 " +
                      ("| powerplan=min | open_app=C:\\путь.exe | keys=ctrl+shift+m | lock | sleep | mute | unmute ..." if cfg.dev else "")
                      + "\nПустая строка: конец.")
                while True:
                    s = ask(f"Шаг {len(acts) + 1}")
                    if not s:
                        break
                    acts += parse_do([s])
                hard = cfg.dev and ask("Требовать «подтверждаю»? (да/нет)", "нет").lower() in ("да", "y", "yes")
                print(cfg.add_macro(title, trig, acts, confirm=hard))
            elif c == "4":
                rows = cfg.listing()
                print("\n".join(f"  {k}: {d}" for k, _, d in rows) or "  пока ничего")
            elif c == "5":
                rows = cfg.listing()
                for i, (k, _, d) in enumerate(rows, 1):
                    print(f"  {i}. {k}: {d}")
                if rows:
                    n = int(ask("Номер для удаления (0 отмена)", "0"))
                    if n:
                        print(cfg.remove(rows[n - 1][0], rows[n - 1][1]))
            elif c == "6":
                print(cfg.undo())
            elif c == "7":
                p = cfg.check()
                print("\n".join(p) if p else "Файлы в порядке.")
            elif c in ("0", ""):
                return 0
        except (CfgError, ValueError, IndexError) as e:
            print("Не вышло:", e)


def main(argv=None, base=HERE, ask_fn=input):
    ap = argparse.ArgumentParser(description="Конструктор команд Джарвиса")
    ap.add_argument("--dev", action="store_true", help="режим разработчика")
    ap.add_argument("--no-check", action="store_true", help="не проверять занятость фраз (быстрее, без импорта commands)")
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("add-site"); s.add_argument("name"); s.add_argument("url")
    s = sub.add_parser("add-synonym"); s.add_argument("action"); s.add_argument("phrase")
    s = sub.add_parser("add-macro"); s.add_argument("title"); s.add_argument("--trigger", action="append", required=True)
    s.add_argument("--do", action="append", required=True); s.add_argument("--id"); s.add_argument("--confirm", action="store_true")
    sub.add_parser("list")
    s = sub.add_parser("remove"); s.add_argument("kind"); s.add_argument("ident")
    sub.add_parser("undo"); sub.add_parser("check")
    a = ap.parse_args(argv)
    dev = a.dev
    if dev and ask_fn("Режим разработчика. Для подтверждения введите «" + DEV_CONFIRM + "»: ").strip().lower() != DEV_CONFIRM:
        print("Подтверждение не введено, работаю в режиме пользователя.")
        dev = False
    cfg = Cfg(base, dev=dev, confirm=lambda q: ask_fn(q + " (да/нет): ").strip().lower() in ("да", "y", "yes"))
    if not a.no_check and a.cmd in (None, "add-synonym", "add-macro"):
        cfg.find_action = lazy_find_action()
    try:
        if a.cmd is None:
            return wizard(cfg)
        if a.cmd == "add-site":
            print(cfg.add_site(a.name, a.url))
        elif a.cmd == "add-synonym":
            print(cfg.add_synonym(a.action, a.phrase))
        elif a.cmd == "add-macro":
            print(cfg.add_macro(a.title, a.trigger, parse_do(a.do), mid=a.id, confirm=a.confirm))
        elif a.cmd == "list":
            print("\n".join(f"{k}: {d}" for k, _, d in cfg.listing()) or "пока ничего")
        elif a.cmd == "remove":
            print(cfg.remove(a.kind, a.ident))
        elif a.cmd == "undo":
            print(cfg.undo())
        elif a.cmd == "check":
            p = cfg.check()
            print("\n".join(p) if p else "Файлы в порядке.")
            return 1 if p else 0
    except CfgError as e:
        print("Не вышло:", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
