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
        for cols in (5,6,8):
            self.assertEqual(app.save_layout(list(reversed(ids)),cols)["layout"]["cols"],cols)
        self.assertEqual(app.save_layout(list(reversed(ids)),99)["layout"]["cols"],12)
        # Rectangular + custom walls: 6x4, 8x4, any cols x rows.
        for cols,rows in ((6,4),(8,4),(7,3),(12,12),(4,0)):
            lay=app.save_layout(ids,cols,rows)["layout"]
            self.assertEqual((lay["cols"],lay["rows"]),(cols,rows))
        lay=app.save_layout(ids,99,99)["layout"]
        self.assertEqual((lay["cols"],lay["rows"]),(12,12))
        lay=app.save_layout(ids,"x","y")["layout"]
        self.assertEqual((lay["cols"],lay["rows"]),(2,0))
        for token in ("5 × 5","6 × 6","8 × 8","6 × 4","8 × 4","Custom…",
                      "customGrid","gridCols","gridRows","applyCustomGrid()",
                      "setLayoutPreset(this.value)","gridPager","gridPage(-1)",
                      "cameras per page","renderLive()",".grid.c8",".grid.compact"):
            self.assertIn(token, app.PAGE)
        app.save_layout(list(reversed(ids)),6,4)
        self.assertEqual([c["name"] for c in app.load_config()["cameras"]],["B","A"])
        self.assertEqual(app.load_config()["layout"]["rows"],4)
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

class CameraIdentityRefreshTests(unittest.TestCase):
    INFO_XML = """<s:Envelope><s:Body><tds:GetDeviceInformationResponse>
      <tds:Manufacturer>TP-Link</tds:Manufacturer><tds:Model>Tapo C210</tds:Model>
      <tds:FirmwareVersion>1.3.9</tds:FirmwareVersion>
      <tds:SerialNumber>ABC123456</tds:SerialNumber>
      <tds:HardwareId>1.0</tds:HardwareId>
      </tds:GetDeviceInformationResponse></s:Body></s:Envelope>"""
    def setUp(self):
        app.DEMO = False
        app._DEMO_CFG = None
    def test_parse_device_information(self):
        info = app.parse_device_information(self.INFO_XML)
        self.assertEqual(info["manufacturer"], "TP-Link")
        self.assertEqual(info["model"], "Tapo C210")
        self.assertEqual(info["serial"], "ABC123456")
        self.assertIsNone(app.parse_device_information("<html>no</html>"))
    def test_ws_discovery_uuid_identity(self):
        xml = """<Envelope><Body><ProbeMatches><ProbeMatch>
          <EndpointReference><Address>urn:uuid:1111-AAAA</Address></EndpointReference>
          <XAddrs>http://192.168.22.50:2020/onvif/device_service</XAddrs>
          <Scopes>onvif://www.onvif.org/name/Garage onvif://www.onvif.org/hardware/Tapo_C210</Scopes>
          </ProbeMatch></ProbeMatches></Body></Envelope>"""
        d = app.parse_ws_discovery(xml, "192.168.22.50")
        self.assertEqual(d["onvif"]["uuid"], "1111-aaaa")
        self.assertEqual(d["onvif"]["hardware"], "Tapo C210")
    def test_match_strong_only_on_serial_mac_uuid(self):
        stored = {"serial":"ABC123","mac":"aa:bb:cc:dd:ee:ff",
                  "manufacturer":"TP-Link","model":"Tapo C210"}
        strong,_,why = app.identity_match(stored, {"serial":"abc123"})
        self.assertTrue(strong); self.assertIn("serial number", why)
        strong,_,_ = app.identity_match(stored, {"mac":"AA:BB:CC:DD:EE:FF"})
        self.assertTrue(strong)
        # Same make/model alone must never auto-apply (identical cameras).
        strong,score,_ = app.identity_match(stored,
            {"manufacturer":"TP-Link","model":"Tapo C210","serial":"OTHER999"})
        self.assertFalse(strong)
    def test_replace_url_host_keeps_port_path_creds(self):
        self.assertEqual(
            app.replace_url_host("rtsp://user:pw@192.168.22.6:554/stream1",
                                 "192.168.22.6", "192.168.22.99"),
            "rtsp://user:pw@192.168.22.99:554/stream1")
        self.assertEqual(
            app.replace_url_host("http://192.168.22.6/snap.jpg",
                                 "192.168.22.6", "192.168.22.99"),
            "http://192.168.22.99/snap.jpg")
    def _cfg_with_cam(self, identity):
        cfg = {"cameras":[{"id":"cam1","name":"Garage","brand":"TP-Link Tapo / VIGI",
                "ip":"192.168.22.6","username":"u","password":"p",
                "main_rtsp":"rtsp://192.168.22.6:554/stream1",
                "sub_rtsp":"rtsp://192.168.22.6:554/stream2","snapshot_url":"",
                "record_mode":"off","record_quality":"original","retention_days":14,
                "schedule_hours":list(range(24)),"detect":{},"enabled":True,
                "identity":identity}],
               "storage_path":"/tmp/nvr","retention_days":14,"alerts":{},"oidc":{}}
        saved = {}
        orig_load, orig_save = app.load_config, app.save_config
        app.load_config = lambda: cfg
        app.save_config = lambda c: saved.update(c)
        self.addCleanup(lambda: setattr(app,"load_config",orig_load))
        self.addCleanup(lambda: setattr(app,"save_config",orig_save))
        return cfg, saved
    def test_refresh_finds_moved_camera_by_serial(self):
        cfg,_ = self._cfg_with_cam({"serial":"ABC123","manufacturer":"TP-Link",
                                    "model":"Tapo C210"})
        orig = (app.probe_camera, app.discover_onvif, app.discover_mdns,
                app.scan_subnet, app.fetch_identity)
        self.addCleanup(lambda: setattr(app,"probe_camera",orig[0]))
        self.addCleanup(lambda: setattr(app,"discover_onvif",orig[1]))
        self.addCleanup(lambda: setattr(app,"discover_mdns",orig[2]))
        self.addCleanup(lambda: setattr(app,"scan_subnet",orig[3]))
        self.addCleanup(lambda: setattr(app,"fetch_identity",orig[4]))
        app.probe_camera = lambda cam, ip=None: {"online":False,"ip":ip or "192.168.22.6","identity":{}}
        app.discover_onvif = lambda timeout=3.0: []
        app.discover_mdns = lambda timeout=2.5: []
        app.scan_subnet = lambda net: {"ok":True,"devices":[
            {"ip":"192.168.22.99","source":"scan","ports":[554]},
            {"ip":"192.168.22.100","source":"scan","ports":[554]}]}
        def fake_ident(ip, u="", p="", xaddrs=None, uuid="", hardware=""):
            if ip == "192.168.22.99":
                return {"serial":"ABC123","manufacturer":"TP-Link","model":"Tapo C210",
                        "mac":"aa:bb:cc:00:00:99"}
            return {"serial":"ZZZ999","manufacturer":"TP-Link","model":"Tapo C210"}
        app.fetch_identity = fake_ident
        r = app.refresh_camera("cam1")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["ip"], "192.168.22.99")
        self.assertEqual(r["moved_from"], "192.168.22.6")
        cam = cfg["cameras"][0]
        self.assertEqual(cam["ip"], "192.168.22.99")
        self.assertIn("192.168.22.99:554/stream1", cam["main_rtsp"])
        self.assertIn("192.168.22.99:554/stream2", cam["sub_rtsp"])
        self.assertEqual(cam["identity"]["mac"], "aa:bb:cc:00:00:99")
    def test_refresh_no_identity_asks_user_not_guess(self):
        cfg,_ = self._cfg_with_cam({})
        orig = (app.probe_camera, app.discover_onvif, app.discover_mdns,
                app.scan_subnet, app.fetch_identity)
        for name, fn in zip(("probe_camera","discover_onvif","discover_mdns",
                             "scan_subnet","fetch_identity"), orig):
            self.addCleanup(lambda n=name,f=fn: setattr(app,n,f))
        app.probe_camera = lambda cam, ip=None: {"online":False,"ip":"192.168.22.6","identity":{}}
        app.discover_onvif = lambda timeout=3.0: []
        app.discover_mdns = lambda timeout=2.5: []
        app.scan_subnet = lambda net: {"ok":True,"devices":[
            {"ip":"192.168.22.99","source":"scan","ports":[554]}]}
        app.fetch_identity = lambda ip,*a,**k: {"serial":"ABC123",
            "manufacturer":"TP-Link","model":"Tapo C210","mac":"aa:bb:cc:00:00:99"}
        r = app.refresh_camera("cam1")
        self.assertFalse(r["ok"]); self.assertTrue(r["needs_confirmation"])
        self.assertEqual(r["candidates"][0]["ip"], "192.168.22.99")
        self.assertEqual(cfg["cameras"][0]["ip"], "192.168.22.6")  # unchanged
        # User confirms -> applied + identity learned.
        app.probe_camera = lambda cam, ip=None: {"online":True,"ip":ip,
            "identity":{"serial":"ABC123","manufacturer":"TP-Link","model":"Tapo C210"}}
        r2 = app.refresh_camera("cam1", apply_ip="192.168.22.99")
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(cfg["cameras"][0]["identity"]["serial"], "ABC123")
    def test_refresh_online_learns_identity(self):
        cfg,_ = self._cfg_with_cam({})
        orig = app.probe_camera
        self.addCleanup(lambda: setattr(app,"probe_camera",orig))
        app.probe_camera = lambda cam, ip=None: {"online":True,"ip":"192.168.22.6",
            "identity":{"serial":"ABC123","manufacturer":"TP-Link","model":"Tapo C210",
                        "mac":"aa:bb:cc:00:00:06","firmware":"1.3.9"}}
        r = app.refresh_camera("cam1")
        self.assertTrue(r["ok"]); self.assertIn("Tapo C210", r["message"])
        self.assertEqual(cfg["cameras"][0]["identity"]["serial"], "ABC123")
        pub = app.public_camera(cfg["cameras"][0])
        self.assertEqual(pub["identity"]["serial"], "ABC123")
        self.assertNotIn("password", pub)
    def test_refresh_ui_present(self):
        for token in ("↻ Refresh all", "refreshCam(this", "identLine(c)",
                      "applyIp(this", "/api/cameras/refresh",
                      "same serial/MAC",
                      # disconnected cam: refresh icon on the preview itself
                      "refreshIcon", "↻ Refresh / reconnect",
                      "🔴 Disconnected", "class=preview"):
            self.assertIn(token, app.PAGE)

    def test_refresh_mac_impostor_triggers_scan(self):
        # DHCP gave the old IP to a different camera (same model, no
        # serial reported, different MAC): must not call it "online".
        cfg,_ = self._cfg_with_cam({"mac":"aa:bb:cc:00:00:06",
                                    "manufacturer":"TP-Link","model":"Tapo C210"})
        orig = (app.probe_camera, app.discover_onvif, app.discover_mdns,
                app.scan_subnet, app.fetch_identity)
        for name, fn in zip(("probe_camera","discover_onvif","discover_mdns",
                             "scan_subnet","fetch_identity"), orig):
            self.addCleanup(lambda n=name,f=fn: setattr(app,n,f))
        app.probe_camera = lambda cam, ip=None: {"online":True,
            "ip":"192.168.22.6","identity":{"mac":"aa:bb:cc:00:00:77",
            "manufacturer":"TP-Link","model":"Tapo C210"}}
        app.discover_onvif = lambda timeout=3.0: []
        app.discover_mdns = lambda timeout=2.5: []
        app.scan_subnet = lambda net: {"ok":True,"devices":[
            {"ip":"192.168.22.99","source":"scan","ports":[554]}]}
        app.fetch_identity = lambda ip,*a,**k: {"mac":"aa:bb:cc:00:00:06",
            "serial":"ABC123","manufacturer":"TP-Link","model":"Tapo C210"}
        r = app.refresh_camera("cam1")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["ip"], "192.168.22.99")
        self.assertEqual(cfg["cameras"][0]["identity"]["serial"], "ABC123")
    def test_learn_identity_while_reachable(self):
        cfg,_ = self._cfg_with_cam({})
        orig = app.fetch_identity
        self.addCleanup(lambda: setattr(app,"fetch_identity",orig))
        app.fetch_identity = lambda ip,*a,**k: {"serial":"ABC123",
            "manufacturer":"TP-Link","model":"Tapo C210","mac":"aa:bb:cc:00:00:06"}
        app._learn_identity(dict(cfg["cameras"][0]))
        self.assertEqual(cfg["cameras"][0]["identity"]["serial"], "ABC123")
        # A different strong identity is never overwritten.
        app.fetch_identity = lambda ip,*a,**k: {"serial":"OTHER999",
            "manufacturer":"TP-Link","model":"Tapo C210"}
        app._learn_identity(dict(cfg["cameras"][0]))
        self.assertEqual(cfg["cameras"][0]["identity"]["serial"], "ABC123")

class OtherNvrTests(unittest.TestCase):
    def setUp(self):
        app.DEMO = True
        app._DEMO_CFG = {"cameras":[],"nvrs":[],"storage_path":"/tmp/nvr",
            "retention_days":14,"alerts":{},"oidc":{}}
    def _dahua(self, **kw):
        d = {"action":"add","brand_id":"dahua","name":"Parents house",
             "host":"192.168.1.108","channels":4,"username":"admin",
             "password":"secret","serial":"TESTSERIAL1234"}
        d.update(kw); return d
    def test_dahua_channels_become_cameras(self):
        r = app.nvr_action(self._dahua())
        self.assertTrue(r["ok"], r)
        cfg = app.load_config()
        self.assertEqual(len(cfg["nvrs"]), 1)
        self.assertEqual(len(cfg["cameras"]), 4)
        urls = [c["main_rtsp"] for c in cfg["cameras"]]
        self.assertIn("rtsp://192.168.1.108:554/cam/realmonitor?channel=1&subtype=0", urls)
        self.assertIn("rtsp://192.168.1.108:554/cam/realmonitor?channel=4&subtype=0", urls)
        self.assertIn("subtype=1", cfg["cameras"][0]["sub_rtsp"])
        self.assertEqual(cfg["cameras"][0]["snapshot_url"],
                         "http://192.168.1.108/cgi-bin/snapshot.cgi?channel=1")
        self.assertTrue(all(c["source_nvr"] for c in cfg["cameras"]))
        self.assertTrue(all(c["record_mode"]=="always" for c in cfg["cameras"]))
    def test_serial_and_password_never_public(self):
        r = app.nvr_action(self._dahua())
        pub = r["nvr"]
        self.assertNotIn("password", pub); self.assertNotIn("serial", pub)
        self.assertEqual(pub["serial_masked"], "••••1234")
        self.assertNotIn("TESTSERIAL1234", str(pub))
        self.assertNotIn("secret", str(r["cameras"]))
    def test_duplicate_and_validation(self):
        self.assertTrue(app.nvr_action(self._dahua())["ok"])
        self.assertFalse(app.nvr_action(self._dahua())["ok"])
        bad = app.nvr_action(self._dahua(name="X", host="not a host!"))
        self.assertFalse(bad["ok"]); self.assertIn("QR/serial", bad["error"])
        bad2 = app.nvr_action(self._dahua(name="Y", host="10.0.0.2", channels=99))
        self.assertFalse(bad2["ok"])
    def test_hikvision_and_custom_port(self):
        r = app.nvr_action({"action":"add","brand_id":"hikvision","name":"Shop",
            "host":"shop.ddns.net","port":8554,"channels":2,
            "username":"admin","password":"x","record_mode":"off"})
        self.assertTrue(r["ok"], r)
        cfg = app.load_config()
        self.assertIn("rtsp://shop.ddns.net:8554/Streaming/Channels/101",
                      cfg["cameras"][0]["main_rtsp"])
        self.assertIn("Streaming/Channels/202", cfg["cameras"][1]["sub_rtsp"])
        self.assertTrue(all(c["record_mode"]=="off" for c in cfg["cameras"]))
    def test_record_all_and_delete_keeps_nothing_dangling(self):
        r = app.nvr_action(self._dahua(record_mode="off"))
        nid = r["nvr"]["id"]
        r2 = app.nvr_action({"action":"record_all","id":nid,"record_mode":"always"})
        self.assertTrue(r2["ok"])
        self.assertTrue(all(c["record_mode"]=="always"
                            for c in app.load_config()["cameras"]))
        r3 = app.nvr_action({"action":"delete","id":nid})
        self.assertTrue(r3["ok"])
        cfg = app.load_config()
        self.assertEqual(cfg["nvrs"], []); self.assertEqual(cfg["cameras"], [])
    def test_test_action_demo_and_unreachable_message(self):
        r = app.nvr_action(self._dahua(action="test"))
        self.assertTrue(r["ok"], r); self.assertIn("channel 1 works", r["message"])
        app.DEMO = False
        orig = app._tcp_open
        self.addCleanup(lambda: setattr(app, "_tcp_open", orig))
        app._tcp_open = lambda *a, **k: False
        r2 = app.nvr_action(self._dahua(action="test"))
        self.assertFalse(r2["ok"])
        self.assertIn("QR/serial alone cannot stream", r2["error"])
        self.assertIn("VPN/Tailscale", r2["error"])
    def test_nvr_ui_present(self):
        for token in ("📡 Sources", "pane-sources", "🗄️ Other NVRs", "srctab-nvrs", "nvrBrand", "testNvr(this)",
                      "addNvr(this)", "/api/nvrs", "About the QR code",
                      "renderNvrs()", "channel_cameras"):
            self.assertIn(token, app.PAGE)
    def _nvr_cfg(self, serial="TESTSERIAL1234"):
        app.DEMO = False
        self.addCleanup(lambda: setattr(app, "DEMO", True))
        device = {"id":"nvr1","name":"Parents house","brand":"Dahua / Amcrest",
                  "brand_id":"dahua","host":"192.168.1.108","port":554,
                  "web_port":80,"channels":2,"username":"admin",
                  "password":"secret","serial":serial,"template":""}
        chans = []
        for ch in (1,2):
            raw = app.nvr_channel_camera(device, ch)
            cam, err = app.validate_camera(raw); assert not err
            chans.append(cam)
        cfg = {"cameras":chans,"nvrs":[device],"storage_path":"/tmp/nvr",
               "retention_days":14,"alerts":{},"oidc":{},"scan_networks":""}
        orig = (app.load_config, app.save_config, app._tcp_open,
                app.discover_onvif, app.discover_mdns, app.scan_subnet,
                app.fetch_identity, app.lan_cidr)
        for name, fn in zip(("load_config","save_config","_tcp_open",
                "discover_onvif","discover_mdns","scan_subnet",
                "fetch_identity","lan_cidr"), orig):
            self.addCleanup(lambda n=name,f=fn: setattr(app,n,f))
        app.load_config = lambda: cfg
        app.save_config = lambda c: None
        app.discover_onvif = lambda timeout=3.0: []
        app.discover_mdns = lambda timeout=2.5: []
        app.lan_cidr = lambda: "192.168.11.0/24"
        return cfg, device
    def test_nvr_refresh_finds_moved_box_by_serial(self):
        cfg, device = self._nvr_cfg()
        app._tcp_open = lambda ip, port, timeout=0.6: ip in (
            "192.168.1.150","192.168.1.151")
        app.scan_subnet = lambda net: {"ok":True,"devices":[
            {"ip":"192.168.1.150","source":"scan","ports":[554,37777]},
            {"ip":"192.168.1.151","source":"scan","ports":[554]}]}
        app.fetch_identity = lambda ip,*a,**k: (
            {"serial":"TESTSERIAL1234","manufacturer":"Dahua","model":"NVR"}
            if ip=="192.168.1.150" else
            {"serial":"OTHER999","manufacturer":"Dahua","model":"NVR"})
        r = app.nvr_action({"action":"refresh","id":"nvr1"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["host"], "192.168.1.150")
        self.assertEqual(r["moved_from"], "192.168.1.108")
        self.assertEqual(device["host"], "192.168.1.150")
        for c in cfg["cameras"]:
            self.assertEqual(c["ip"], "192.168.1.150")
            self.assertIn("192.168.1.150", c["main_rtsp"])
            self.assertNotIn("192.168.1.108", c["main_rtsp"])
        self.assertNotIn("secret", str(r))
    def test_nvr_refresh_no_identity_asks_user(self):
        cfg, device = self._nvr_cfg(serial="")
        app._tcp_open = lambda ip, port, timeout=0.6: ip == "192.168.1.150"
        app.scan_subnet = lambda net: {"ok":True,"devices":[
            {"ip":"192.168.1.150","source":"scan","ports":[554,37777]}]}
        app.fetch_identity = lambda ip,*a,**k: {"serial":"TESTSERIAL1234",
            "manufacturer":"Dahua","model":"NVR","mac":"aa:bb:cc:00:00:50"}
        r = app.refresh_nvr("nvr1")
        self.assertFalse(r["ok"]); self.assertTrue(r["needs_confirmation"])
        self.assertEqual(device["host"], "192.168.1.108")  # unchanged
        r2 = app.refresh_nvr("nvr1", apply_host="192.168.1.150")
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(device["host"], "192.168.1.150")
        self.assertEqual(device["identity"]["serial"], "TESTSERIAL1234")
    def test_nvr_refresh_online_learns_identity(self):
        cfg, device = self._nvr_cfg(serial="")
        app._tcp_open = lambda ip, port, timeout=0.6: ip == "192.168.1.108"
        app.fetch_identity = lambda ip,*a,**k: {"serial":"TESTSERIAL1234",
            "manufacturer":"Dahua","model":"NVR","mac":"aa:bb:cc:00:00:08"}
        r = app.refresh_nvr("nvr1")
        self.assertTrue(r["ok"], r); self.assertIn("online", r["message"])
        self.assertEqual(device["identity"]["mac"], "aa:bb:cc:00:00:08")
    def test_nvr_refresh_ui_present(self):
        for token in ("refreshNvr(this", "↻ Refresh / find new IP",
                      "applyNvrHost(this", "nvrmsg-"):
            self.assertIn(token, app.PAGE)

class EditCameraTests(unittest.TestCase):
    def setUp(self):
        app.DEMO=True
        app._DEMO_CFG={"cameras":[],"nvrs":[],"agent_tokens":[],"audit":[],
            "storage_path":"/tmp/nvr","retention_days":14,"alerts":{},"oidc":{}}
        app.DESKTOP_FRAMES.clear(); app.AGENT_LIVE.clear()
        r=app.camera_action({"action":"add","name":"Front Door","brand":"TP-Link Tapo / VIGI",
            "host":"192.168.22.50","rtsp_port":554,"username":"camuser",
            "password":"s3cret-pw","main_rtsp":"rtsp://192.168.22.50:554/stream1",
            "sub_rtsp":"rtsp://192.168.22.50:554/stream2",
            "snapshot_url":"http://192.168.22.50/snapshot.jpg",
            "identity":{"serial":"ABC123","mac":"aa:bb:cc:00:00:01"}})
        self.assertTrue(r["ok"],r); self.cam=r["camera"]
    def _edit(self,**kw):
        base={"action":"update","edit":True,"id":self.cam["id"],
              "name":"Front Door","brand":"TP-Link Tapo / VIGI",
              "host":"192.168.22.50","rtsp_port":554,"username":"camuser",
              "password":"","main_rtsp":"rtsp://192.168.22.50:554/stream1",
              "sub_rtsp":"rtsp://192.168.22.50:554/stream2",
              "snapshot_url":"http://192.168.22.50/snapshot.jpg",
              "location":"","enabled":True,"onvif_enabled":True,"onvif_port":2020,
              "record_mode":"always","record_quality":"original","retention_days":14}
        base.update(kw); return app.camera_action(base)
    def test_edit_preserves_id_password_identity_recordings(self):
        r=self._edit(name="Porch",location="Front porch")
        self.assertTrue(r["ok"],r)
        cam=app.load_config()["cameras"][0]
        self.assertEqual(cam["id"],self.cam["id"])
        self.assertEqual(cam["password"],"s3cret-pw")      # blank = keep
        self.assertEqual(cam["identity"]["serial"],"ABC123")
        self.assertEqual(cam["record_dir"],"Front-Door")   # history kept
        self.assertEqual(str(app.recording_dir(app.load_config(),cam)),
                         "/tmp/nvr/Front-Door")
        self.assertNotIn("s3cret-pw",str(r))
        self.assertNotIn("password",r["camera"])
    def test_edit_host_port_rewrites_urls_preserving_paths(self):
        r=self._edit(host="192.168.22.99",rtsp_port=10554)
        self.assertTrue(r["ok"],r); cam=app.load_config()["cameras"][0]
        self.assertEqual(cam["main_rtsp"],"rtsp://192.168.22.99:10554/stream1")
        self.assertEqual(cam["sub_rtsp"],"rtsp://192.168.22.99:10554/stream2")
        self.assertEqual(cam["snapshot_url"],"http://192.168.22.99/snapshot.jpg")
        self.assertEqual(cam["host"],"192.168.22.99")
    def test_edit_full_url_typed_wins_and_password_change(self):
        r=self._edit(main_rtsp="rtsp://10.0.0.7:554/live",password="new-pw-9")
        self.assertTrue(r["ok"],r); cam=app.load_config()["cameras"][0]
        self.assertEqual(cam["main_rtsp"],"rtsp://10.0.0.7:554/live")
        self.assertEqual(cam["password"],"new-pw-9")
        self.assertNotIn("new-pw-9",str(r))
    def test_edit_duplicate_stream_excluding_self(self):
        app.camera_action({"action":"add","name":"Other",
            "main_rtsp":"rtsp://192.168.22.60:554/stream1"})
        r=self._edit(main_rtsp="rtsp://192.168.22.60:554/stream1")
        self.assertFalse(r["ok"]); self.assertIn("already added",r["error"])
        self.assertTrue(self._edit()["ok"])   # same stream as self is fine
    def test_edit_disabled_and_audit_no_secrets(self):
        r=self._edit(enabled=False,password="another-secret")
        self.assertTrue(r["ok"],r); cam=app.load_config()["cameras"][0]
        self.assertFalse(cam["enabled"]); self.assertFalse(app.should_record(cam))
        audit=app.load_config()["audit"]
        self.assertTrue(any(a["action"]=="camera_update" and
                            "enabled" in a["fields"] for a in audit))
        self.assertNotIn("another-secret",str(audit))
        self.assertNotIn("s3cret-pw",str(audit))
        r=self._edit(enabled=True)
        self.assertTrue(r["ok"]); self.assertTrue(app.should_record(
            app.load_config()["cameras"][0]))
    def test_edit_validation(self):
        self.assertFalse(self._edit(host="bad host!")["ok"])
        self.assertFalse(self._edit(rtsp_port=99999)["ok"])
        self.assertFalse(self._edit(main_rtsp="http://x/")["ok"])
        self.assertFalse(self._edit(sub_rtsp="http://x/")["ok"])
    def test_public_camera_strips_url_credentials(self):
        cam=dict(app.load_config()["cameras"][0])
        cam["main_rtsp"]="rtsp://user:topsecret@192.168.22.50:554/stream1"
        pub=app.public_camera(cam)
        self.assertNotIn("topsecret",str(pub)); self.assertNotIn("password",pub)
    def test_edit_ui_present(self):
        for token in ("openEdit('","✏️ Edit","Edit camera","Test connection",
                      "Save anyway","blank = keep current","eHost","eOnvif",
                      "rewriteUrlHost"):
            self.assertIn(token,app.PAGE)

class DesktopAgentServerTests(unittest.TestCase):
    JPEG=b"\xff\xd8"+b"\x00"*64+b"\xff\xd9"
    def setUp(self):
        app.DEMO=False
        app._DEMO_CFG=None
        # Use demo config store but non-demo snapshot path: emulate by
        # pointing load/save at an in-memory cfg via DEMO flag toggling.
        app.DEMO=True
        app._DEMO_CFG={"cameras":[],"nvrs":[],"agent_tokens":[],"audit":[],
            "storage_path":"/tmp/nvr","retention_days":14,"alerts":{},"oidc":{}}
        app.DESKTOP_FRAMES.clear(); app.AGENT_LIVE.clear()
        app.AGENT_FRAME_TIMES.clear()
        r=app.agent_token_action({"action":"create","label":"Study PC"})
        self.assertTrue(r["ok"],r); self.plain=r["token"]
        self.rec=app.authenticate_agent(app.load_config(),self.plain)
        self.assertIsNotNone(self.rec)
    def _register(self,confirmed=True,record=True):
        return app.agent_register(self.rec,{
            "agent_id":"install-1","hostname":"study-pc","os":"Windows 11",
            "agent_version":"0.3.0","confirmed":confirmed,
            "cameras":[{"device_id":"dshow:HD Webcam","name":"Study webcam",
                        "location":"Study","record":record}]})
    def test_token_hashed_shown_once_and_revoke(self):
        cfg=app.load_config()
        self.assertNotIn(self.plain,str(cfg))          # hash only stored
        pub=app.public_agent_token(cfg["agent_tokens"][0],cfg)
        self.assertNotIn(self.plain,str(pub)); self.assertIn("••••",pub["token_masked"])
        self.assertIsNone(app.authenticate_agent(cfg,"knvr_agent_wrong"))
        self.assertIsNone(app.authenticate_agent(cfg,""))
        r=app.agent_token_action({"action":"revoke","id":self.rec["id"]})
        self.assertTrue(r["ok"])
        self.assertIsNone(app.authenticate_agent(app.load_config(),self.plain))
        audit=str(app.load_config()["audit"])
        self.assertIn("agent_token_create",audit); self.assertNotIn(self.plain,audit)
    def test_register_requires_confirmation_and_idempotent(self):
        r,code=self._register(confirmed=False)
        self.assertEqual(code,403); self.assertEqual(app.load_config()["cameras"],[])
        r,code=self._register()
        self.assertEqual(code,200); self.assertTrue(r["ok"])
        cam=app.load_config()["cameras"][0]
        self.assertEqual(cam["source_type"],"desktop_agent")
        self.assertTrue(cam["agent_confirmed"]); self.assertEqual(cam["location"],"Study")
        self.assertEqual(cam["record_mode"],"always")
        r2,code=self._register()                        # reconnect: no dup
        self.assertEqual(len(app.load_config()["cameras"]),1)
        self.assertEqual(r2["cameras"][0]["id"],cam["id"])
        self.assertNotIn(self.plain,str(r2))
    def test_frame_ingest_snapshot_pause_privacy(self):
        self._register(); cam=app.load_config()["cameras"][0]
        app.DEMO=False
        # load_config now reads disk; restore in-memory via DEMO for cfg
        # operations but snapshot() needs non-demo: temporarily patch.
        cfg=app._DEMO_CFG
        orig_load,orig_save=app.load_config,app.save_config
        app.load_config=lambda: cfg; app.save_config=lambda c: None
        try:
            r,code=app.agent_ingest_frame(self.rec,"dshow:HD Webcam",self.JPEG)
            self.assertEqual(code,200)
            body,ctype=app.snapshot(cam)
            self.assertEqual(body,self.JPEG); self.assertEqual(ctype,"image/jpeg")
            pub=app.public_camera(cam)
            self.assertEqual(pub["desktop_state"],"live")
            self.assertNotIn("agent_token_id",pub)
            r,code=app.agent_set_state(self.rec,{"device_id":"dshow:HD Webcam",
                                                 "state":"paused"})
            self.assertTrue(r["ok"])
            body,ctype=app.snapshot(cam)
            self.assertIn(b"Paused",body)               # last frame dropped
            r,code=app.agent_ingest_frame(self.rec,"dshow:HD Webcam",self.JPEG)
            self.assertEqual(code,409)                  # paused: no frames
        finally:
            app.load_config,app.save_config=orig_load,orig_save
            app.DEMO=True
    def test_frame_validation_and_unknown_device(self):
        self._register()
        r,code=app.agent_ingest_frame(self.rec,"dshow:HD Webcam",b"notjpeg")
        self.assertEqual(code,400)
        r,code=app.agent_ingest_frame(self.rec,"dshow:HD Webcam",
                                      b"\xff\xd8"+b"x"*(app.AGENT_FRAME_MAX+1)+b"\xff\xd9")
        self.assertEqual(code,413)
        r,code=app.agent_ingest_frame(self.rec,"dshow:Nope",self.JPEG)
        self.assertEqual(code,404)
    def test_desktop_record_cmd_and_frame_gate(self):
        from pathlib import Path as P
        cmd=app.desktop_record_cmd("ffmpeg",P("/tmp/nvr/Study"))
        joined=" ".join(cmd)
        self.assertIn("image2pipe",joined); self.assertIn("libx264",joined)
        self.assertIn("segment",joined)
        self.assertIsNone(app._desktop_frame_for_recording("missing"))
        app.DESKTOP_FRAMES["c1"]={"jpeg":self.JPEG,"ts":1000,"state":"live"}
        self.assertEqual(app._desktop_frame_for_recording("c1",now=1005),self.JPEG)
        self.assertIsNone(app._desktop_frame_for_recording("c1",now=2000))  # stale
        app.DESKTOP_FRAMES["c1"]["state"]="paused"
        self.assertIsNone(app._desktop_frame_for_recording("c1",now=1005))
    def test_agent_ui_present(self):
        for token in ("Desktop Agent","createAgentToken","revokeAgentToken",
                      "Show existing","agentTokenList","KirraNAS does not mint"):
            self.assertIn(token,app.PAGE)
    def test_version_031(self):
        self.assertEqual(app.VERSION,"0.3.12")

class DesktopAgentClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib.util
        path=Path(__file__).resolve().parent.parent/"agent"/"kirranvr_agent.py"
        spec=importlib.util.spec_from_file_location("kirranvr_agent",path)
        cls.agent=importlib.util.module_from_spec(spec); spec.loader.exec_module(cls.agent)
    def test_parse_dshow(self):
        text=('''[dshow @ 0] DirectShow video devices (some may be both video and audio devices)
[dshow @ 0]  "Integrated Camera"
[dshow @ 0]     Alternative name "@device_pnp_..."
[dshow @ 0]  "USB HD Webcam"
[dshow @ 0] DirectShow audio devices
[dshow @ 0]  "Microphone Array"''')
        devs=self.agent.parse_dshow_devices(text)
        self.assertEqual([d["name"] for d in devs],
                         ["Integrated Camera","USB HD Webcam"])
    def test_parse_avfoundation(self):
        text=('''[AVFoundation indev] AVFoundation video devices:
[AVFoundation indev] [0] FaceTime HD Camera
[AVFoundation indev] [1] Capture screen 0
[AVFoundation indev] AVFoundation audio devices:
[AVFoundation indev] [0] MacBook Microphone''')
        devs=self.agent.parse_avfoundation_devices(text)
        self.assertEqual(devs[0]["name"],"FaceTime HD Camera")
        self.assertEqual(devs[0]["index"],0); self.assertEqual(len(devs),2)
    def test_parse_v4l2(self):
        text=("HD Webcam (usb-0000:00:14.0-1):\n\t/dev/video0\n\t/dev/video1\n"
              "Integrated Camera:\n\t/dev/video2\n")
        devs=self.agent.parse_v4l2_devices(text)
        self.assertEqual(devs[0]["name"],"HD Webcam")
        self.assertEqual(devs[0]["path"],"/dev/video0")
        self.assertEqual(devs[-1]["name"],"Integrated Camera")
    def test_config_roundtrip_and_token_not_printed(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"agent.json"
            cfg=self.agent.load_agent_config(path)
            cfg.update(server="https://nas:8448",token="knvr_agent_test",
                       name="Study",confirmed=True)
            self.agent.save_agent_config(cfg,path)
            back=self.agent.load_agent_config(path)
            self.assertEqual(back["server"],"https://nas:8448")
            self.assertTrue(back["agent_id"])
            if os.name=="posix":
                self.assertEqual(oct(path.stat().st_mode)[-3:],"600")
    def test_jpeg_stream_split_and_ffmpeg_cmd(self):
        import io
        frames=list(self.agent.iter_jpeg_frames(
            io.BytesIO(b"junk\xff\xd8aaa\xff\xd9\xff\xd8bb\xff\xd9tail")))
        self.assertEqual(frames,[b"\xff\xd8aaa\xff\xd9",b"\xff\xd8bb\xff\xd9"])
        cmd=self.agent.ffmpeg_capture_cmd(
            {"kind":"dshow","name":"USB HD Webcam"},5)
        self.assertIn("video=USB HD Webcam",cmd)
        cmd=self.agent.ffmpeg_capture_cmd(
            {"kind":"v4l2","path":"/dev/video2","index":2},5)
        self.assertIn("/dev/video2",cmd)

class DesktopAgentBuildKitTests(unittest.TestCase):
    """Windows BuildKit mirroring Ashi's KirraBackup/KirraWatch kits."""
    @classmethod
    def setUpClass(cls):
        import importlib.util
        cls.root = Path(__file__).resolve().parent.parent
        path = cls.root / "agent" / "kirranvr_agent.py"
        spec = importlib.util.spec_from_file_location("kirranvr_agent2", path)
        cls.agent = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.agent)

    def test_pause_status_files_no_token(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "kirranvr-agent.json"
            cfg = self.agent.load_agent_config(cfg_path)
            cfg.update(server="https://nas:8448", token="SECRET-TOKEN",
                       name="Study PC", confirmed=True,
                       device_id="dshow:HD Webcam")
            self.agent.save_agent_config(cfg, cfg_path)
            self.assertFalse(self.agent.is_paused_file(cfg_path))
            self.agent.set_paused_file(True, cfg_path)
            self.assertTrue(self.agent.is_paused_file(cfg_path))
            self.assertEqual(self.agent.pause_file_path(cfg_path).name,
                             "kirranvr-agent-paused.json")
            data = self.agent.write_status_file(
                cfg, self.agent.device_from_id("dshow:HD Webcam"),
                "paused", cfg_path)
            self.assertEqual(data["state"], "paused")
            self.assertEqual(data["server_host"], "nas:8448")
            self.assertEqual(data["version"], "0.3.7")
            status_text = self.agent.status_file_path(cfg_path).read_text()
            self.assertNotIn("SECRET-TOKEN", status_text)
            self.agent.set_paused_file(False, cfg_path)
            self.assertFalse(self.agent.is_paused_file(cfg_path))

    def test_config_path_and_device_from_id(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "sub" / "kirranvr-agent.json"
            cfg = self.agent.load_agent_config(cfg_path)
            self.agent.save_agent_config(cfg, cfg_path)  # creates parent
            self.assertTrue(cfg_path.exists())
            self.assertEqual(self.agent.data_dir_for(cfg_path), cfg_path.parent)
        dev = self.agent.device_from_id("dshow:USB HD Webcam")
        self.assertEqual(dev["kind"], "dshow")
        self.assertEqual(dev["name"], "USB HD Webcam")
        dev = self.agent.device_from_id("opencv:2")
        self.assertEqual(dev["index"], 2)
        dev = self.agent.device_from_id("v4l2:/dev/video2")
        self.assertEqual(dev["path"], "/dev/video2")
        self.assertIsNone(self.agent.device_from_id("nope"))
        self.assertEqual(self.agent.AGENT_VERSION, "0.3.7")

    def test_cli_version_pause_status(self):
        import io, tempfile
        from contextlib import redirect_stdout
        out = io.StringIO()
        with redirect_stdout(out):
            rc = self.agent.main(["--version"])
        self.assertEqual(rc, 0)
        self.assertIn("0.3.7", out.getvalue())
        with tempfile.TemporaryDirectory() as td:
            cfg = str(Path(td) / "kirranvr-agent.json")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(self.agent.main(["--config", cfg, "--pause"]), 0)
                self.assertTrue(self.agent.is_paused_file(cfg))
                self.assertEqual(self.agent.main(["--config", cfg, "--resume"]), 0)
                self.assertFalse(self.agent.is_paused_file(cfg))

    def test_buildkit_files_and_guards(self):
        import xml.etree.ElementTree as ET
        agent = self.root / "agent"
        wi = agent / "windows-installer"
        for p in (agent / "Build-All.cmd", agent / "README-BUILD-KIT.md",
                  agent / "make-build-kit.sh",
                  wi / "Build-KirraNVRAgent.cmd", wi / "build-windows.ps1",
                  wi / "KirraNVRAgent.iss", wi / "KirraNVRAgent.wxs",
                  wi / "KirraNVRAgentTray.ps1",
                  wi / "README-BUILD-WINDOWS.md", wi / "README.md",
                  wi / "version.txt", wi / "kirranvr-agent.spec",
                  wi / "make-icon.py"):
            self.assertTrue(p.exists(), f"missing {p}")
        build = (wi / "build-windows.ps1").read_text()
        for needle in ("winget", "Python.Python.3.12", "JRSoftware.InnoSetup",
                       "Microsoft.DotNet.SDK.8", "Gyan.FFmpeg", "5.0.2",
                       "Refresh-Path", "WindowsApps", "-SkipDependencies",
                       "KirraNVRAgent-Setup-$Version.exe",
                       "KirraNVRAgent-$Version.msi", "Get-FileHash"):
            self.assertIn(needle, build)
        iss = (wi / "KirraNVRAgent.iss").read_text()
        for needle in ("if not IsUninstaller", "PrepareToInstall",
                       "commonappdata", "commonstartup", "Root: HKLM",
                       "Start KirraNVR Agent tray icon"):
            self.assertIn(needle, iss)
        self.assertNotIn("skipifsilent unchecked", iss)
        wxs_root = ET.parse(wi / "KirraNVRAgent.wxs").getroot()
        self.assertFalse([e for e in wxs_root.iter()
                          if e.tag.endswith("}Condition")])
        for ps1 in (wi / "KirraNVRAgentTray.ps1", wi / "build-windows.ps1"):
            data = ps1.read_bytes()
            self.assertTrue(all(b < 128 for b in data), f"{ps1} not ASCII")
        tray = (wi / "KirraNVRAgentTray.ps1").read_text()
        for needle in ("KirraNVRAgentTray", "Tray icon running",
                       "Pause camera", "kirranvr-agent-paused.json",
                       "kirranvr-agent-status.json", "ProgramData"):
            self.assertIn(needle, tray)
        kit = (agent / "make-build-kit.sh").read_text()
        for needle in ("KirraNVRAgent-BuildKit", "Build-All.cmd",
                       "IsUninstaller", "commonstartup"):
            self.assertIn(needle, kit)

class HelpAboutTests(unittest.TestCase):
    """Kirra standard: Help -> About, no separate About tab."""
    def test_help_about_present(self):
        page = app.PAGE
        for needle in ("data-tab=help", "❓ Help", "Getting started",
                       "User guide", "Troubleshooting", "⭐ About",
                       "openHelp('about')", "KirraNVR 0.3.12",
                       "Rasel Mahmud", "Ashi", "Arizrah",
                       "github.com/KirraSyncAU/KirraNVR",
                       "github.com/KirraSyncAU\"",
                       "KirraNVR/releases", "KirraNVR/issues",
                       "What's new in 0.3.7", "MIT licence",
                       "KirraSyncAU@gmail.com", "Copy system info",
                       "copySysInfo", "navigator.userAgent"):
            self.assertIn(needle, page)
        # No separate About top tab / Settings About subtab
        self.assertNotIn("data-tab=about", page)
        self.assertNotIn("data-stab=about", page)
        # Copy-system-info must not include secrets
        start = page.index("async function copySysInfo")
        fn = page[start:start + 700]
        for secret in ("token", "password", "agentTokens", "cameras"):
            self.assertNotIn(secret, fn.lower().replace(
                "no tokens, passwords or camera credentials", ""))
    def test_agent_and_tray_about(self):
        root = Path(__file__).resolve().parent.parent
        agent = (root / "agent" / "kirranvr_agent.py").read_text()
        self.assertIn("About KirraNVR Desktop Agent", agent)
        self.assertIn("github.com/KirraSyncAU/KirraNVR", agent)
        tray = (root / "agent" / "windows-installer"
                / "KirraNVRAgentTray.ps1").read_text()
        self.assertIn("About KirraNVR Agent", tray)
        self.assertIn("Rasel Mahmud", tray)

class TokenPanelPairingTests(unittest.TestCase):
    def setUp(self):
        app.DEMO=True
        app._DEMO_CFG={"cameras":[],"nvrs":[],"agent_tokens":[],"agent_pairing":[],
            "audit":[],"storage_path":"/tmp/nvr","retention_days":14,
            "alerts":{},"oidc":{},"users":{}}
        app.REVEAL_ATTEMPTS.clear(); app.PAIR_ATTEMPTS.clear()
        app.AGENT_LIVE.clear()
        r=app.agent_token_action({"action":"create","label":"Study PC"})
        self.plain=r["token"]; self.id=r["agent_token"]["id"]
    def test_encrypted_at_rest_and_reveal_demo_password(self):
        cfg=app.load_config()
        self.assertNotIn(self.plain,str(cfg))
        self.assertTrue(cfg["agent_tokens"][0]["token_enc"].startswith("v1:"))
        bad=app.agent_token_action({"action":"reveal","id":self.id,"password":"no"})
        self.assertFalse(bad["ok"]); self.assertNotIn(self.plain,str(bad))
        ok=app.agent_token_action({"action":"reveal","id":self.id,"password":"demo"})
        self.assertTrue(ok["ok"]); self.assertEqual(ok["token"],self.plain)
        self.assertEqual(ok["auto_hide_s"],60)
        audit=str(app.load_config()["audit"])
        self.assertIn("agent_token_reveal",audit); self.assertNotIn(self.plain,audit)
    def test_reveal_own_admin_and_sso_confirm(self):
        cfg=app.load_config()
        cfg["users"]={"rasel":{**app.hash_password("correct horse"),"role":"admin"}}
        app.save_config(cfg)
        sess={"username":"rasel","role":"admin","source":"kirranvr"}
        self.assertFalse(app.agent_token_action(
            {"action":"reveal","id":self.id,"password":"wrong"},sess)["ok"])
        self.assertTrue(app.agent_token_action(
            {"action":"reveal","id":self.id,"password":"correct horse"},sess)["ok"])
        cfg=app.load_config(); cfg["users"]={}; app.save_config(cfg)
        app.DEMO=False
        try:
            sso={"username":"rasel","role":"admin","source":"kirranas-oidc"}
            # load/save still demo store? DEMO False reads disk; patch
            orig=(app.load_config,app.save_config)
            store=app._DEMO_CFG
            app.load_config=lambda: store; app.save_config=lambda c: None
            try:
                self.assertEqual(app.reveal_mode(store,sso),"sso-confirm")
                self.assertFalse(app.verify_admin_reveal(store,sso,"password"))
                self.assertTrue(app.verify_admin_reveal(store,sso,"SHOW TOKEN"))
            finally:
                app.load_config,app.save_config=orig
        finally:
            app.DEMO=True
    def test_reveal_rate_limit_and_legacy_cannot_show(self):
        cfg=app.load_config()
        cfg["agent_tokens"].append({"id":"legacy1","label":"Old","hash":"x",
            "created":"","last_seen":"","hostname":"","os":"",
            "agent_version":"","cameras":[]})
        app.save_config(cfg)
        r=app.agent_token_action({"action":"reveal","id":"legacy1","password":"demo"})
        self.assertFalse(r["ok"]); self.assertIn("cannot be shown",r["error"])
        for _ in range(5):
            app.agent_token_action({"action":"reveal","id":self.id,"password":"no"})
        r=app.agent_token_action({"action":"reveal","id":self.id,"password":"demo"})
        self.assertFalse(r["ok"]); self.assertIn("Too many",r["error"])
    def test_rotate_invalidates_old(self):
        other=app.agent_token_action({"action":"create","label":"Other PC"})
        r=app.agent_token_action({"action":"rotate","id":self.id})
        # unique per desktop: rotating one leaves the other working
        self.assertIsNotNone(app.authenticate_agent(
            app.load_config(),other["token"]))
        self.assertTrue(r["ok"]); self.assertNotEqual(r["token"],self.plain)
        cfg=app.load_config()
        self.assertIsNone(app.authenticate_agent(cfg,self.plain))
        self.assertIsNotNone(app.authenticate_agent(cfg,r["token"]))
        self.assertNotIn(r["token"],str(cfg))
    def test_panel_info_always_visible_fields(self):
        info=app.agent_panel_info(app.load_config(),"https://nas:8448",
                                  {"username":"demo","source":"kirranvr"})
        self.assertEqual(info["agent_url"],"https://nas:8448")
        self.assertEqual(info["agent_endpoint"],"https://nas:8448/api/agent")
        self.assertEqual(info["port"],"8448"); self.assertEqual(info["token_count"],1)
        self.assertIn("Each desktop gets its own token",info["warning"])
        self.assertIn("do not copy another desktop",info["warning"])
        for k in ("hostname","lan_ip","last_used","status","reveal_mode"):
            self.assertIn(k,info)
        for needle in ("Pair new desktop (collect token)","Show existing",
                       "Generate NEW (replaces existing)","agentUrl",
                       "agentPanelDetails","Each desktop gets its own token",
                       "desktop-agent","openAgentPanel","127.0.0.1:8771"):
            self.assertIn(needle,app.PAGE)
    def test_pairing_collect_expire_reuse(self):
        r=app.agent_token_action({"action":"pair_create","label":"Laptop"},
                                 base_url="https://nas:8448")
        self.assertTrue(r["ok"]); code=r["pairing_code"]
        self.assertRegex(code,r"^[A-Z2-9]{4}-[A-Z2-9]{4}$")
        self.assertNotIn(code.replace("-",""),str(app.load_config()["agent_pairing"]))
        bad,c=app.agent_pair({"code":"AAAA-AAAA"},"1.2.3.4","https://nas:8448")
        self.assertEqual(c,403)
        ok,c=app.agent_pair({"code":code.lower(),"hostname":"laptop-1",
                             "os":"Windows 11","agent_version":"0.3.0"},
                            "1.2.3.4","https://nas:8448")
        self.assertEqual(c,200); self.assertTrue(ok["ok"])
        self.assertIsNotNone(app.authenticate_agent(app.load_config(),ok["token"]))
        self.assertNotEqual(ok["token"],self.plain)  # own token per desktop
        self.assertNotIn(ok["token"],str(app.load_config()))
        again,c=app.agent_pair({"code":code},"1.2.3.4","https://nas:8448")
        self.assertEqual(c,403)  # single use
        r2=app.agent_token_action({"action":"pair_create","label":"Old"})
        expired,c=app.agent_pair({"code":r2["pairing_code"]},"5.6.7.8",
                                 "https://nas:8448",
                                 now=__import__("time").time()+601)
        self.assertEqual(c,403)
        audit=str(app.load_config()["audit"])
        self.assertIn("agent_pair_redeem",audit)
        self.assertNotIn(ok["token"],audit)
    def test_pairing_rate_limit(self):
        for _ in range(10):
            app.agent_pair({"code":"AAAA-AAAA"},"9.9.9.9","https://nas")
        r,c=app.agent_pair({"code":"AAAA-AAAA"},"9.9.9.9","https://nas")
        self.assertEqual(c,429)

class AgentLoopbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib.util
        path=Path(__file__).resolve().parent.parent/"agent"/"kirranvr_agent.py"
        spec=importlib.util.spec_from_file_location("kirranvr_agent_web",path)
        cls.agent=importlib.util.module_from_spec(spec); spec.loader.exec_module(cls.agent)
    def _ui(self,td):
        return self.agent.AgentWebUI(Path(td)/"kirranvr-agent.json")
    def test_loopback_bind_and_host_check(self):
        import tempfile
        self.assertEqual(self.agent.LOOPBACK_HOST,"127.0.0.1")
        self.assertEqual(self.agent.LOOPBACK_PORT,8771)
        self.assertTrue(self.agent._host_is_loopback("127.0.0.1:8771"))
        self.assertTrue(self.agent._host_is_loopback("localhost:8771"))
        self.assertFalse(self.agent._host_is_loopback("192.168.1.5:8771"))
        self.assertFalse(self.agent._host_is_loopback("evil.example"))
        with tempfile.TemporaryDirectory() as td:
            ui=self._ui(td); srv=self.agent.make_web_server(ui,port=0)
            try:
                self.assertEqual(srv.server_address[0],"127.0.0.1")
            finally:
                srv.server_close()
    def test_local_code_session_csrf_and_masked_token(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            ui=self._ui(td)
            self.assertIsNone(ui.exchange_code("wrong"))
            sid=ui.exchange_code(ui.local_code)
            self.assertTrue(sid)
            # code rotated: old code cannot be reused (history-safe)
            csrf=ui.csrf_for(sid)
            self.assertTrue(ui.check_csrf(sid,csrf))
            self.assertFalse(ui.check_csrf(sid,"wrong"))
            self.assertFalse(ui.check_csrf("nosession",csrf))
            ui.cfg.update(server="https://nas:8448",token="knvr_agent_SECRETVALUE")
            page=ui.render(csrf)
            self.assertNotIn("SECRETVALUE",page)
            self.assertIn("token saved",page)
            for needle in ("Collect token","pairing code","Paste","Detect cameras",
                           "I confirm","CAMERA LIVE","Paused","Help",
                           "About","127.0.0.1","Open KirraNVR token page",
                           "#desktop-agent"):
                self.assertIn(needle,page)
    def test_pair_action_saves_token_not_displayed(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            ui=self._ui(td)
            class FakeClient:
                def __init__(self,*a): pass
                def pair(self,code,label):
                    assert code=="ABCD-EFGH"
                    return 200,{"ok":True,"token":"knvr_agent_COLLECTED"}
            orig=self.agent.KirraClient; self.agent.KirraClient=FakeClient
            try:
                ok,msg=ui.dispatch("pair",{"server":"https://nas:8448",
                    "pairing_code":"ABCD-EFGH","label":"Laptop"})
            finally:
                self.agent.KirraClient=orig
            self.assertTrue(ok); self.assertNotIn("COLLECTED",msg)
            saved=self.agent.load_agent_config(ui.config_path)
            self.assertEqual(saved["token"],"knvr_agent_COLLECTED")
            self.assertNotIn("COLLECTED",ui.render("csrf"))
    def test_detect_confirm_requires_checkbox(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            ui=self._ui(td)
            ui.cfg.update(server="https://nas:8448",token="x")
            ui.devices=[{"device_id":"opencv:0","name":"Camera 0",
                         "kind":"opencv","index":0}]
            ok,msg=ui.dispatch("confirm_start",{"device_id":"opencv:0"})
            self.assertFalse(ok); self.assertIn("confirmation",msg)
            self.assertIsNone(ui.runner)
            # detect mock
            orig=self.agent.detect_cameras
            self.agent.detect_cameras=lambda: ui.devices
            try:
                ok,msg=ui.dispatch("detect",{})
            finally:
                self.agent.detect_cameras=orig
            self.assertTrue(ok); self.assertIn("Found 1",msg)

class ReconnectIdentityTests(unittest.TestCase):
    """Same PC reconnect: never duplicate camera/recordings."""
    def setUp(self):
        app.DEMO=True
        app._DEMO_CFG={"cameras":[],"nvrs":[],"agent_tokens":[],
            "agent_pairing":[],"audit":[],"layout":{"order":[],"cols":2},
            "storage_path":"/tmp/nvr","retention_days":14,"alerts":{},
            "oidc":{},"users":{}}
        app.REVEAL_ATTEMPTS.clear(); app.PAIR_ATTEMPTS.clear()
        app.AGENT_LIVE.clear(); app.DESKTOP_FRAMES.clear()
        r=app.agent_token_action({"action":"create","label":"Study PC"})
        self.plain=r["token"]; self.id=r["agent_token"]["id"]
        self.rec=app.authenticate_agent(app.load_config(),self.plain)
    def _reg(self,rec,agent_id="install-1",hostname="study-pc",
             device_id="dshow:HD Webcam",name="Study webcam"):
        return app.agent_register(rec,{
            "agent_id":agent_id,"hostname":hostname,"os":"Windows 11",
            "agent_version":"0.3.0","confirmed":True,
            "cameras":[{"device_id":device_id,"name":name,
                        "location":"Study","record":True}]})
    def test_same_token_new_agent_id_no_duplicate_preserves(self):
        r,c=self._reg(self.rec); self.assertEqual(c,200)
        cam=app.load_config()["cameras"][0]
        # user renamed + tuned recording; layout points at camera id
        cfg=app.load_config()
        cfg["cameras"][0].update(name="My Study Cam",record_mode="schedule",
                                 record_dir="StudyCam",retention_days=30)
        cfg["layout"]["order"]=[cam["id"]]; app.save_config(cfg)
        # delete-data reinstall: new agent_id, same revealed token
        rec=app.authenticate_agent(app.load_config(),self.plain)
        r,c=self._reg(rec,agent_id="install-2-fresh")
        self.assertEqual(c,200)
        cams=app.load_config()["cameras"]
        self.assertEqual(len(cams),1)
        self.assertEqual(cams[0]["id"],cam["id"])
        self.assertEqual(cams[0]["name"],"My Study Cam")
        self.assertEqual(cams[0]["record_mode"],"schedule")
        self.assertEqual(cams[0]["record_dir"],"StudyCam")
        self.assertEqual(cams[0]["agent_id"],"install-2-fresh")
        self.assertEqual(app.load_config()["layout"]["order"],[cam["id"]])
        self.assertIn("agent_camera_reconnect",
                      str(app.load_config()["audit"]))
    def test_reconnect_code_returns_existing_token_single_use(self):
        self._reg(self.rec)
        cam_id=app.load_config()["cameras"][0]["id"]
        r=app.agent_token_action({"action":"reconnect_create","id":self.id},
                                 base_url="https://nas:8448")
        self.assertTrue(r["ok"]); self.assertEqual(r["kind"],"reconnect")
        self.assertIn("Reconnect",r["message"])
        ok,c=app.agent_pair({"code":r["pairing_code"],
                             "hostname":"study-pc","os":"Windows 11",
                             "agent_version":"0.3.0"},
                            "1.2.3.4","https://nas:8448")
        self.assertEqual(c,200); self.assertEqual(ok["kind"],"reconnect")
        self.assertEqual(ok["token"],self.plain)  # existing, not new
        self.assertEqual(len(app.load_config()["agent_tokens"]),1)
        again,c=app.agent_pair({"code":r["pairing_code"]},
                               "1.2.3.4","https://nas:8448")
        self.assertEqual(c,403)  # single use
        rec=app.authenticate_agent(app.load_config(),ok["token"])
        r2,c=self._reg(rec,agent_id="install-3-fresh")
        self.assertEqual(c,200)
        self.assertEqual(len(app.load_config()["cameras"]),1)
        self.assertEqual(r2["cameras"][0]["id"],cam_id)
        self.assertIn("agent_reconnect_redeem",
                      str(app.load_config()["audit"]))
        self.assertNotIn(self.plain,str(app.load_config()["audit"]))
    def test_reconnect_legacy_rotates_same_record_no_duplicate(self):
        self._reg(self.rec)
        cam_id=app.load_config()["cameras"][0]["id"]
        cfg=app.load_config()
        cfg["agent_tokens"][0].pop("token_enc",None)  # legacy hash-only
        app.save_config(cfg)
        r=app.agent_token_action({"action":"reconnect_create","id":self.id})
        ok,c=app.agent_pair({"code":r["pairing_code"],
                             "hostname":"study-pc"},"1.2.3.4","https://nas")
        self.assertEqual(c,200); self.assertTrue(ok["rotated"])
        self.assertNotEqual(ok["token"],self.plain)
        self.assertIsNone(app.authenticate_agent(app.load_config(),self.plain))
        rec=app.authenticate_agent(app.load_config(),ok["token"])
        self.assertEqual(rec["id"],self.id)  # same record/token_id
        r2,c=self._reg(rec,agent_id="install-4-fresh")
        self.assertEqual(c,200)
        self.assertEqual(len(app.load_config()["cameras"]),1)
        self.assertEqual(r2["cameras"][0]["id"],cam_id)
    def test_pair_new_same_pc_active_conflict_no_duplicate(self):
        self._reg(self.rec)
        # user mistakenly pairs same PC as a NEW desktop
        pr=app.agent_token_action({"action":"pair_create","label":"Study PC"})
        ok,c=app.agent_pair({"code":pr["pairing_code"],
                             "hostname":"study-pc"},"1.2.3.4","https://nas")
        self.assertEqual(c,200)
        rec2=app.authenticate_agent(app.load_config(),ok["token"])
        r,c=self._reg(rec2,agent_id="install-5-fresh")
        self.assertEqual(c,409); self.assertEqual(r["error"],"desktop_conflict")
        self.assertIn("Reconnect this PC",r["message"])
        self.assertIn("Study PC",r["message"])
        self.assertEqual(len(app.load_config()["cameras"]),1)
    def test_revoked_old_pair_new_reassigns_same_camera(self):
        self._reg(self.rec)
        cam_id=app.load_config()["cameras"][0]["id"]
        app.agent_token_action({"action":"revoke","id":self.id})
        pr=app.agent_token_action({"action":"pair_create",
                                   "label":"Study PC replacement"})
        ok,c=app.agent_pair({"code":pr["pairing_code"],
                             "hostname":"study-pc"},"1.2.3.4","https://nas")
        self.assertEqual(c,200)
        rec2=app.authenticate_agent(app.load_config(),ok["token"])
        r,c=self._reg(rec2,agent_id="install-6-fresh")
        self.assertEqual(c,200)
        cams=app.load_config()["cameras"]
        self.assertEqual(len(cams),1)
        self.assertEqual(cams[0]["id"],cam_id)  # recordings preserved
        self.assertEqual(cams[0]["agent_token_id"],rec2["id"])
        self.assertEqual(cams[0]["agent_id"],"install-6-fresh")
    def test_reconnect_bound_device_id_changed(self):
        self._reg(self.rec)
        cam_id=app.load_config()["cameras"][0]["id"]
        r=app.agent_token_action({"action":"reconnect_create","id":self.id})
        ok,c=app.agent_pair({"code":r["pairing_code"],
                             "hostname":"study-pc"},"1.2.3.4","https://nas")
        self.assertEqual(c,200)
        rec=app.authenticate_agent(app.load_config(),ok["token"])
        # driver enumeration changed device_id format after reinstall
        r2,c=self._reg(rec,agent_id="install-7-fresh",
                       device_id="opencv:0",name="Study webcam")
        self.assertEqual(c,200)
        cams=app.load_config()["cameras"]
        self.assertEqual(len(cams),1)
        self.assertEqual(cams[0]["id"],cam_id)
        self.assertEqual(cams[0]["agent_device_id"],"opencv:0")
    def test_reconnect_ui_wording(self):
        for needle in ("Reconnect this PC","reconnectDesktop",
                       "Connection lost","kept data",
                       "Generate NEW</b> only if the token is",
                       "no\nduplicate","Already belongs"):
            self.assertIn(needle.replace("\n"," "),app.PAGE.replace("\n"," "))
        agent=(Path(__file__).resolve().parent.parent/"agent"/
               "kirranvr_agent.py").read_text()
        for needle in ("Reconnect this PC","auto-reconnects",
                       "existing token collected","no duplicate"):
            self.assertIn(needle,agent)

class PageJavaScriptSyntaxTests(unittest.TestCase):
    def test_page_script_parses(self):
        # Regression 30 Dec 2026: an unescaped apostrophe in a JS string
        # broke every tab handler on the page. Parse the real script.
        import re, shutil, subprocess, tempfile
        scripts=re.findall(r"<script>(.*?)</script>",app.PAGE,re.S)
        self.assertTrue(scripts)
        node=shutil.which("node")
        if not node: self.skipTest("node not available")
        with tempfile.NamedTemporaryFile("w",suffix=".js",delete=False) as f:
            f.write("\n".join(scripts)); path=f.name
        r=subprocess.run([node,"--check",path],capture_output=True,text=True)
        self.assertEqual(r.returncode,0,r.stderr)

class UserManagementTests(unittest.TestCase):
    """Rasel 30 Dec 2026: KirraNVR user management; KirraNAS SSO user
    (identity/role/per-app ACL) applies automatically when accessed
    via KirraNAS, own users still work without SSO."""
    def setUp(self):
        app.DEMO=True
        app._DEMO_CFG={"cameras":[],"users":{},"sso_users":{},"setup_done":True,
            "storage_path":"/tmp/nvr","retention_days":14,"alerts":{},"oidc":{},"audit":[]}
        self.admin={"username":"Rasel","role":"admin","source":"kirranvr"}
    def test_create_roles_case_insensitive_password_case_sensitive(self):
        r=app.user_action({"action":"create","username":"Family","role":"viewer",
                           "password":"BlueRiver9!"},self.admin)
        self.assertTrue(r["ok"],r)
        cfg=app.load_config()
        self.assertEqual(app.own_user_auth(cfg,"FAMILY","BlueRiver9!"),"viewer")
        self.assertIsNone(app.own_user_auth(cfg,"family","blueriver9!"))
        dup=app.user_action({"action":"create","username":"FAMILY","role":"admin",
                             "password":"BlueRiver9!"},self.admin)
        self.assertFalse(dup["ok"])
    def test_non_admin_cannot_manage_users(self):
        for role in ("viewer","operator","user"):
            r=app.user_action({"action":"list"},{"username":"x","role":role})
            self.assertFalse(r["ok"],role)
    def test_update_disable_reset_delete_and_audit(self):
        app.user_action({"action":"create","username":"op1","role":"operator",
                         "password":"BlueRiver9!"},self.admin)
        r=app.user_action({"action":"update","username":"OP1","role":"viewer"},self.admin)
        self.assertTrue(r["ok"],r)
        app.user_action({"action":"update","username":"op1","disabled":True},self.admin)
        self.assertIsNone(app.own_user_auth(app.load_config(),"op1","BlueRiver9!"))
        app.user_action({"action":"update","username":"op1","disabled":False},self.admin)
        app.user_action({"action":"reset_password","username":"op1",
                         "password":"NewPass99"},self.admin)
        self.assertEqual(app.own_user_auth(app.load_config(),"op1","NewPass99"),"viewer")
        self.assertTrue(app.user_action({"action":"delete","username":"op1"},self.admin)["ok"])
        actions=[a["action"] for a in app.load_config()["audit"]]
        for a in ("user_create","user_update","user_password_reset","user_delete"):
            self.assertIn(a,actions)
    def test_last_admin_and_self_protection(self):
        app.user_action({"action":"create","username":"rasel","role":"admin",
                         "password":"BlueRiver9!"},self.admin)
        self.assertFalse(app.user_action(
            {"action":"delete","username":"rasel"},self.admin)["ok"])
        self.assertFalse(app.user_action(
            {"action":"update","username":"rasel","role":"viewer"},self.admin)["ok"])
        other={"username":"boss","role":"admin"}
        self.assertFalse(app.user_action(
            {"action":"delete","username":"rasel"},other)["ok"])  # last admin
    def test_sso_role_mapping_and_acl_deny(self):
        self.assertEqual(app.sso_role_from_claims({"groups":["admin"]}),"admin")
        self.assertEqual(app.sso_role_from_claims({"groups":["users"]}),"viewer")
        self.assertEqual(app.sso_role_from_claims({"groups":["operator"]}),"operator")
        self.assertIsNone(app.sso_role_from_claims(
            {"groups":["admin"],"kirranas_app_acl":"deny"}))
    def test_sso_user_listed_kirranas_managed_not_editable(self):
        cfg=app.load_config()
        app.record_sso_user(cfg,"Azmery","viewer",["users"]); app.save_config(cfg)
        users=app.public_users(app.load_config())
        sso=[u for u in users if u["username"]=="azmery"][0]
        self.assertEqual(sso["managed_by"],"KirraNAS"); self.assertFalse(sso["editable"])
        for act in ("update","delete","reset_password"):
            r=app.user_action({"action":act,"username":"azmery","role":"admin",
                               "password":"BlueRiver9!"},self.admin)
            self.assertFalse(r["ok"],act); self.assertIn("KirraNAS",r["error"])
    def test_role_ranks_viewer_read_only(self):
        self.assertTrue(app.can({"role":"viewer"},"viewer"))
        self.assertFalse(app.can({"role":"viewer"},"operator"))
        self.assertFalse(app.can({"role":"user"},"admin"))  # legacy user=viewer
        self.assertTrue(app.can({"role":"operator"},"operator"))
        self.assertFalse(app.can({"role":"operator"},"admin"))
        self.assertTrue(app.can({"role":"admin"},"admin"))
    def test_users_ui_present(self):
        for tok in ("👥 Users","stab-users","KirraNAS-managed","createUser",
                    "Viewer (read-only)","/api/users"):
            self.assertIn(tok,app.PAGE)
