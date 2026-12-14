"""FastAPI HTTP and security tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app
from tests.test_renderer_and_pipeline import make_synthetic_video


class TestApi(unittest.TestCase):
    def test_health_and_video_catalog_and_security(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            demo_dir = root / "demo"
            demo_dir.mkdir()
            make_synthetic_video(demo_dir / "cam1.mp4", frames=8, fps=4)

            app = create_app(
                outputs_dir=root / "outputs",
                demo_dir=demo_dir,
                trusted_origins=("http://127.0.0.1:8080",),
            )
            client = TestClient(app)

            r_root = client.get("/")
            self.assertEqual(r_root.status_code, 200)
            self.assertEqual(r_root.headers["x-frame-options"], "DENY")
            self.assertEqual(r_root.headers["x-content-type-options"], "nosniff")
            self.assertIn("content-security-policy", r_root.headers)

            r_health = client.get("/api/health")
            self.assertEqual(r_health.status_code, 200)
            self.assertEqual(r_health.json()["status"], "ok")

            r_list = client.get("/api/videos")
            self.assertEqual(r_list.status_code, 200)
            videos = r_list.json()["videos"]
            self.assertEqual(len(videos), 1)
            self.assertEqual(videos[0]["video_key"], "demo/cam1.mp4")

            r_frame = client.get("/api/videos/demo/cam1.mp4/frame?second=0.2")
            self.assertEqual(r_frame.status_code, 200)
            self.assertTrue(r_frame.content.startswith(b"\xff\xd8"))

            r_forbid = client.post(
                "/api/jobs",
                headers={"Origin": "https://evil.example"},
                json={
                    "video_key": "demo/cam1.mp4",
                    "polygon": [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9]],
                },
            )
            self.assertEqual(r_forbid.status_code, 403)

            r_bad_ext = client.post(
                "/api/videos/upload?filename=malware.exe",
                content=b"not-a-video",
            )
            self.assertEqual(r_bad_ext.status_code, 400)

            raw_mp4 = (demo_dir / "cam1.mp4").read_bytes()
            r_up = client.post(
                "/api/videos/upload?filename=street_test.mp4",
                content=raw_mp4,
            )
            self.assertEqual(r_up.status_code, 200)
            up_key = r_up.json()["video_key"]
            self.assertTrue(up_key.startswith("upload/street_test_"))


if __name__ == "__main__":
    unittest.main()
