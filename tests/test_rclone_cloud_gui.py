import json, sys, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app

class FakeRclone:
    """In-memory rclone: config create/update/delete, listremotes,
    config dump, obscure, lsjson. Records every argv."""
    def __init__(self):
        self.remotes = {}   # name -> type
        self.calls = []
        self.shares = ["backup", "media"]
    def run(self, args, capture_output=True, text=True, timeout=25):
        self.calls.append(list(args))
        a = args[1:]  # drop exe
        out = SimpleNamespace(returncode=0, stdout="", stderr="")
        if a == ["listremotes"]:
            out.stdout = "".join(n + ":\n" for n in self.remotes)
        elif a == ["config", "dump"]:
            out.stdout = json.dumps({n: {"type": t, "pass": "OBSCURED-SECRET"}
                                     for n, t in self.remotes.items()})
        elif a[:2] == ["config", "file"]:
            out.stdout = "Config file: /nonexistent/rclone.conf\n"
        elif a and a[0] == "obscure":
            out.stdout = "obscured:" + a[1][::-1] + "\n"
        elif a[:2] in (["config", "create"], ["config", "update"]):
            name = a[2]
            typ = a[3] if a[1] == "create" else self.remotes.get(name, "smb")
            self.remotes[name] = typ
        elif a[:2] == ["config", "delete"]:
            self.remotes.pop(a[2], None)
        elif a and a[0] == "lsjson":
            target = a[1]
            name = target.split(":")[0]
            if name not in self.remotes:
                out.returncode = 1; out.stderr = "didn't find section in config file"
            elif target.rstrip(":").endswith("backup"):
                out.stdout = json.dumps([{"Name": "kirranvr", "IsDir": True}])
            else:
                out.stdout = json.dumps([{"Name": s, "IsDir": True} for s in self.shares])
        elif a and a[0] == "lsd":
            out.stdout = " -1 2026-01-01 00:00:00 -1 backup\n"
        return out

class RcloneCloudGuiTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeRclone()
        self.cfg = {"cameras": [], "storage_path": "/srv/kirranvr",
                    "retention_days": 14, "alerts": {}, "audit": [], "oidc": {}}
        app._RCLONE_CACHE.update(t=0, remotes=[])
        self.patches = [
            mock.patch.object(app.shutil, "which", return_value="/usr/bin/rclone"),
            mock.patch.object(app.subprocess, "run", side_effect=self.fake.run),
            mock.patch.object(app, "save_config", lambda cfg: None),
        ]
        for p in self.patches: p.start()
    def tearDown(self):
        for p in self.patches: p.stop()
        app._RCLONE_CACHE.update(t=0, remotes=[])

    def test_ui_exact_backup_layout(self):
        html = app.PAGE
        for needle in ("cloudWrap", "cloudLeft", "connectedRemotesLeft",
                       "Connected remotes", "Cloud remotes", "↻ Refresh remotes",
                       "remotename", "remotetype", "remotefields",
                       "1️⃣ 🔌 Test connection", "2️⃣ ＋ Add remote",
                       "smb — Windows/NAS share", "drive — Google Drive",
                       "REMOTE_FIELDS", "remoteTreeHtml", "treeActs",
                       "🔌 Test", "📁 Browse", "⚙ Configure", "✏ Edit", "🗑 Delete",
                       "configureRemoteDest", "browseRemote", "editRemote",
                       "deleteRemote", "testRemoteForm", "addRemote",
                       "KirraBackup &amp; Sync"):
            self.assertIn(needle, html, needle)
        self.assertEqual(app.VERSION, "0.3.15")

    def test_test_before_save_uses_temp_remote_and_obscures(self):
        r = app.rclone_remote_test_form(self.cfg, {
            "name": "ip3", "type": "smb",
            "details": {"host": "192.0.2.3", "user": "rasel", "pass": "hunter2secret"}})
        self.assertTrue(r["ok"], r)
        self.assertEqual([s["path"] for s in r["shares"]], ["ip3:backup", "ip3:media"])
        self.assertNotIn("ip3", self.fake.remotes)          # test only, not saved
        self.assertEqual(self.fake.remotes, {})             # temp deleted
        create = [c for c in self.fake.calls if c[1:3] == ["config", "create"]][0]
        self.assertNotIn("hunter2secret", create)           # obscured before argv
        self.assertNotIn("hunter2secret", json.dumps(r))    # never echoed

    def test_add_edit_browse_configure_delete(self):
        r = app.rclone_remote_add(self.cfg, {
            "name": "ip3", "type": "smb",
            "details": {"host": "192.0.2.3", "user": "rasel", "pass": "hunter2secret"}})
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.fake.remotes, {"ip3": "smb"})
        # left-panel remembered shares, no secrets anywhere in cfg/status
        self.assertEqual([x["path"] for x in self.cfg["remote_shares"]],
                         ["ip3:backup", "ip3:media"])
        st = app.rclone_status(self.cfg)
        self.assertEqual(st["remotes"][0]["name"], "ip3")
        self.assertEqual(st["remotes"][0]["type"], "smb")
        self.assertNotIn("hunter2secret", json.dumps(self.cfg))
        self.assertNotIn("OBSCURED-SECRET", json.dumps(st))
        # browse share -> subfolder, parent back to root
        b = app.rclone_remote_browse(self.cfg, "ip3:backup")
        self.assertTrue(b["ok"], b)
        self.assertEqual(b["entries"][0]["path"], "ip3:backup/kirranvr")
        self.assertEqual(b["parent"], "ip3:")
        self.assertFalse(app.rclone_remote_browse(self.cfg, "nope:x")["ok"])
        # configure destination (sync): binding saved, local cache fallback
        with mock.patch.object(app, "rclone_sync_now",
                               return_value={"ok": True, "message": "syncing"}):
            u = app.rclone_use_destination(self.cfg, {
                "remote": "ip3", "path": "backup/kirranvr", "mode": "sync"})
        self.assertTrue(u["ok"], u)
        self.assertEqual(self.cfg["rclone"]["remote"], "ip3")
        self.assertEqual(self.cfg["rclone"]["path"], "backup/kirranvr")
        # edit = add same name with new details -> config update
        r2 = app.rclone_remote_add(self.cfg, {
            "name": "ip3", "type": "smb",
            "details": {"host": "192.0.2.4", "user": "rasel", "pass": "newsecret99"}})
        self.assertTrue(r2["ok"], r2)
        self.assertTrue(any(c[1:3] == ["config", "update"] for c in self.fake.calls))
        self.assertNotIn("newsecret99", json.dumps(self.cfg))
        # delete: remote + remembered shares gone, selected destination off
        d = app.rclone_remote_delete(self.cfg, "ip3")
        self.assertTrue(d["ok"], d)
        self.assertEqual(self.fake.remotes, {})
        self.assertEqual(self.cfg["remote_shares"], [])
        self.assertFalse(self.cfg["rclone"]["enabled"])

    def test_required_fields_and_oauth_guidance(self):
        r = app.rclone_remote_test_form(self.cfg, {
            "name": "x", "type": "s3", "details": {"access_key_id": "AK"}})
        self.assertFalse(r["ok"]); self.assertIn("Secret access key", r["message"])
        r = app.rclone_remote_add(self.cfg, {"name": "gdrive", "type": "drive",
                                             "details": {}})
        self.assertFalse(r["ok"]); self.assertIn("rclone config create gdrive drive",
                                                 r["message"])
        r = app.rclone_remote_add(self.cfg, {"name": "", "type": "smb", "details": {}})
        self.assertFalse(r["ok"])

    def test_actions_wired(self):
        src = Path(app.__file__).read_text()
        for act in ("rclone_remotes", "rclone_remote_test_form", "rclone_remote_add",
                    "rclone_remote_delete", "rclone_remote_browse",
                    "rclone_use_destination"):
            self.assertIn(act, src, act)

    def test_password_field_full_width_eye_inside(self):
        src = Path(app.__file__).read_text()
        self.assertIn("#remotefields>span{display:flex!important;width:calc(100% - 8px)", src)
        self.assertIn("#remotefields>span input{flex:1;width:auto!important", src)

if __name__ == "__main__":
    unittest.main()
