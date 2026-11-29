"""Слой понимания свободной речи для Джарвиса. Без нейросети, мгновенно, только белый список.

1) СОСТАВНЫЕ КОМАНДЫ: «сделай потише и поставь таймер на пять минут», «открой ютуб, потом сверни всё».
   Фраза режется на шаги, каждый шаг должен распознаться обычным способом (ключевые слова или синонимы).
   Если хоть один шаг не распознан, нужна цифра которой нет, или шаг опасный, то составная команда НЕ выполняется.
2) СИНОНИМЫ (intents.json): «убавь звук» -> act_volume_down. Работает только когда обычные ключевые слова
   ничего не нашли. Опасные действия (HARD/CONFIRM), действия с цифрой и со свободным текстом по синонимам
   не запускаются никогда: их можно вызвать только точной командой.
   Уверенное совпадение выполняется, сомнительное переспрашивается («Вы имели в виду …? Скажите: подтверждаю»).
Вопросы к модели («почему…», «что такое…», фразы с «?») этот слой не трогает.
"""
import json
import os
import re

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INTENTS_FILE = os.path.join(BASE_DIR, "intents.json")

RUN_THRESHOLD = 0.75     # совпадение выше: выполняем
ASK_THRESHOLD = 0.55     # между ASK и RUN: переспрашиваем
MARGIN = 0.08            # разрыв с лучшим соперником (другое действие), иначе считаем неясным
MAX_WORDS = 8            # длинные фразы не угадываем
MAX_STEPS = 4
STOP = {"пожалуйста", "джарвис", "мне", "ка", "немного", "чуть", "будь", "добр", "давай", "ну", "а", "же", "ещё", "еще"}
QUESTION_START = ("почему", "зачем", "что такое", "кто такой", "кто такая", "как ", "сколько ", "где ", "когда ",
                  "расскажи", "объясни", "что ", "какой смысл")
_STRONG = re.compile(r"\s+(?:и\s+)?(?:а\s+)?(?:потом|затем|следом)\s+|\s+после этого\s+")


def norm(text):
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[^\w\s-]", " ", text)
    return " ".join(text.split())


def _tokens(text):
    return [w[:5] for w in norm(text).split() if w not in STOP]


def _trigrams(text):
    s = " ".join(_tokens(text))
    s = f"  {s} "
    return {s[i:i + 3] for i in range(len(s) - 2)}


def similarity(a, b):
    """Насколько фраза a (сказанное) похожа на b (образец). Образец должен почти целиком содержаться в a;
    лишние слова в a (больше одного) не дают выполнить действие без переспроса."""
    ta, tb = set(_tokens(a)), set(_tokens(b))
    if not ta or not tb:
        return 0.0
    cover = len(ta & tb) / len(tb)
    jac = len(ta & tb) / len(ta | tb)
    ga, gb = _trigrams(a), _trigrams(b)
    dice = 2 * len(ga & gb) / (len(ga) + len(gb)) if ga and gb else 0.0
    score = 0.6 * cover + 0.25 * dice + 0.15 * jac
    if len(ta - tb) > 1:
        score = min(score, RUN_THRESHOLD - 0.01)
    return score


def is_question(text):
    t = norm(text) + " "
    return "?" in text or t.startswith(QUESTION_START)


class IntentLayer:
    """find_action(cmd) -> действие|None;  by_name: {'act_x': функция};
    blocked: действия, которые нельзя запускать по синонимам и в цепочках (HARD и CONFIRM);
    free_text: действия, которые забирают остаток фразы (только последним шагом);
    slots: действия, которым нужна цифра;  has_number(text) -> bool."""

    def __init__(self, find_action, by_name, blocked=(), free_text=(), slots=(), has_number=None,
                 intents_path=None, log=print):
        self.find_action = find_action
        self.by_name = by_name
        self.blocked = set(blocked)
        self.free_text = set(free_text)
        self.slots = set(slots)
        self.has_number = has_number or (lambda t: bool(re.search(r"\d", t)))
        self.log = log
        self.catalog = []            # (фраза, действие)
        self.warnings = []
        self.load(intents_path or INTENTS_FILE)

    # ---------- синонимы ----------
    def load(self, path):
        self.catalog, self.warnings = [], []
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            self.warnings.append(f"intents.json не читается: {e}")
            return
        if not isinstance(data, dict):
            self.warnings.append("intents.json: ожидается объект {действие: [фразы]}")
            return
        for name, phrases in data.items():
            if name.startswith("_"):
                continue
            action = self.by_name.get(name)
            if action is None:
                self.warnings.append(f"intents.json: нет действия {name}")
                continue
            if action in self.blocked or action in self.slots or action in self.free_text:
                self.warnings.append(f"intents.json: {name} нельзя вызывать по синонимам "
                                     f"(опасное, с цифрой или со свободным текстом)")
                continue
            for p in phrases if isinstance(phrases, list) else []:
                if isinstance(p, str) and len(norm(p)) >= 4:
                    self.catalog.append((p, action))

    def fuzzy(self, text):
        """(действие, оценка, фраза) лучшего совпадения или None."""
        if is_question(text) or len(norm(text).split()) > MAX_WORDS or not self.catalog:
            return None
        best, second = (None, 0.0, ""), 0.0
        for phrase, action in self.catalog:
            sc = similarity(text, phrase)
            if sc > best[1]:
                if best[0] is not None and best[0] is not action:
                    second = max(second, best[1])
                best = (action, sc, phrase)
            elif action is not best[0]:
                second = max(second, sc)
        if best[0] is None or best[1] < ASK_THRESHOLD or best[1] - second < MARGIN:
            return None
        return best

    # ---------- составные команды ----------
    def _resolve(self, seg):
        action = self.find_action(seg)
        if action is not None:
            return action
        f = self.fuzzy(seg)
        return f[0] if f and f[1] >= RUN_THRESHOLD else None

    def _segments(self, text):
        text = norm(text)
        parts = [p for p in _STRONG.split(text) if p.strip()]
        out = []
        for part in parts:               # внутри каждой части «и» делит, только если по обе стороны ясные команды
            pieces = part.split(" и ")
            cur = pieces[0]
            for p in pieces[1:]:
                a, b = self._resolve(cur), self._resolve(p)
                if (a is not None and b is not None and a not in self.free_text and b not in self.free_text
                        and len(cur.split()) >= 2 and len(p.split()) >= 2):
                    out.append(cur)
                    cur = p
                else:
                    cur = cur + " и " + p
            out.append(cur)
        return out

    def plan(self, text):
        """None | ('compound', [(действие, текст)]) | ('danger', действие) | ('fuzzy_run'|'fuzzy_ask', действие, фраза)."""
        text = text.strip()
        if not text or is_question(text):
            return None
        segs = self._segments(text)
        if 2 <= len(segs) <= MAX_STEPS:
            steps = [(self._resolve(s), s) for s in segs]
            if all(a is not None for a, _ in steps):
                if any(a in self.blocked for a, _ in steps):
                    return ("danger", next(a for a, _ in steps if a in self.blocked))
                if any(a in self.free_text for a, _ in steps[:-1]):
                    return None
                if any(a in self.slots and not self.has_number(s) for a, s in steps):
                    return None
                return ("compound", steps)
        if self.find_action(text) is None:
            f = self.fuzzy(text)
            if f:
                return ("fuzzy_run" if f[1] >= RUN_THRESHOLD else "fuzzy_ask", f[0], f[2])
        return None
