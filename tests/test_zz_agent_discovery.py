import importlib.util, json, os, sys, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent
os.environ["KIRRANVR_HOME"]=tempfile.mkdtemp()
spec=importlib.util.spec_from_file_location("kirranvr_app",ROOT/"app.py")
app=importlib.util.module_from_spec(spec); spec.loader.exec_module(app)
spec2=importlib.util.spec_from_file_location("kirranvr_agent",ROOT/"agent"/"kirranvr_agent.py")
agent=importlib.util.module_from_spec(spec2); spec2.loader.exec_module(agent)

class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        app.AGENT_LIVE.clear()
        cfg={"cameras":[],"agent_tokens":[],"users":{},"alerts_log":[]}
        app.save_config(cfg)
        self.cfg,self.plain=None,None
        cfg=app.load_config()
        rec,self.plain=app.create_agent_token(cfg,"Study PC")
        app.save_config(cfg); self.rec=rec
    def test_unconfirmed_register_becomes_pending_then_approve(self):
        data={"agent_id":"abc12345xyz","hostname":"STUDY-PC","os":"Windows 11",
              "agent_version":"0.3.4","confirmed":False,
              "cameras":[{"device_id":"dshow:Cam","name":"Integrated Camera"}]}
        result,code=app.agent_register(self.rec,data,"192.168.11.50")
        self.assertEqual(code,403); self.assertEqual(result["error"],"confirmation_required")
        cfg=app.load_config(); pub=app.public_agent_token(cfg["agent_tokens"][0],cfg)
        self.assertEqual(pub["pairing_status"],"pending")
        self.assertEqual(pub["pending_cameras"][0]["name"],"Integrated Camera")
        self.assertEqual(pub["ip"],"192.168.11.50")
        self.assertIn("Approve",pub["next_step"])
        r=app.approve_agent_camera(cfg,self.rec["id"],"dshow:Cam")
        self.assertTrue(r["ok"],r)
        cfg=app.load_config()
        cams=[c for c in cfg["cameras"] if c.get("source_type")=="desktop_agent"]
        self.assertEqual(len(cams),1); self.assertTrue(cams[0]["enabled"])
        self.assertTrue(cams[0]["approved_in_nvr"])
        pub=app.public_agent_token(cfg["agent_tokens"][0],cfg)
        self.assertEqual(pub["pending_cameras"],[])
        self.assertEqual(pub["cameras_detail"][0]["name"],"Integrated Camera")
    def test_connected_no_camera_next_step_plain(self):
        app.agent_heartbeat(self.rec,{"agent_id":"abc12345","hostname":"STUDY-PC"},"192.168.11.50")
        cfg=app.load_config(); pub=app.public_agent_token(cfg["agent_tokens"][0],cfg)
        self.assertEqual(pub["status"],"connected")
        self.assertIn("Detect cameras",pub["next_step"])
    def test_scan_merges_unpaired_and_paired(self):
        app.agent_heartbeat(self.rec,{"agent_id":"abc12345","hostname":"STUDY-PC"},"192.168.11.50")
        cfg=app.load_config()
        found=[{"hostname":"STUDY-PC","ip":"192.168.11.50","agent_id":"abc12345",
                "agent_id_short":"abc12345","cameras":["Integrated Camera"],"source":"mdns"},
               {"hostname":"LAPTOP","ip":"192.168.11.51","agent_id":"zzz99999",
                "agent_id_short":"zzz99999","cameras":["USB Cam"],"source":"mdns"}]
        out=app.scan_agents(cfg,manual_ip="192.168.11.51",
                            probe_fn=lambda ip,timeout=1: found[1],
                            mdns_fn=lambda: found)
        by={a["hostname"]:a for a in out}
        self.assertEqual(by["STUDY-PC"]["status"],"paired")
        self.assertEqual(by["LAPTOP"]["status"],"unpaired")
        self.assertIn("Pair",by["LAPTOP"]["next_step"])
    def test_mdns_packet_roundtrip_no_token(self):
        cfg={"agent_id":"abc12345xyz","token":"SECRET-TOKEN","name":"Integrated Camera"}
        pkt=agent.mdns_response_packet(cfg,[{"name":"Integrated Camera"}],"paired")
        self.assertNotIn(b"SECRET-TOKEN",pkt)
        out=app.parse_mdns_response(pkt,"192.168.11.50")
        self.assertTrue(out,out)
        self.assertEqual(out[0]["agent_id"],"abc12345xyz")
        self.assertIn("Integrated Camera",out[0]["cameras"])
    def test_identity_no_token_and_preview_dims(self):
        ident=agent.agent_identity({"agent_id":"abc","token":"SECRET"},
                                   [{"name":"Cam"}],"unpaired")
        self.assertNotIn("SECRET",json.dumps(ident))
        self.assertEqual(ident["camera_count"],1)
        # minimal JPEG SOF0 640x480
        jpeg=b"\xff\xd8\xff\xc0\x00\x11\x08\x01\xe0\x02\x80\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01\xff\xd9"
        self.assertEqual(agent.jpeg_dimensions(jpeg),(640,480))
    def test_ui_scan_preview_present(self):
        for needle in ("Search / scan network for agents","Approve / Add camera",
                       "_kirranvr-agent._tcp","Probe IP","Test frame"):
            self.assertIn(needle,app.PAGE)
        src=(ROOT/"agent"/"kirranvr_agent.py").read_text()
        for needle in ("Live preview","/preview.jpg","Pause preview",
                       "agent_identity","start_discovery"):
            self.assertIn(needle,src)
if __name__=="__main__":
    unittest.main()
