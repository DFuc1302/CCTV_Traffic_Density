"""FastAPI HTTP and security tests."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from fastapi.testclient import TestClient

from app import jobs as jobs_module
from app.jobs import JobManager, sanitize_filename
from app.main import create_app
from app.security import resolve_trusted_origins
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

    def test_bug1_job_path_traversal_and_symlink_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            outputs_dir = root / "outputs"
            demo_dir = root / "demo"
            outputs_dir.mkdir()
            demo_dir.mkdir()
            # Seed files outside outputs/jobs/ that job_id=".." would resolve to.
            (outputs_dir / "summary.json").write_text('{"secret": true}', encoding="utf-8")
            (outputs_dir / "output.mp4").write_bytes(b"fake-secret-video")

            app = create_app(
                outputs_dir=outputs_dir,
                demo_dir=demo_dir,
                trusted_origins=("http://127.0.0.1:8080",),
            )
            client = TestClient(app)

            for endpoint in ("summary", "video", "download"):
                resp = client.get(f"/api/jobs/%2e%2e/{endpoint}")
                self.assertEqual(
                    resp.status_code,
                    404,
                    f"Expected 404 for /api/jobs/%2e%2e/{endpoint}, got {resp.status_code}",
                )

            manager: JobManager = app.state.manager
            with self.assertRaises(ValueError):
                manager.job_summary_path("..")
            with self.assertRaises(ValueError):
                manager.job_video_path("..")

            # Also verify symlink escape is blocked when OS allows creating symlinks.
            escaped_dir = root / "outside"
            escaped_dir.mkdir()
            secret_summary = escaped_dir / "summary.json"
            secret_summary.write_text('{"leaked": true}', encoding="utf-8")
            sym_job_dir = outputs_dir / "jobs" / "job-sym"
            sym_job_dir.mkdir(parents=True, exist_ok=True)
            sym_file = sym_job_dir / "summary.json"
            try:
                sym_file.symlink_to(secret_summary)
            except OSError:
                pass
            else:
                r_sym = client.get("/api/jobs/job-sym/summary")
                self.assertEqual(r_sym.status_code, 404)

    def test_bug2_sanitize_filename_truncates_stem_before_extension(self):
        disguised = f"{'a' * 116}.exe.mp4"
        cleaned_disguised = sanitize_filename(disguised)
        self.assertTrue(cleaned_disguised.endswith(".mp4"), f"Got {cleaned_disguised!r}")
        self.assertFalse(cleaned_disguised.endswith(".exe"), f"Got {cleaned_disguised!r}")
        self.assertLessEqual(len(cleaned_disguised), 120)

        long_name = f"{'b' * 126}.mp4"
        cleaned_long = sanitize_filename(long_name)
        self.assertTrue(cleaned_long.endswith(".mp4"), f"Got {cleaned_long!r}")
        self.assertLessEqual(len(cleaned_long), 120)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            demo_dir = root / "demo"
            demo_dir.mkdir()
            make_synthetic_video(demo_dir / "cam1.mp4", frames=6, fps=4)
            raw_mp4 = (demo_dir / "cam1.mp4").read_bytes()

            app = create_app(
                outputs_dir=root / "outputs",
                demo_dir=demo_dir,
                trusted_origins=("http://127.0.0.1:8080",),
            )
            client = TestClient(app)

            r_up = client.post(
                f"/api/videos/upload?filename={long_name}",
                content=raw_mp4,
            )
            self.assertEqual(r_up.status_code, 200)
            uploaded_key = r_up.json()["video_key"]
            self.assertTrue(uploaded_key.endswith(".mp4"))

            r_list = client.get("/api/videos")
            self.assertEqual(r_list.status_code, 200)
            keys = [v["video_key"] for v in r_list.json()["videos"]]
            self.assertIn(uploaded_key, keys)

    def test_bug3_upload_validates_and_streams_without_buffering_all_chunks(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            demo_dir = root / "demo"
            demo_dir.mkdir()
            outputs_dir = root / "outputs"

            app = create_app(
                outputs_dir=outputs_dir,
                demo_dir=demo_dir,
                trusted_origins=("http://127.0.0.1:8080",),
            )
            client = TestClient(app)

            # Case A: Bad extension must be rejected BEFORE consuming any stream chunks.
            bad_ext_consumed = 0

            async def bad_ext_stream(self_req):
                nonlocal bad_ext_consumed
                for _ in range(50):
                    bad_ext_consumed += 1
                    yield b"x" * 1024

            with mock.patch("starlette.requests.Request.stream", bad_ext_stream):
                r_bad = client.post("/api/videos/upload?filename=payload.exe", content=b"ignored")
            self.assertEqual(r_bad.status_code, 400)
            self.assertEqual(
                bad_ext_consumed,
                0,
                f"Stream should not be consumed for invalid filename, consumed {bad_ext_consumed} chunks",
            )
            self.assertEqual(list((outputs_dir / "uploads").iterdir()), [])

            # Case B: Oversize upload must abort streaming early and leave uploads/ clean.
            oversize_consumed = 0

            async def oversize_stream(self_req):
                nonlocal oversize_consumed
                for _ in range(50):
                    oversize_consumed += 1
                    yield b"y" * 1024

            with (
                mock.patch.object(jobs_module, "MAX_UPLOAD_BYTES", 1024),
                mock.patch("starlette.requests.Request.stream", oversize_stream),
            ):
                r_big = client.post("/api/videos/upload?filename=oversize.mp4", content=b"ignored")

            self.assertIn(r_big.status_code, (400, 413))
            self.assertLess(
                oversize_consumed,
                50,
                f"Upload buffered all {oversize_consumed} chunks instead of stopping early",
            )
            self.assertEqual(list((outputs_dir / "uploads").iterdir()), [])

    def test_bug4_start_job_rolls_back_state_on_persist_or_thread_failure(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            demo_dir = root / "demo"
            demo_dir.mkdir()
            make_synthetic_video(demo_dir / "cam1.mp4", frames=6, fps=4)

            manager = JobManager(outputs_dir=root / "outputs", demo_dir=demo_dir)
            polygon = [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9]]

            with mock.patch.object(manager, "_persist_job", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    manager.start_job(video_key="demo/cam1.mp4", polygon=polygon)
            self.assertFalse(manager.is_busy())
            self.assertEqual(manager.list_jobs(), [])

            with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("thread limit")):
                with self.assertRaises(RuntimeError):
                    manager.start_job(video_key="demo/cam1.mp4", polygon=polygon)
            self.assertFalse(manager.is_busy())
            self.assertEqual(manager.list_jobs(), [])

    def test_bug5_resolve_video_path_rejects_non_video_extensions(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            demo_dir = root / "demo"
            demo_dir.mkdir()
            img = np.zeros((32, 32, 3), dtype=np.uint8)
            cv2.imwrite(str(demo_dir / "private_doc.png"), img)

            app = create_app(
                outputs_dir=root / "outputs",
                demo_dir=demo_dir,
                trusted_origins=("http://127.0.0.1:8080",),
            )
            client = TestClient(app)

            r_img = client.get("/api/videos/demo/private_doc.png/frame")
            self.assertEqual(r_img.status_code, 404)

    def test_bug6_list_videos_handles_vanishing_part_file(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            demo_dir = root / "demo"
            demo_dir.mkdir()
            outputs_dir = root / "outputs"
            app = create_app(
                outputs_dir=outputs_dir,
                demo_dir=demo_dir,
                trusted_origins=("http://127.0.0.1:8080",),
            )
            client = TestClient(app)
            uploads_dir = outputs_dir / "uploads"
            make_synthetic_video(uploads_dir / "valid.mp4", frames=6, fps=4)
            part_file = uploads_dir / "transient.mp4.part"
            part_file.write_bytes(b"partial")

            orig_iterdir = Path.iterdir

            def flaky_iterdir(path_self: Path):
                entries = list(orig_iterdir(path_self))
                if path_self.resolve() == uploads_dir.resolve() and part_file.exists():
                    part_file.unlink()
                return iter(entries)

            with mock.patch.object(Path, "iterdir", flaky_iterdir):
                resp = client.get("/api/videos")
            self.assertEqual(resp.status_code, 200)
            keys = [v["video_key"] for v in resp.json()["videos"]]
            self.assertEqual(keys, ["upload/valid.mp4"])

    def test_bug7_require_trusted_origin_normalizes_origin_header(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            demo_dir = root / "demo"
            demo_dir.mkdir()
            make_synthetic_video(demo_dir / "cam1.mp4", frames=6, fps=4)
            raw_mp4 = (demo_dir / "cam1.mp4").read_bytes()

            app = create_app(
                outputs_dir=root / "outputs",
                demo_dir=demo_dir,
                trusted_origins=("http://127.0.0.1:80", "http://localhost:8080"),
            )
            client = TestClient(app)

            r_port80 = client.post(
                "/api/videos/upload?filename=ok1.mp4",
                headers={"Origin": "http://127.0.0.1:80"},
                content=raw_mp4,
            )
            self.assertEqual(r_port80.status_code, 200)

            r_upper = client.post(
                "/api/videos/upload?filename=ok2.mp4",
                headers={"Origin": "HTTP://localhost:8080"},
                content=raw_mp4,
            )
            self.assertEqual(r_upper.status_code, 200)

            r_null = client.post(
                "/api/videos/upload?filename=bad1.mp4",
                headers={"Origin": "null"},
                content=raw_mp4,
            )
            self.assertEqual(r_null.status_code, 403)

            r_evil = client.post(
                "/api/videos/upload?filename=bad2.mp4",
                headers={"Origin": "https://evil.example"},
                content=raw_mp4,
            )
            self.assertEqual(r_evil.status_code, 403)

    def test_bug8_null_created_at_and_video_name_in_persisted_jobs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            demo_dir = root / "demo"
            demo_dir.mkdir()
            outputs_dir = root / "outputs"

            job1_dir = outputs_dir / "jobs" / "job-null-fields"
            job1_dir.mkdir(parents=True)
            (job1_dir / "job.json").write_text(
                json.dumps(
                    {
                        "job_id": "job-null-fields",
                        "status": "complete",
                        "created_at": None,
                        "video_name": None,
                    }
                ),
                encoding="utf-8",
            )
            (job1_dir / "output.mp4").write_bytes(b"mp4-bytes")

            job2_dir = outputs_dir / "jobs" / "job-valid-fields"
            job2_dir.mkdir(parents=True)
            (job2_dir / "job.json").write_text(
                json.dumps(
                    {
                        "job_id": "job-valid-fields",
                        "status": "complete",
                        "created_at": "2026-01-01T00:00:00+00:00",
                        "video_name": "cam1.mp4",
                    }
                ),
                encoding="utf-8",
            )

            app = create_app(
                outputs_dir=outputs_dir,
                demo_dir=demo_dir,
                trusted_origins=("http://127.0.0.1:8080",),
            )
            client = TestClient(app)

            r_jobs = client.get("/api/jobs")
            self.assertEqual(r_jobs.status_code, 200)
            self.assertEqual(len(r_jobs.json()["jobs"]), 2)

            r_dl = client.get("/api/jobs/job-null-fields/download")
            self.assertEqual(r_dl.status_code, 200)
            self.assertIn("job-null-fields_traffic_embedded.mp4", r_dl.headers.get("content-disposition", ""))

    def test_high1_non_finite_floats_bool_and_odd_width_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            demo_dir = root / "demo"
            demo_dir.mkdir()
            outputs_dir = root / "outputs"
            make_synthetic_video(demo_dir / "cam1.mp4", frames=6, fps=4)

            app = create_app(
                outputs_dir=outputs_dir,
                demo_dir=demo_dir,
                trusted_origins=("http://127.0.0.1:8080",),
            )
            client = TestClient(app, raise_server_exceptions=False)

            bad_bodies = [
                '{"video_key":"demo/cam1.mp4","polygon":[[0.1,0.1],[0.9,0.1],[0.9,0.9]],"start_sec":Infinity}',
                '{"video_key":"demo/cam1.mp4","polygon":[[0.1,0.1],[0.9,0.1],[0.9,0.9]],"start_sec":1e309}',
                '{"video_key":"demo/cam1.mp4","polygon":[[0.1,0.1],[0.9,0.1],[0.9,0.9]],"start_sec":NaN}',
                '{"video_key":"demo/cam1.mp4","polygon":[[0.1,0.1],[0.9,0.1],[0.9,0.9]],"duration_sec":NaN}',
                '{"video_key":"demo/cam1.mp4","polygon":[[0.1,0.1],[0.9,0.1],[0.9,0.9]],"duration_sec":Infinity}',
                '{"video_key":"demo/cam1.mp4","polygon":[[0.1,0.1],[0.9,0.1],[0.9,0.9]],"target_fps":NaN}',
                '{"video_key":"demo/cam1.mp4","polygon":[[0.1,0.1],[0.9,0.1],[0.9,0.9]],"conf":NaN}',
                '{"video_key":"demo/cam1.mp4","polygon":[[0.1,0.1],[0.9,0.1],[0.9,0.9]],"start_sec":true}',
                '{"video_key":"demo/cam1.mp4","polygon":[[0.1,0.1],[0.9,0.1],[0.9,0.9]],"output_width":961}',
            ]
            for raw_body in bad_bodies:
                with self.subTest(raw_body=raw_body):
                    resp = client.post(
                        "/api/jobs",
                        content=raw_body.encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                    )
                    self.assertEqual(resp.status_code, 422, f"Expected 422, got {resp.status_code}: {resp.text}")
                    self.assertIn("content-security-policy", resp.headers)
                    json.loads(resp.text, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))

            self.assertEqual(list((outputs_dir / "jobs").iterdir()), [])
            r_jobs = client.get("/api/jobs")
            self.assertEqual(r_jobs.status_code, 200)
            self.assertEqual(r_jobs.json()["jobs"], [])

            recreated = create_app(
                outputs_dir=outputs_dir,
                demo_dir=demo_dir,
                trusted_origins=("http://127.0.0.1:8080",),
            )
            r_jobs_after = TestClient(recreated).get("/api/jobs")
            self.assertEqual(r_jobs_after.status_code, 200)
            self.assertEqual(r_jobs_after.json()["jobs"], [])

            for query in ("inf", "1e309"):
                with self.subTest(frame_second=query):
                    r_frame = client.get(f"/api/videos/demo/cam1.mp4/frame?second={query}")
                    self.assertEqual(r_frame.status_code, 422)
                    self.assertIn("content-security-policy", r_frame.headers)

    def test_high1_start_job_direct_validation_and_persist_no_nan(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            demo_dir = root / "demo"
            demo_dir.mkdir()
            make_synthetic_video(demo_dir / "cam1.mp4", frames=6, fps=4)
            manager = JobManager(outputs_dir=root / "outputs", demo_dir=demo_dir)
            polygon = [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9]]

            bad_kwargs = [
                {"duration_sec": 0.0},
                {"duration_sec": -1.0},
                {"duration_sec": float("inf")},
                {"duration_sec": float("nan")},
                {"duration_sec": True},
                {"target_fps": 0.0},
                {"target_fps": -5.0},
                {"target_fps": float("inf")},
                {"target_fps": float("nan")},
                {"target_fps": False},
                {"start_sec": -0.1},
                {"start_sec": float("inf")},
                {"start_sec": float("nan")},
                {"start_sec": True},
                {"conf": 0.0},
                {"conf": 1.0},
                {"conf": -0.1},
                {"conf": 1.2},
                {"conf": float("nan")},
                {"conf": True},
                {"output_width": True},
                {"output_width": 961},
                {"device": "tpu"},
            ]
            for extra in bad_kwargs:
                with self.subTest(extra=extra):
                    with self.assertRaises(ValueError):
                        manager.start_job(video_key="demo/cam1.mp4", polygon=polygon, **extra)

            self.assertFalse(manager.is_busy())
            self.assertEqual(manager.list_jobs(), [])

            with self.assertRaises(ValueError):
                manager._persist_job({"job_id": "job-nan", "bad": float("nan")})
            self.assertFalse((root / "outputs" / "jobs" / "job-nan" / "job.json").exists())
            self.assertFalse((root / "outputs" / "jobs" / "job-nan" / "job.json.tmp").exists())

    def test_medium1_low2_upload_cleanup_on_base_exception_and_uuid_collision(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            demo_dir = root / "demo"
            demo_dir.mkdir()
            outputs_dir = root / "outputs"
            make_synthetic_video(demo_dir / "clip.mp4", frames=6, fps=4)
            raw_mp4 = (demo_dir / "clip.mp4").read_bytes()
            manager = JobManager(outputs_dir=outputs_dir, demo_dir=demo_dir)
            uploads_dir = outputs_dir / "uploads"

            # Async stream raising asyncio.CancelledError cleans up .part.
            async def cancelled_chunks():
                yield b"partial"
                raise asyncio.CancelledError("cancelled")

            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(manager.save_upload_stream("cancel.mp4", cancelled_chunks()))
            self.assertEqual(list(uploads_dir.iterdir()), [])

            # Sync stream raising KeyboardInterrupt cleans up .part.
            def interrupted_chunks():
                yield b"partial"
                raise KeyboardInterrupt("ctrl-c")

            with self.assertRaises(KeyboardInterrupt):
                manager.save_upload("kb.mp4", interrupted_chunks())
            self.assertEqual(list(uploads_dir.iterdir()), [])

            # Normal upload uses a 12-char hex suffix.
            uploaded = manager.save_upload("clip.mp4", [raw_mp4])
            self.assertRegex(uploaded["video_key"], r"^upload/clip_[0-9a-f]{12}\.mp4$")
            Path(uploads_dir / uploaded["name"]).unlink()

            # Colliding UUID suffix must not unlink an existing completed target file.
            existing6 = uploads_dir / "dup_abcdef.mp4"
            existing12 = uploads_dir / "dup_abcdef123456.mp4"
            existing6.write_bytes(b"keep-6")
            existing12.write_bytes(b"keep-12")
            fixed_uuid = mock.Mock(hex="abcdef1234567890abcdef1234567890")
            with mock.patch("app.jobs.uuid.uuid4", return_value=fixed_uuid):
                with self.assertRaises((RuntimeError, ValueError)):
                    manager.save_upload("dup.mp4", [])
            self.assertEqual(existing6.read_bytes(), b"keep-6")
            self.assertEqual(existing12.read_bytes(), b"keep-12")
            self.assertEqual(sorted(p.name for p in uploads_dir.iterdir()), ["dup_abcdef.mp4", "dup_abcdef123456.mp4"])

            # Existing .part collision retries on FileExistsError without touching existing .part.
            existing_part = uploads_dir / "retry_abcdef123456.mp4.part"
            existing_part.write_bytes(b"in-flight")
            fresh_uuid = mock.Mock(hex="11112222333344445555666677778888")
            with mock.patch("app.jobs.uuid.uuid4", side_effect=[fixed_uuid, fresh_uuid]):
                retried = manager.save_upload("retry.mp4", [raw_mp4])
            self.assertEqual(retried["video_key"], "upload/retry_111122223333.mp4")
            self.assertEqual(existing_part.read_bytes(), b"in-flight")

    def test_medium2_low4_start_app_ps1_validation_and_ast(self):
        script = Path(__file__).resolve().parent.parent / "scripts" / "Start-App.ps1"
        ast_cmd = (
            "$tokens = $null; $errors = $null; "
            f"[void][System.Management.Automation.Language.Parser]::ParseFile('{script}', [ref]$tokens, [ref]$errors); "
            "if ($errors.Count -gt 0) { $errors | ForEach-Object { $_.Message }; exit 1 }"
        )
        ast_res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ast_cmd],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(ast_res.returncode, 0, f"AST parse failed: {ast_res.stdout}\n{ast_res.stderr}")

        bad_port_res = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-NoBrowser", "-Port", "99999"],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        self.assertNotEqual(bad_port_res.returncode, 0, "Expected non-zero exit code for invalid port 99999")

        source = script.read_text(encoding="utf-8")
        self.assertIn("ValidateRange(1, 65535)", source)
        self.assertIn("$BrowserJob", source)
        self.assertIn("Stop-Job", source)
        self.assertIn("Remove-Job", source)
        self.assertIn("exit $ExitCode", source)

    def test_medium3_setup_windows_ps1_python_with_args_and_ast(self):
        script = Path(__file__).resolve().parent.parent / "scripts" / "Setup-Windows.ps1"
        with tempfile.TemporaryDirectory() as td:
            spaced = Path(td) / "dir with spaces"
            spaced.mkdir()
            fake_exe = spaced / "python.exe"
            fake_exe.write_bytes(b"")

            ps_cmd = (
                "$tokens = $null; $errors = $null; "
                f"$ast = [System.Management.Automation.Language.Parser]::ParseFile('{script}', [ref]$tokens, [ref]$errors); "
                "if ($errors.Count -gt 0) { $errors | ForEach-Object { $_.Message }; exit 1 }; "
                "$fn = $ast.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Resolve-PythonCommand' }, $true); "
                "if ($null -eq $fn) { Write-Error 'Resolve-PythonCommand missing'; exit 2 }; "
                "Invoke-Expression $fn.Extent.Text; "
                "$r1 = Resolve-PythonCommand 'py -3.11'; "
                f"$r2 = Resolve-PythonCommand '{fake_exe}'; "
                "[pscustomobject]@{ r1 = $r1; r2 = $r2 } | ConvertTo-Json -Compress -Depth 4"
            )
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, f"Setup-Windows.ps1 check failed: {res.stdout}\n{res.stderr}")
            parsed = json.loads(res.stdout)
            self.assertEqual(parsed["r1"]["Command"], "py")
            self.assertEqual(parsed["r1"]["PrefixArgs"], ["-3.11"])
            self.assertEqual(parsed["r2"]["Command"], str(fake_exe))
            self.assertEqual(parsed["r2"]["PrefixArgs"], [])

    def test_medium4_low4_origin_strictness_and_traffic_port_validation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            demo_dir = root / "demo"
            demo_dir.mkdir()
            make_synthetic_video(demo_dir / "cam1.mp4", frames=6, fps=4)
            raw_mp4 = (demo_dir / "cam1.mp4").read_bytes()

            app = create_app(
                outputs_dir=root / "outputs",
                demo_dir=demo_dir,
                trusted_origins=("http://127.0.0.1:8080",),
            )
            client = TestClient(app)

            bad_origins = (
                "http://evil@127.0.0.1:8080",
                "http://:secret@127.0.0.1:8080",
                "http://127.0.0.1:8080/path",
                "http://127.0.0.1:8080/",
                "http://127.0.0.1:8080?x=1",
                "http://127.0.0.1:8080#frag",
            )
            for origin in bad_origins:
                with self.subTest(origin=origin):
                    resp = client.post(
                        "/api/videos/upload?filename=bad.mp4",
                        headers={"Origin": origin},
                        content=raw_mp4,
                    )
                    self.assertEqual(resp.status_code, 403, f"Expected 403 for origin {origin!r}, got {resp.status_code}")

            for bad_port in ("abc", "0", "65536", ""):
                with self.subTest(bad_port=bad_port):
                    with mock.patch.dict(os.environ, {"TRAFFIC_TRUSTED_ORIGINS": "", "TRAFFIC_PORT": bad_port}, clear=False):
                        with self.assertRaises(ValueError) as ctx:
                            resolve_trusted_origins(None)
                        self.assertIn("TRAFFIC_PORT", str(ctx.exception))

    def test_medium6_low1_load_existing_jobs_folder_key_and_safe_persist(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            demo_dir = root / "demo"
            demo_dir.mkdir()
            outputs_dir = root / "outputs"
            make_synthetic_video(demo_dir / "cam1.mp4", frames=6, fps=4)

            mismatch_dir = outputs_dir / "jobs" / "job-real"
            mismatch_dir.mkdir(parents=True)
            (mismatch_dir / "job.json").write_text(
                json.dumps({"job_id": "job-spoofed", "status": "complete", "created_at": "2026-01-01T00:00:00+00:00"}),
                encoding="utf-8",
            )

            interrupted_dir = outputs_dir / "jobs" / "job-interrupted"
            interrupted_dir.mkdir(parents=True)
            (interrupted_dir / "job.json").write_text(
                json.dumps({"status": "running", "created_at": "2026-01-02T00:00:00+00:00"}),
                encoding="utf-8",
            )

            manager = JobManager(outputs_dir=outputs_dir, demo_dir=demo_dir)
            self.assertIsNone(manager.get_job("job-spoofed"))
            self.assertIsNone(manager.get_job("job-real"))

            loaded = manager.get_job("job-interrupted")
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["job_id"], "job-interrupted")
            self.assertEqual(loaded["status"], "interrupted")
            persisted = json.loads((interrupted_dir / "job.json").read_text(encoding="utf-8"))
            self.assertEqual(persisted["status"], "interrupted")
            self.assertEqual(persisted["job_id"], "job-interrupted")

            # _run_worker must not flip complete -> failed if final persist raises OSError.
            fake_report = {"frames_processed": 6, "summary": "ok"}

            def fake_process_video(**kwargs):
                Path(kwargs["output_mp4"]).write_bytes(b"mp4")
                return fake_report

            with mock.patch("app.jobs.process_video", side_effect=fake_process_video):
                job = manager.start_job(
                    video_key="demo/cam1.mp4",
                    polygon=[[0.1, 0.1], [0.9, 0.1], [0.9, 0.9]],
                )
                job_id = job["job_id"]
                manager._worker.join(timeout=5)

            # Retry with _persist_job failing during worker completion.
            orig_persist = manager._persist_job
            calls = {"count": 0}

            def fail_after_start(payload):
                calls["count"] += 1
                if calls["count"] >= 2:
                    raise OSError("disk full")
                return orig_persist(payload)

            with (
                mock.patch("app.jobs.process_video", side_effect=fake_process_video),
                mock.patch.object(manager, "_persist_job", side_effect=fail_after_start),
            ):
                job2 = manager.start_job(
                    video_key="demo/cam1.mp4",
                    polygon=[[0.1, 0.1], [0.9, 0.1], [0.9, 0.9]],
                )
                job2_id = job2["job_id"]
                manager._worker.join(timeout=5)

            self.assertEqual(manager.get_job(job_id)["status"], "complete")
            self.assertEqual(manager.get_job(job2_id)["status"], "complete")
            self.assertFalse(manager.is_busy())

    def test_medium7_windows_ads_trailing_dot_space_and_case_rejection(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            demo_dir = root / "demo"
            demo_dir.mkdir()
            outputs_dir = root / "outputs"
            make_synthetic_video(demo_dir / "cam1.mp4", frames=6, fps=4)

            job_dir = outputs_dir / "jobs" / "job-ok"
            job_dir.mkdir(parents=True)
            (job_dir / "output.mp4").write_bytes(b"mp4")
            (job_dir / "summary.json").write_text("{}", encoding="utf-8")

            manager = JobManager(outputs_dir=outputs_dir, demo_dir=demo_dir)

            for bad_key in (
                "demo/cam1.mp4:stream",
                "demo/cam1.mp4.",
                "demo/ cam1.mp4",
                "demo/cam1.mp4 ",
            ):
                with self.subTest(bad_key=bad_key):
                    with self.assertRaises(ValueError):
                        manager.resolve_video_path(bad_key)

            with self.assertRaises((FileNotFoundError, ValueError)):
                manager.resolve_video_path("demo/CAM1.MP4")

            for bad_job_id in (
                "job-ok:stream",
                "job-ok.",
                " job-ok",
                "job-ok ",
            ):
                with self.subTest(bad_job_id=bad_job_id):
                    with self.assertRaises(ValueError):
                        manager.job_video_path(bad_job_id)
                    with self.assertRaises(ValueError):
                        manager.job_summary_path(bad_job_id)

            with self.assertRaises((FileNotFoundError, ValueError)):
                manager.job_video_path("JOB-OK")

    def test_low3_low4_sanitize_error_details_and_whitespace_video_name(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            demo_dir = root / "demo"
            demo_dir.mkdir()
            outputs_dir = root / "outputs"
            make_synthetic_video(demo_dir / "cam1.mp4", frames=6, fps=4)

            ws_job_dir = outputs_dir / "jobs" / "job-ws"
            ws_job_dir.mkdir(parents=True)
            (ws_job_dir / "job.json").write_text(
                json.dumps({"job_id": "job-ws", "status": "complete", "video_name": "   "}),
                encoding="utf-8",
            )
            (ws_job_dir / "output.mp4").write_bytes(b"mp4-bytes")

            app = create_app(
                outputs_dir=outputs_dir,
                demo_dir=demo_dir,
                trusted_origins=("http://127.0.0.1:8080",),
            )
            client = TestClient(app)

            for err_msg in (
                r"Failed opening C:\Users\secret\clip.mp4",
                "Failed opening D:/Users/secret/clip.mp4",
            ):
                with self.subTest(err_msg=err_msg):
                    with mock.patch.object(app.state.manager, "save_upload_stream", side_effect=RuntimeError(err_msg)):
                        r_up = client.post("/api/videos/upload?filename=clip.mp4", content=b"abc")
                    self.assertEqual(r_up.status_code, 400)
                    detail_up = r_up.json()["detail"]
                    self.assertNotIn("\\", detail_up)
                    self.assertNotIn(":/", detail_up)
                    self.assertNotIn("secret", detail_up)

                    with mock.patch("app.main.extract_frame_jpeg", side_effect=RuntimeError(err_msg)):
                        r_fr = client.get("/api/videos/demo/cam1.mp4/frame?second=0")
                    self.assertEqual(r_fr.status_code, 400)
                    detail_fr = r_fr.json()["detail"]
                    self.assertNotIn("\\", detail_fr)
                    self.assertNotIn(":/", detail_fr)
                    self.assertNotIn("secret", detail_fr)

            r_dl = client.get("/api/jobs/job-ws/download")
            self.assertEqual(r_dl.status_code, 200)
            self.assertIn("job-ws_traffic_embedded.mp4", r_dl.headers.get("content-disposition", ""))


if __name__ == "__main__":
    unittest.main()
