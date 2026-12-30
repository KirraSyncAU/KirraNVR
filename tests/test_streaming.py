import os, pathlib, sys, tempfile, unittest
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "agent"))
os.environ.setdefault("KIRRANVR_DEMO", "1")
import app, kirranvr_agent as agent

class StreamingTests(unittest.TestCase):
    def test_profiles(self):
        p = agent.STREAM_PROFILES
        self.assertEqual((p["low"]["width"], p["low"]["height"], p["low"]["fps"], p["low"]["quality"]), (640,360,15,55))
        self.assertEqual((p["balanced"]["width"], p["balanced"]["quality"]), (854,65))
        self.assertEqual((p["high"]["width"], p["high"]["quality"]), (1280,75))
        self.assertEqual(agent.stream_profile({})[0], "balanced")
        self.assertEqual(agent.stream_profile({"stream_profile":"bogus"})[0], "balanced")
    def test_resize_before_encode_cmd(self):
        cmd = agent.ffmpeg_capture_cmd({"kind":"dshow","name":"Cam"}, 15, agent.STREAM_PROFILES["low"])
        joined = " ".join(cmd)
        self.assertIn("scale='min(640,iw)'", joined); self.assertIn("fps=15", joined)
    def test_auto_degrade(self):
        self.assertEqual(agent.degrade_profile("balanced", 0.2, 1/15), "low")
        self.assertEqual(agent.degrade_profile("balanced", 0.01, 1/15), "balanced")
        self.assertEqual(agent.degrade_profile("low", 1.0, 1/15), "low")
    def test_keepalive_and_latest_only_source(self):
        src = (ROOT/"agent/kirranvr_agent.py").read_text()
        self.assertIn("keep-alive", src); self.assertIn("mailbox", src)
        self.assertIn("stale: skip", src)
    def test_ui_profiles(self):
        with tempfile.TemporaryDirectory() as td:
            ui = agent.AgentWebUI(str(pathlib.Path(td)/"cfg.json"))
            page = ui.render("csrf")
            self.assertIn("Streaming profile", page)
            self.assertIn("Recording profile (separate", page)
            self.assertIn("Balanced", page)
    def test_server_stats_and_mjpeg(self):
        self.assertIn("X-Accel-Buffering", (ROOT/"app.py").read_text())
        self.assertIn("stream_stats", app.PAGE)
        jpeg = pathlib.Path("/tmp/t.jpg")
        if jpeg.exists():
            w,h = app._jpeg_size(jpeg.read_bytes())
            self.assertEqual((w,h),(320,240))
    def test_version(self):
        self.assertEqual(app.VERSION, "0.3.12")
        self.assertEqual(agent.AGENT_VERSION, "0.3.7")
if __name__ == "__main__":
    unittest.main()
