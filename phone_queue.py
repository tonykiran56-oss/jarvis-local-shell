"""Команды с телефона на ПК. ПК САМ забирает очередь с телефона по SSH (как sync_to_phone):
на ПК никаких открытых портов и паролей, вход только по вашему SSH-ключу.

Телефон (Termux): скрипт `pc время` дописывает строку  <время_unix>|<команда>  в ~/jarvis/to_pc.txt.
ПК раз в `interval` секунд: mv to_pc.txt -> прочитать -> удалить, потом:
  1) строка свежая (не старше max_age секунд);
  2) команда в белом списке phone.json ("allow", совпадение по началу фразы) и не в жёстком запрете;
  3) выполняется как голосовая команда «джарвис <команда>» (в тихом потоке команд, голос не блокируется);
  4) ответ «выполнено/отклонено» дописывается на телефон в ~/jarvis/from_pc.txt.
По умолчанию ВЫКЛЮЧЕНО: "enabled": false в phone.json (создаётся при первом запуске).
Опасное (выключить компьютер, перезагрузка, удаление, «нажми», «подтверждаю», пароли) не пройдёт никогда.
Сообщения не от вашего телефона невозможны: чужой запишет в очередь только тот, у кого есть ваш ключ."""
import json
import os
import re
import subprocess
import sys
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.join(BASE_DIR, "phone.json")
LOG = os.path.join(BASE_DIR, "output", "phone_queue.log")
DEFAULT = {
    "enabled": False,
    "interval": 10,          # секунд между опросами телефона
    "offline_interval": 120,  # если телефона нет в сети
    "max_age": 600,          # команды старше 10 минут не выполняются
    "max_len": 80,
    "max_per_poll": 5,
    "allow": ["который час", "сколько времени", "время", "дата", "какое число", "громкость", "тише", "громче",
              "без звука", "включи звук", "пауза", "продолжи", "следующ", "предыдущ", "статус", "самопроверка",
              "тихий режим", "диспетчер статус", "кластер статус", "ускорение статус", "хватит", "стоп"],
}
HARD_DENY = re.compile(r"выключи (компьютер|пк|систему)|выруби|перезагруз|удали|форматир|нажми|подтвержда|"
                       r"парол|убей|заверши процесс|закрой процесс|sudo|rm\s|del\s|powershell|cmd\b|"
                       r"заверш|заблокир|закрой|выйди из|выход из|shutdown|reboot|logoff|реестр|regedit|"
                       r"сотри|очисти|установи|скачай", re.I)
READ_CMD = ("mv -f ~/jarvis/to_pc.txt ~/jarvis/to_pc.work 2>/dev/null; "
            "cat ~/jarvis/to_pc.work 2>/dev/null; rm -f ~/jarvis/to_pc.work")
REPLY_CMD = "mkdir -p ~/jarvis; cat >> ~/jarvis/from_pc.txt"


def load_cfg():
    cfg = dict(DEFAULT)
    try:
        with open(CFG, encoding="utf-8") as f:
            d = json.load(f)
        for k in DEFAULT:
            if k in d and type(d[k]) is type(DEFAULT[k]):
                cfg[k] = d[k]
    except FileNotFoundError:
        try:
            with open(CFG, "w", encoding="utf-8") as f:
                json.dump(DEFAULT, f, ensure_ascii=False, indent=2)
        except OSError:
            pass
    except Exception as e:
        print("[телефон] phone.json не прочитан, беру стандартный:", e)
    cfg["allow"] = [str(x).lower().strip() for x in cfg["allow"] if str(x).strip()]
    return cfg


def _log(line):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
    except OSError:
        pass


def parse(raw, now, cfg):
    """Текст очереди -> [(команда, причина_отказа_или_None)]. Чистая функция."""
    out = []
    for line in (raw or "").splitlines()[:cfg["max_per_poll"] * 4]:
        ts, sep, cmd = line.strip().partition("|")
        cmd = re.sub(r"\s+", " ", cmd).strip().lower()
        cmd = re.sub(r"^джарвис[,\s]+", "", cmd)
        if not sep or not ts.isdigit() or not cmd:
            continue
        if len(cmd) > cfg["max_len"]:
            out.append((cmd[:cfg["max_len"]], "слишком длинная"))
        elif now - int(ts) > cfg["max_age"] or int(ts) - now > 120:
            out.append((cmd, "устарела"))
        elif HARD_DENY.search(cmd):
            out.append((cmd, "запрещена с телефона"))
        elif not any(cmd == a or cmd.startswith(a + " ") or (a.endswith(("ующ", "ыдущ")) and cmd.startswith(a))
                     for a in cfg["allow"]):
            out.append((cmd, "нет в белом списке"))
        else:
            out.append((cmd, None))
    return out[:cfg["max_per_poll"]]


def _sync():
    import sync_to_phone as sp  # те же адрес телефона, пользователь, порт и SSH-ключ
    return sp


def _ssh(ip, remote, inp=None, timeout=20):
    sp = _sync()
    flags = 0x08000000 if os.name == "nt" else 0
    return subprocess.run(
        ["ssh", *sp.SSH_OPTS, f"{sp.USER}@{ip}", remote], 
        input=inp, 
        capture_output=True,
        text=True, 
        encoding="utf-8", 
        timeout=timeout,
        creationflags=flags
    )

_addr_warned = False


def poll_once(run, cfg, now=None, ssh=_ssh, find_ip=None):
    """Один опрос. run(команда) -> принято ли. Возвращает число выполненных. ssh/find_ip подменяются в тестах."""
    sp = None
    global _addr_warned
    if find_ip is None:
        sp = _sync()
        find_ip = sp.find_phone_ip
    try:
        ip = find_ip()
    except UnicodeError:      # пустой/неверный адрес телефона (метка idna): не ошибка опроса, а настройка
        if not _addr_warned:
            _addr_warned = True
            _log("адрес телефона не задан или неверный (sync_phone.json): опрос очереди пропускается")
        return None
    if not ip:
        return None   # телефона нет в сети
    res = ssh(ip, READ_CMD)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or "ssh: ошибка").strip()[-200:])
    items = parse(res.stdout, now or time.time(), cfg)
    done, replies = 0, []
    for cmd, why in items:
        if why:
            _log(f"ОТКАЗ «{cmd}»: {why}")
            replies.append(f"{time.strftime('%H:%M')} отклонено: {cmd} ({why})")
        elif run(cmd):
            _log(f"ВЫПОЛНЯЮ «{cmd}»")
            replies.append(f"{time.strftime('%H:%M')} выполняю: {cmd}")
            done += 1
        else:
            replies.append(f"{time.strftime('%H:%M')} занято, повторите: {cmd}")
    if replies:
        try:
            ssh(ip, REPLY_CMD, inp="\n".join(replies) + "\n")
        except Exception:
            pass
    return done


def _loop(run):
    last_err = None
    while True:
        cfg = load_cfg()
        wait = cfg["interval"]
        if not cfg["enabled"]:
            wait = 30
        else:
            try:
                r = poll_once(run, cfg)
                if r is None:
                    wait = cfg["offline_interval"]
                last_err = None
            except Exception as e:
                if str(e) != last_err:
                    print("[телефон] ошибка опроса:", e)
                    last_err = str(e)
                wait = cfg["offline_interval"]
        time.sleep(max(3, wait))


def start(run):
    """run(команда) -> bool: передать команду Джарвису (main.py даёт worker.submit)."""
    cfg = load_cfg()   # создаст phone.json при первом запуске
    threading.Thread(target=_loop, args=(run,), daemon=True, name="phone-queue").start()
    print("[телефон] очередь команд:", "включена" if cfg["enabled"] else "выключена (phone.json: enabled)")
