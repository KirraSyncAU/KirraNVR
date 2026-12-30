"""Windows agent download is EXE/MSI ONLY (Rasel 30 Dec).

Filename kept from the earlier kit-download tests (snapshot pushes
cannot delete files); contents now assert the opposite: no build-kit
download in UI or endpoints, ready EXE/MSI listed with version, size
and SHA256, admin-only hosted download with hash header + Range,
plain not-hosted message, unknown downloads 404.
"""
import hashlib, json, pathlib, sys, tempfile, threading, unittest
import urllib.request, urllib.error
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import app
ROOT = pathlib.Path(__file__).resolve().parent.parent
EXE_SHA = "8d24045473342fcdc6ebcdc8dd368ff7a347c2ed9a558c15652105ea27d323b9"
MSI_SHA = "98fecf4d28fde3ab30ffe49617472aed33f436ce345e8166aac697c4d3ba1aef"

class ExeMsiMetadataTests(unittest.TestCase):
    def test_only_exe_and_msi_listed_with_hashes(self):
        self.assertEqual([e["kind"] for e in app.AGENT_DOWNLOADS], ["exe", "msi"])
        exe, msi = app.AGENT_DOWNLOADS
        self.assertEqual((exe["filename"], exe["size"], exe["sha256"], exe["version"]),
            ("KirraNVRAgent-Setup-0.3.7.exe", 144779265, EXE_SHA, "0.3.7"))
        self.assertEqual((msi["filename"], msi["size"], msi["sha256"], msi["version"]),
            ("KirraNVRAgent-0.3.7.msi", 155279360, MSI_SHA, "0.3.7"))
        self.assertEqual(exe["download_path"], "/api/agent/download/exe")
        self.assertEqual(msi["download_path"], "/api/agent/download/msi")
        info = app.agent_downloads_info()
        self.assertEqual([f["kind"] for f in info["files"]], ["exe", "msi"])
        self.assertTrue(info["place_in"])

    def test_no_buildkit_download_anywhere_in_app(self):
        src = (ROOT / "app.py").read_text()
        self.assertNotIn("buildkit", src.lower())
        self.assertNotIn("Build-All", app.PAGE)
        self.assertFalse(hasattr(app, "AGENT_BUILDKIT"))
        self.assertFalse(hasattr(app, "agent_buildkit_bytes"))
        for f in ("install.sh", "Dockerfile", "README.md"):
            self.assertNotIn("BuildKit-0.3.7.zip", (ROOT / f).read_text(), f)

    def test_download_card_in_desktop_agents(self):
        for token in ("⬇️ Download Windows agent (EXE / MSI 0.3.7)",
                      "/api/agent/download/exe", "/api/agent/download/msi",
                      "KirraNVRAgent-Setup-0.3.7.exe", "KirraNVRAgent-0.3.7.msi",
                      EXE_SHA, MSI_SHA, "144,779,265", "155,279,360",
                      "Get-FileHash", "Pair new desktop", "Detect cameras",
                      "live preview", "http://127.0.0.1:8771/",
                      "agentDownloadHostNote", "Not hosted on this KirraNVR yet"):
            self.assertIn(token, app.PAGE)
        self.assertLess(app.PAGE.index("srctab-agents"),
                        app.PAGE.index("Download Windows agent"))
        self.assertLess(app.PAGE.index("Download Windows agent"),
                        app.PAGE.index("🔑 Agent connection"))

    def test_installers_keep_downloads_dir(self):
        self.assertIn("/opt/kirranvr/downloads", (ROOT / "install.sh").read_text())
        self.assertIn("/opt/kirranvr/downloads", (ROOT / "Dockerfile").read_text())
        self.assertNotIn("COPY downloads/", (ROOT / "Dockerfile").read_text())

class ExeMsiEndpointTests(unittest.TestCase):
    def setUp(self):
        self.cfg = app.load_config()
        self.orig = (app.load_config, app.save_config, app.agent_download_dirs)
        app.load_config = lambda: self.cfg
        app.save_config = lambda c: None
        self.td = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.td.name)
        app.agent_download_dirs = lambda: [self.dir]
        app.SESSIONS["dl-admin"] = {"username": "rasel", "role": "admin"}
        app.SESSIONS["dl-viewer"] = {"username": "guest", "role": "viewer"}
        self.srv = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.saved = [(e["size"], e["sha256"]) for e in app.AGENT_DOWNLOADS]
        self.body = {}
        for e in app.AGENT_DOWNLOADS:
            body = (e["kind"].upper() + "-installer-bytes-").encode() * 64
            self.body[e["kind"]] = body
            (self.dir / e["filename"]).write_bytes(body)
            e["size"] = len(body); e["sha256"] = hashlib.sha256(body).hexdigest()
        app._AGENT_DL_HASH_CACHE.clear()

    def tearDown(self):
        self.srv.shutdown(); self.td.cleanup()
        app.load_config, app.save_config, app.agent_download_dirs = self.orig
        for e, (size, sha) in zip(app.AGENT_DOWNLOADS, self.saved):
            e["size"], e["sha256"] = size, sha
        app._AGENT_DL_HASH_CACHE.clear()
        app.SESSIONS.pop("dl-admin", None); app.SESSIONS.pop("dl-viewer", None)

    def get(self, path, cookie="dl-admin", headers=None):
        req = urllib.request.Request(self.base + path)
        if cookie: req.add_header("Cookie", f"kirranvr={cookie}")
        for k, v in (headers or {}).items(): req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def test_admin_downloads_exe_and_msi_with_hash(self):
        for kind, name in (("exe", "KirraNVRAgent-Setup-0.3.7.exe"),
                           ("msi", "KirraNVRAgent-0.3.7.msi")):
            code, headers, body = self.get(f"/api/agent/download/{kind}")
            self.assertEqual(code, 200, kind)
            self.assertEqual(body, self.body[kind])
            self.assertIn(name, headers.get("Content-Disposition", ""))
            self.assertEqual(headers.get("X-Checksum-SHA256"),
                             hashlib.sha256(body).hexdigest())
            self.assertEqual(headers.get("Accept-Ranges"), "bytes")
        self.assertTrue(any(a.get("action") == "agent_download"
                            for a in self.cfg.get("audit", [])))

    def test_range_resume(self):
        code, headers, body = self.get("/api/agent/download/exe",
                                       headers={"Range": "bytes=4-9"})
        self.assertEqual(code, 206)
        self.assertEqual(body, self.body["exe"][4:10])
        self.assertEqual(headers.get("Content-Range"),
                         f"bytes 4-9/{len(self.body['exe'])}")

    def test_viewer_and_anonymous_refused(self):
        self.assertEqual(self.get("/api/agent/download/exe", "dl-viewer")[0], 403)
        self.assertEqual(self.get("/api/agent/download/msi", None)[0], 401)

    def test_unknown_and_old_kit_downloads_404(self):
        for path in ("/api/agent/download/zip", "/api/agent/download",
                     "/api/agent/buildkit/download",
                     "/api/agent/download/exe/extra"):
            code, _, body = self.get(path)
            self.assertEqual(code, 404, path)
            self.assertNotIn(b"PK\x03\x04", body)

    def test_not_hosted_plain_message(self):
        (self.dir / "KirraNVRAgent-Setup-0.3.7.exe").unlink()
        code, _, body = self.get("/api/agent/download/exe")
        self.assertEqual(code, 404)
        data = json.loads(body)
        self.assertIn("not hosted on this KirraNVR yet", data["error"])
        self.assertIn(str(self.dir), data["error"])
        self.assertEqual(data["filename"], "KirraNVRAgent-Setup-0.3.7.exe")

    def test_tampered_hosted_file_not_served(self):
        (self.dir / "KirraNVRAgent-0.3.7.msi").write_bytes(b"tampered")
        app._AGENT_DL_HASH_CACHE.clear()
        code, _, body = self.get("/api/agent/download/msi")
        self.assertEqual(code, 500)
        self.assertIn("does not match", json.loads(body)["error"])

if __name__ == "__main__":
    unittest.main()
