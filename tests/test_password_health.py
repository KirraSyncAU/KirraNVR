"""Password health standard (Rasel, 30 Dec 2026) — same pattern as
KirraNAS / KirraBackup & Sync.

Wherever a KirraNVR password is SET/CHANGED — setup wizard create
admin, Settings -> Users create and reset password — a live local
strength meter (bar + Weak/Fair/Strong/Excellent + score, length/mix/
common/username/repeat-sequence issues), Essential Eight tips,
confirm-match and show/hide eye apply. Very weak passwords are
blocked client + server with a plain reason (<8, common incl.
leet/trailing variants, = username, all same character, Weak
overall); Fair is warned but allowed. Checking is local only — never
sent anywhere, never logged/stored in plaintext. Login, token-reveal
(admin/current password) and camera password fields get no meter.
"""
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app

SRC = Path(app.__file__).read_text()


class TestServerRules(unittest.TestCase):
    def err(self, pw, user="alice"):
        return app._password_error(pw, required=True, username=user)

    def test_blocked_very_weak(self):
        self.assertIn("at least 8", self.err("short"))
        self.assertIn("common/weak", self.err("password123"))
        self.assertIn("common/weak", self.err("Password1!"))
        self.assertIn("common/weak", self.err("KirraNVR2026!"))
        self.assertIn("common/weak", self.err("Camera2026!"))
        self.assertIn("common/weak", self.err("Sunshine2024!"))
        self.assertIn("same as the username", self.err("Alice", "alice"))
        self.assertIn("all the same character", self.err("zzzzzzzz"))
        self.assertIn("required", self.err(""))
        self.assertIsNone(app._password_error("", username="alice"))

    def test_blocked_leet_and_trailing_variants(self):
        for pw in ("P@ssw0rd2026!", "W3lcome2026", "p@ssword99",
                   "Kirra2026!", "welcome123!"):
            self.assertIn("common/weak", self.err(pw, "rasel"), pw)

    def test_blocked_weak_overall(self):
        # Not short/common/=username, but Weak score (sequence).
        self.assertEqual(app.password_health("zxcv1234", "bob")["label"],
                         "Weak")
        self.assertIn("too weak", self.err("zxcv1234", "bob"))

    def test_fair_warned_but_allowed(self):
        health = app.password_health("longenough1", "admin")
        self.assertEqual(health["label"], "Fair")
        self.assertIsNone(self.err("longenough1", "admin"))

    def test_strong_and_excellent(self):
        self.assertIn(app.password_health(
            "correct horse battery staple", "rasel")["label"],
            ("Strong", "Excellent"))
        self.assertEqual(app.password_health("Tr7!kQ9#mZ2$xW", "rasel")
                         ["label"], "Excellent")
        self.assertIsNone(self.err("Tr7!kQ9#mZ2$xW", "rasel"))

    def test_issues_cover_mix_username_repeat_sequence(self):
        issues = " ".join(app.password_health("alicealice", "alice")
                          ["issues"])
        self.assertIn("username", issues)
        issues = " ".join(app.password_health("abcd1234!x", "bob")
                          ["issues"])
        self.assertIn("sequences", issues)
        issues = " ".join(app.password_health("aaaBBB111", "bob")
                          ["issues"])
        self.assertIn("repeated", issues)
        issues = " ".join(app.password_health("alllowercase", "bob")
                          ["issues"])
        self.assertIn("Mix character types", issues)


class TestCallersEnforce(unittest.TestCase):
    def setUp(self):
        self.orig_demo = app.DEMO
        app.DEMO = True
        app._DEMO_CFG = {"cameras": [], "users": {}, "sso_users": {},
                         "setup_done": True, "storage_path": "/tmp/nvr",
                         "retention_days": 14, "alerts": {}, "oidc": {},
                         "audit": []}
        self.admin = {"username": "Rasel", "role": "admin"}

    def tearDown(self):
        app.DEMO = self.orig_demo

    def test_setup_wizard_blocks_very_weak_and_mismatch(self):
        cfg = app.load_config()
        for pw in ("short", "password123", "P@ssw0rd2026!", "zzzzzzzz"):
            r = app.create_own_admin(cfg, "rasel", pw, pw)
            self.assertFalse(r["ok"], pw)
            self.assertTrue(r["error"], pw)
        r = app.create_own_admin(cfg, "rasel", "BlueRiverStone9!",
                                 "BlueRiverStone9?")
        self.assertFalse(r["ok"])
        self.assertIn("do not match", r["error"])
        self.assertNotIn("rasel", cfg.get("users") or {})

    def test_setup_wizard_fair_allowed_hash_only(self):
        cfg = app.load_config()
        r = app.create_own_admin(cfg, "rasel", "longenough1",
                                 "longenough1")
        self.assertTrue(r["ok"], r)
        self.assertNotIn("longenough1", str(cfg["users"]))  # hash only
        self.assertEqual(app.own_user_auth(cfg, "RASEL", "longenough1"),
                         "admin")

    def test_users_create_and_reset_block_very_weak(self):
        for pw in ("short", "password123", "op1op1op1"[0:3],
                   "zzzzzzzz", "zxcv1234"):
            r = app.user_action({"action": "create", "username": "op1",
                                 "role": "operator", "password": pw},
                                self.admin)
            self.assertFalse(r["ok"], pw)
        r = app.user_action({"action": "create", "username": "op1",
                             "role": "operator",
                             "password": "BlueRiver9!",
                             "confirm": "BlueRiver9?"}, self.admin)
        self.assertFalse(r["ok"])
        self.assertIn("do not match", r["error"])
        r = app.user_action({"action": "create", "username": "op1",
                             "role": "operator",
                             "password": "BlueRiver9!",
                             "confirm": "BlueRiver9!"}, self.admin)
        self.assertTrue(r["ok"], r)
        self.assertNotIn("BlueRiver9!", str(app.load_config()["users"]))
        # reset: very weak + mismatch blocked, Fair allowed + warned
        r = app.user_action({"action": "reset_password",
                             "username": "op1",
                             "password": "Welcome2026!"}, self.admin)
        self.assertFalse(r["ok"])
        self.assertIn("common/weak", r["error"])
        r = app.user_action({"action": "reset_password",
                             "username": "op1",
                             "password": "longenough1",
                             "confirm": "longenough2"}, self.admin)
        self.assertFalse(r["ok"])
        r = app.user_action({"action": "reset_password",
                             "username": "op1",
                             "password": "longenough1",
                             "confirm": "longenough1"}, self.admin)
        self.assertTrue(r["ok"], r)
        self.assertIn("Fair", r["message"])
        self.assertEqual(
            app.own_user_auth(app.load_config(), "op1", "longenough1"),
            "operator")


class TestMeterUi(unittest.TestCase):
    def test_shared_js_once_in_page_and_setup_not_login(self):
        self.assertEqual(app.PAGE.count("window.kirraPwHealth=function"), 1)
        setup = app.setup_page()
        self.assertEqual(setup.count("window.kirraPwHealth=function"), 1)
        self.assertNotIn("__PWHEALTH_JS__", app.PAGE)
        self.assertNotIn("__PWHEALTH_JS__", setup)
        for page in (app.PAGE, setup):
            for needle in ("Password strength:", "Weak", "Fair", "Strong",
                           "Excellent", "Essential Eight password tips",
                           "14+ characters recommended", "never reuse",
                           "MFA / passkey", "password manager",
                           "Never share", "Passwords match",
                           "do not match yet", "kirraPwHealthError",
                           "addEventListener('input',upd)"):
                self.assertIn(needle, page, needle)
        login = app.login_page()
        self.assertNotIn("kirraPwHealth", login)
        self.assertNotIn("Password strength", login)

    def test_set_change_fields_marked_excluded_fields_not(self):
        # Setup wizard create admin + confirm.
        self.assertIn("id=setupPw name=password", SRC)
        self.assertIn('data-pw-confirm-for=setupPw', SRC)
        # Settings Users create + confirm, username field wired.
        self.assertIn("id=nuPass type=password", SRC)
        self.assertIn("data-pw-username-field=nuName", SRC)
        self.assertIn("id=nuPass2 type=password", SRC)
        self.assertIn("data-pw-confirm-for=nuPass", SRC)
        # Reset password dialog + confirm, username pinned.
        self.assertIn("id=resetPw type=password", SRC)
        self.assertIn("data-pw-confirm-for=resetPw", SRC)
        self.assertIn("pwEl.dataset.pwUsername=u", SRC)
        # Client-side block before create/reset submit.
        self.assertIn("kirraPwHealthError(pw,$('#nuName').value)", SRC)
        self.assertIn("kirraPwHealthError(pw,u)", SRC)
        # Excluded: camera edit password (no new-password/meter),
        # token reveal admin password, login password.
        self.assertIn("id=ePass type=password", SRC)
        self.assertIn("data-camera-password", SRC)
        e_pass = [ln for ln in SRC.splitlines() if "id=ePass" in ln][0]
        self.assertNotIn("data-pw-health", e_pass)
        self.assertNotIn("autocomplete=new-password", e_pass)
        tok = [ln for ln in SRC.splitlines() if "id=tokpw-" in ln][0]
        self.assertNotIn("data-pw-health", tok)
        # Show/hide eye kept on every password field incl. new ones.
        self.assertIn("function pwEyes", SRC)
        self.assertIn("Show/hide password", SRC)

    def test_local_only_no_network_in_meter(self):
        js = app.PASSWORD_HEALTH_JS
        for banned in ("fetch(", "XMLHttpRequest", "sendBeacon",
                       "WebSocket"):
            self.assertNotIn(banned, js)

    @unittest.skipUnless(shutil.which("node"), "node not available")
    def test_js_mirror_matches_python(self):
        cases = [("password123", "rasel"), ("P@ssw0rd2026!", "rasel"),
                 ("longenough1", "admin"),
                 ("correct horse battery staple", "rasel"),
                 ("Tr7!kQ9#mZ2$xW", "rasel"), ("zzzzzzzz", "bob"),
                 ("zxcv1234", "bob"), ("abcd1234!x", "bob"),
                 ("Alice", "alice"), ("KirraNVR2026!", "rasel")]
        stub = ("global.window=global;global.document={head:{appendChild(){}},"
                "documentElement:{},addEventListener(){},createElement:()=>({style:{},setAttribute(){}}),"
                "querySelectorAll:()=>[],readyState:'complete'};"
                "global.MutationObserver=class{observe(){}};\n")
        script = stub + app.PASSWORD_HEALTH_JS + "\nconsole.log(JSON.stringify(" \
            + json.dumps(cases) + ".map(c=>[kirraPwHealth(c[0],c[1]).score," \
            "kirraPwHealth(c[0],c[1]).label,!!kirraPwHealthError(c[0],c[1])])));"
        out = subprocess.run(["node", "-e", script], capture_output=True,
                             text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        for (pw, user), (score, label, blocked) in zip(
                cases, json.loads(out.stdout)):
            health = app.password_health(pw, user)
            self.assertEqual((score, label),
                             (health["score"], health["label"]), pw)
            self.assertEqual(blocked, bool(app._password_error(
                pw, required=True, username=user)), pw)


if __name__ == "__main__":
    unittest.main()
