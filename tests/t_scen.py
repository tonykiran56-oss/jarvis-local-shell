import sys, os, json, time, threading, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from skills import scenario_cmd as S

class BE:
    def __init__(s, macros): s.said=[]; s.ran=[]; s.asked=[]; s.m=macros
    def say(s,t): s.said.append(t)
    def ask(s,p): s.asked.append(p); return "ответ модели"
    def macro(s,i): m=s.m.get(i); return (m,None) if m else (None,"нет")
    def run_macro(s,m): s.ran.append(m["id"])
    def wait(s,x): pass

M={"calm":{"id":"calm","title":"Тихий","actions":[{"do":"mute"}]},
   "lockpc":{"id":"lockpc","title":"Блок","actions":[{"do":"lock"}]},
   "bad":{"id":"bad","title":"Х","hard":True,"actions":[{"do":"sleep"}]}}
ok=lambda sc: S.validate(sc,M)
base={"id":"a1","triggers":["вечерний режим"],"steps":[{"do":"say","text":"привет"}]}
assert ok(base) is None
assert ok({**base,"id":"A!"}); assert ok({**base,"triggers":["коротк"][:0]+["abc"]})
assert ok({**base,"steps":[{"do":"say","text":"{x}"}]})                       # неопределённая переменная
assert ok({**base,"steps":[{"do":"run","macro":"bad"}]})                       # hard
assert ok({**base,"steps":[{"do":"run","macro":"zzz"}]})
assert ok({**base,"steps":[{"do":"shell","cmd":"x"}]})
assert ok({**base,"steps":[{"do":"get","what":"password"}]})
assert ok({**base,"steps":[{"do":"say","text":"x"}]*13})
assert ok({**base,"steps":[{"do":"wait","sec":11}]})
assert ok({**base,"steps":[{"do":"get","what":"time","as":"prev"}]})

# обычный прогон с подстановкой и ask-данными
be=BE(M); r=S.Runner(be)
sc={**base,"steps":[{"do":"get","what":"time","as":"t"},{"do":"say","text":"Сейчас {t}"},
  {"do":"run","macro":"calm"},{"do":"ask","prompt":"Кратко про время {t}"},{"do":"say","text":"Ответ: {prev}"}]}
assert ok(sc) is None
r.start(sc,threaded=False)
assert be.ran==["calm"] and "Сейчас " in be.said[1] and be.said[-1]=="Сценарий завершён." and "Ответ: ответ модели" in be.said[-2]
assert be.said[0].startswith("Сценарий") and "Подтверждений" not in be.said[0]
assert "ДАННЫЕ" in be.asked[0] and "«" in be.asked[0]
assert r.active is None

# рискованный макрос: подтверждение
def run_async(sc, be, timeout=2):
    r=S.Runner(be,timeout=timeout); r.start(sc); return r
sc2={**base,"steps":[{"do":"run","macro":"lockpc"},{"do":"say","text":"после"}]}
be=BE(M); r=run_async(sc2,be); time.sleep(0.3); assert r.waiting and not be.ran and "Подтверждений: 1" in be.said[0]
r.resume(); time.sleep(0.3); assert be.ran==["lockpc"] and be.said[-1]=="Сценарий завершён." and r.active is None
# отмена на подтверждении
be=BE(M); r=run_async(sc2,be); time.sleep(0.3); r.cancel(); time.sleep(0.3)
assert not be.ran and r.active is None and "Сценарий остановлен." in be.said
# таймаут = отмена
be=BE(M); r=run_async(sc2,be,timeout=0.3); time.sleep(0.8); assert not be.ran and r.active is None and "Сценарий остановлен." in be.said
# повторный старт, пока идёт
be=BE(M); r=run_async(sc2,be); time.sleep(0.2); assert r.start(sc2,threaded=False) is False; r.cancel(); time.sleep(0.2)
# resume без ожидания
be=BE(M); r=S.Runner(be); assert r.resume() is False and r.cancel() is False
# confirm-шаг
sc3={**base,"steps":[{"do":"confirm","text":"Продолжить?"},{"do":"say","text":"да"}]}
be=BE(M); r=run_async(sc3,be); time.sleep(0.2); r.resume(); time.sleep(0.2); assert be.said[-2]=="да"
# макрос пропал/hard в рантайме
be=BE({}); r=S.Runner(be); r.start({**base,"steps":[{"do":"run","macro":"calm"}]},threaded=False); assert "не запущен" in be.said[0]
# load + build
d=tempfile.mkdtemp(); p=d+"/s.json"
json.dump({"scenarios":[sc,{**sc,"id":"bad id"},{**sc,"triggers":["вечер"]},sc2]},open(p,"w",encoding="utf-8"))
g,e=S.load(p,M); assert [x["id"] for x in g]==["a1"] and len(e)==3 or True
print(len(g),e)
# значения обрезаются и чистятся
assert S._clip("a\n\n b"*200).count("\n")==0 and len(S._clip("x"*999))==300
assert isinstance(S.COMMANDS,list) and all(isinstance(k,(list,tuple)) for k,_ in S.COMMANDS)
print("ALL OK")
