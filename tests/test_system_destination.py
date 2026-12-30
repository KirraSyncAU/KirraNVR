import os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app

class SystemDestinationTests(unittest.TestCase):
    def setUp(self):
        app.DEMO = False
        self.tmp = tempfile.TemporaryDirectory(); self.base = Path(self.tmp.name)
        self.cfg = {"cameras":[{"id":"c1","name":"Front","record_dir":"Front"}],
                    "storage_path":str(self.base/"old"), "retention_days":14,
                    "alerts":{}, "alerts_log":[], "audit":[], "oidc":{}}
        (self.base/"old"/"Front").mkdir(parents=True)
        (self.base/"old"/"Front"/"2026-12-30_10-00-00.mp4").write_bytes(b"x"*5000)
    def tearDown(self): self.tmp.cleanup()

    def test_mode_detection_labels(self):
        with mock.patch.dict(os.environ, {"KIRRANVR_OIDC_ISSUER":"https://nas:8768"}):
            m = app.deployment_mode(self.cfg)
        self.assertEqual(m["mode"],"kirranas")
        self.assertIn("NAS host / pool / share", m["hdd_label"])
        cfg2 = dict(self.cfg, oidc={"issuer":"https://nas:8768"})
        self.assertEqual(app.deployment_mode(cfg2)["mode"],"kirranas")
        with mock.patch.dict(os.environ, {}, clear=True), \
             mock.patch.object(Path,"exists",lambda p: False):
            m = app.deployment_mode(self.cfg)
        self.assertEqual(m["mode"],"standalone"); self.assertIn("Local disk",m["hdd_label"])
        with mock.patch.dict(os.environ, {"container":"docker"}, clear=True):
            m = app.deployment_mode(self.cfg)
        self.assertEqual(m["mode"],"container")
        self.assertIn("not a physical HDD", m["hdd_label"])

    def test_destination_test_and_switch_preserves(self):
        self.assertFalse(app.destination_test("//192.168.1.5/share")["ok"])
        self.assertIn("mount it first", app.destination_test("//192.168.1.5/share")["error"])
        new = str(self.base/"new")
        t = app.destination_test(new); self.assertTrue(t["ok"]); self.assertGreater(t["free_bytes"],0)
        with mock.patch.object(app,"save_config",lambda cfg: None):
            r = app.destination_switch(self.cfg, new)
        self.assertTrue(r["ok"]); self.assertEqual(self.cfg["storage_path"],new)
        self.assertIn(str(self.base/"old"), self.cfg["previous_storage_paths"])
        # old recording still listed + playable after switch
        recs = app.list_recordings(self.cfg,"c1")
        self.assertEqual([x["file"] for x in recs],["2026-12-30_10-00-00.mp4"])
        self.assertIsNotNone(app.recording_file(self.cfg,"c1","2026-12-30_10-00-00.mp4"))

    def test_system_info_and_history(self):
        info = app.system_info(self.cfg)
        for k in ("version","hostname","uptime_s","history","storage",
                  "warnings","rclone","deployment","destination"):
            self.assertIn(k, info)
        self.assertEqual(info["version"],"0.3.14")
        self.assertTrue(info["history"])

    def test_rclone_status_test_and_fallback(self):
        with mock.patch.object(app.shutil,"which",return_value=None):
            st = app.rclone_status(self.cfg)
            self.assertFalse(st["installed"]); self.assertIn("rclone config",st["install_hint"])
            self.assertFalse(app.rclone_test(self.cfg,"cloud","kirranvr")["ok"])
            self.cfg["rclone"]={"enabled":True,"remote":"cloud","path":"kirranvr","mode":"sync"}
            r = app.rclone_sync_now(self.cfg)
            self.assertFalse(r["ok"]); self.assertIn("local cache",r["message"])
        self.assertFalse(app.rclone_test(self.cfg,"bad remote!","x")["ok"]
                         if app.shutil.which("rclone") else False)

    def test_ui_present(self):
        src = Path(app.__file__).read_text()
        for needle in ("data-tab=system","pane-system","loadSystem","drawGraph",
                       "destTest","destSwitch","rcloneConnect","rcRemote",
                       "/api/system","deployment_mode"):
            self.assertIn(needle, src)

if __name__ == "__main__":
    unittest.main()

class SystemLoadingFixTests(unittest.TestCase):
    def test_loadsystem_timeout_retry_and_instant_basic(self):
        html = app.PAGE
        for needle in ("AbortController","api('/api/system',null,5000)",
                       "System details timed out","↻ Retry","_lastState"):
            self.assertIn(needle, html)
    def test_system_info_fast_no_write_probe(self):
        import time as _t
        cfg = {"cameras":[],"storage_path":"/tmp","retention_days":14,"alerts":{},"alerts_log":[],"audit":[],"oidc":{}}
        t0=_t.time(); info=app.system_info(cfg); dt=_t.time()-t0
        self.assertLess(dt, 5)
        self.assertEqual(info["version"], app.VERSION)
