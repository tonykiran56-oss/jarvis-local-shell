"""Языковой пакет команд. Русские команды остаются; английские добавляются
сразу после первой русской записи того же действия (двуязычный режим)."""
import json
import os

_BASE = os.path.dirname(os.path.abspath(__file__))


def _lang():
    try:
        import settings as _st
        return str(_st.get("language") or "ru").strip().lower()
    except Exception:
        return "ru"


def _name(action):
    n = getattr(action, "__name__", str(action))
    return n[4:] if n.startswith("act_") else n


def apply(commands, lang=None, base=_BASE):
    lang = lang or _lang()
    if lang == "ru":
        return commands
    path = os.path.join(base, "lang", f"commands_{lang}.json")
    if not os.path.exists(path):
        print(f"Языковой пакет не найден: {path} (остаются русские команды)")
        return commands
    with open(path, encoding="utf-8") as f:
        pack = json.load(f)
    # английские записи идут ПЕРВЫМИ в проверенном порядке пакета (он без конфликтов),
    # затем все русские записи без изменений
    present = {_name(a) for _, a in commands}
    by_name = {_name(a): a for _, a in commands}
    out = []
    for n, entries in pack.items():
        if n not in by_name:
            continue
        for e in entries:
            kw = list(e["kw"])
            out.append((tuple(kw) if e["kind"] == "all" else kw, by_name[n]))
    return out + list(commands)


# ---------------- перевод ответов ----------------
_replies = None
_UNITS = {"мин": "min", "минуту": "minute", "минуты": "minutes", "минут": "minutes",
          "час": "hour", "часа": "hours", "часов": "hours",
          "сек": "sec", "секунду": "second", "секунды": "seconds", "секунд": "seconds"}


def _load_replies(lang, base=_BASE):
    import re
    exact, tpl = {}, []
    path = os.path.join(base, "lang", f"replies_{lang}.json")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            print("Словарь ответов не загружен:", repr(e))
            data = {}
        for ru, e in data.items():
            en = (e.get("en") if isinstance(e, dict) else e) or ""
            if not en:
                continue
            if "{" in ru:
                parts = re.split(r"\{[^}]*\}", ru)
                names = re.findall(r"\{([^}]*)\}", ru)
                rx = re.compile("^" + "(.+?)".join(re.escape(p) for p in parts) + "$", re.S)
                tpl.append((rx, en, names))
            else:
                exact[ru] = en
    return exact, tpl


def tr(text, lang=None, base=_BASE):
    """Русская фраза -> перевод из lang\\replies_<язык>.json; нет перевода -> текст как есть."""
    global _replies
    lang = lang or _lang()
    if lang == "ru" or not isinstance(text, str) or not text:
        return text
    if _replies is None or _replies[0] != lang:
        _replies = (lang, _load_replies(lang, base))
    exact, tpl = _replies[1]
    if text in exact:
        return exact[text]
    for rx, en, names in tpl:
        m = rx.match(text)
        if m:
            out = en
            for n, v in zip(names, m.groups()):
                out = out.replace("{" + n + "}", _UNITS.get(v, v))
            return out
    return text


# ---------------- английские числа и единицы времени ----------------
import re
_EN_UNITS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
             "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
             "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
_EN_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50, "sixty": 60}


def _en_numbers(text):
    """«timer for twenty five minutes» -> «timer for 25 мин»; «half an hour» -> «30 мин»; «an hour» -> «1 час»."""
    t = text.lower()
    t = re.sub(r"\bhalf an hour\b|\ba half hour\b", "30 мин", t)
    t = re.sub(r"\b(?:a|an) (hour|minute|second)\b", lambda m: "1 " + m.group(1), t)
    out, words, i = [], t.split(), 0
    while i < len(words):
        w = words[i].strip(",.")
        if w in _EN_TENS:
            n = _EN_TENS[w]
            if i + 1 < len(words) and words[i + 1].strip(",.") in _EN_UNITS and 1 <= _EN_UNITS[words[i + 1].strip(",.")] <= 9:
                n += _EN_UNITS[words[i + 1].strip(",.")]
                i += 1
            out.append(str(n))
        elif w in _EN_UNITS:
            out.append(str(_EN_UNITS[w]))
        else:
            out.append(words[i])
        i += 1
    t = " ".join(out)
    t = re.sub(r"\b(\d+)\s*(?:hours?|hrs?)\b", r"\1 час", t)
    t = re.sub(r"\b(\d+)\s*(?:minutes?|mins?)\b", r"\1 мин", t)
    t = re.sub(r"\b(\d+)\s*(?:seconds?|secs?)\b", r"\1 сек", t)
    t = re.sub(r"\b1 (hour|minute|second)\b", lambda m: {"hour": "1 час", "minute": "1 мин", "second": "1 сек"}[m.group(1)], t)
    return t
