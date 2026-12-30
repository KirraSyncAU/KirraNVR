"""User source labelling standard (Rasel 30 Dec 2026): every KirraNVR
user row is labelled KirraNAS SSO / App-only / Host-PAM, filterable by
source; SSO and Host-PAM users are not editable locally (denied edits
are audited), app-only users are."""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app


class UserSourceTests(unittest.TestCase):
    def setUp(self):
        app.DEMO = True
        app._DEMO_CFG = {"cameras": [], "users": {}, "sso_users": {},
                         "pam_users": {}, "setup_done": True,
                         "storage_path": "/tmp/nvr", "retention_days": 14,
                         "alerts": {}, "oidc": {}, "audit": []}
        self.admin = {"username": "Rasel", "role": "admin"}

    def _seed(self):
        app.user_action({"action": "create", "username": "family",
                         "role": "viewer", "password": "BlueRiver9!"},
                        self.admin)
        cfg = app.load_config()
        app.record_sso_user(cfg, "Azmery", "viewer", ["users"])
        app.record_pam_user(cfg, "hostadmin")
        app.save_config(cfg)

    def test_labels_badges_and_editable_flags(self):
        self._seed()
        users = {u["username"]: u for u in app.public_users(app.load_config())}
        self.assertEqual(users["family"]["source"], "app-only")
        self.assertEqual(users["family"]["source_label"], "App-only")
        self.assertTrue(users["family"]["editable"])
        self.assertEqual(users["azmery"]["source"], "kirranas-sso")
        self.assertEqual(users["azmery"]["source_label"], "KirraNAS SSO")
        self.assertEqual(users["azmery"]["managed_by"], "KirraNAS")
        self.assertFalse(users["azmery"]["editable"])
        self.assertIn("Managed in KirraNAS", users["azmery"]["source_note"])
        self.assertEqual(users["hostadmin"]["source"], "host-pam")
        self.assertEqual(users["hostadmin"]["source_label"], "Host-PAM")
        self.assertFalse(users["hostadmin"]["editable"])

    def test_same_username_shown_per_source_and_filter_counts(self):
        self._seed()
        cfg = app.load_config()
        app.record_sso_user(cfg, "family", "admin", ["admin"])
        app.save_config(cfg)
        rows = [u for u in app.public_users(app.load_config())
                if u["username"] == "family"]
        self.assertEqual({u["source"] for u in rows},
                         {"app-only", "kirranas-sso"})
        r = app.user_action({"action": "list", "source": "kirranas-sso"},
                            self.admin)
        self.assertTrue(r["ok"])
        self.assertTrue(all(u["source"] == "kirranas-sso"
                            for u in r["users"]))
        self.assertEqual(r["source_counts"],
                         {"kirranas-sso": 2, "app-only": 1, "host-pam": 1})
        self.assertEqual(r["sources"]["app-only"]["label"], "App-only")

    def test_sso_and_pam_edits_denied_and_audited(self):
        self._seed()
        for name, src in (("azmery", "kirranas-sso"),
                          ("hostadmin", "host-pam")):
            for act in ("update", "delete", "reset_password"):
                r = app.user_action({"action": act, "username": name,
                                     "role": "admin",
                                     "password": "BlueRiver9!"}, self.admin)
                self.assertFalse(r["ok"], (name, act))
        audit = app.load_config().get("audit") or []
        denied = [a for a in audit
                  if a["action"] == "user_edit_denied_source"]
        self.assertEqual({a["source"] for a in denied},
                         {"kirranas-sso", "host-pam"})
        # app-only user stays editable, audit carries its source
        r = app.user_action({"action": "update", "username": "family",
                             "role": "operator"}, self.admin)
        self.assertTrue(r["ok"], r)
        upd = [a for a in app.load_config()["audit"]
               if a["action"] == "user_update"][-1]
        self.assertEqual(upd["source"], "app-only")

    def test_ui_badges_and_filter_present(self):
        for tok in ("userSourceFilter", "KirraNAS SSO", "App-only",
                    "Host-PAM", "src-sso", "sourceBadge",
                    "userSourceCounts"):
            self.assertIn(tok, app.PAGE)


if __name__ == "__main__":
    unittest.main()
