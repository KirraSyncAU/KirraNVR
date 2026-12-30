import pathlib, unittest, xml.etree.ElementTree as ET
import app
ROOT = pathlib.Path(__file__).resolve().parent.parent
class SourcesTests(unittest.TestCase):
    def test_sources_menu_sections(self):
        for token in ("📡 Sources","pane-sources","sourceTabs","srctab-nvrs",
                      "srctab-agents","🗄️ Other NVRs","💻 Desktop Agents",
                      "openSources('agents')","id=desktop-agent",
                      "#desktop-agent","scanAgents()","pairDesktop()"):
            self.assertIn(token, app.PAGE)
        self.assertNotIn("data-tab=nvrs", app.PAGE)
        self.assertNotIn("id=stab-agent", app.PAGE)
    def test_desktop_badge_live(self):
        self.assertIn("💻 Desktop Agent ·", app.PAGE)
    def test_version_consistent(self):
        self.assertEqual(app.VERSION, "0.3.15")
        self.assertEqual((ROOT/"VERSION").read_text().strip(), "0.3.15")
class InstallerUpgradeTests(unittest.TestCase):
    def test_inno_upgrade_detection(self):
        iss = (ROOT/"agent/windows-installer/KirraNVRAgent.iss").read_text()
        for token in ("AppId={{8B1D266F-983F-5503-AF02-E1E77F9E3B81}",
                      "DetectInstalled","DisplayVersion","CompareVersion",
                      "Downgrade to","already installed","UpgradePage",
                      "Uninstall KirraNVR Agent instead","IsSilentUpgrade",
                      "{commonappdata}\\KirraNVRAgent","PrepareToInstall",
                      "DeleteData","/VERYSILENT"):
            self.assertIn(token, iss)
    def test_inno_no_nested_brace_comment(self):
        # Regression: "{ Inno key is {AppId}_is1 ... }" ended the Pascal
        # comment at the inner brace, leaving _is1 as code ->
        # ISCC "Unknown identifier '_is1'" line 174 (BuildKit 0.3.3).
        iss = (ROOT/"agent/windows-installer/KirraNVRAgent.iss").read_text()
        code = iss.split("[Code]",1)[1]
        i=0
        while i < len(code):
            if code[i]=="'":  # skip string literal ('' = escaped quote)
                i+=1
                while i < len(code):
                    if code[i]=="'":
                        if i+1 < len(code) and code[i+1]=="'": i+=2; continue
                        break
                    i+=1
            elif code.startswith("(*",i):
                j=code.index("*)",i); i=j+2; continue
            elif code[i]=="{":
                j=code.index("}",i)
                self.assertNotIn("{", code[i+1:j],
                    "nested brace in Inno Pascal comment: "+code[i:j+1])
                i=j
            i+=1
        self.assertIn("'_is1'", iss)  # registry suffix still present as string
    def test_wxs_major_upgrade(self):
        p = ROOT/"agent/windows-installer/KirraNVRAgent.wxs"
        t = p.read_text(); ET.parse(p)
        for token in ('UpgradeCode="8b1d266f-983f-5503-af02-e1e77f9e3b81"',
                      "<MajorUpgrade","DowngradeErrorMessage","StopAgentTask",
                      "KillOldAgent","StartAgentTask","KIRRA_DELETE_DATA",
                      "ProgramData"):
            self.assertIn(token, t)
        self.assertNotIn("<Condition>", t)
if __name__ == "__main__": unittest.main()
