"""Связка контекста диалога с памятью, заметками и планировщиком («живой диалог»).
  «запомни это» / «запомни ответ»            -> факт в память (memory_db) из последнего ответа Джарвиса
  «запиши это в заметки» / «заметка это»     -> заметка из последнего ответа (или вашего вопроса)
  «напомни об этом через час / в 18:30»      -> разовое напоминание в планировщик (tasks.json), тема из контекста
  «напомни через 20 минут позвонить маме»    -> то же с явным текстом (без текста: обычный таймер)
  «то же самое» / «повтори действие»         -> повторить последнюю команду (кроме опасных и требующих подтверждения)
  «о чём мы говорили»                        -> последние реплики голосом
  «что у меня на сегодня» / «план на день»   -> задачи планировщика + заметки за сегодня
Контекст живёт только в памяти 15 минут; секреты в него не попадают. Модель ничего не выполняет."""
import re
from datetime import datetime, timedelta

try:
    from skill_registry import background
except Exception:
    import threading

    def background(f):
        def w(*a, **k):
            threading.Thread(target=f, args=a, kwargs=k, daemon=True).start()
        return w

try:
    from jarvis_audio import say_text
except Exception:
    def say_text(t, *a, **k):
        print("Джарвис:", t)

import context as ctx

MAX_TOPIC = 120
_BRIDGE = set()   # сами команды-мосты: их фразы не считаются «последним ответом» (заполняется ниже)


def _topic(extra=""):
    t = (extra or "").strip() or ctx.last_answer(_BRIDGE) or ctx.last_question(_BRIDGE)
    t = " ".join(t.split())
    if len(t) > MAX_TOPIC:
        t = t[:MAX_TOPIC].rsplit(" ", 1)[0] + "…"
    return t


def _num_text(text):
    try:
        from commands import parse_russian_number
        return parse_russian_number(text)
    except Exception:
        return text


def parse_when(text, now=None):
    """«через 20 минут», «через час», «через полчаса», «в 18:30», «в 7 30» -> (datetime, остаток_текста) или (None, text)."""
    now = now or datetime.now()
    low = _num_text((text or "").lower())
    m = re.search(r"через\s+(?:(\d+)\s*)?(минуту|минут[ы]?|мин|час[а-я]*|секунд[а-я]*|сек)", low)
    if m:
        n = int(m.group(1)) if m.group(1) else 1
        unit = m.group(2)
        mins = n * 60 if unit.startswith("час") else (max(1, n // 60) if unit.startswith("сек") else n)
        rest = (low[:m.start()] + " " + low[m.end():])
        return now + timedelta(minutes=max(1, mins)), rest
    if "через полчаса" in low:
        return now + timedelta(minutes=30), low.replace("через полчаса", " ")
    m = re.search(r"\bв\s+(\d{1,2})[:\. ](\d{2})\b", low)
    if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
        t = now.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
        if t <= now:
            t += timedelta(days=1)
        return t, (low[:m.start()] + " " + low[m.end():])
    return None, low


def _clean(rest):
    r = re.sub(r"\b(джарвис|пожалуйста|напомни|напомнить|мне|об этом|про это|это)\b", " ", rest or "")
    return " ".join(r.split())


def add_once(when, phrase):
    """Разовая задача планировщика: say: фраза, один день, once=true (planner удаляет после запуска)."""
    import planner
    store = planner.TaskStore()
    ok, msg = store.add("Напоминание", when.strftime("%H:%M"), [when.weekday()], "say: " + phrase)
    if not ok:
        return False, msg
    tasks = store.load()
    t = tasks[-1]
    t["once"] = True
    store.save(tasks)
    return True, ""


@background
def act_remember_this(cmd=""):
    text = ctx.last_answer(_BRIDGE) or ctx.last_question(_BRIDGE)
    if not text:
        say_text("Сэр, пока нечего запоминать.")
        return
    import memory_db
    say_text(memory_db.add_fact(text))


@background
def act_note_this(cmd=""):
    text = ctx.last_answer(_BRIDGE) or ctx.last_question(_BRIDGE)
    if not text:
        say_text("Сэр, пока нечего записывать.")
        return
    import memory_db
    say_text(memory_db.add_note(text))


def act_remind_this(cmd=""):
    when, rest = parse_when(cmd)
    if when is None:
        say_text("Сэр, когда напомнить? Например: «напомни об этом через час».")
        return
    topic = _topic(_clean(rest))
    if not topic:
        say_text("Сэр, о чём напомнить?")
        return
    ok, msg = add_once(when, "Сэр, напоминание: " + topic)
    say_text(f"Напомню в {when:%H:%M}." if ok else "Сэр, не получилось добавить: " + msg)


def act_remind_text(cmd=""):
    """«напомни через 20 минут позвонить маме». Без текста это обычный таймер."""
    when, rest = parse_when(cmd)
    text = _clean(rest)
    if when is None or not text:
        try:
            import commands
            return commands.act_timer(cmd)
        except Exception:
            say_text("Сэр, уточните время и о чём напомнить.")
            return
    ok, msg = add_once(when, "Сэр, напоминание: " + text)
    say_text(f"Напомню в {when:%H:%M}: {text}." if ok else "Сэр, не получилось добавить: " + msg)


def act_repeat_action(cmd=""):
    import commands
    last = ctx.last_action(skip={act_repeat_action})
    if not last:
        say_text("Сэр, повторять пока нечего.")
        return
    func, text = last
    if func in commands._HARD or func in commands._CONFIRM:
        say_text("Сэр, такие команды повторяю только после прямой просьбы.")
        return
    commands._run_action(func, text)


def act_what_talked(cmd=""):
    turns = ctx.recent(3)
    if not turns:
        say_text("Сэр, мы пока ни о чём не говорили.")
        return
    parts = []
    for t in turns:
        if t["user"]:
            parts.append(f"вы сказали: {t['user'][:60]}")
        if t["answer"]:
            parts.append(f"я ответил: {t['answer'][:60]}")
    say_text("Сэр, недавно " + "; ".join(parts) + ".")


def plan_today(now=None):
    """Данные для «что у меня на сегодня»: (задачи планировщика, заметки за сегодня). Секреты скрыты."""
    now = now or datetime.now()
    tasks, notes = [], []
    try:
        import planner
        for t in planner.TaskStore().load():
            if t.get("enabled", True) and now.weekday() in t.get("days", range(7)) and t.get("time", "") >= now.strftime("%H:%M"):
                label = t.get("command", "")
                label = label[4:].strip() if label.lower().startswith("say:") else (t.get("title") or label)
                tasks.append((t["time"], label.replace("Сэр, напоминание: ", "")))
    except Exception as e:
        print("[контекст] планировщик:", repr(e))
    try:
        import memory_db
        today = now.strftime("%Y-%m-%d")
        for line in memory_db.get_notes(40):
            if line.startswith(today):
                notes.append(line.split(": ", 1)[-1])
    except Exception as e:
        print("[контекст] заметки:", repr(e))
    return sorted(tasks), notes


def act_day_plan(cmd=""):
    tasks, notes = plan_today()
    if not tasks and not notes:
        say_text("Сэр, на сегодня у вас ничего не запланировано.")
        return
    parts = []
    if tasks:
        parts.append("Впереди " + "; ".join(f"в {t} {lbl[:40]}" for t, lbl in tasks[:4]))
    if notes:
        parts.append(f"заметок за сегодня {len(notes)}: " + "; ".join(n[:40] for n in notes[:3]))
    say_text("Сэр. " + ". ".join(parts) + ".")


_BRIDGE.update({act_remember_this, act_note_this, act_remind_this, act_remind_text, act_repeat_action,
               act_what_talked, act_day_plan})
TITLES = {act_remember_this: "запомнить это", act_note_this: "заметка из ответа", act_remind_this: "напоминание об этом",
          act_remind_text: "напоминание", act_repeat_action: "повтор действия", act_what_talked: "о чём говорили",
          act_day_plan: "план на день"}
COMMANDS = [
    (["запомни это", "запомни ответ", "запомни что ты сказал"], act_remember_this),
    (["запиши это в заметки", "заметка это", "запиши это", "запиши ответ"], act_note_this),
    (("напомни", "об этом"), act_remind_this),
    (("напомни", "про это"), act_remind_this),
    (["напомни через", "напомни в "], act_remind_text),
    (["то же самое", "повтори действие", "сделай ещё раз", "сделай еще раз"], act_repeat_action),
    (["о чём мы говорили", "о чем мы говорили"], act_what_talked),
    (["что у меня на сегодня", "план на день", "план на сегодня", "что на сегодня"], act_day_plan),
]
