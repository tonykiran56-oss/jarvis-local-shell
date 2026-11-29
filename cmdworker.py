"""Очередь команд: handle() выполняется в отдельном потоке, а микрофон продолжает слушать.
Раньше долгая команда (озвучка, сеть, модель) блокировала цикл слушания: Telegram отвечал, голос молчал.
submit(text, source) -> True/False (False: очередь занята). Один исполнитель: команды идут по порядку.
slow() -> (текст, секунд) если текущая команда висит дольше порога (для сторожа)."""
import queue
import threading
import time

try:
    import status
except Exception:
    status = None


class CommandWorker:
    def __init__(self, handle, maxsize=5, slow_after=60):
        self._handle = handle
        self._q = queue.Queue(maxsize=maxsize)
        self.slow_after = slow_after
        self.current = None        # (текст, источник, момент старта)
        self._reported = None
        self._t = threading.Thread(target=self._run, daemon=True, name="cmd-worker")
        self._t.start()

    def submit(self, text, source="голос"):
        try:
            self._q.put_nowait((text, source))
            return True
        except queue.Full:
            print(f"[команды] очередь занята, пропускаю: {text[:40]}")
            return False

    def busy(self):
        return self.current is not None or not self._q.empty()

    def slow(self):
        """Команда висит дольше порога: (текст, секунд), по одному разу на команду."""
        cur = self.current
        if not cur:
            return None
        text, _, t0 = cur
        sec = time.time() - t0
        if sec >= self.slow_after and self._reported != t0:
            self._reported = t0
            return text, int(sec)
        return None

    def _run(self):
        while True:
            text, source = self._q.get()
            self.current = (text, source, time.time())
            
            # 1. Устанавливаем контекст (откуда пришла команда: голос, телефон, окно)
            try:
                import context
                context.source = source
            except Exception:
                pass

            # 2. Выполняем команду (с индикатором занятости, если есть модуль status)
            try:
                if status:
                    with status.busy("cmd", "обработка команды"):
                        self._handle(text)
                else:
                    self._handle(text)
            except Exception as e:
                print(f"[команды] ошибка в «{text[:40]}»:", repr(e))
            finally:
                self.current = None