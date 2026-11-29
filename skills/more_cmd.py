"""«Подробнее»: продолжение предыдущего ответа умной модели.
«Подробней» / «поподробнее» одним словом: Джарвис повторяет последний вопрос с просьбой раскрыть тему.
«Расскажи подробнее о себе» (есть тема): уходит в умный режим как обычный вопрос."""
import re
import threading

try:
    from jarvis_audio import say_text
except Exception:
    def say_text(t, *a, **k):
        print("Джарвис:", t)

FILLER = set("""джарвис пожалуйста расскажи скажи объясни а ну еще ещё давай про это подробней подробнее поподробнее
поподробней более подробно""".split())


def _last_question():
    try:
        from smart_mode import smart
        q = (getattr(smart, "last_question", "") or "").strip()
        if q:
            return q
    except Exception:
        pass
    try:
        import context
        return (context.last_question() or "").strip()
    except Exception:
        return ""


def act_more(cmd=""):
    import commands                                   # внутри функции: навыки грузятся раньше commands
    words = [w for w in re.findall(r"\w+", (cmd or "").lower()) if w not in FILLER]
    if words:                                          # есть тема: обычный вопрос
        commands.ask_smart(re.sub(r"^\s*джарвис[,\s]*", "", cmd, flags=re.I).strip())
        return
    q = _last_question()
    if not q:
        say_text("Сэр, подробнее о чём? Задайте вопрос.")
        return
    commands.ask_smart(f"Расскажи подробнее об этом, раскрой тему. Мой предыдущий вопрос: {q}")


COMMANDS = [
    (["=подробней", "=подробнее", "=поподробнее", "=поподробней"], act_more),
]
TITLES = {act_more: "рассказал подробнее"}
