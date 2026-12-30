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
        self.assertEqual(app.VERSION, "0.3.3")
        self.assertEqual((ROOT/"VERSION").read_text().strip(), "0.3.3")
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
