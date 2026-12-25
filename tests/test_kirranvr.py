import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app

class ProfileTests(unittest.TestCase):
    def test_brand_match(self):
        self.assertEqual(app.profile_for("Hikvision DS-2CD")["brand"], "Hikvision")
        self.assertEqual(app.profile_for("tapo c210")["brand"], "TP-Link Tapo / VIGI")
        self.assertIsNone(app.profile_for("unknown thing"))
    def test_rtsp_templates(self):
        p = app.profile_for("dahua")
        self.assertIn("channel=1&subtype=0", app.rtsp_url(p["main"], "10.0.0.5"))
        url = app.rtsp_url(p["main"], "10.0.0.5", "admin", "p@ss word")
        self.assertIn("admin:p%40ss%20word@", url)
        self.assertNotIn("p@ss", app.mask_url(url))
    def test_reolink_channel_padding(self):
        p = app.profile_for("reolink")
        self.assertIn("h264Preview_01_main", app.rtsp_url(p["main"], "10.0.0.6"))

class SuggestTests(unittest.TestCase):
    def test_onvif_hikvision_top(self):
        s = app.suggest(app.DEMO_DEVICES[0])
        self.assertEqual(s[0]["brand"], "Hikvision")
        self.assertGreaterEqual(s[0]["confidence"], 90)
        self.assertIn("Streaming/Channels/101", s[0]["main_rtsp"])
    def test_dahua_port_hint(self):
        s = app.suggest({"ip":"10.0.0.9","ports":[554,37777]})
        self.assertEqual(s[0]["brand"], "Dahua / Amcrest")
    def test_generic_rtsp(self):
        s = app.suggest({"ip":"10.0.0.9","ports":[554]})
        self.assertTrue(s and s[0]["main_rtsp"].startswith("rtsp://10.0.0.9"))
    def test_no_ports_no_suggestion(self):
        self.assertEqual(app.suggest({"ip":"10.0.0.9","ports":[22]}), [])

class DiscoveryParseTests(unittest.TestCase):
    XML = """<Envelope><Body><ProbeMatches><ProbeMatch>
      <XAddrs>http://192.168.1.50/onvif/device_service</XAddrs>
      <Scopes>onvif://www.onvif.org/name/Front_Door onvif://www.onvif.org/hardware/Hikvision_DS</Scopes>
      </ProbeMatch></ProbeMatches></Body></Envelope>"""
    def test_parse(self):
        d = app.parse_ws_discovery(self.XML, "192.168.1.50")
        self.assertEqual(d["ip"], "192.168.1.50")
        self.assertEqual(d["name"], "Front Door")
        self.assertEqual(app.suggest(d)[0]["brand"], "Hikvision")
    def test_parse_garbage(self):
        self.assertIsNone(app.parse_ws_discovery("<html>hi</html>"))

class CameraTests(unittest.TestCase):
    def setUp(self):
        app.DEMO = True; app._DEMO_CFG = {"cameras":[],"storage_path":"/tmp/nvr",
            "retention_days":14,"alerts":{},"oidc":{}}
    def test_add_and_mask(self):
        r = app.camera_action({"action":"add","name":"Door","brand":"Hikvision",
            "main_rtsp":"rtsp://10.0.0.5:554/Streaming/Channels/101",
            "username":"admin","password":"secret"})
        self.assertTrue(r["ok"]); self.assertNotIn("password", r["camera"])
        dup = app.camera_action({"action":"add","name":"Door2",
            "main_rtsp":"rtsp://10.0.0.5:554/Streaming/Channels/101"})
        self.assertFalse(dup["ok"])
    def test_validate_rejects_http(self):
        cam, err = app.validate_camera({"name":"x","main_rtsp":"http://cam/"})
        self.assertIsNone(cam); self.assertIn("rtsp", err)
    def test_schedule(self):
        cam,_ = app.validate_camera({"name":"x","main_rtsp":"rtsp://h/s",
            "record_mode":"schedule","schedule_hours":[8,9,10]})
        import time as _t
        self.assertTrue(app.should_record(cam, _t.struct_time((2026,1,1,9,0,0,0,1,0))))
        self.assertFalse(app.should_record(cam, _t.struct_time((2026,1,1,22,0,0,0,1,0))))
        cam["record_mode"]="off"; self.assertFalse(app.should_record(cam))
    def test_demo_discover(self):
        r = app.discover()
        self.assertEqual(len(r["devices"]), 3)
        self.assertTrue(all(d["suggestions"] for d in r["devices"]))

class OidcTests(unittest.TestCase):
    def test_exchange(self):
        import json as _j
        calls=[]
        class R:
            def __init__(s,b): s.b=b
            def read(s): return s.b
            def __enter__(s): return s
            def __exit__(s,*a): pass
        orig=app.urllib.request.urlopen
        def fake(req,timeout=0,context=None):
            calls.append(req.full_url)
            if req.full_url.endswith("/oidc/token"): return R(_j.dumps({"access_token":"t"}).encode())
            return R(_j.dumps({"preferred_username":"rasel","groups":["admin"]}).encode())
        app.urllib.request.urlopen=fake
        try:
            info=app.oidc_exchange({"issuer":"https://nas:8768","client_id":"kirranas-kirranvr","client_secret":"x"},"code","http://nas:8770/oidc/callback")
        finally: app.urllib.request.urlopen=orig
        self.assertEqual(info["preferred_username"],"rasel"); self.assertEqual(len(calls),2)

if __name__ == "__main__":
    unittest.main()

class UxTests(unittest.TestCase):
    def setUp(self):
        app.DEMO=True; app._DEMO_CFG={"cameras":[],"storage_path":"/tmp/nvr","retention_days":14,"alerts":{},"oidc":{}}
    def test_layout_and_ptz(self):
        app.camera_action({"action":"add","name":"A","main_rtsp":"rtsp://h/1"})
        app.camera_action({"action":"add","name":"B","main_rtsp":"rtsp://h/2"})
        ids=[c["id"] for c in app.load_config()["cameras"]]
        r=app.save_layout(list(reversed(ids)),3)
        self.assertTrue(r["ok"]); self.assertEqual(r["layout"]["cols"],3)
        self.assertEqual([c["name"] for c in app.load_config()["cameras"]],["B","A"])
        self.assertTrue(app.ptz_action(ids[0],"up")["placeholder"])
        self.assertFalse(app.ptz_action(ids[0],"spin")["ok"])
    def test_alerts_timeline_page(self):
        self.assertTrue(app.alerts_list())
        m=app.timeline_markers([{"camera":"Door","file":"2026-12-24_18-30-00.mp4"}])
        self.assertEqual(m[0]["hour"],18.5)
        for token in ("wizSteps","brandSearch","timeline","alertsList","ptzHtml","draggable"):
            self.assertIn(token, app.PAGE)
    def test_no_browser_popups_in_app_dialogs(self):
        # Rasel 25 Dec 2026: "Saved." must be an in-app toast, never a
        # browser alert; same for confirm/prompt anywhere in the UI.
        import re
        self.assertIsNone(re.search(r"\b(alert|confirm|prompt)\s*\(", app.PAGE))
        self.assertIsNone(re.search(r"\b(alert|confirm|prompt)\s*\(", app.LOGIN))
        for token in ("function toast(", "function notify(", "function confirmDlg(",
                      "function promptDlg(", "notify(r);load();",
                      "await confirmDlg('Remove this camera?"):
            self.assertIn(token, app.PAGE)

class TestMultiSubnetEye(unittest.TestCase):
    def test_parse_cidrs(self):
        self.assertEqual(app.parse_cidrs("192.168.22.0/24, 192.168.11.0/24")[0],
                         ["192.168.22.0/24","192.168.11.0/24"])
        self.assertEqual(app.parse_cidrs("192.168.22")[0],["192.168.22.0/24"])
        self.assertTrue(app.parse_cidrs("bogus")[1])
        self.assertTrue(app.parse_cidrs("10.0.0.0/8")[1])
    def test_eye_and_subnet_ui(self):
        self.assertIn("pwEyes", app.PAGE); self.assertIn("pwEyes", app.LOGIN)
        self.assertIn("192.168.22.0/24", app.PAGE)
    def test_nonstandard_rtsp_port_suggestion(self):
        s=app.suggest({"ip":"192.168.22.50","ports":[10554],"rtsp_port":10554})
        self.assertTrue(any(":10554/" in x["main_rtsp"] for x in s))

class TestPreviewOnTest(unittest.TestCase):
    def test_demo_test_returns_live_preview(self):
        app.DEMO=True
        r=app.test_stream("rtsp://192.168.22.240:554/stream1","u","secretpw",sub_rtsp="rtsp://192.168.22.240:554/stream2")
        self.assertTrue(r["ok"]); self.assertIn("/api/preview/",r["preview_url"])
        token=r["preview_url"].split("/")[3]
        cam=app.preview_cam(token); self.assertEqual(cam["username"],"u")
        self.assertNotIn("secretpw",r["preview_url"]); self.assertTrue(r["preview_snapshot_url"].endswith("/snapshot"))
        self.assertIn("preview_snapshot_url",app.PAGE); self.assertIn("Preview unavailable",app.PAGE)
        body,ctype=app.snapshot(cam); self.assertTrue(body)
        self.assertIn("showPreview",app.PAGE)

class TestPlaybackRecording(unittest.TestCase):
    def test_alaw_audio_transcoded_not_copied(self):
        from pathlib import Path as P
        cmd=app.record_cmd("ffmpeg","rtsp://x/stream1",P("/srv/kirranvr/Cam"),"pcm_alaw")
        self.assertIn("aac",cmd); self.assertNotIn("pcm_alaw",cmd)
        self.assertIn("frag_keyframe", " ".join(cmd))
        cmd2=app.record_cmd("ffmpeg","rtsp://x/stream1",P("/srv/kirranvr/Cam"),"aac")
        i=cmd2.index("-c:a"); self.assertEqual(cmd2[i+1],"copy")
        cmd3=app.record_cmd("ffmpeg","rtsp://x/stream1",P("/srv/kirranvr/Cam"),None)
        self.assertIn("-an",cmd3)
    def test_empty_recordings_cleaned_and_not_listed(self):
        import tempfile, os, time
        from pathlib import Path as P
        app.DEMO=False
        with tempfile.TemporaryDirectory() as d:
            cam={"id":"abc","name":"Pargola"}
            cfg={"cameras":[cam],"storage_path":d}
            folder=P(d)/"Pargola"; folder.mkdir()
            empty=folder/"2026-12-24_15-10-14.mp4"; empty.write_bytes(b"")
            old=time.time()-3600; os.utime(empty,(old,old))
            good=folder/"2026-12-24_15-20-00.mp4"; good.write_bytes(b"x"*5000)
            self.assertEqual(app.cleanup_empty_recordings(cfg),1)
            self.assertFalse(empty.exists())
            recs=app.list_recordings(cfg)
            self.assertEqual([r["file"] for r in recs],["2026-12-24_15-20-00.mp4"])
            self.assertEqual(recs[0]["url"],"/api/recordings/abc/2026-12-24_15-20-00.mp4")
            self.assertEqual(app.list_recordings(cfg,date="2026-12-25"),[])
            self.assertIsNotNone(app.recording_file(cfg,"abc","2026-12-24_15-20-00.mp4"))
            self.assertIsNone(app.recording_file(cfg,"abc","../config.json"))
            self.assertIsNone(app.recording_file(cfg,"abc","2026-12-24_15-10-14.mp4"))
    def test_playback_ui(self):
        for tok in ('id=player','pbCam','pbDate','pbPlay','pbSeekHour','nowPlaying','controls'):
            self.assertIn(tok, app.PAGE)
    def test_rec_fail_backoff_and_health(self):
        cam={"id":"zz","name":"Z"}
        app.REC_BACKOFF.pop("zz",None); app.REC_HEALTH.pop("zz",None)
        r=app._rec_fail(cam,"boom"); self.assertFalse(r["ok"])
        self.assertEqual(app.record_health(cam)["state"],"error")
        self.assertGreater(app.REC_BACKOFF["zz"]["next_try"],0)

class TestRecordQuality(unittest.TestCase):
    def test_default_original_and_validation(self):
        cam,err=app.validate_camera({"name":"A","main_rtsp":"rtsp://x/s"})
        self.assertIsNone(err); self.assertEqual(cam["record_quality"],"original")
        cam,_=app.validate_camera({"name":"A","main_rtsp":"rtsp://x/s","record_quality":"bogus"})
        self.assertEqual(cam["record_quality"],"original")
        cam,_=app.validate_camera({"name":"A","main_rtsp":"rtsp://x/s","record_quality":"web720"})
        self.assertEqual(app.quality_info(cam)["id"],"web720")
        self.assertIn("GB/day",app.quality_info(cam)["estimate"])
    def test_record_cmd_qualities(self):
        from pathlib import Path as P
        o=app.record_cmd("ffmpeg","rtsp://x/s",P("/tmp/C"),"aac","original")
        self.assertEqual(o[o.index("-c:v")+1],"copy")
        h=app.record_cmd("ffmpeg","rtsp://x/s",P("/tmp/C"),"pcm_alaw","h265")
        self.assertIn("libx265",h); self.assertIn("hvc1",h); self.assertIn("1500k",h)
        w=app.record_cmd("ffmpeg","rtsp://x/s",P("/tmp/C"),"aac","web720")
        self.assertIn("libx264",w); self.assertTrue(any("min(720,ih)" in x for x in w))
        self.assertIn("800k",w)
        for tok in ("qual-","QUALITIES","Storage estimate","H.265 compressed","Web 720p"):
            self.assertIn(tok,app.PAGE)

class TestDayPlaybackSummary(unittest.TestCase):
    def test_coverage_and_gaps(self):
        recs=[{"time":"08:00:00"},{"time":"08:10:00"},{"time":"09:00:00"}]
        cov=app.day_coverage(recs)
        self.assertEqual(cov["segments"],3); self.assertEqual(cov["first"],"08:00")
        self.assertEqual(cov["gaps"],[{"from":"08:20","to":"09:00","minutes":40}])
        self.assertEqual(app.day_coverage([])["segments"],0)
    def test_summary_cmd_and_ui(self):
        from pathlib import Path as P
        cmd=app.summary_cmd("ffmpeg",P("/tmp/l.txt"),P("/tmp/o.mp4"),300)
        self.assertIn("nokey",cmd); self.assertTrue(any("setpts=PTS/300" in x for x in cmd))
        self.assertIn("libx264",cmd)
        for tok in ("Play full day","Quick summary","makeSummary","sumSpeed","Export summary","pbClock","playhead"):
            self.assertIn(tok,app.PAGE)
    def test_summary_no_recordings_and_safety(self):
        import tempfile
        app.DEMO=False
        with tempfile.TemporaryDirectory() as d:
            cfg={"cameras":[{"id":"abc","name":"Pargola"}],"storage_path":d}
            r=app.generate_day_summary(cfg,"abc","2026-12-25",300)
            self.assertFalse(r["ok"]); self.assertIn("nothing to summarise",r["error"])
            self.assertFalse(app.generate_day_summary(cfg,"","2026-12-25",300)["ok"])
            self.assertIsNone(app.summary_file(cfg,"abc","../2026-12-25-300x.mp4"))
            self.assertIsNone(app.summary_file(cfg,"abc","2026-12-25-999x.mp4"))

class TestBrowseRetentionQualitySync(unittest.TestCase):
    def test_browse_roots_and_traversal(self):
        app.DEMO=True
        r=app.browse_dirs("")
        self.assertTrue(r["ok"]); self.assertEqual(r["dirs"],["/srv","/mnt","/home"])
        self.assertTrue(app.browse_dirs("/srv/tank")["ok"])
        self.assertFalse(app.browse_dirs("/etc")["ok"])
        self.assertFalse(app.browse_dirs("/srv/../etc")["ok"])
        app.DEMO=False
    def test_apply_retention_all(self):
        app.DEMO=True; app._DEMO_CFG=None
        cfg=app.load_config()
        cfg["cameras"]=[{"id":"a","name":"A","main_rtsp":"rtsp://x/1","retention_days":14},
                        {"id":"b","name":"B","main_rtsp":"rtsp://x/2","retention_days":30}]
        app.save_config(cfg)
        r=app.camera_action({"action":"settings","retention_days":8})
        self.assertEqual([c["retention_days"] for c in app.load_config()["cameras"]],[14,30])
        r=app.camera_action({"action":"settings","retention_days":8,"apply_retention_all":"1"})
        self.assertIn("applied to 2",r["message"])
        self.assertEqual([c["retention_days"] for c in app.load_config()["cameras"]],[8,8])
        app._DEMO_CFG=None; app.DEMO=False
    def test_recorder_quality_changed(self):
        cam={"id":"q1","record_quality":"web720"}
        app.REC_HEALTH["q1"]={"quality":"original"}
        self.assertTrue(app.recorder_quality_changed(cam))
        app.REC_HEALTH["q1"]={"quality":"web720"}
        self.assertFalse(app.recorder_quality_changed(cam))
        app.REC_HEALTH.pop("q1",None)
        self.assertFalse(app.recorder_quality_changed(cam))
    def test_settings_ui_tokens(self):
        for tok in ("browseStorage","Default keep days (new cameras)",
                    "Apply keep-days to all cameras","/api/browse"):
            self.assertIn(tok,app.PAGE)

class OidcHostChangeTests(unittest.TestCase):
    def test_env_issuer_overrides_stale_persisted_config(self):
        """Rasel 25 Dec 2026 exact scenario: config.json persisted
        issuer https://192.168.11.174:8768, container env repaired to
        .12 — authorize must use .12, not the stale persisted copy."""
        import json as _j, os, tempfile
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/"config.json"
            p.write_text(_j.dumps({"cameras":[],"oidc":{
                "issuer":"https://192.168.11.174:8768",
                "client_id":"kirranas-kirranvr","client_secret":"old"}}))
            orig_path, orig_demo = app.CONFIG_PATH, app.DEMO
            orig_env={k:os.environ.get(k) for k in
                      ("KIRRANVR_OIDC_ISSUER","KIRRANVR_OIDC_CLIENT_SECRET")}
            app.CONFIG_PATH, app.DEMO = p, False
            os.environ["KIRRANVR_OIDC_ISSUER"]="https://192.168.11.12:8768"
            os.environ["KIRRANVR_OIDC_CLIENT_SECRET"]="new"
            try:
                cfg=app.load_config()
            finally:
                app.CONFIG_PATH, app.DEMO = orig_path, orig_demo
                for k,v in orig_env.items():
                    if v is None: os.environ.pop(k,None)
                    else: os.environ[k]=v
            self.assertEqual(cfg["oidc"]["issuer"],"https://192.168.11.12:8768")
            self.assertEqual(cfg["oidc"]["client_secret"],"new")
    def test_public_base_forwarded_https_not_loopback(self):
        h={"Host":"127.0.0.1:8770","X-Forwarded-Host":"192.168.11.12:8448",
           "X-Forwarded-Proto":"https"}
        self.assertEqual(app.public_base(h),"https://192.168.11.12:8448")
        self.assertEqual(app.public_base({"Host":"192.168.11.12:8770"}),
                         "http://192.168.11.12:8770")

class SetupWizardTests(unittest.TestCase):
    """Rasel 25 Dec 2026: own KirraNVR login via first-run setup wizard
    (login screen / after install), SSO optional and skips the wizard."""
    def _cfg(self, **kw):
        cfg={"cameras":[],"users":{},"setup_done":False,"oidc":{}}
        cfg.update(kw); return cfg
    def test_fresh_needs_setup_existing_not_fresh(self):
        self.assertEqual(app.setup_state(self._cfg()),
                         {"needs_setup":True,"fresh":True,"sso":False})
        st=app.setup_state(self._cfg(cameras=[{"id":"c1"}]))
        self.assertTrue(st["needs_setup"]); self.assertFalse(st["fresh"])
        st=app.setup_state(self._cfg(oidc={"issuer":"https://nas:8768"}))
        self.assertTrue(st["sso"])
    def test_create_admin_hashes_and_login_works(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            orig=(app.CONFIG_PATH,app.DEMO)
            app.CONFIG_PATH,app.DEMO=Path(td)/"config.json",False
            try:
                cfg=self._cfg()
                r=app.create_own_admin(cfg,"rasel","longpassword","longpassword")
                self.assertTrue(r["ok"])
                self.assertTrue(cfg["setup_done"])
                self.assertNotIn("longpassword",str(cfg["users"]))
                self.assertEqual(app.own_user_auth(cfg,"rasel","longpassword"),"admin")
                self.assertIsNone(app.own_user_auth(cfg,"rasel","wrongpassword"))
                self.assertFalse(app.setup_state(cfg)["needs_setup"])
                # persisted + reload keeps own user
                cfg2=app.load_config()
                self.assertEqual(app.own_user_auth(cfg2,"rasel","longpassword"),"admin")
            finally:
                app.CONFIG_PATH,app.DEMO=orig
    def test_create_admin_validation(self):
        cfg=self._cfg()
        self.assertFalse(app.create_own_admin(cfg,"x","longpassword","longpassword")["ok"])
        self.assertFalse(app.create_own_admin(cfg,"rasel","short","short")["ok"])
        self.assertFalse(app.create_own_admin(cfg,"rasel","longpassword","different1")["ok"])
    def test_sso_or_linux_choice_skips_wizard(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            orig=(app.CONFIG_PATH,app.DEMO)
            app.CONFIG_PATH,app.DEMO=Path(td)/"config.json",False
            try:
                cfg=self._cfg(oidc={"issuer":"https://nas:8768"})
                app.mark_setup_done(cfg)
                self.assertFalse(app.setup_state(app.load_config())["needs_setup"])
            finally:
                app.CONFIG_PATH,app.DEMO=orig
    def test_pages_offer_choices(self):
        src=Path(app.__file__).read_text()
        for tok in ("/setup","setup wizard","Create my KirraNVR admin account",
                    "Continue with KirraNAS","Use my Linux account",
                    "Run the setup wizard"):
            self.assertIn(tok,src)
