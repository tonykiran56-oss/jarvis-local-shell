"""Список навыков в skills_enabled.json + контроль целостности (хеши) вместо ручных импортов и reg.add.

Это НЕ слепая автозагрузка: исполняется только то, что вписано в список (белый список, порядок = приоритет).
  - Новый файл в skills\\ не запускается. Джарвис пишет: «найден новый навык X, подключить: --approve X».
  - Подключение одной командой: python skills_manifest.py --approve X
    (покажет, что в файле: импорты и «опасные» вызовы; спросит y/N; впишет в конец списка и запомнит хеш SHA-256).
  - Файл изменился после утверждения: режим "verify" в списке: "warn" (по умолчанию: предупредить и грузить)
    или "block" (не грузить, пока не утвердите заново). "off" отключает проверку.
  - Сломанный навык (ошибка импорта) пропускается с сообщением, а не роняет запуск.
  - Навык может сам объявить LONG_OK = {действие, ...}: свободный текст (как long_ok в router).

skills_enabled.json:
  {"first": ["selftest", ..., "@macros", "sysinfo"],   порядок = приоритет
   "last":  ["docs_cmd", "tts_cmd", "screenshot"],     после базового списка commands.py
   "ignore": ["media", "health"],                      модули с COMMANDS, подключённые иначе
   "verify": "warn"}                                   off | warn | block
  «@имя» = навык, который commands.py передаёт сам (extra), например macros.
Хеши лежат в skills_lock.json (создаётся командами --lock и --approve).

В commands.py:
  import skills_manifest
  _man = skills_manifest.apply(reg, os.path.join(BASE_DIR, "skills_enabled.json"),
                               extra={"macros": Skill("macros", _m_cmds, _m_hard, _m_confirm, _m_titles)})
  ...  long_ok={...} | _man.long_ok

Команды (из C:\\jarvis, venv):
  python skills_manifest.py --scan              что не подключено, что изменилось, чего нет
  python skills_manifest.py --approve X [Y ..]  подключить / утвердить заново (спросит y/N; --yes без вопроса)
  python skills_manifest.py --lock              запомнить хеши ВСЕХ подключённых навыков (первый раз после установки)
  python skills_manifest.py --history X         утверждённые версии навыка X (копии в skills_approved\\X\\)
  python skills_manifest.py --rollback X        вернуть навык X к утверждённой версии (--to N: номер из --history)
Статический обзор (--approve) помогает читать код, но не заменяет его чтения."""
import ast
import hashlib
import importlib
import json
import os
import re
import shutil
import sys
import time

RISKY_CALLS = {"eval", "exec", "compile", "__import__", "system", "popen", "Popen", "check_output",
               "rmtree", "unlink", "rmdir", "urlopen", "CDLL", "WinDLL"}
RISKY_IMPORTS = {"subprocess", "socket", "requests", "urllib", "http", "ctypes", "shutil", "pickle", "winreg",
                 "ftplib", "smtplib", "paramiko"}


class Result:
    def __init__(self):
        self.long_ok, self.problems, self.unlisted, self.loaded = set(), [], [], []
        self.changed, self.unlocked = [], []


def read_manifest(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        raise RuntimeError(f"[навыки] не прочитать {path}: {e!r}. Без списка навыков Джарвис не запускается.")
    if not isinstance(data, dict) or not isinstance(data.get("first", []), list) or not isinstance(data.get("last", []), list):
        raise RuntimeError(f"[навыки] {path}: нужен объект с ключами first и last (списки имён)")
    return data


def read_lock(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def file_hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


def has_commands(py_path):
    """True, если в файле на верхнем уровне задан COMMANDS. Без импорта: код файла не выполняется."""
    try:
        with open(py_path, encoding="utf-8") as f:
            tree = ast.parse(f.read(), py_path)
    except Exception:
        return False
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        if any(isinstance(t, ast.Name) and t.id == "COMMANDS" for t in targets):
            return True
    return False


def review(py_path):
    """Статический обзор файла (без запуска): (импорты, рискованные импорты, рискованные вызовы, строк)."""
    with open(py_path, encoding="utf-8") as f:
        src = f.read()
    tree = ast.parse(src, py_path)
    imports, calls = set(), set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            imports |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module:
            imports.add(n.module.split(".")[0])
        elif isinstance(n, ast.Call):
            f = n.func
            name = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")
            if name in RISKY_CALLS:
                calls.add(name)
    return sorted(imports), sorted(imports & RISKY_IMPORTS), sorted(calls), src.count("\n") + 1


def find_unlisted(skills_dir, listed, ignore=()):
    out = []
    try:
        names = sorted(os.listdir(skills_dir))
    except OSError:
        return out
    for fn in names:
        if not fn.endswith(".py") or fn.startswith("_"):
            continue
        name = fn[:-3]
        if name in listed or name in ignore:
            continue
        if has_commands(os.path.join(skills_dir, fn)):
            out.append(name)
    return out


def apply(reg, manifest_path, package="skills", extra=None, skills_dir=None, quiet=False):
    """Подключить навыки из списка к реестру reg. Возвращает Result."""
    data = read_manifest(manifest_path)
    base = os.path.dirname(os.path.abspath(manifest_path))
    sdir = skills_dir or os.path.join(base, package)
    lock = read_lock(os.path.join(base, "skills_lock.json"))
    verify = data.get("verify", "warn")
    extra = extra or {}
    res = Result()
    seen = set()
    for where in ("first", "last"):
        for name in data.get(where, []):
            if name in seen:
                res.problems.append(f"{name}: в списке дважды, вторая запись пропущена")
                continue
            seen.add(name)
            if name.startswith("@"):
                skill = extra.get(name[1:])
                if skill is None:
                    res.problems.append(f"{name}: commands.py не передал этот навык (extra)")
                    continue
                reg.add(skill, where)
                res.loaded.append(name)
                continue
            path = os.path.join(sdir, name + ".py")
            if verify != "off" and os.path.exists(path):          # хеш проверяем ДО импорта: код не исполняется
                want = lock.get(name)
                if want is None:
                    res.unlocked.append(name)
                    if verify == "block":
                        res.problems.append(f"{name}: нет в skills_lock.json, не загружен (--approve {name} или --lock)")
                        continue
                elif want != file_hash(path):
                    res.changed.append(name)
                    if verify == "block":
                        res.problems.append(f"{name}: изменён после утверждения, не загружен (--approve {name})")
                        continue
            try:
                mod = importlib.import_module(f"{package}.{name}")
            except Exception as e:
                res.problems.append(f"{name}: не загрузился: {e!r}")
                continue
            if not hasattr(mod, "COMMANDS"):
                res.problems.append(f"{name}: в модуле нет COMMANDS, пропущен")
                continue
            reg.add(mod, where)
            res.loaded.append(name)
            res.long_ok |= set(getattr(mod, "LONG_OK", ()))
    res.unlisted = find_unlisted(sdir, seen, set(data.get("ignore", [])))
    if not quiet:
        for p in res.problems:
            print("[навыки] ОШИБКА:", p)
        for n in res.unlisted:
            print(f"[навыки] найден новый навык «{n}», он НЕ запущен. Подключить: python skills_manifest.py --approve {n}")
        if res.changed and verify == "warn":
            print("[навыки] изменены после утверждения: " + ", ".join(res.changed)
                  + "  → проверьте и утвердите: python skills_manifest.py --approve <имя>")
        if res.unlocked and verify == "warn":
            print(f"[навыки] у {len(res.unlocked)} навыков нет хеша: python skills_manifest.py --lock")
    return res


# ---------------- командная строка ----------------
def _paths(base):
    return (os.path.join(base, "skills_enabled.json"), os.path.join(base, "skills_lock.json"),
            os.path.join(base, "skills"))


NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")
VER_RE = re.compile(r"^(\d{8}-\d{6})_([0-9a-f]{8})\.py$")


def valid_name(name):
    """Имя навыка только из латиницы, цифр и _: защита от путей вроде ..\\x."""
    return bool(NAME_RE.match(name or ""))


def _vdir(base, name):
    return os.path.join(base, "skills_approved", name)


def store_version(base, name, path):
    """Копия утверждённой версии: skills_approved\\имя\\ГГГГММДД-ЧЧММСС_хеш8.py. Одинаковый хеш не дублируется."""
    h = file_hash(path)
    d = _vdir(base, name)
    os.makedirs(d, exist_ok=True)
    for fn in os.listdir(d):
        m = VER_RE.match(fn)
        if m and m.group(2) == h[:8]:
            return os.path.join(d, fn), False
    dst = os.path.join(d, f"{time.strftime('%Y%m%d-%H%M%S')}_{h[:8]}.py")
    shutil.copyfile(path, dst)
    return dst, True


def versions(base, name):
    """Утверждённые версии, новые первыми: [(файл, ГГГГММДД-ЧЧММСС, хеш8)]."""
    d = _vdir(base, name)
    out = []
    if os.path.isdir(d):
        for fn in os.listdir(d):
            m = VER_RE.match(fn)
            if m:
                out.append((os.path.join(d, fn), m.group(1), m.group(2)))
    # одна секунда у двух версий возможна: порядок добиваем временем создания копии
    return sorted(out, key=lambda x: (x[1], os.stat(x[0]).st_mtime_ns), reverse=True)


def cmd_history(base, name):
    if not valid_name(name):
        print("недопустимое имя навыка")
        return 1
    mp, lp, sdir = _paths(base)
    p = os.path.join(sdir, name + ".py")
    cur = file_hash(p)[:8] if os.path.exists(p) else None
    vs = versions(base, name)
    if not vs:
        print(f"{name}: утверждённых версий нет (python skills_manifest.py --approve {name})")
        return 1
    for i, (f, ts, h) in enumerate(vs, 1):
        print(f"  {i}. {ts[:4]}-{ts[4:6]}-{ts[6:8]} {ts[9:11]}:{ts[11:13]}:{ts[13:]}  {h}" + ("   <- сейчас в skills\\" if h == cur else ""))
    if cur and all(h != cur for _, _, h in vs):
        print("  (текущий файл не совпадает ни с одной утверждённой версией)")
    return 0


def cmd_rollback(base, name, which=None, yes=False, ask=input):
    if not valid_name(name):
        print("недопустимое имя навыка")
        return 1
    mp, lp, sdir = _paths(base)
    p = os.path.join(sdir, name + ".py")
    vs = versions(base, name)
    if not vs:
        print(f"{name}: утверждённых версий нет")
        return 1
    cur = file_hash(p)[:8] if os.path.exists(p) else None
    if which is None:
        cand = [v for v in vs if v[2] != cur]        # новейшая версия, отличная от текущей
        if not cand:
            print(f"{name}: текущий файл уже равен единственной утверждённой версии")
            return 0
        pick = cand[0]
    else:
        if not 1 <= which <= len(vs):
            print(f"{name}: номера от 1 до {len(vs)} (см. --history {name})")
            return 1
        pick = vs[which - 1]
    print(f"{name}: вернуть версию {pick[1]} ({pick[2]})")
    if not yes and ask("Заменить файл skills\\" + name + ".py этой версией? Текущий сохранится копией. [y/N] ").strip().lower() not in ("y", "yes", "д", "да"):
        print("   пропущено")
        return 0
    if os.path.exists(p):
        shutil.copyfile(p, os.path.join(_vdir(base, name), f"_replaced_{time.strftime('%Y%m%d-%H%M%S')}.py"))
    shutil.copyfile(pick[0], p)
    lock = read_lock(lp)
    lock[name] = file_hash(p)
    write_json(lp, lock)
    print("   готово: файл возвращён, хеш обновлён. Перезапустите Джарвиса.")
    return 0


def cmd_scan(base):
    mp, lp, sdir = _paths(base)
    data, lock = read_manifest(mp), read_lock(lp)
    listed = data.get("first", []) + data.get("last", [])
    real = [n for n in listed if not n.startswith("@")]
    missing = [n for n in real if not os.path.exists(os.path.join(sdir, n + ".py"))]
    unlisted = find_unlisted(sdir, set(listed), set(data.get("ignore", [])))
    changed = [n for n in real if n in lock and n not in missing and lock[n] != file_hash(os.path.join(sdir, n + ".py"))]
    nolock = [n for n in real if n not in lock and n not in missing]
    print(f"в списке: {len(listed)}, режим verify: {data.get('verify', 'warn')}")
    for title, arr in (("не подключены (есть COMMANDS)", unlisted), ("записей без файла", missing),
                       ("изменены после утверждения", changed), ("без хеша", nolock)):
        print(f"  {title}: {len(arr)}" + (": " + ", ".join(arr) if arr else ""))
    return 1 if (unlisted or missing or changed) else 0


def cmd_lock(base):
    mp, lp, sdir = _paths(base)
    data, lock = read_manifest(mp), read_lock(lp)
    n = 0
    for name in data.get("first", []) + data.get("last", []):
        p = os.path.join(sdir, name + ".py")
        if not name.startswith("@") and os.path.exists(p):
            lock[name] = file_hash(p)
            store_version(base, name, p)
            n += 1
    write_json(lp, lock)
    print(f"хеши записаны: {n} навыков -> skills_lock.json, копии версий -> skills_approved\\")
    return 0


def cmd_approve(base, names, yes=False, ask=input):
    mp, lp, sdir = _paths(base)
    data, lock = read_manifest(mp), read_lock(lp)
    rc = 0
    for name in names:
        if not valid_name(name):
            print(f"{name!r}: недопустимое имя навыка (только латиница, цифры, _)")
            rc = 1
            continue
        p = os.path.join(sdir, name + ".py")
        if not os.path.exists(p):
            print(f"{name}: файла skills\\{name}.py нет")
            rc = 1
            continue
        if not has_commands(p):
            print(f"{name}: в файле нет COMMANDS на верхнем уровне, подключать нечего")
            rc = 1
            continue
        try:
            imports, risky_i, risky_c, lines = review(p)
        except SyntaxError as e:
            print(f"{name}: синтаксическая ошибка: {e}")
            rc = 1
            continue
        listed = name in data.get("first", []) + data.get("last", [])
        print(f"== {name}.py: {lines} строк, {'уже в списке (повторное утверждение)' if listed else 'новый, пойдёт в конец списка last'}")
        print("   импорты:", ", ".join(imports) or "—")
        print("   рискованные импорты:", ", ".join(risky_i) or "нет")
        print("   вызовы, на которые стоит посмотреть:", ", ".join(risky_c) or "нет")
        if not yes and ask(f"Подключить / утвердить {name}? Файл прочитан? [y/N] ").strip().lower() not in ("y", "yes", "д", "да"):
            print("   пропущено")
            continue
        if not listed:
            if os.path.exists(mp):
                shutil.copyfile(mp, mp + ".bak")
            data.setdefault("last", []).append(name)
            write_json(mp, data)
        lock[name] = file_hash(p)
        write_json(lp, lock)
        _, new = store_version(base, name, p)
        print(f"   готово: {'добавлен в last, ' if not listed else ''}хеш записан, "
              f"{'копия версии сохранена' if new else 'такая версия уже сохранена'}. Перезапустите Джарвиса.")
    return rc


def main(argv=None, base=None, ask=input):
    argv = sys.argv[1:] if argv is None else argv
    base = base or os.path.dirname(os.path.abspath(__file__))
    if "--lock" in argv:
        return cmd_lock(base)
    if "--history" in argv:
        rest = [a for a in argv[argv.index("--history") + 1:] if not a.startswith("--")]
        return cmd_history(base, rest[0]) if rest else (print("укажите имя: --history имя_навыка") or 1)
    if "--rollback" in argv:
        i = argv.index("--rollback")
        rest = [a for a in argv[i + 1:] if not a.startswith("--")]
        if not rest:
            print("укажите имя: --rollback имя_навыка [--to N]")
            return 1
        which = None
        if "--to" in argv:
            try:
                which = int(argv[argv.index("--to") + 1])
            except (IndexError, ValueError):
                print("--to N: N это номер из --history")
                return 1
        return cmd_rollback(base, rest[0], which, yes="--yes" in argv, ask=ask)
    if "--approve" in argv:
        i = argv.index("--approve")
        names = [a for a in argv[i + 1:] if not a.startswith("--")]
        if not names:
            print("укажите имя: --approve имя_навыка")
            return 1
        return cmd_approve(base, names, yes="--yes" in argv, ask=ask)
    return cmd_scan(base)


if __name__ == "__main__":
    sys.exit(main())
