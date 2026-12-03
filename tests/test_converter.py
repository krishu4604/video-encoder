"""Automated integration tests for StarMaker Live video conversion and FastAPI API."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import app as web_app  # noqa: E402
from converter import convert_video, get_tool_paths  # noqa: E402


def _make_sample_video(
    dest: Path,
    *,
    width: int = 1280,
    height: int = 720,
    with_letterbox: bool = True,
    with_audio: bool = True,
) -> None:
    ffmpeg = get_tool_paths()["ffmpeg"]
    vf = (
        f"testsrc2=size={width}x{height - 120}:rate=30,pad={width}:{height}:0:60:black"
        if with_letterbox
        else f"testsrc2=size={width}x{height}:rate=30"
    )
    cmd = [ffmpeg, "-y", "-f", "lavfi", "-i", vf]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"]
    cmd += ["-t", "2.0", "-c:v", "libx264", "-pix_fmt", "yuv420p"]
    if with_audio:
        cmd += ["-c:a", "aac", "-b:a", "96k"]
    cmd.append(str(dest))
    subprocess.check_call(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class ConverterAndApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="sm_prep_test_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_landscape_letterboxed_blurred_fill(self) -> None:
        src = self.tmp_dir / "letterbox_1280x720.mp4"
        out = self.tmp_dir / "out_blur.mp4"
        _make_sample_video(src, width=1280, height=720, with_letterbox=True, with_audio=True)

        result = convert_video(src, out, layout_mode="blurred_fill", auto_crop=True)
        self.assertIsNotNone(result["crop_detected"])
        self.assertTrue(result["verification"]["passed"], result["verification"]["checks"])

    def test_center_crop_and_black_bars_modes(self) -> None:
        src = self.tmp_dir / "plain_1280x720.mp4"
        _make_sample_video(src, width=1280, height=720, with_letterbox=False, with_audio=True)

        for mode in ("center_crop", "black_bars"):
            out = self.tmp_dir / f"out_{mode}.mp4"
            result = convert_video(src, out, layout_mode=mode, auto_crop=False)
            self.assertTrue(result["verification"]["passed"], f"{mode}: {result['verification']['checks']}")

    def test_muted_video_gets_silent_audio_track(self) -> None:
        src = self.tmp_dir / "muted.mp4"
        out = self.tmp_dir / "out_muted.mp4"
        _make_sample_video(src, width=720, height=1280, with_letterbox=False, with_audio=False)

        result = convert_video(src, out, layout_mode="blurred_fill", auto_crop=False)
        self.assertTrue(result["verification"]["passed"], result["verification"]["checks"])

    def test_fastapi_upload_convert_download_and_delete(self) -> None:
        src = self.tmp_dir / "api_clip.mp4"
        _make_sample_video(src, width=640, height=360, with_letterbox=False, with_audio=True)

        client = TestClient(web_app.app)
        health = client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        self.assertTrue(health.json()["ffmpeg"])

        with src.open("rb") as fh:
            resp = client.post(
                "/api/jobs",
                files={"file": ("api_clip.mp4", fh, "video/mp4")},
                data={"layout_mode": "blurred_fill", "auto_crop": "true", "video_bitrate_kbps": "1300"},
            )
        self.assertEqual(resp.status_code, 202, resp.text)
        job_id = resp.json()["job"]["id"]

        try:
            deadline = time.time() + 45
            final_job = None
            while time.time() < deadline:
                poll = client.get(f"/api/jobs/{job_id}")
                self.assertEqual(poll.status_code, 200)
                final_job = poll.json()["job"]
                if final_job["stage"] in ("done", "error"):
                    break
                time.sleep(0.3)

            self.assertIsNotNone(final_job)
            self.assertEqual(final_job["stage"], "done", final_job.get("error"))
            self.assertTrue(final_job["verification"]["passed"], final_job["verification"]["checks"])

            dl = client.get(f"/api/jobs/{job_id}/download")
            self.assertEqual(dl.status_code, 200)
            self.assertGreater(len(dl.content), 10000)

            pv = client.get(f"/api/jobs/{job_id}/preview")
            self.assertEqual(pv.status_code, 200)
        finally:
            client.delete(f"/api/jobs/{job_id}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
