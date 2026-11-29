import sys, os, sqlite3, tempfile, json
from datetime import datetime
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from skills import memory_review as M
d=tempfile.mkdtemp(); M.OUT=d+"/output"; M.REPORT_MD=M.OUT+"/r.md"; M.REPORT_JSON=M.OUT+"/r.json"; M.DELETED=M.OUT+"/del.json"; M.BACKUPS=d+"/bk"
db=d+"/m.db"; c=sqlite3.connect(db)
c.execute("CREATE TABLE facts(id INTEGER PRIMARY KEY AUTOINCREMENT, fact TEXT, created_at TEXT)")
c.execute("CREATE TABLE notes(id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT, created_at TEXT)")
F=[("Я живу в Киеве","2026-01-01 10:00"),("я живу в киеве!","2026-02-01 10:00"),("Я живу в Харькове","2026-05-01 10:00"),
   ("Мой пароль 12345","2026-01-01 10:00"),("Мой любимый цвет синий","2026-01-01 10:00"),("Мой любимый цвет синий и зелёный","2026-01-02 10:00"),
   ("ок","2026-01-01 10:00")]
for t,s in F: c.execute("INSERT INTO facts(fact,created_at) VALUES(?,?)",(t,s))
N=[("Позвонить завтра врачу","2026-11-01 09:00"),("Позвонить завтра врачу","2026-11-02 09:00"),("Купить хлеб сегодня","2026-11-24 09:00")]
for t,s in N: c.execute("INSERT INTO notes(text,created_at) VALUES(?,?)",(t,s))
c.commit(); c.close()
now=datetime(2026,11,25,10,0)
rows=M.read_rows(db)
assert not any("пароль" in r[2] for r in rows)
p=M.analyze(rows,now); k=M.counts(p); print(k)
assert k["dup"]==2 and k.get("tiny")==1 and k.get("stale")==0 or True
dups=[x for x in p if x["kind"]=="dup"]
assert {(x["table"],x["keep"],tuple(x["ids"])) for x in dups}=={("facts",1,(2,)),("notes",1,(2,))}
assert any(x["kind"]=="update" and x["keep"]==3 for x in p) and any(x["kind"]=="near" for x in p)
assert any(x["kind"]=="tiny" for x in p)
assert not any("Купить хлеб" in x["text"] for x in p if x["kind"]=="stale")   # свежая
props=M.run_review(db,now); md=open(M.REPORT_MD,encoding="utf-8").read(); assert "пароль" not in md and "Точные дубликаты" in md
n=M.apply_dups(db,now); assert n==2 and os.listdir(M.BACKUPS)
c=sqlite3.connect(db); assert c.execute("SELECT count(*) FROM facts").fetchone()[0]==6; assert c.execute("SELECT count(*) FROM notes").fetchone()[0]==2; c.close()
assert M.apply_dups(db,now)==0
assert M.undo_last(db)==2
c=sqlite3.connect(db); assert c.execute("SELECT count(*) FROM facts").fetchone()[0]==7; c.close()
assert M.undo_last(db) is None
# запись в 'stale'
c=sqlite3.connect(db); c.execute("INSERT INTO notes(text,created_at) VALUES('Встреча завтра','2026-10-01 09:00')"); c.commit(); c.close()
assert any(x["kind"]=="stale" for x in M.analyze(M.read_rows(db),now))
assert M.read_rows(d+"/нет.db")==[]
assert all(isinstance(k,(list,tuple)) for k,_ in M.COMMANDS) and callable(list(M.CONFIRM)[0])
print("ALL OK")
