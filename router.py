"""Маршрутизатор фраз Джарвиса: команда или диалог с моделью. Не зависит от Windows и от commands.py,
действия передаются при создании (поэтому логику можно проверять отдельно).

Что делает:
  * Диалог с моделью «залипает»: после ответа умного режима ещё DIALOG_SECONDS секунд обычные фразы
    идут модели, а командой считаются только короткие фразы (до 3 слов), фразы с «Джарвис, ...»
    и фразы выхода («другая тема», «закончили»).
  * Длинная фраза не бывает командой (слово «выключи» внутри рассказа ничего не запускает).
    Исключение: команды со свободным текстом («запомни ...», «найди файл ...», таймер), и то только
    если команда стоит в начале фразы.
  * Опасные команды (hard) выполняются только после «Джарвис, ...».
  * Подтверждение (confirm): «Выключить компьютер? Скажите: подтверждаю.» Без ответа 15 секунд = отмена.
  * Уточнение (slots): «таймер» без времени, и Джарвис спрашивает «На сколько?», ответ дополняет команду.
  * Журнал решений output\\routing.log: что услышал и куда отправил (для настройки правил).
"""
import os
import time


class Router:
    CONFIRM_WORDS = {"подтверждаю", "подтверди", "подтвердить", "выполняй", "выполни", "да", "давай", "ага"}
    CANCEL_WORDS = {"нет", "отмена", "отмени", "отбой", "стоп", "не", "неа"}
    DIALOG_EXIT = ("другая тема", "сменим тему", "смени тему", "новая тема", "закончили", "выйди из диалога",
                   "хватит разговаривать", "закончим разговор")

    def __init__(self, find_action, *, hard=(), confirm=None, short_only=(), long_ok=(), slots=None,
                 keep_dialog=(), has_number=None, smart_long_words=6, nosmart_long_words=8,
                 smart_min_words=3, dialog_seconds=150, pending_seconds=15, short_words=3, log_path=None):
        self.find_action = find_action
        self.hard = set(hard)
        self.confirm = dict(confirm or {})
        self.short_only = set(short_only)
        self.long_ok = set(long_ok)
        self.slots = dict(slots or {})
        self.keep_dialog = set(keep_dialog)
        self.has_number = has_number or (lambda c: any(ch.isdigit() for ch in c))
        self.smart_long, self.nosmart_long = smart_long_words, nosmart_long_words
        self.smart_min_words = smart_min_words
        self.dialog_seconds, self.pending_seconds, self.short_words = dialog_seconds, pending_seconds, short_words
        self.log_path = log_path
        self.dialog_until = 0.0
        self.pending = None  # (вид: "confirm"|"slot", действие, исходная фраза, до какого момента)

    # ---------- диалог ----------
    def in_dialog(self, now):
        return now < self.dialog_until

    def start_dialog(self, now):
        self.dialog_until = now + self.dialog_seconds

    def end_dialog(self):
        self.dialog_until = 0.0

    # ---------- ожидание подтверждения / уточнения ----------
    def set_pending(self, kind, action, cmd, now):
        self.pending = (kind, action, cmd, now + self.pending_seconds)

    def resolve_pending(self, cmd, now):
        """None: ничего не ждали. ("run", действие, фраза): подтверждено. ("redo", фраза): уточнено, разобрать заново.
        ("cancel",): отказ. ("drop",): ответ не по теме, ожидание снято, фраза разбирается как обычно."""
        if self.pending is None:
            return None
        kind, action, orig, until = self.pending
        self.pending = None
        if now > until:
            return None
        words = cmd.split()
        if any(w in self.CANCEL_WORDS for w in words) and len(words) <= 3:
            return ("cancel",)
        if kind == "confirm":
            if 0 < len(words) <= 3 and any(w in self.CONFIRM_WORDS for w in words):
                return ("run", action, orig)
            return ("drop",)
        if kind == "slot" and words and len(words) <= 6 and self.has_number(cmd):
            return ("redo", orig + " " + cmd)
        return ("drop",)

    # ---------- решение ----------
    def decide(self, cmd, action, woke, smart_on, now):
        """Возвращает: ("run", действие) | ("confirm", действие, вопрос) | ("slot", действие, вопрос) |
        ("ask",) | ("wake",) | ("unknown",) | ("dialog_end",)."""
        words = cmd.split()
        n = len(words)
        dialog = smart_on and self.in_dialog(now)
        if dialog and any(p in cmd for p in self.DIALOG_EXIT):
            self.end_dialog()
            return ("dialog_end",)

        if action is not None and n >= (self.smart_long if smart_on else self.nosmart_long):
            # длинная фраза: командой остаётся только «запомни/найди/таймер ...» с командой в начале
            if not (action in self.long_ok and self.find_action(" ".join(words[:4])) is action):
                action = None
        if action in self.hard and not woke:
            action = None  # опасное только с обращением «Джарвис, ...»
        if action in self.short_only and n > self.short_words:
            action = None
        if action is not None and dialog and not woke and n > self.short_words and action not in self.long_ok:
            action = None  # в диалоге обычная реплика не команда

        if action is not None:
            prompt = self.slots.get(action)
            if prompt and not self.has_number(cmd):
                return ("slot", action, prompt)
            if action in self.confirm:
                return ("confirm", action, self.confirm[action])
            if action not in self.keep_dialog:
                self.end_dialog()
            return ("run", action)

        if cmd and smart_on and (woke or n >= (2 if dialog else self.smart_min_words)):
            self.start_dialog(now)
            return ("ask",)
        if woke:
            return ("wake",)
        return ("unknown",)

    # ---------- журнал ----------
    def log(self, cmd, verdict, woke=False):
        if not self.log_path:
            return
        try:
            os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
            if os.path.exists(self.log_path) and os.path.getsize(self.log_path) > 1_000_000:
                os.replace(self.log_path, self.log_path + ".old")
            what = verdict[0] + (":" + getattr(verdict[1], "__name__", str(verdict[1])) if len(verdict) > 1 else "")
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{'W' if woke else '-'}\t{what}\t{cmd[:120]}\n")
        except OSError:
            pass
