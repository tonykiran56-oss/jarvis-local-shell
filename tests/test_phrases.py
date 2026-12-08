"""Автотест фраз и порядка навыков. Без микрофона, звука и моделей: только commands.find_action.

Запуск (из C:\\jarvis, в venv):
    python tests\\test_phrases.py            проверить
    python tests\\test_phrases.py --accept    принять текущие пересечения как известные (после просмотра!)
    python tests\\test_phrases.py -v          показать и известные пересечения

Что проверяется
  1. tests\\phrases.txt: «фраза => действие»: фраза должна вести именно к этому действию.
        имя без act_ или с ним; «-» = ничего не должно сработать; строки с # игнорируются.
  2. Пересечения: у каждой записи COMMANDS берутся её собственные ключевые фразы; если такую фразу
     перехватывает ДРУГОЕ действие (стоит выше в порядке), это пересечение. Новые пересечения = провал,
     известные лежат в tests\\known_overlaps.txt.
  3. Мёртвые команды: действие, до которого не доходит ни одна его фраза.
Проверяется только поиск действия (find_action), а не router (подтверждения, «короткая фраза», слоты)."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.chdir(ROOT)

PHRASES = os.path.join(HERE, "phrases.txt")
PHRASES_EN = os.path.join(HERE, "phrases_en.txt")
CORE_ONLY = os.path.exists(os.path.join(HERE, ".core_only"))
KNOWN = os.path.join(HERE, "known_overlaps.txt")


def _name(fn):
    return getattr(fn, "__name__", str(fn))


def _where(fn):
    return f"{_name(fn)} ({getattr(fn, '__module__', '?')})"


def clean(cm, text):
    """Как handle(): нижний регистр, убрать обращение «Джарвис»."""
    t = text.strip().lower()
    for w in getattr(cm, "WAKE_PHRASES", ["джарвис"]):
        t = t.replace(w, " ")
    return " ".join(t.split())


def route(cm, text):
    cmd = clean(cm, text)
    act = cm.find_action(cmd) if cmd else None
    if act is None and cmd:                       # как handle(): запасной веб-поиск
        try:
            if cm.web_search.parse_query(cmd):
                return cm.act_web_search
        except Exception:
            pass
    return act


def samples(kws):
    def fix(p):
        return p + "тест" if p.endswith(" ") else p
    if isinstance(kws, tuple):
        return [fix(" ".join(k.lstrip("=") for k in kws))]
    return [fix(k.lstrip("=")) for k in kws if k.strip("=")]


def read_pairs(path):
    out = []
    if not os.path.exists(path):
        return out
    for n, line in enumerate(open(path, encoding="utf-8"), 1):
        line = line.rstrip("\n")
        if line.lstrip().startswith("#") or "=>" not in line:
            continue
        a, b = line.split("=>", 1)
        out.append((n, a.strip().lower(), b.strip()))
    return out


def norm_action(s):
    s = s.strip()
    return s if s in ("-", "") else (s if s.startswith("act_") else "act_" + s)


def check_table(cm):
    fails = []
    known = {_name(a) for _, a in cm.COMMANDS}
    files = [PHRASES]
    if str(getattr(cm, "LANG", "ru")) == "en":
        files.append(PHRASES_EN)
    for path in files:
        for n, phrase, want in read_pairs(path):
            want_n = norm_action(want)
            if CORE_ONLY and want_n != "-" and want_n not in known:
                continue          # навык не входит в публичное ядро
            act = route(cm, phrase)
            got = _name(act) if act else "-"
            if got != want_n:
                fails.append(f"  {os.path.basename(path)}:{n}  «{phrase}»  ожидалось {want_n}, получено {got}")
    return fails

def find_overlaps(cm):
    """-> (пересечения {(фраза, владелец, перехватчик)}, мёртвые {действие})."""
    over, reach, owned = set(), {}, {}
    for kws, action in cm.COMMANDS:
        owned.setdefault(action, 0)
        for ph in samples(kws):
            win = route(cm, ph)
            if win is action:
                reach[action] = True
            else:
                over.add((ph, _where(action), _where(win) if win else "ничего"))
    dead = {a for a in owned if not reach.get(a)}
    return over, dead


def save_known(over):
    with open(KNOWN, "w", encoding="utf-8") as f:
        f.write("# известные пересечения: фраза => владелец | перехватчик (создано --accept)\n")
        for ph, own, win in sorted(over):
            f.write(f"{ph} => {own} | {win}\n")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        import commands as cm
    except Exception as e:
        print("[FAIL] не удалось импортировать commands:", repr(e))
        return 2
    total = len(cm.COMMANDS)
    print(f"записей COMMANDS: {total}")
    bad = 0

    fails = check_table(cm)
    pairs = len(read_pairs(PHRASES))
    print(f"[таблица] фраз: {pairs}, ошибок: {len(fails)}")
    for f in fails:
        print(f)
    bad += len(fails)

    over, dead = find_overlaps(cm)
    if "--accept" in argv:
        save_known(over)
        print(f"[пересечения] записано {len(over)} в tests\\known_overlaps.txt")
        known = {(p.lower(), o + " | " + w) for p, o, w in over}
    else:
        known = {(a.lower(), b) for _, a, b in read_pairs(KNOWN)}
    new = sorted(x for x in over if (x[0].lower(), x[1] + " | " + x[2]) not in known)
    print(f"[пересечения] всего: {len(over)}, известных: {len(over) - len(new)}, новых: {len(new)}")
    for ph, own, win in new:
        print(f"  НОВОЕ  «{ph}»  принадлежит {own}, перехватывает {win}")
    if "-v" in argv:
        for ph, own, win in sorted(set(over) - set(new)):
            print(f"  известное  «{ph}»  {own} → {win}")
    bad += len(new)

    print(f"[мёртвые команды] {len(dead)}")
    for a in sorted(dead, key=_name):
        print(f"  {_where(a)}: ни одна фраза не доходит")
    bad += len(dead)

    print("ИТОГ:", "ВСЁ ХОРОШО" if not bad else f"проблем: {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
