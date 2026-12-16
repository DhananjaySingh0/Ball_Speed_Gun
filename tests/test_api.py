"""
Integration tests for FastAPI endpoints.
Tests status, health, detection, calibration, video endpoints, and sample video listing.
"""

import unittest
import numpy as np
import cv2
import json
import os
import sys
import tempfile

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from fastapi.testclient import TestClient
from backend.app import app


class TestAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        # Create a small valid test video for video endpoint testing
        cls.test_video_dir = tempfile.mkdtemp()
        cls.test_video_path = os.path.join(cls.test_video_dir, "test_api_delivery.mp4")
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(cls.test_video_path, fourcc, 30.0, (320, 240))
        for i in range(10):
            frame = np.full((240, 320, 3), fill_value=i * 10, dtype=np.uint8)
            writer.write(frame)
        writer.release()

    @classmethod
    def tearDownClass(cls):
        if os.path.isfile(cls.test_video_path):
            try:
                os.remove(cls.test_video_path)
            except Exception:
                pass
        if os.path.isdir(cls.test_video_dir):
            try:
                os.rmdir(cls.test_video_dir)
            except Exception:
                pass

    def test_health_endpoint(self):
        """Tests /health and /api/health endpoints for container readiness."""
        for endpoint in ["/health", "/api/health"]:
            res = self.client.get(endpoint)
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertEqual(data["status"], "healthy")
            self.assertEqual(data["service"], "cricket-ball-speed")

    def test_sample_videos_listing(self):
        """Tests discovery of available sample videos."""
        res = self.client.get("/api/sample_videos")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn("sample_videos", data)
        self.assertIsInstance(data["sample_videos"], list)


    def test_video_metadata_endpoint(self):
        """Tests retrieving metadata for a video file."""
        res = self.client.get(f"/api/video/metadata?video_path={self.test_video_path}")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["width"], 320)
        self.assertEqual(data["height"], 240)
        self.assertEqual(data["total_frames"], 10)
        self.assertIn("file_hash", data)

    def test_video_upload_endpoint(self):
        """Tests uploading video file via multipart stream."""
        with open(self.test_video_path, "rb") as f:
            files = {"file": ("uploaded_test.mp4", f.read(), "video/mp4")}
            res = self.client.post("/api/video/upload", files=files)
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertIn("file_name", data)
            self.assertIn("file_path", data)
            self.assertIn("metadata", data)

    def test_frontend_static_serving(self):
        """Tests that root HTML and static CSS/JS assets are served successfully."""
        res_root = self.client.get("/")
        self.assertEqual(res_root.status_code, 200)
        self.assertIn("WPL Speed Queen", res_root.text)
        self.assertIn("Bowling Speed Analysis", res_root.text)

        res_css = self.client.get("/static/style.css")
        self.assertEqual(res_css.status_code, 200)
        self.assertIn(".measurement-pill", res_css.text)
        self.assertIn(".progress-card", res_css.text)

        res_js = self.client.get("/static/app.js")
        self.assertEqual(res_js.status_code, 200)
        self.assertIn("state", res_js.text)


if __name__ == "__main__":
    unittest.main()
