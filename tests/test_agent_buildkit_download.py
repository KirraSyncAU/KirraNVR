import base64, hashlib, pathlib, sys, threading, unittest, urllib.request, urllib.error
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import app
ROOT = pathlib.Path(__file__).resolve().parent.parent
SHA = "ece52d5e67e0ebd98c6ef1c57e1edfab2461e1164470bb849142a257e1afe148"

class BuildKitBundleTests(unittest.TestCase):
    def test_bundled_zip_matches_published_hash_and_size(self):
        # Repo stores the kit base64 (GitHub push path is UTF-8 only);
        # a real .zip may also sit beside it on deployed installs.
        f = ROOT / "downloads" / "KirraNVRAgent-BuildKit-0.3.7.zip.b64"
        self.assertTrue(f.is_file(), "BuildKit must be bundled in downloads/")
        body = base64.b64decode(f.read_bytes())
        self.assertEqual(app.agent_buildkit_bytes(), body)
        self.assertEqual(len(body), 63692)
        self.assertEqual(hashlib.sha256(body).hexdigest(), SHA)
        self.assertEqual(app.AGENT_BUILDKIT["sha256"], SHA)
        self.assertEqual(app.AGENT_BUILDKIT["size"], 63692)
        self.assertEqual(app.AGENT_BUILDKIT["version"], "0.3.7")
        self.assertIn(SHA, (ROOT / "downloads" /
            "KirraNVRAgent-BuildKit-0.3.7.zip.sha256.txt").read_text())
        info = app.agent_buildkit_info()
        self.assertTrue(info["bundled"])
        self.assertEqual(info["download_path"], "/api/agent/buildkit/download")

    def test_download_card_in_desktop_agents(self):
        for token in ("⬇️ Download Windows agent (BuildKit 0.3.7)",
                      "/api/agent/buildkit/download",
                      "KirraNVRAgent-BuildKit-0.3.7.zip", SHA, "63,692",
                      "BuildKit zip, not a ready-made",
                      "Build-All.cmd", "Setup EXE and MSI",
                      "Get-FileHash", "Pair new desktop",
                      "Detect cameras", "live preview",
                      "http://127.0.0.1:8771/"):
            self.assertIn(token, app.PAGE)
        # card sits inside the Desktop Agents section, before token panel
        self.assertLess(app.PAGE.index("srctab-agents"),
                        app.PAGE.index("Download Windows agent"))
        self.assertLess(app.PAGE.index("Download Windows agent"),
                        app.PAGE.index("🔑 Agent connection"))

    def test_installers_carry_downloads(self):
        self.assertIn("downloads", (ROOT / "install.sh").read_text())
        self.assertIn("COPY downloads/", (ROOT / "Dockerfile").read_text())

class BuildKitEndpointTests(unittest.TestCase):
    def setUp(self):
        self.cfg = app.load_config()
        self.orig = (app.load_config, app.save_config)
        app.load_config = lambda: self.cfg
        app.save_config = lambda c: None
        app.SESSIONS["bk-admin"] = {"username": "rasel", "role": "admin"}
        app.SESSIONS["bk-viewer"] = {"username": "guest", "role": "viewer"}
        self.srv = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown()
        app.load_config, app.save_config = self.orig
        app.SESSIONS.pop("bk-admin", None); app.SESSIONS.pop("bk-viewer", None)

    def get(self, cookie=None):
        req = urllib.request.Request(self.base + "/api/agent/buildkit/download")
        if cookie: req.add_header("Cookie", f"kirranvr={cookie}")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def test_admin_downloads_exact_zip(self):
        code, headers, body = self.get("bk-admin")
        self.assertEqual(code, 200)
        self.assertEqual(len(body), 63692)
        self.assertEqual(hashlib.sha256(body).hexdigest(), SHA)
        self.assertIn("KirraNVRAgent-BuildKit-0.3.7.zip",
                      headers.get("Content-Disposition", ""))
        self.assertEqual(headers.get("X-Checksum-SHA256"), SHA)
        self.assertTrue(any(a.get("action") == "agent_buildkit_download"
                            for a in self.cfg.get("audit", [])))

    def test_viewer_and_anonymous_refused(self):
        self.assertEqual(self.get("bk-viewer")[0], 403)
        self.assertEqual(self.get()[0], 401)

if __name__ == "__main__":
    unittest.main()
