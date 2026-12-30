import pathlib, re, unittest
ROOT=pathlib.Path(__file__).resolve().parent.parent
class SilentWindowsTests(unittest.TestCase):
    def test_every_agent_subprocess_silent(self):
        s=(ROOT/"agent/kirranvr_agent.py").read_text()
        self.assertIn("CREATE_NO_WINDOW = 0x08000000",s)
        self.assertIn("SW_HIDE",s)
        for m in re.finditer(r"subprocess\.(run|Popen)\(",s):
            self.assertIn("silent_kwargs()",s[m.start():m.start()+450],s[m.start():m.start()+200])
    def test_ffmpeg_stderr_to_programdata_log(self):
        s=(ROOT/"agent/kirranvr_agent.py").read_text()
        self.assertIn("kirranvr-agent-ffmpeg.log",s)
        self.assertNotIn("stderr=subprocess.DEVNULL",s)
    def test_tray_and_installer_hidden(self):
        tray=(ROOT/"agent/windows-installer/KirraNVRAgentTray.ps1").read_text()
        self.assertIn("Start-Process $exe -WindowStyle Hidden",tray)
        self.assertIn("-Verb RunAs -WindowStyle Hidden",tray)
        iss=(ROOT/"agent/windows-installer/KirraNVRAgent.iss").read_text()
        self.assertIn("runhidden",iss); self.assertIn("SW_HIDE",iss)
        wxs=(ROOT/"agent/windows-installer/KirraNVRAgent.wxs").read_text()
        for line in wxs.splitlines():
            if "ExeCommand=" in line and any(c in line for c in ("schtasks.exe /End","schtasks.exe /Run","taskkill")):
                self.assertIn("-WindowStyle Hidden",line,line)
    def test_hidden_task(self):
        s=(ROOT/"agent/kirranvr_agent.py").read_text()
        self.assertIn("New-ScheduledTaskSettingsSet -Hidden",s)
if __name__=="__main__": unittest.main()
