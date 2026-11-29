"""Чистая логика уточнений («а завтра», «а в Киеве», «то же для Одессы», «подробней»): без звука, без команд, без побочных действий.
Общая для skills\\followup_cmd.py (ПК, голос) и tg_control.py (Telegram), чтобы правила не расходились.
trigger_of(фраза) -> (триггер, фраза без вводных) | (None, ...);  rewrite(прошлая_фраза, уточнение);
compose_prompt(прошлая_реплика, уточнение) -> текст запроса к модели;  MORE_WORDS: «подробней» и варианты."""
import re

MAX_WORDS = 9
FILLERS = {"джарвис", "ну", "слушай", "так", "ладно", "хорошо", "тогда",
           "авто", "жарвис", "джервис", "жарви"}      # так Vosk иногда слышит обращение «Джарвис»
WAKE = ("джарвис", "джарви", "джорвис", "джорви")
PREPS = {"в", "во", "для", "у", "на", "по"}
PLACE = {"в", "во", "для", "у"}          # «в Киеве» и «для Одессы» заменяют друг друга
TIME = {"сегодня", "завтра", "послезавтра", "вчера", "сейчас", "утром", "вечером", "днём", "днем", "ночью"}
TRIGGERS = ["а завтра", "а послезавтра", "а сегодня", "а вчера", "а там", "а тут", "а здесь", "а в ", "а во ", "а для ",
            "а у ", "а на ", "а если", "а что насчёт", "а что насчет", "а как насчёт", "а как насчет", "а теперь",
            "а почему", "а зачем", "и ещё", "и еще", "то же для", "то же самое для", "то же в ", "то же на "]
HYPOTHETICAL = ("а если", "а что если", "а там", "а тут", "а здесь", "а почему", "а зачем", "а что насчёт",
                "а что насчет", "а как насчёт", "а как насчет", "и ещё", "и еще", "а теперь")


def _clean(text):
    t = (text or "").lower().replace("ё", "ё")
    for w in WAKE:
        t = t.replace(w, " ")
    return " ".join(t.split())


def _lead(text):
    """Без вводных слов в начале; None, если фраза слишком длинная."""
    words = _clean(text).split()
    while words and words[0] in FILLERS:
        words.pop(0)
    return " ".join(words) if 0 < len(words) <= MAX_WORDS else None


def trigger_of(text):
    t = _lead(text)
    if not t:
        return None, None
    for tr in sorted(TRIGGERS, key=len, reverse=True):
        if t.startswith(tr.strip()) and (not tr.endswith(" ") or t.startswith(tr)):
            return tr.strip(), t
    return None, t


def _rest(follow, trigger):
    """«а в киеве» -> «в киеве»; «то же для одессы» -> «для одессы»; «а завтра» -> «завтра»."""
    r = follow[len(trigger):].strip() if follow.startswith(trigger) else follow
    tail = trigger.split()[-1]
    if tail in TIME:                         # «а завтра»: само слово и есть уточнение
        return (tail + " " + r).strip()
    if trigger.startswith("то же"):
        return r if r.split()[:1] and r.split()[0] in PREPS | TIME else (trigger.split()[-1] + " " + r).strip()
    if trigger.startswith(("а в", "а во", "а для", "а у", "а на")):
        return (trigger[2:] + " " + r).strip()
    return r


def rewrite(prev, follow_rest):
    """Вшить уточнение в прошлую команду: заменить «в X» / время или дописать в конец."""
    toks = _clean(prev).split()
    new = follow_rest.split()
    if not new:
        return " ".join(toks)
    head = new[0]
    key = lambda w: w in PREPS or w in TIME
    if head in PREPS or head in TIME:
        idx = None
        for i in range(len(toks) - 1, -1, -1):
            same = toks[i] in PLACE if head in PLACE else toks[i] == head
            if (head in TIME and toks[i] in TIME) or (head in PREPS and same):
                idx = i
                break
        if idx is not None:
            # слово сразу после предлога («на завтра», «в киеве») это его объект, даже если оно из TIME;
            # дальше замена идёт до следующей границы (предлог или время)
            end = idx + (2 if head in PREPS else 1)
            while end < len(toks) and not key(toks[end]):
                end += 1
            span = new
            nxt = 2 if head in PREPS else 1
            while nxt < len(span) and not key(span[nxt]):
                nxt += 1
            return " ".join(toks[:idx] + span[:nxt] + toks[end:] + span[nxt:])
    return " ".join(toks + new)


MORE_WORDS = {"подробней", "подробнее", "поподробнее", "поподробней"}


def compose_prompt(last, lead):
    """Запрос модели: прошлый вопрос, её ответ (до 400 знаков) и уточнение. last: реплика из context.recent()."""
    q, a = (last or {}).get("user", ""), (last or {}).get("answer", "")
    return ("Это уточнение к предыдущему разговору. "
            + (f"Мой прошлый вопрос: {q}. " if q else "")
            + (f"Твой ответ: {a[:400]}. " if a else "")
            + f"Моё уточнение: {lead}. Ответь коротко, только на уточнение.")
