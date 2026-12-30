"""PC Agent: связь Android-приложения Sovereign Shell с этим ПК (HTTP, по токену). По умолчанию ВЫКЛЮЧЕН.

Безопасность:
- токен только в secrets_store (PC_AGENT_TOKEN, Windows DPAPI), в settings.json/код/логи не попадает;
- слушает один адрес: 127.0.0.1 («local»), адрес домашней сети («lan») или Tailscale («tailscale»), не 0.0.0.0;
- клиенты только из локальной/частной сети/Tailscale; сравнение токена постоянное по времени; 5 ошибок -> бан на 5 минут;
- команды проходят тот же белый список и жёсткий запрет, что и очередь с телефона (phone.json, phone_queue.HARD_DENY);
  «выключи компьютер», «удали», «нажми», пароли и т.п. не выполняются никогда;
- память ПК читается только на чтение; данные телефона хранятся отдельно (output/phone_memory.json);
- тело запроса <= 1 МБ, записей <= 2000, текст записи <= 2000 символов.
Эндпоинты: GET /health, GET /api/v1/memory, POST /api/v1/memory/sync, POST /api/v1/command, POST /api/v1/vision (404)."""
import hashlib
import hmac
import ipaddress
import json
import os
import re
import socket
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TOKEN_NAME = "PC_AGENT_TOKEN"
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{24,200}")
MAX_BODY = 1_000_000
MAX_ENTRIES = 2000
MAX_TEXT = 2000
MAX_CMD = 80
FAIL_LIMIT = 5
BAN_SECONDS = 300
CMD_PER_MIN = 20
TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")

_server = None
_lock = threading.Lock()


# ---------- токен ----------
def generate_token() -> str:
    import secrets
    return secrets.token_urlsafe(32)


def valid_token(t: str) -> bool:
    return bool(TOKEN_RE.fullmatch(t or ""))


def _secret_get() -> str:
    import secrets_store
    return secrets_store.get(TOKEN_NAME)


# ---------- адреса ----------
def _ifaces():
    """[(имя, ipv4-строка)] всех интерфейсов."""
    out = []
    try:
        import psutil
        for name, addrs in psutil.net_if_addrs().items():
            for a in addrs:
                if a.family == socket.AF_INET:
                    out.append((name, a.address))
    except Exception:
        try:
            for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
                out.append(("host", ip))
        except OSError:
            pass
    return out


def primary_ip():
    """Адрес интерфейса, через который идёт выход в сеть (пакеты не отправляются)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((".".join(("10", "254", "254", "254")), 9))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return None


def resolve_bind(mode: str, ifaces=None):
    """-> (адрес или None, пояснение)."""
    if mode == "local":
        return "127.0.0.1", "только этот ПК"
    pairs = []
    for name, ip in (ifaces if ifaces is not None else _ifaces()):
        try:
            pairs.append((name, ipaddress.ip_address(ip)))
        except ValueError:
            pass
    ips = [ip for _, ip in pairs]
    if mode == "tailscale":
        for ip in ips:
            if ip in TAILSCALE_NET:
                return str(ip), "Tailscale"
        return None, "адрес Tailscale не найден (Tailscale запущен?)"
    if mode == "lan":
        def ok(ip):
            return ip.is_private and not ip.is_loopback and not ip.is_link_local and ip not in TAILSCALE_NET
        cand = [(n, ip) for n, ip in pairs if ok(ip)]
        # 1) адрес основного выхода в сеть (интерфейс с маршрутом по умолчанию)
        prim = primary_ip() if ifaces is None else None
        for n, ip in cand:
            if prim and str(ip) == prim:
                return str(ip), "домашняя сеть"
        # 2) любой, кроме виртуальных адаптеров (VirtualBox, VMware, Hyper-V, WSL, Docker)
        virt = re.compile(r"virtual|vmware|vbox|host-only|vethernet|hyper-v|wsl|docker|loopback", re.I)
        for n, ip in cand:
            if not virt.search(n):
                return str(ip), "домашняя сеть"
        if cand:
            return str(cand[0][1]), "домашняя сеть"
        return None, "адрес домашней сети не найден"
    return None, "неизвестный режим"


def addr_allowed(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_loopback or a.is_private or a in TAILSCALE_NET


# ---------- данные ----------
def _now_ms():
    return int(time.time() * 1000)


def _to_ms(v):
    try:
        f = float(v)
        return int(f if f > 1e11 else f * 1000)
    except (TypeError, ValueError):
        pass
    try:
        return int(time.mktime(time.strptime((str(v)[:19].replace("T", " ") + ":00")[:19], "%Y-%m-%d %H:%M:%S")) * 1000)
    except (ValueError, OverflowError):
        return _now_ms()


def clean_entries(items):
    """Проверка записей от телефона. Чужие pc_* и readme не принимаются."""
    out = []
    if not isinstance(items, list):
        return out
    for e in items[:MAX_ENTRIES]:
        if not isinstance(e, dict):
            continue
        eid = str(e.get("id", ""))[:80]
        src = str(e.get("source", ""))[:40]
        if not eid or eid.startswith("pc_") or src == "readme":
            continue
        fact = str(e.get("fact") or e.get("content") or "")[:MAX_TEXT]
        out.append({
            "id": eid, "title": str(e.get("title", ""))[:200], "content": str(e.get("content", fact))[:MAX_TEXT],
            "fact": fact, "source": src,
            "timestamp": _to_ms(e.get("timestamp")), "updatedAt": _to_ms(e.get("updatedAt") or e.get("timestamp")),
        })
    return out


class Context:
    def __init__(self, token, base=BASE_DIR, run=None, policy=None, sleep=time.sleep, now=time.time):
        self.token = token
        self.base = base
        self.run = run
        self.policy = policy
        self.sleep = sleep
        self.now = now
        self.fails = {}
        self.cmds = []
        self.glock = threading.Lock()
        self.out = os.path.join(base, "output")

    def log(self, line):
        try:
            os.makedirs(self.out, exist_ok=True)
            with open(os.path.join(self.out, "pc_agent.log"), "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line[:200] + "\n")
        except OSError:
            pass

    def pc_entries(self):
        db = Path(self.base) / "memory.db"
        if not db.exists():
            return []
        try:
            con = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=3)
            try:
                rows = con.execute("SELECT rowid, fact, created_at FROM facts").fetchall()
            finally:
                con.close()
        except sqlite3.Error:
            return []
        out = []
        for _, fact, created in rows[:MAX_ENTRIES]:
            fact = str(fact or "")[:MAX_TEXT]
            if not fact:
                continue
            ts = _to_ms(created)
            out.append({"id": "pc_" + hashlib.sha1(fact.encode("utf-8")).hexdigest()[:12], "title": fact[:40],
                        "content": fact, "fact": fact, "source": "pc", "timestamp": ts, "updatedAt": ts})
        return out

    def phone_path(self):
        return os.path.join(self.out, "phone_memory.json")

    def phone_entries(self):
        try:
            with open(self.phone_path(), encoding="utf-8") as f:
                return clean_entries(json.load(f))
        except (OSError, ValueError):
            return []

    def save_phone(self, entries):
        os.makedirs(self.out, exist_ok=True)
        tmp = self.phone_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(entries, f, ensure_ascii=False)
        os.replace(tmp, self.phone_path())
        try:
            with open(os.path.join(self.out, "pc_agent_state.json"), "w", encoding="utf-8") as f:
                json.dump({"last_sync": int(self.now()), "count": len(entries)}, f)
        except OSError:
            pass

    def decide(self, cmd):
        """-> причина отказа или None."""
        if self.policy:
            return self.policy(cmd)
        import phone_queue
        t = int(self.now())
        res = phone_queue.parse(f"{t}|{cmd}", t, phone_queue.load_cfg())
        return res[0][1] if res else "пустая команда"

    def execute(self, cmd):
        if self.run:
            self.run(cmd)   # префикс активации добавляет вызывающий (main.py)
            return True
        import textbridge
        ok, _ = textbridge.send("cmd", "джарвис " + cmd)
        return ok


def make_handler(ctx):
    class H(BaseHTTPRequestHandler):
        timeout = 10
        server_version = "SovereignAgent"

        def log_message(self, *a):
            pass

        def _json(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            if code in (413, 429):
                self.close_connection = True
                self.send_header("Connection", "close")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _auth(self):
            ip = self.client_address[0]
            if not addr_allowed(ip):
                self._json(403, {"error": "forbidden"})
                return False
            with ctx.glock:
                f = ctx.fails.get(ip, (0, 0))
                if f[0] >= FAIL_LIMIT and ctx.now() < f[1]:
                    banned = True
                else:
                    banned = False
            if banned:
                self._json(429, {"error": "too many attempts"})
                return False
            hdr = self.headers.get("Authorization", "")
            ok = hdr.startswith("Bearer ") and hmac.compare_digest(
                hdr[7:].encode("utf-8", "replace"), ctx.token.encode("utf-8"))
            if ok:
                with ctx.glock:
                    ctx.fails.pop(ip, None)
                return True
            with ctx.glock:
                n = ctx.fails.get(ip, (0, 0))[0] + 1
                ctx.fails[ip] = (n, ctx.now() + BAN_SECONDS)
            ctx.log(f"отказ в доступе {ip} (попытка {n})")
            ctx.sleep(0.5)
            self._json(401, {"error": "unauthorized"})
            return False

        def _body(self):
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                self._json(413, {"error": "body too large"})
                return None
            try:
                obj = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except (ValueError, OSError):
                self._json(400, {"error": "bad json"})
                return None
            if not isinstance(obj, dict):
                self._json(400, {"error": "bad json"})
                return None
            return obj

        def do_GET(self):
            if not self._auth():
                return
            path = self.path.split("?")[0]
            if path == "/health":
                self._json(200, {"status": "ok", "agent_version": "1.3.1"})
            elif path == "/api/v1/memory":
                self._json(200, {"entries": ctx.pc_entries() + ctx.phone_entries()})
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self):
            if not self._auth():
                return
            path = self.path.split("?")[0]
            if path == "/api/v1/vision":
                self._json(404, {"error": "not supported"})
                return
            if path not in ("/api/v1/command", "/api/v1/memory/sync"):
                self._json(404, {"error": "not found"})
                return
            obj = self._body()
            if obj is None:
                return
            try:
                if path == "/api/v1/command":
                    self._command(obj)
                else:
                    self._sync(obj)
            except Exception as e:
                ctx.log("ошибка: " + type(e).__name__)
                self._json(500, {"error": "internal error"})

        def _command(self, obj):
            cmd = re.sub(r"\s+", " ", str(obj.get("command", ""))).strip().lower()
            cmd = re.sub(r"^джарвис[,\s]+", "", cmd)
            if cmd == "ping":
                self._json(200, {"reply": "pong", "ok": True})
                return
            now = ctx.now()
            with ctx.glock:
                ctx.cmds[:] = [t for t in ctx.cmds if now - t < 60]
                limited = len(ctx.cmds) >= CMD_PER_MIN
                if not limited:
                    ctx.cmds.append(now)
            if limited:
                self._json(429, {"error": "rate limit"})
                return
            if not cmd:
                self._json(200, {"reply": "Отклонено: пустая команда", "ok": False})
                return
            if len(cmd) > MAX_CMD:
                why = "слишком длинная"
            else:
                why = ctx.decide(cmd)
            if why:
                ctx.log(f"отклонено ({why}): {cmd[:40]}")
                self._json(200, {"reply": f"Отклонено: {why}", "ok": False})
                return
            ok = ctx.execute(cmd)
            ctx.log(f"выполняю: {cmd[:40]}")
            self._json(200, {"reply": ("Выполняю: " if ok else "Ассистент не отвечает: ") + cmd, "ok": ok})

        def _sync(self, obj):
            action = str(obj.get("action", "pull_and_merge"))
            if action == "commit":
                entries = clean_entries(obj.get("entries"))
                ctx.save_phone(entries)
                ctx.log(f"синхронизация: принято записей {len(entries)}")
                self._json(200, {"ok": True, "count": len(entries)})
            else:
                if isinstance(obj.get("entries"), list):
                    # слияние: свежее по updatedAt побеждает
                    cur = {e["id"]: e for e in ctx.phone_entries()}
                    for e in clean_entries(obj["entries"]):
                        if e["id"] not in cur or e["updatedAt"] >= cur[e["id"]]["updatedAt"]:
                            cur[e["id"]] = e
                    merged = list(cur.values())
                else:
                    merged = ctx.phone_entries()
                self._json(200, {"entries": ctx.pc_entries() + merged})
    return H


class AgentServer:
    def __init__(self, host, port, ctx):
        self.httpd = ThreadingHTTPServer((host, port), make_handler(ctx))
        self.httpd.daemon_threads = True
        self.host, self.port = self.httpd.server_address[:2]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


# ---------- публичный API ----------
def _cfg():
    import settings
    c = settings.all_settings()
    return bool(c.get("pc_agent_enabled")), str(c.get("pc_agent_bind", "local")), int(c.get("pc_agent_port", 8765))


def start(run=None):
    """Запуск, если включён в настройках. -> (ok, сообщение)."""
    global _server
    enabled, mode, port = _cfg()
    if not enabled:
        return False, "PC Agent выключен в настройках"
    token = _secret_get()
    if not valid_token(token):
        return False, "PC Agent: токен не задан или короткий (нужно от 24 знаков)"
    host, why = resolve_bind(mode)
    if not host:
        return False, "PC Agent: " + why
    with _lock:
        if _server:
            return True, f"PC Agent уже запущен: {_server.host}:{_server.port}"
        try:
            srv = AgentServer(host, port, Context(token, run=run))
        except OSError as e:
            return False, f"PC Agent: порт {port} занят или недоступен ({type(e).__name__})"
        srv.start()
        _server = srv
    return True, f"PC Agent запущен: {host}:{port} ({why})"


def stop():
    global _server
    with _lock:
        if _server:
            _server.stop()
            _server = None


def status_text():
    enabled, mode, port = _cfg()
    tok = "задан" if valid_token(_secret_get()) else "не задан"
    st = ""
    try:
        with open(os.path.join(BASE_DIR, "output", "pc_agent_state.json"), encoding="utf-8") as f:
            d = json.load(f)
        st = "; последняя синхронизация: " + time.strftime("%d.%m %H:%M", time.localtime(d["last_sync"])) + \
             f", записей с телефона: {d['count']}"
    except (OSError, ValueError, KeyError):
        pass
    return f"{'включён' if enabled else 'выключен'}; токен: {tok}{st}"


def self_check():
    """Проверка связи: GET /health с токеном на адрес из настроек. -> (ok, сообщение)."""
    import urllib.error
    import urllib.request
    enabled, mode, port = _cfg()
    token = _secret_get()
    if not valid_token(token):
        return False, "Токен не задан: сгенерируйте и сохраните его."
    host, why = resolve_bind(mode)
    if not host:
        return False, why
    req = urllib.request.Request(f"http://{host}:{port}/health", headers={"Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req, timeout=4) as r:
            if r.status == 200:
                return True, f"Связь есть: {host}:{port} ({why}), токен подходит."
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return False, "Агент отвечает, но токен не подошёл (перезапустите ассистента после смены токена)."
        return False, f"Агент ответил кодом {e.code}."
    except Exception:
        pass
    if not enabled:
        return False, "PC Agent выключен: включите и перезапустите ассистента."
    return False, f"Агент не отвечает на {host}:{port}. Перезапустите ассистента ↻."


def export_memory(base=BASE_DIR):
    """Выгрузка памяти (факты ПК + записи телефона) в output/memory_export.json. -> (ok, сообщение)."""
    ctx = Context("x", base=base)
    pc, ph = ctx.pc_entries(), ctx.phone_entries()
    path = os.path.join(ctx.out, "memory_export.json")
    try:
        os.makedirs(ctx.out, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"exported": int(time.time()), "pc": pc, "phone": ph}, f, ensure_ascii=False, indent=1)
    except OSError as e:
        return False, f"Экспорт не удался: {type(e).__name__}"
    return True, f"Экспорт: фактов ПК {len(pc)}, записей телефона {len(ph)} -> output\\memory_export.json"


# ---------- командная строка (для исходников без окна настроек) ----------
USAGE = ("python pc_agent.py token            создать токен и сохранить в защищённое хранилище (показывается один раз)\n"
         "python pc_agent.py delete-token     удалить токен\n"
         "python pc_agent.py enable [local|lan|tailscale] [порт]   включить в settings.json (по умолчанию lan 8765)\n"
         "python pc_agent.py disable          выключить\n"
         "python pc_agent.py status | check | export")


def _cli(argv):
    cmd = argv[0] if argv else "status"
    if cmd == "token":
        import secrets_store
        t = generate_token()
        secrets_store.set(TOKEN_NAME, t)
        print("Токен сохранён в защищённом хранилище Windows (не в settings.json).")
        print("Введите его в приложении на телефоне. Показывается один раз:\n")
        print(t)
        print("\nПерезапустите ассистента.")
        return 0
    if cmd == "delete-token":
        import secrets_store
        secrets_store.delete(TOKEN_NAME)
        print("Токен удалён.")
        return 0
    if cmd in ("enable", "disable"):
        import settings
        if cmd == "disable":
            settings.save({"pc_agent_enabled": False})
            print("PC Agent выключен. Перезапустите ассистента.")
            return 0
        mode = argv[1] if len(argv) > 1 else "lan"
        try:
            port = int(argv[2]) if len(argv) > 2 else 8765
        except ValueError:
            port = 0
        if mode not in ("local", "lan", "tailscale") or not 1024 <= port <= 65535:
            print("Режим: local, lan или tailscale; порт 1024-65535.\n" + USAGE)
            return 2
        settings.save({"pc_agent_enabled": True, "pc_agent_bind": mode, "pc_agent_port": port})
        print(f"PC Agent включён: {mode}, порт {port}. Теперь задайте токен (token) и перезапустите ассистента.")
        return 0
    if cmd == "check":
        ok, msg = self_check()
        print(msg)
        return 0 if ok else 1
    if cmd == "export":
        ok, msg = export_memory()
        print(msg)
        return 0 if ok else 1
    if cmd == "status":
        print(status_text())
        return 0
    print(USAGE)
    return 2


if __name__ == "__main__":
    import sys
    sys.exit(_cli(sys.argv[1:]))
