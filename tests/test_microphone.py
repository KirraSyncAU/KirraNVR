import importlib.util, json, os, pathlib, sys, tempfile, unittest
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "agent"))
os.environ.setdefault("KIRRANVR_DEMO", "1")
import app  # noqa
import kirranvr_agent as agent  # noqa

class MicrophoneTests(unittest.TestCase):
    def test_default_off(self):
        cfg = agent.load_agent_config("/tmp/kirranvr-mic-test-none.json")
        self.assertFalse(cfg["record_microphone"])
        self.assertFalse(cfg["microphone_muted"])
    def test_dshow_audio_parser(self):
        text = ('DirectShow video devices\n "Cam" (video)\n'
                'DirectShow audio devices\n "USB Mic" (audio)\n'
                '  Alternative name "@device_cm_{x}"\n')
        mics = agent.parse_dshow_audio_devices(text)
        self.assertEqual([m["name"] for m in mics], ["USB Mic"])
        self.assertEqual(agent.parse_dshow_devices(text)[0]["name"], "Cam")
    def test_avfoundation_and_pulse_parsers(self):
        text = ("AVFoundation video devices:\n[0] FaceTime\n"
                "AVFoundation audio devices:\n[0] Built-in Microphone\n")
        self.assertEqual(agent.parse_avfoundation_audio_devices(text)[0]["name"],
                         "Built-in Microphone")
        src = "1\talsa_input.usb-mic\tmodule-alsa\n2\tsink.monitor\tmodule\n"
        self.assertEqual(len(agent.parse_pactl_sources(src)), 1)
    def test_mic_cmd_pcm(self):
        cmd = agent.ffmpeg_microphone_cmd({"kind": "mic-dshow", "name": "USB Mic"})
        self.assertIn("audio=USB Mic", cmd); self.assertIn("s16le", cmd)
        self.assertIn("16000", cmd)
    def test_ui_optin_default_off(self):
        with tempfile.TemporaryDirectory() as td:
            ui = agent.AgentWebUI(str(pathlib.Path(td) / "cfg.json"))
            page = ui.render("csrf")
            self.assertIn("Record microphone", page)
            self.assertIn("default OFF", page)
            self.assertIn("Mute microphone", page)
            self.assertNotIn("name=record_microphone value=1 checked", page)
    def test_server_rejects_audio_when_off_and_muted(self):
        cfg = {"cameras": [{"id": "c1", "name": "Desk", "source_type": "desktop_agent",
                            "agent_token_id": "t1", "agent_device_id": "d1",
                            "enabled": True, "microphone_enabled": False}],
               "agent_tokens": [{"id": "t1", "label": "Desk"}]}
        orig = app.load_config; app.load_config = lambda: cfg
        try:
            r, code = app.agent_ingest_audio({"id": "t1"}, "d1", b"\x00\x00" * 100, 1)
            self.assertEqual(code, 403); self.assertIn("OFF", r["error"])
            cfg["cameras"][0]["microphone_enabled"] = True
            cfg["cameras"][0]["microphone_muted"] = True
            r, code = app.agent_ingest_audio({"id": "t1"}, "d1", b"\x00\x00" * 100, 2)
            self.assertEqual(code, 409)
            cfg["cameras"][0]["microphone_muted"] = False
            r, code = app.agent_ingest_audio({"id": "t1"}, "d1", b"\x01\x00" * 1600, 3)
            self.assertEqual(code, 200); self.assertTrue(r["mic_live"])
        finally:
            app.load_config = orig; app.DESKTOP_AUDIO.pop("c1", None)
    def test_record_cmd_aac(self):
        cmd = app.desktop_record_cmd("ffmpeg", pathlib.Path("/tmp/out"), audio=True, audio_fd=7)
        self.assertIn("pipe:7", cmd); self.assertIn("aac", cmd)
        self.assertIn("64k", cmd); self.assertNotIn("-an", cmd)
        cmd2 = app.desktop_record_cmd("ffmpeg", pathlib.Path("/tmp/out"))
        self.assertIn("-an", cmd2)
    def test_wav_header_and_page_badge(self):
        self.assertTrue(app.wav_stream_header().startswith(b"RIFF"))
        self.assertIn("MIC LIVE", app.PAGE)
        self.assertIn("audio.wav", app.PAGE)
    def test_version(self):
        self.assertEqual(app.VERSION, "0.3.11")
        self.assertEqual(agent.AGENT_VERSION, "0.3.7")

if __name__ == "__main__":
    unittest.main()
