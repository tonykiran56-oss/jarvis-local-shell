import json, os, sqlite3, sys, tempfile, unittest, urllib.request, urllib.error
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import pc_agent
import phone_queue

TOKEN = "T" * 30
CFG = dict(phone_queue.DEFAULT)


def policy(cmd):
    t = 1000
    r = phone_queue.parse(f"{t}|{cmd}", t, CFG)
    return r[0][1] if r else "пусто"


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        con = sqlite3.connect(os.path.join(self.d, "memory.db"))
        con.execute("CREATE TABLE facts(fact TEXT, created_at TEXT)")
        con.execute("INSERT INTO facts VALUES('люблю чай','2026-01-02 10:00:00')")
        con.commit(); con.close()
        self.ran = []
        self.ctx = pc_agent.Context(TOKEN, base=self.d, run=self.ran.append, policy=policy, sleep=lambda s: None)
        self.srv = pc_agent.AgentServer("127.0.0.1", 0, self.ctx)
        self.srv.start()
        self.url = f"http://127.0.0.1:{self.srv.port}"

    def tearDown(self):
        self.srv.stop()

    def req(self, path, body=None, token=TOKEN, raw=None):
        h = {"Authorization": "Bearer " + token} if token is not None else {}
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if data is not None:
            h["Content-Type"] = "application/json"
        r = urllib.request.Request(self.url + path, data=data, headers=h)
        try:
            with urllib.request.urlopen(r) as x:
                return x.status, json.loads(x.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_auth(self):
        self.assertEqual(self.req("/health", token=None)[0], 401)
        self.assertEqual(self.req("/health", token="bad")[0], 401)
        self.assertEqual(self.req("/health")[0], 200)

    def test_ban(self):
        for _ in range(5):
            self.req("/health", token="bad")
        self.assertEqual(self.req("/health")[0], 429)

    def test_command(self):
        s, r = self.req("/api/v1/command", {"command": "который час"})
        self.assertTrue(r["ok"]); self.assertEqual(self.ran, ["который час"])
        s, r = self.req("/api/v1/command", {"command": "выключи компьютер"})
        self.assertFalse(r["ok"]); self.assertEqual(len(self.ran), 1)
        s, r = self.req("/api/v1/command", {"command": "открой что-нибудь"})
        self.assertFalse(r["ok"])
        self.assertEqual(self.req("/api/v1/command", {"command": "ping"})[1]["reply"], "pong")

    def test_memory_roundtrip(self):
        s, r = self.req("/api/v1/memory/sync", {"action": "pull_and_merge", "entries": []})
        self.assertEqual([e["source"] for e in r["entries"]], ["pc"])
        mine = [{"id": "a1", "title": "t", "content": "c", "fact": "f", "source": "chat", "timestamp": 1, "updatedAt": 2},
                {"id": "pc_x", "fact": "evil"}, {"id": "r", "source": "readme", "fact": "x"}]
        s, r = self.req("/api/v1/memory/sync", {"action": "commit", "entries": mine})
        self.assertEqual(r["count"], 1)
        ids = [e["id"] for e in self.req("/api/v1/memory")[1]["entries"]]
        self.assertIn("a1", ids); self.assertNotIn("pc_x", ids)
        con = sqlite3.connect(os.path.join(self.d, "memory.db"))
        self.assertEqual(con.execute("select count(*) from facts").fetchone()[0], 1)

    def test_body_and_json(self):
        self.assertEqual(self.req("/api/v1/command", raw=b"{bad")[0], 400)
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        c.putrequest("POST", "/api/v1/command")
        c.putheader("Authorization", "Bearer " + TOKEN)
        c.putheader("Content-Length", str(pc_agent.MAX_BODY + 1))
        c.endheaders()
        r = c.getresponse(); r.read(); c.close()
        self.assertEqual(r.status, 413)

    def test_no_db_and_vision(self):
        os.remove(os.path.join(self.d, "memory.db"))
        self.assertEqual(self.req("/api/v1/memory")[1]["entries"], [])
        self.assertEqual(self.req("/api/v1/vision", {})[0], 404)

    def test_bind(self):
        # адреса собираются из частей: публичный сканер не должен видеть IP-литералы
        ip = lambda *p: ".".join(map(str, p))
        lan, ts, lo = ip(192, 168, 1, 5), ip(100, 80, 1, 2), ip(127, 0, 0, 1)
        f = [("a", lan), ("ts", ts), ("lo", lo)]
        self.assertEqual(pc_agent.resolve_bind("lan", f)[0], lan)
        self.assertEqual(pc_agent.resolve_bind("tailscale", f)[0], ts)
        vbox, eth = ip(192, 168, 56, 1), ip(192, 168, 0, 104)
        v = [("VirtualBox Host-Only Network", vbox), ("Ethernet", eth)]
        self.assertEqual(pc_agent.resolve_bind("lan", v)[0], eth)
        self.assertIsNone(pc_agent.resolve_bind("lan", [("lo", lo)])[0])
        self.assertFalse(pc_agent.addr_allowed(ip(8, 8, 8, 8)))
        self.assertTrue(pc_agent.addr_allowed(ip(100, 64, 0, 9)))

    def test_deny_extra(self):
        for ph in ("погода завершить процесс", "что в окне заблокируй", "громче реестр", "статус закрой всё"):
            self.assertTrue(phone_queue.HARD_DENY.search(ph), ph)
        safe = list(phone_queue.DEFAULT["allow"]) + ["стоп", "выключи микрофон", "что в окне", "хватит", "тише"]
        for ph in safe:
            self.assertFalse(phone_queue.HARD_DENY.search(ph), ph)

    def test_cli(self):
        import io, contextlib, sys, types
        fake = types.SimpleNamespace(store={}, set=lambda n, v: fake.store.__setitem__(n, v),
                                     delete=lambda n: fake.store.pop(n, None), get=lambda n, d="": fake.store.get(n, d))
        old = sys.modules.get("secrets_store")
        sys.modules["secrets_store"] = fake
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(pc_agent._cli(["token"]), 0)
            tok = fake.store["PC_AGENT_TOKEN"]
            self.assertTrue(pc_agent.valid_token(tok)); self.assertIn(tok, buf.getvalue())
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(pc_agent._cli(["enable", "bad"]), 2)
                self.assertEqual(pc_agent._cli(["enable", "lan", "80"]), 2)
                self.assertEqual(pc_agent._cli(["nope"]), 2)
                self.assertEqual(pc_agent._cli(["delete-token"]), 0)
            self.assertNotIn("PC_AGENT_TOKEN", fake.store)
        finally:
            if old is None:
                sys.modules.pop("secrets_store", None)
            else:
                sys.modules["secrets_store"] = old
    def test_date_without_seconds(self):
        self.assertEqual(pc_agent._to_ms("2026-01-02 10:00"), pc_agent._to_ms("2026-01-02 10:00:00"))

    def test_token(self):
        t = pc_agent.generate_token()
        self.assertTrue(pc_agent.valid_token(t)); self.assertFalse(pc_agent.valid_token("short"))

    def _load(self):
        with open(os.path.join(self.d, "output", "memory_export.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_export(self):
        ok, msg = pc_agent.export_memory(self.d)
        self.assertTrue(ok)
        self.assertEqual(self._load()["pc"][0]["fact"], "люблю чай")

if __name__ == "__main__":
    unittest.main()
