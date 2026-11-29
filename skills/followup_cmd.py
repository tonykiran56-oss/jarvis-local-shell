"""Уточнения к прошлой реплике: «а завтра?», «а в Киеве?», «то же для Одессы», «а если будет дождь».
Опирается на context.py (последняя реплика, действие и ответ, не старше 15 минут).
  • прошлое действие было командой: уточнение вшивается в прошлую фразу и идёт через обычный разбор
    (commands.handle), поэтому подтверждения и HARD-защита действуют как всегда;
  • прошлое было вопросом к умному режиму: вопрос, ответ и уточнение уходят модели одним запросом;
  • опасные команды (HARD/CONFIRM) по уточнению не повторяются.
Срабатывает как уточнение, только если фраза НАЧИНАЕТСЯ с «а завтра / а в … / и ещё / то же для …» и короткая.
Если «а в …» оказалось в середине обычной фразы, она уходит умному режиму (если включён). Стоит в last."""
import re

try:
    from jarvis_audio import say_text
except Exception:
    def say_text(t, *a, **k):
        print("Джарвис:", t)

import context as ctx
import followup_core as core
from followup_core import (FILLERS, HYPOTHETICAL, MAX_WORDS, PLACE, PREPS, TIME, TRIGGERS, WAKE, _clean, _lead, _rest,
                           compose_prompt, rewrite, trigger_of)

def _name(f):
    return f if isinstance(f, str) else getattr(f, "__name__", "")


def _dangerous(commands, action):
    for attr in ("_HARD", "_CONFIRM"):
        try:
            if action in getattr(commands, attr):
                return True
        except Exception:
            pass
    return False


def act_followup(text=""):
    trig, lead = trigger_of(text)
    if not trig:
        # «а в …» попало в середину обычной фразы: не глотаем её, а отдаём модели, как сделал бы разбор команд
        import commands
        if getattr(getattr(commands, "smart", None), "enabled", False) and _clean(text):
            commands.ask_smart(re.sub(r"^\s*джарвис[,\s]*", "", text.strip(), flags=re.I))
        else:
            print("(уточнение: фраза не начинается с «а …», пропущено)")
        return
    turns = ctx.recent(1)
    if not turns:
        say_text("Сэр, уточнение к чему? Контекста нет.")
        return
    last = turns[-1]
    import commands
    act = last.get("action")
    follow_rest = _rest(lead, trig)
    use_model = (act is None) or lead.startswith(HYPOTHETICAL)
    if not use_model:
        if _dangerous(commands, act):
            say_text("Сэр, такие команды повторяю только после прямой просьбы.")
            return
        prev = last.get("action_text") or last.get("user") or ""
        if not prev.strip():
            use_model = True
        else:
            new_cmd = rewrite(prev, follow_rest)
            print(f"[уточнение] «{prev}» + «{follow_rest}» -> «{new_cmd}»")
            commands.handle("джарвис " + new_cmd)
            return
    q, a = last.get("user", ""), last.get("answer", "")
    if not (q or a):
        say_text("Сэр, уточнение к чему? Контекста нет.")
        return
    commands.ask_smart(compose_prompt(last, lead))


def _kw(trigger):
    """«а завтра» -> ("=а", "завтра"): все слова подряд-не-обязательно, но КАЖДОЕ целым словом/началом слова.
    Так «на завтра» и «план на сегодня» не принимаются за уточнение (раньше совпадало «а завтра» внутри «на завтра»)."""
    words = trigger.split()
    return tuple(("=" + w) if i == 0 or len(w) <= 3 else w for i, w in enumerate(words))


COMMANDS = [(_kw(t), act_followup) for t in dict.fromkeys(TRIGGERS)]
LONG_OK = {act_followup}
TITLES = {act_followup: "ответил на уточнение"}
