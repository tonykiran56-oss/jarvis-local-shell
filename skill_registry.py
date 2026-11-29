"""Реестр навыков Джарвиса: сборка COMMANDS / HARD / CONFIRM / TITLES из модулей + хуки.

Навык = модуль (или Skill) с необязательными атрибутами:
    COMMANDS : [(ключевые_слова, действие), ...]   ключевые слова: список (любое) или кортеж (все сразу)
    HARD     : {действие, ...}
    CONFIRM  : {действие: "текст вопроса"}
    TITLES   : {действие: "как Джарвис называет это действие"}

Порядок = приоритет: первым срабатывает навык, добавленный раньше (where="first"),
затем базовый список из commands.py, затем навыки where="last".
Список навыков задаётся явно в commands.py: ничего не подхватывается автоматически.

Хуки:
    before(cmd) -> True    команда проглочена (например, режим паранойи)
    after(action, cmd, err) вызывается после выполнения действия (err = исключение или None)
Сбой обычного хука не ломает обработку. Критичный хук (critical=True) при сбое глотает команду.
"""
import functools
import os
import threading
import time


class Skill:
    def __init__(self, name, commands=None, hard=None, confirm=None, titles=None):
        self.name = name
        self.commands = list(commands or [])
        self.hard = set(hard or ())
        self.confirm = dict(confirm or {})
        self.titles = dict(titles or {})

    @classmethod
    def from_module(cls, mod, name=None):
        return cls(name or getattr(mod, "__name__", "?").split(".")[-1],
                   getattr(mod, "COMMANDS", []), getattr(mod, "HARD", ()),
                   getattr(mod, "CONFIRM", {}), getattr(mod, "TITLES", {}))


def action_key(func):
    """Ключ для ACTION_TITLES: act_minimize_all -> 'minimize all'."""
    return func.__name__.replace("act_", "").replace("_", " ")


def _check_entry(entry):
    """None, если запись корректна, иначе текст ошибки."""
    if not isinstance(entry, (tuple, list)) or len(entry) != 2:
        n = len(entry) if isinstance(entry, (tuple, list)) else "?"
        return f"запись должна быть парой (ключи, действие), а не из {n} элементов"
    kws, action = entry
    if not isinstance(kws, (tuple, list)) or not kws or not all(isinstance(k, str) and k.strip() for k in kws):
        return f"ключевые слова: непустой список/кортеж строк, получено {kws!r}"
    if not callable(action):
        return f"действие не вызываемо: {action!r}"
    return None


class SkillRegistry:
    def __init__(self):
        self._first, self._last = [], []
        self._before, self._after = [], []
        self.errors, self.notes = [], []
        self.commands, self.hard, self.confirm = [], set(), {}
        self._titles = {}

    # ---------- навыки ----------
    def add(self, skill, where="first"):
        if not isinstance(skill, Skill):
            skill = Skill.from_module(skill)
        (self._last if where == "last" else self._first).append(skill)
        return skill

    def assemble(self, base):
        """Собирает итоговый список команд: first + base + last. Возвращает новый список."""
        out, seen = [], {}
        self.hard, self.confirm, self._titles = set(), {}, {}
        self.errors, self.notes = [], []
        parts = [(s.name, s.commands) for s in self._first] + [("commands.py", base)] \
            + [(s.name, s.commands) for s in self._last]
        for name, cmds in parts:
            for i, entry in enumerate(cmds):
                err = _check_entry(entry)
                if err:
                    self.errors.append(f"{name}[{i}]: {err}")
                    continue
                kws, action = entry
                key = tuple(kws) if isinstance(kws, tuple) else ("|",) + tuple(kws)
                if key in seen and seen[key][1] is not action:
                    self.notes.append(f"{name}: ключи {list(kws)} уже заняты навыком «{seen[key][0]}», "
                                      f"эта запись никогда не сработает")
                seen.setdefault(key, (name, action))
                out.append(entry)
        for s in self._first + self._last:
            self.hard |= s.hard
            for act, text in s.confirm.items():
                if act in self.confirm and self.confirm[act] != text:
                    self.notes.append(f"{s.name}: CONFIRM для {act.__name__} перезаписан")
                self.confirm[act] = text
            for act, title in s.titles.items():
                self._titles[action_key(act)] = title
        self.commands = out
        for e in self.errors:
            print("[реестр] ОШИБКА:", e)
        return out

    def titles(self):
        return dict(self._titles)

    def report(self):
        """Текст для консоли/«диагностики реестра»."""
        lines = []
        for s in self._first + self._last:
            lines.append(f"{s.name}: команд {len(s.commands)}, hard {len(s.hard)}, "
                         f"confirm {len(s.confirm)}, названий {len(s.titles)}")
        lines += [f"! {e}" for e in self.errors] + [f"~ {n}" for n in self.notes]
        lines.append(f"Итого команд: {len(self.commands)}")
        return "\n".join(lines)

    # ---------- хуки ----------
    def before(self, fn, critical=False):
        self._before.append((fn, critical))

    def after(self, fn):
        self._after.append(fn)

    def run_before(self, cmd):
        for fn, critical in self._before:
            try:
                if fn(cmd):
                    return True
            except Exception as e:
                print(f"[реестр] хук {getattr(fn, '__name__', fn)} упал:", repr(e))
                if critical:
                    return True  # охранник сломался: безопаснее проглотить команду
        return False

    def run_after(self, action, cmd, err=None):
        for fn in self._after:
            try:
                fn(action, cmd, err)
            except Exception as e:
                print(f"[реестр] хук {getattr(fn, '__name__', fn)} упал:", repr(e))


def make_action_logger(path, max_bytes=1_000_000):
    """Хук after: одна строка на действие. Текст команды НЕ пишется (там могут быть секреты)."""
    def log_action(action, cmd, err):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if os.path.exists(path) and os.path.getsize(path) > max_bytes:
                os.replace(path, path + ".1")
            status = "ok" if err is None else "ERR " + type(err).__name__
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{action.__name__}\t{status}\n")
        except OSError:
            pass
    return log_action


def background(func):
    """Декоратор для МЕДЛЕННЫХ действий (COM/Windows API, сеть, диск): выполняются в фоновом потоке,
    главный цикл распознавания не замирает. Повторный вызов, пока предыдущий идёт, пропускается.
    Исключения не пропадают молча: печатаются в консоль. Подпись функции сохраняется (handle() смотрит,
    нужен ли ей текст команды). Ставить только там, где реально есть задержка."""
    lock = threading.Lock()

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        if not lock.acquire(blocking=False):
            print(f"[{func.__name__}] уже выполняется, повтор пропущен")
            return

        def run():
            try:
                try:
                    import status
                    ctx = status.busy("bg:" + func.__name__.replace("act_", ""), func.__name__)
                except Exception:
                    ctx = None
                if ctx:
                    with ctx:
                        func(*args, **kwargs)
                else:
                    func(*args, **kwargs)
            except Exception as e:
                print(f"Ошибка в фоне ({func.__name__}):", repr(e))
            finally:
                lock.release()

        threading.Thread(target=run, daemon=True, name="bg-" + func.__name__).start()
    return wrapper
