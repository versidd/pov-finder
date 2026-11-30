"""Server mode: accounts, invites, the scan queue and the HTTP API (real server, fake scans)."""
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from povfinder import util  # noqa: E402
from povfinder.accounts import Accounts  # noqa: E402
from povfinder.multi import MultiHandler, ScanQueue, ServerApp, load_settings  # noqa: E402

SECRETS = {"POV_HENRIK_API_KEY": "HDEV-secret-henrik", "POV_TWITCH_CLIENT_ID": "twitch-id-123",
           "POV_TWITCH_CLIENT_SECRET": "twitch-secret-456"}


class AccountsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.acc = Accounts(self.dir)

    def test_invite_is_single_use(self):
        code, _ = self.acc.create_invite("Sam")
        uid, token = self.acc.redeem(code)
        self.assertEqual(self.acc.user_for(token)[1]["name"], "Sam")
        self.assertIsNone(self.acc.redeem(code))
        self.assertIsNone(self.acc.redeem("made-up"))
        self.assertEqual(self.acc.user_for("wrong-token"), (None, None))

    def test_tokens_are_not_stored_in_clear(self):
        code, _ = self.acc.create_invite("Sam")
        _, token = self.acc.redeem(code)
        with open(os.path.join(self.dir, "accounts.json"), encoding="utf-8") as f:
            raw = f.read()
        self.assertNotIn(code, raw)
        self.assertNotIn(token, raw)

    def test_login_link_for_existing_friend_and_revoke(self):
        uid, t1 = self.acc.redeem(self.acc.create_invite("Sam")[0])
        uid2, t2 = self.acc.redeem(self.acc.create_invite("", uid=uid)[0])
        self.assertEqual(uid, uid2)  # same profile, second device
        self.acc.redeem(self.acc.create_invite("Me", admin=True)[0])
        pending, _ = self.acc.create_invite("", uid=uid)
        self.acc.revoke_user(uid)
        self.assertEqual(self.acc.user_for(t1), (None, None))
        self.assertEqual(self.acc.user_for(t2), (None, None))
        self.assertIsNone(self.acc.redeem(pending))  # pending login links die with the friend

    def test_last_admin_cannot_be_removed(self):
        uid, _ = self.acc.redeem(self.acc.create_invite("Me", admin=True)[0])
        with self.assertRaises(ValueError):
            self.acc.revoke_user(uid)

    def test_link_made_by_another_process_works_without_restart(self):
        other = Accounts(self.dir)  # e.g. `run.py --new-admin-link` while the server runs
        time.sleep(0.05)
        code, _ = other.create_invite("admin", admin=True)
        self.assertIsNotNone(self.acc.redeem(code))


class QueueTest(unittest.TestCase):
    def test_one_at_a_time_dedupe_and_cooldown(self):
        order, gate = [], threading.Event()

        def run(uid, progress, log):
            gate.wait(2)
            order.append(uid)
            return ""

        q = ScanQueue(run, cooldown=60)
        self.assertTrue(q.enqueue("a")[0])
        self.assertTrue(q.enqueue("b")[0])
        self.assertFalse(q.enqueue("b")[0])  # already queued
        time.sleep(0.1)
        self.assertEqual(q.snapshot("b")["position"], 1)
        self.assertTrue(q.snapshot("b")["running"])
        gate.set()
        for _ in range(50):
            if len(order) == 2 and not q.snapshot("b")["running"]:
                break
            time.sleep(0.05)
        self.assertEqual(order, ["a", "b"])
        ok, msg = q.enqueue("a")
        self.assertFalse(ok)
        self.assertIn("wait", msg)


class HttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cache_dir = util.CACHE_DIR
        settings, missing = load_settings(dict(SECRETS, POV_DATA_DIR=tempfile.mkdtemp(),
                                                POV_PUBLIC_HOST="pov.example-tailnet.ts.net",
                                                POV_SCAN_COOLDOWN="60"))
        assert not missing
        cls.app = ServerApp(settings)
        cls.scans = []

        def fake_scan(uid, progress, log):
            cls.scans.append(uid)
            return ""
        cls.app.queue.run = fake_scan
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), MultiHandler)
        cls.httpd.app = cls.app
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        util.CACHE_DIR = cls.cache_dir

    def req(self, method, path, body=None, cookie=None, post_header=True, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Host": host or f"127.0.0.1:{self.port}"}
        if cookie:
            headers["Cookie"] = f"pov_session={cookie}"
        if method == "POST":
            headers["Content-Type"] = "application/json"
            if post_header:
                headers["X-POV"] = "1"
        conn.request(method, path, body=json.dumps(body or {}) if method == "POST" else None, headers=headers)
        res = conn.getresponse()
        data = res.read()
        conn.close()
        return res, data

    def join(self, code):
        res, _ = self.req("GET", f"/join/{code}")
        self.assertEqual(res.status, 302)
        cookie = res.getheader("Set-Cookie")
        self.assertIn("HttpOnly", cookie)
        return cookie.split(";")[0].split("=", 1)[1]

    def test_full_flow(self):
        # not logged in: locked page, API refuses
        res, page = self.req("GET", "/")
        self.assertIn(b"invite-only", page)
        self.assertEqual(self.req("GET", "/api/state")[0].status, 401)
        self.assertEqual(self.req("GET", "/api/state", host="evil.example")[0].status, 403)

        admin_code, _ = self.app.accounts.create_invite("Owner", admin=True)
        admin = self.join(admin_code)
        self.assertEqual(self.req("GET", f"/join/{admin_code}")[0].status, 403)  # single use
        state = json.loads(self.req("GET", "/api/state", cookie=admin)[1])
        self.assertEqual(state["user"], {"name": "Owner", "admin": True})
        self.assertEqual(state["mode"], "server")

        # CSRF guard, then an invite for a friend
        self.assertEqual(self.req("POST", "/api/admin/invite", {"name": "Sam"}, admin, post_header=False)[0].status, 403)
        link = json.loads(self.req("POST", "/api/admin/invite", {"name": "Sam"}, admin)[1])["link"]
        self.assertTrue(link.startswith("https://pov.example-tailnet.ts.net/join/"))
        sam = self.join(link.rsplit("/", 1)[1])

        # friends can't use admin routes, can't set keys, and are capped
        self.assertEqual(self.req("GET", "/api/admin", cookie=sam)[0].status, 403)
        self.assertEqual(self.req("POST", "/api/admin/invite", {"name": "x"}, sam)[0].status, 403)
        cfg = json.loads(self.req("POST", "/api/config", {"riot_id": "Sam#EUW", "lookback_days": 60,
                                                          "max_matches": 999, "henrik_api_key": "mine"}, sam)[1])
        self.assertEqual((cfg["riot_id"], cfg["lookback_days"], cfg["max_matches"]), ("Sam#EUW", 14, 40))
        self.assertNotIn("henrik_api_key", cfg)

        # per-friend data
        self.req("POST", "/api/link", {"puuid": "p1", "login": "someone"}, sam)
        sam_maps = json.loads(self.req("GET", "/api/results", cookie=sam)[1])["mappings"]
        admin_maps = json.loads(self.req("GET", "/api/results", cookie=admin)[1])["mappings"]
        self.assertIn("p1", sam_maps["links"])
        self.assertNotIn("p1", admin_maps["links"])

        # scans: needs a Riot ID, then queue + cooldown
        self.assertEqual(self.req("POST", "/api/scan", {}, admin)[0].status, 400)
        self.assertTrue(json.loads(self.req("POST", "/api/scan", {}, sam)[1])["started"])
        time.sleep(0.3)
        again = json.loads(self.req("POST", "/api/scan", {}, sam)[1])
        self.assertFalse(again["started"])
        self.assertIn("wait", again["message"])

        # the API keys never reach a browser
        for path in ("/api/state", "/api/results", "/api/admin", "/app.js", "/"):
            body = self.req("GET", path, cookie=admin)[1].decode("utf-8", "replace")
            for secret in SECRETS.values():
                self.assertNotIn(secret, body)

        # removing a friend logs them out everywhere
        sam_uid = next(u["uid"] for u in json.loads(self.req("GET", "/api/admin", cookie=admin)[1])["users"]
                       if u["name"] == "Sam")
        self.req("POST", "/api/admin/revoke", {"uid": sam_uid}, admin)
        self.assertEqual(self.req("GET", "/api/state", cookie=sam)[0].status, 401)

        # logout clears the admin session
        self.req("POST", "/api/logout", {}, admin)
        self.assertEqual(self.req("GET", "/api/state", cookie=admin)[0].status, 401)


if __name__ == "__main__":
    unittest.main()
