import sys
from pathlib import Path
import unittest

from fastapi.testclient import TestClient


BATCH_DIR = Path(__file__).resolve().parents[1]
if str(BATCH_DIR) not in sys.path:
    sys.path.insert(0, str(BATCH_DIR))

from app import app


class ManualConsoleTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_home_serves_the_manual_checklist(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("订阅检查清单", response.text)
        self.assertIn("https://play.google.com/store/account/subscriptions", response.text)

    def test_legacy_api_and_screenshot_routes_return_gone(self):
        requests = [
            ("GET", "/api"),
            ("GET", "/api/state"),
            ("POST", "/api/config"),
            ("POST", "/api/accounts/import"),
            ("POST", "/api/run/single"),
            ("POST", "/api/run/batch"),
            ("POST", "/api/open_browser"),
            ("OPTIONS", "/api/run/single"),
            ("GET", "/screenshots/example.png"),
        ]

        for method, path in requests:
            with self.subTest(method=method, path=path):
                response = self.client.request(method, path)
                self.assertEqual(response.status_code, 410)
                self.assertIn("旧接口已停用", response.json()["detail"])

    def test_api_documentation_is_disabled(self):
        for path in ("/docs", "/redoc", "/openapi.json"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)


if __name__ == "__main__":
    unittest.main()
