import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urljoin

from PIL import Image

from app import create_app


class PwaIconTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.icon_path = Path(self.directory.name) / "icon.png"
        Image.new("RGBA", (400, 400), "orange").save(self.icon_path)
        with patch.dict("os.environ", {"DATABASE_URL": "sqlite://", "SECRET_KEY": "test-key"}):
            self.app = create_app()
        self.app.config.update(
            TESTING=True, LOYALTY_CONFIG_PATH=str(Path(self.directory.name) / "loyalty.json")
        )
        self.client = self.app.test_client()

    def test_manifest_and_iphone_icon_serve_the_configured_image(self):
        manifest_url = "/static/manifest.json"
        manifest_response = self.client.get(manifest_url)
        self.addCleanup(manifest_response.close)
        manifest = manifest_response.get_json()
        icon = manifest["icons"][0]
        self.assertEqual(icon["sizes"], "400x400")
        response = self.client.get(urljoin(manifest_url, icon["src"]))
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/png")
        with Image.open(io.BytesIO(response.data)) as image:
            self.assertEqual(image.size, (400, 400))
            self.assertEqual(image.getpixel((0, 0)), (255, 165, 0, 255))
        page = self.client.get("/login").get_data(as_text=True)
        self.assertIn('rel="apple-touch-icon" href="/pwa-icon.png"', page)

    def test_missing_icon_returns_404(self):
        self.icon_path.unlink()
        self.assertEqual(self.client.get("/pwa-icon.png").status_code, 404)


if __name__ == "__main__":
    unittest.main()
