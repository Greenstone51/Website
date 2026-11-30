"""Guard against regressions to whole-file Blob downloads."""
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class DownloadFrontendTests(unittest.TestCase):
    def test_single_file_downloads_are_native_browser_requests(self):
        for template in (
            "templates/download.html",
            "templates/multimedia_download.html",
            "templates/mmag_download.html",
        ):
            content = (ROOT / template).read_text(encoding="utf-8")
            with self.subTest(template=template):
                self.assertNotIn("response.blob()", content)
                self.assertNotIn("createObjectURL", content)
                self.assertIn("link.click()", content)

    def test_text_previews_request_only_a_small_range(self):
        for template in (
            "templates/download.html",
            "templates/multimedia_download.html",
            "templates/mmag_download.html",
        ):
            content = (ROOT / template).read_text(encoding="utf-8")
            with self.subTest(template=template):
                self.assertIn("bytes=0-16383", content)


if __name__ == "__main__":
    unittest.main()
