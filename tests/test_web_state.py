"""Guard test for POST /api/state/import (the redeploy restore path).

    .venv/bin/python -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def setUpModule():
    global TMP
    TMP = tempfile.TemporaryDirectory()
    os.environ.update({
        "DATA_DIR": TMP.name,
        "STATE_IMPORT_TOKEN": "test-token",
        "ADMIN_PASSWORD_HASH": "x",
        "SEED_DEFAULTS": "0",
        "TELEGRAM_BOT_TOKEN": "",
        "TELEGRAM_CHAT_ID": "",
    })


def tearDownModule():
    TMP.cleanup()


class StateImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import config, db, web
        # test_core imports config first, so DATA_DIR/DB_PATH were resolved from /app/data
        config.DATA_DIR = Path(TMP.name)
        config.DB_PATH = Path(TMP.name) / "alert.db"
        config.STATE_IMPORT_TOKEN = "test-token"
        db.connect()
        cls.client = web.app.test_client()
        cls.web = web

    def test_rejects_without_token(self):
        self.assertEqual(self.client.post("/api/state/import", json={"keywords": []}).status_code, 403)

    def test_rejects_wrong_token(self):
        r = self.client.post("/api/state/import", json={"keywords": []},
                             headers={"X-State-Token": "nope"})
        self.assertEqual(r.status_code, 403)

    def test_imports_snapshot(self):
        payload = {"keywords": [{"keyword": "샤넬", "exclude": "케이스", "regions": "",
                                 "price_min": 100000, "price_max": None, "active": 1}],
                   "seen": [],
                   "alerts": [{"article_id": "/kr/buy-sell/x/", "keyword": "샤넬",
                               "title": "샤넬 클래식", "price": 1200000, "region": "역삼동",
                               "article_created_at": "2026-11-29T00:00:00+00:00",
                               "sent_at": "2026-11-29T00:02:00+00:00", "status": "sent",
                               "lag_seconds": 120.0}],
                   "kv": {}}
        r = self.client.post("/api/state/import", json=payload,
                             headers={"X-State-Token": "test-token"})
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.get_json()["keywords"], 1)
        self.assertEqual(r.get_json()["alerts"], 1)
        # Replaying the same snapshot must not duplicate the alert row.
        r2 = self.client.post("/api/state/import", json=payload,
                              headers={"X-State-Token": "test-token"})
        self.assertEqual(r2.get_json()["alerts"], 0)
        from app import db
        rows = db.list_keywords()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["keyword"], "샤넬")
        self.assertEqual(rows[0]["price_min"], 100000)

    def test_disabled_when_no_token(self):
        self.web.config.STATE_IMPORT_TOKEN = ""
        try:
            r = self.client.post("/api/state/import", json={"keywords": []})
            self.assertEqual(r.status_code, 404)
        finally:
            self.web.config.STATE_IMPORT_TOKEN = "test-token"

    def test_state_import_keeps_admin_password_hash(self):
        """The customer's password must survive a redeploy: export carries kv, import restores it."""
        from app import db, state
        from werkzeug.security import check_password_hash, generate_password_hash
        h = generate_password_hash("phone-easy-1", method="pbkdf2:sha256:260000")
        db.kv_set("admin_password_hash", h)
        snapshot = state.export_state()
        self.assertEqual((snapshot.get("kv") or {}).get("admin_password_hash"), h)
        db.kv_del("admin_password_hash")
        state.import_state(snapshot)
        restored = db.kv_get("admin_password_hash")
        self.assertEqual(restored, h)
        self.assertTrue(check_password_hash(restored, "phone-easy-1"))

    def test_lockout_after_failures_and_clear_on_success(self):
        from app import db, web
        from werkzeug.security import generate_password_hash
        h = generate_password_hash("right-one-9", method="pbkdf2:sha256:260000")
        db.kv_set("admin_password_hash", h)
        db.clear_login_failures()
        ip = "203.0.113.9"
        for _ in range(web._LOCKOUT_MAX_FAILURES):
            db.note_login_failure(ip)
        r = self.client.post("/login", data={"username": "admin", "password": "wrong"},
                             headers={"X-Client-IP": ip})
        self.assertIn("너무 많습니다", r.get_data(as_text=True))
        # Right password is refused while the address is locked, so ops must clear it.
        r = self.client.post("/login", data={"username": "admin", "password": "right-one-9"},
                             headers={"X-Client-IP": ip})
        self.assertIn("너무 많습니다", r.get_data(as_text=True))
        self.assertEqual(db.clear_login_failures(ip), web._LOCKOUT_MAX_FAILURES)
        r = self.client.post("/login", data={"username": "admin", "password": "right-one-9"},
                             headers={"X-Client-IP": ip})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(db.login_failures(ip), 0)

    def test_login_is_case_sensitive_and_uses_kv_over_env(self):
        from app import db
        from werkzeug.security import generate_password_hash
        h = generate_password_hash("kv-wins-3", method="pbkdf2:sha256:260000")
        db.kv_set("admin_password_hash", h)
        db.clear_login_failures()
        r = self.client.post("/login", data={"username": "Admin", "password": "kv-wins-3"},
                             headers={"X-Client-IP": "198.51.100.4"})
        self.assertEqual(r.status_code, 200)  # exact lowercase `admin` only
        r = self.client.post("/login", data={"username": "admin", "password": "kv-wins-3"},
                             headers={"X-Client-IP": "198.51.100.4"})
        self.assertEqual(r.status_code, 302)


if __name__ == "__main__":
    unittest.main()
