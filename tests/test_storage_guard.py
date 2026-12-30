import os, sys, tempfile, time, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app

GB = 1024**3

class StorageGuardTests(unittest.TestCase):
    def setUp(self):
        app.DEMO=False
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.now = time.time()
        self.cfg = {"cameras":[{"id":"c1","name":"Front","record_dir":"Front"}],
                    "storage_path":str(self.base), "retention_days":14,
                    "alerts":{}, "alerts_log":[], "audit":[]}
    def tearDown(self): self.tmp.cleanup()
    def seg(self, name, size, age_s, folder="Front"):
        d = self.base/folder; d.mkdir(parents=True, exist_ok=True)
        f = d/name; f.write_bytes(b"x"*size)
        t = self.now-age_s; os.utime(f,(t,t)); return f

    def test_defaults(self):
        g = app.storage_guard_cfg({})
        self.assertTrue(g["enabled"]); self.assertEqual(g["min_free_gb"],5.0)
        self.assertEqual(g["max_recordings_gb"],0.0)

    def test_min_free_deletes_oldest_first_never_current(self):
        old = self.seg("2026-12-29_10-00-00.mp4", 3000, 90000)
        mid = self.seg("2026-12-30_10-00-00.mp4", 3000, 80000)
        cur = self.seg("2026-12-30_16-00-00.mp4", 3000, 10)  # being written
        self.cfg["storage_guard"]={"enabled":True,"min_free_gb":1,"max_recordings_gb":0}
        # free is 1GB-4000: deleting oldest (3000) not enough, mid too
        r = app.apply_storage_guard(self.cfg, now=self.now,
                                    free_bytes=GB-4000, persist=False)
        self.assertEqual(r["deleted"],2)
        self.assertFalse(old.exists()); self.assertFalse(mid.exists())
        self.assertTrue(cur.exists(), "current segment must never be deleted")
        self.assertEqual(self.cfg["alerts_log"][-1]["kind"],"storage")
        self.assertTrue(any(a["action"]=="storage_guard_cleanup"
                            for a in self.cfg["audit"]))

    def test_max_recordings_cap(self):
        a = self.seg("a.mp4", 4000, 90000); b = self.seg("b.mp4", 4000, 80000)
        cur = self.seg("c.mp4", 4000, 10)
        self.cfg["storage_guard"]={"enabled":True,"min_free_gb":0,
                                   "max_recordings_gb":9000/GB}
        r = app.apply_storage_guard(self.cfg, now=self.now,
                                    free_bytes=10*GB, persist=False)
        self.assertEqual(r["deleted"],1)  # 12000 -> 8000 <= 9000
        self.assertFalse(a.exists()); self.assertTrue(b.exists())
        self.assertTrue(cur.exists())

    def test_within_limits_and_disabled_delete_nothing(self):
        a = self.seg("a.mp4", 4000, 90000)
        self.cfg["storage_guard"]={"enabled":True,"min_free_gb":1,"max_recordings_gb":0}
        r = app.apply_storage_guard(self.cfg, now=self.now, free_bytes=2*GB, persist=False)
        self.assertEqual(r["deleted"],0); self.assertTrue(a.exists())
        self.cfg["storage_guard"]["enabled"]=False
        r = app.apply_storage_guard(self.cfg, now=self.now, free_bytes=0, persist=False)
        self.assertEqual((r["deleted"],r["state"]),(0,"off")); self.assertTrue(a.exists())

    def test_critical_when_only_current_segment(self):
        cur = self.seg("c.mp4", 4000, 5)
        self.cfg["storage_guard"]={"enabled":True,"min_free_gb":1,"max_recordings_gb":0}
        r = app.apply_storage_guard(self.cfg, now=self.now, free_bytes=0, persist=False)
        self.assertEqual(r["state"],"critical"); self.assertTrue(cur.exists())
        self.assertIn("current recording protected", r["message"])
        # throttled: second run within the hour adds no new alert
        n=len(self.cfg["alerts_log"])
        app.apply_storage_guard(self.cfg, now=self.now+60, free_bytes=0, persist=False)
        self.assertEqual(len(self.cfg["alerts_log"]),n)

    def test_summaries_never_deleted_and_status(self):
        exp = self.seg("summary.mp4", 4000, 90000, folder=".summaries/c1")
        old = self.seg("a.mp4", 4000, 90000)
        self.cfg["storage_guard"]={"enabled":True,"min_free_gb":1,"max_recordings_gb":0}
        st = app.storage_status(self.cfg, now=self.now)
        self.assertEqual(st["segments"],1); self.assertEqual(st["recordings_bytes"],4000)
        self.assertIn(st["state"],("ok","warning","critical"))
        app.apply_storage_guard(self.cfg, now=self.now, free_bytes=0, persist=False)
        self.assertTrue(exp.exists()); self.assertFalse(old.exists())

    def test_hdd_banner_levels_and_estimates(self):
        self.seg("a.mp4", 4000, 5*86400)
        self.cfg["storage_guard"]={"enabled":True,"min_free_gb":5,
                                   "warn_free_gb":15,"max_recordings_gb":0}
        st=app.storage_status(self.cfg, now=self.now)
        self.assertIn(st["level"],("green","yellow","red"))
        self.assertEqual(st["retention_days"],14)
        self.assertGreater(st["daily_recordings_bytes"],0)
        self.assertIsNotNone(st["est_days_left"])
        # tiny warn threshold + huge min-free => red (over min free)
        self.cfg["storage_guard"]["min_free_gb"]=10**6
        self.assertEqual(app.storage_status(self.cfg,now=self.now)["level"],"red")
        src=Path(app.__file__).read_text()
        for needle in ("hddBanner","renderHddBanner","dismissHddBanner",
                       "warn_free_gb","warnFreeGb","Est.","days</b> left"):
            self.assertIn(needle,src)
        # yellow dismissible, red has no dismiss button in the renderer
        self.assertIn("lvl==='yellow'?'<button class=ghost onclick=\"dismissHddBanner()\">Dismiss</button>'",src)

    def test_settings_action_and_ui_present(self):
        src = Path(app.__file__).read_text()
        for needle in ("storage_guard_enabled","min_free_gb","max_recordings_gb",
                       "storage_cleanup","renderStorage","Storage loop guard",
                       "apply_storage_guard(cfg)"):
            self.assertIn(needle, src)

if __name__ == "__main__":
    unittest.main()
