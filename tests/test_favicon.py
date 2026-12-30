import importlib.util, pathlib, unittest
ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("kirranvr_app", ROOT / "app.py")
app = importlib.util.module_from_spec(spec); spec.loader.exec_module(app)

class FaviconTests(unittest.TestCase):
    def test_links_cache_busted_all_pages(self):
        links = app.favicon_links()
        for needle in ("/favicon.ico?v=" + app.VERSION, "/favicon.svg?v=",
                       "/favicon-32.png?v=", "/favicon-16.png?v=",
                       "/apple-touch-icon.png?v=", 'rel="apple-touch-icon"'):
            self.assertIn(needle, links)
        self.assertIn(links, app.PAGE)
        self.assertNotIn("__FAVICON__", app.PAGE)
        self.assertIn(links, app.login_page())
        self.assertIn(links, app.setup_page())
    def test_icon_bytes_valid(self):
        ico = app.favicon_bytes("/favicon.ico")
        self.assertEqual(ico[:4], b"\x00\x00\x01\x00")  # ICO magic
        for path in ("/favicon-32.png", "/favicon-16.png", "/apple-touch-icon.png"):
            self.assertEqual(app.favicon_bytes(path)[:8], b"\x89PNG\r\n\x1a\n", path)
        self.assertIn(b"<svg", app.favicon_bytes("/favicon.svg"))
        self.assertIn(b"#f5c542", app.favicon_bytes("/favicon.svg"))
    def test_agent_and_docs_have_icon(self):
        agent = (ROOT / "agent/kirranvr_agent.py").read_text()
        self.assertIn('rel="icon"', agent)
        docs = (ROOT / "docs/index.html").read_text()
        self.assertIn("data:image/svg+xml", docs)
        self.assertIn("apple-touch-icon", docs)
    def test_assets_present(self):
        for name in ("favicon.ico", "favicon-32.png", "apple-touch-icon.png", "icon.svg"):
            self.assertTrue((ROOT / "assets" / name).stat().st_size > 100, name)
if __name__ == "__main__":
    unittest.main()
