import asyncio
import io
import os
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

import accounts
import auth_routes
import openrouter_student_keys as osk
import wallet
import httpx


class PowerPointDurabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tempdir = tempfile.TemporaryDirectory()
        cls.store = accounts.Store(url="sqlite:///" + str(Path(cls.tempdir.name) / "test.db"))
        auth_routes.use_store(cls.store)
        osk._engine()
        wallet._engine()
        cls.addClassCleanup(cls.tempdir.cleanup)

    def setUp(self):
        with osk._engine().begin() as conn:
            conn.execute(osk._pptx_jobs.delete())
            conn.execute(wallet.ops.delete())
            conn.execute(osk._sessions.delete())
            conn.execute(osk._codes.delete())
            result = conn.execute(osk._codes.insert().values(
                request_id="test-request", package="PREMIUM", limit_usd=10.0,
                code_hash="a" * 64, code_encrypted="encrypted-placeholder",
                key_name="test-key", key_hash="b" * 128, key_encrypted="encrypted-placeholder",
                status="active", session_hash=None, spent_usd=0.0, created_at=osk._now(),
                activated_at=None, student_name="Test Student"
            ))
            self.code_id = result.inserted_primary_key[0]
            self.row = conn.execute(osk.select(osk._codes).where(osk._codes.c.id == self.code_id)).first()

    def test_schema_has_no_persistent_pptx_artifact_column(self):
        from sqlalchemy import inspect
        columns = {c["name"] for c in inspect(osk._engine()).get_columns("nabil_powerpoint_jobs")}
        self.assertTrue({"status", "code_id", "op_id", "title", "subject", "grade", "language", "model", "download_attempts", "actual_image_cost_usd", "generated_images"} <= columns)
        self.assertNotIn("result", columns)
        self.assertNotIn("container_id", columns)
        self.assertNotIn("file_id", columns)


    def test_internal_artifact_callback_requires_token_and_keeps_bytes_in_memory(self):
        job_id = "callback-test-job-0001"
        pptx = io.BytesIO()
        with zipfile.ZipFile(pptx, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", "<Types xmlns='http://schemas.openxmlformats.org/package/2006/content-types'/>")
            archive.writestr("ppt/presentation.xml", "<p:presentation xmlns:p='http://schemas.openxmlformats.org/presentationml/2006/main'><p:sldSz cx='12192000' cy='6858000'/></p:presentation>")
            for n in range(1, 5):
                archive.writestr(f"ppt/media/image{n}.png", (f"test-image-{n}-" * 300).encode())
            for i in range(1, 9):
                archive.writestr(f"ppt/slides/slide{i}.xml",
                    "<p:sld xmlns:p='http://schemas.openxmlformats.org/presentationml/2006/main' "
                    "xmlns:a='http://schemas.openxmlformats.org/drawingml/2006/main'>"
                    "<p:cSld><p:spTree><p:pic/>"
                    "<p:sp><p:spPr><a:xfrm><a:off x='384048' y='164592'/><a:ext cx='2057400' cy='384048'/></a:xfrm></p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:pPr rtl='0' algn='l'/><a:r><a:t>NABIL AI</a:t></a:r></a:p></p:txBody></p:sp>"
                    "<p:sp><p:spPr><a:xfrm><a:off x='1000000' y='1000000'/><a:ext cx='5000000' cy='1000000'/></a:xfrm></p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:pPr rtl='0' algn='l'/><a:r><a:t>callback slide "
                    f"{i}"
                    "</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>")
                archive.writestr(f"ppt/slides/_rels/slide{i}.xml.rels",
                    "<Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'>"
                    f"<Relationship Id='rId1' Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/image' Target='../media/image{(i - 1) % 2 + 1}.png'/>"
                    "</Relationships>")
                archive.writestr(f"ppt/notesSlides/notesSlide{i}.xml",
                    "<p:notes xmlns:p='http://schemas.openxmlformats.org/presentationml/2006/main'/>")
        raw = pptx.getvalue()
        with osk._engine().begin() as conn:
            conn.execute(osk.insert(osk._pptx_jobs).values(
                id=job_id, code_id=self.code_id, op_id="callback-operation-0001",
                status="running", progress=20, message="running",
                created_at=osk._now(), updated_at=osk._now()))
        osk._PPTX_ARTIFACT_TOKENS[job_id] = "callback-secret"
        image_asset = b"temporary-image-bytes"
        osk._PPTX_IMAGE_ASSETS[job_id] = ([(image_asset, "image/png")], osk.time.monotonic() + osk._PPTX_ARTIFACT_TTL_SECONDS)
        app = FastAPI()
        app.include_router(osk.router)
        with TestClient(app) as client:
            denied_asset = client.get(f"/api/internal/powerpoint/jobs/{job_id}/assets/0")
            self.assertEqual(denied_asset.status_code, 403)
            asset = client.get(f"/api/internal/powerpoint/jobs/{job_id}/assets/0",
                headers={"x-nabil-artifact-token": "callback-secret"})
            self.assertEqual(asset.status_code, 200)
            self.assertEqual(asset.content, image_asset)
            denied = client.post(f"/api/internal/powerpoint/jobs/{job_id}/artifact",
                content=raw, headers={"Content-Type": "application/vnd.openxmlformats-officedocument.presentationml.presentation"})
            self.assertEqual(denied.status_code, 403)
            accepted = client.post(f"/api/internal/powerpoint/jobs/{job_id}/artifact",
                content=raw, headers={"Content-Type": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                                      "x-nabil-artifact-token": "callback-secret"})
            self.assertEqual(accepted.status_code, 200, accepted.text)
            self.assertTrue(accepted.json()["accepted"])
            self.assertEqual(accepted.json()["slides"], 8)
            self.assertEqual(accepted.json()["media"], 2)
        self.assertEqual(osk._PPTX_ARTIFACTS[job_id][0], raw)
        with osk._engine().connect() as conn:
            stored = conn.execute(osk.select(osk._pptx_jobs).where(osk._pptx_jobs.c.id == job_id)).first()
        self.assertFalse(hasattr(stored, "result"))
        osk._PPTX_ARTIFACTS.pop(job_id, None)
        osk._PPTX_IMAGE_ASSETS.pop(job_id, None)
        osk._PPTX_ARTIFACT_TOKENS.pop(job_id, None)

    def test_legacy_database_migration_adds_library_columns(self):
        from sqlalchemy import create_engine, inspect, text
        engine = create_engine("sqlite://")
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE nabil_access_codes (id INTEGER PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE nabil_powerpoint_jobs (id VARCHAR(64) PRIMARY KEY, status VARCHAR(20))"))
        osk._add_missing_columns(engine)
        code_columns = {c["name"] for c in inspect(engine).get_columns("nabil_access_codes")}
        job_columns = {c["name"] for c in inspect(engine).get_columns("nabil_powerpoint_jobs")}
        self.assertIn("student_name", code_columns)
        self.assertTrue({"actual_cost_usd", "actual_image_cost_usd", "generated_images", "title", "subject", "grade", "language", "model", "download_attempts"} <= job_columns)
        self.assertNotIn("result", job_columns)
        engine.dispose()

    def test_wallet_success_charges_once_and_retries_are_idempotent(self):
        async def run():
            hold = await wallet.hold(self.row, "powerpoint", 1, "pptx-idempotency-test-0001", True)
            self.assertAlmostEqual(hold.held, 0.50, places=6)
            first = await wallet.settle(hold, True, real_cost=0.02, key_cost=0.02,
                                        provider="fake-openrouter", model="fake-model")
            second = await wallet.settle(hold, True, real_cost=0.02, key_cost=0.02,
                                         provider="fake-openrouter", model="fake-model")
            self.assertAlmostEqual(first["charged"], 0.50, places=6)
            self.assertTrue(second.get("already"))
            with wallet._engine().connect() as conn:
                rows = conn.execute(wallet.select(wallet.ops).where(
                    wallet.ops.c.code_id == self.code_id,
                    wallet.ops.c.op_id == "pptx-idempotency-test-0001"
                )).fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].status, "charged")
        asyncio.run(run())

    def test_image_wallet_settlement_uses_actual_openrouter_image_cost(self):
        async def run():
            hold = await wallet.hold(self.row, "images", 4, "pptx-image-actual-cost-0001", True)
            result = await wallet.settle(hold, True, units=4, real_cost=0.2016, key_cost=0.2016,
                                        provider="openrouter-image-generation", model="google/gemini-nano-banana-3")
            self.assertAlmostEqual(result["charged"], 0.4032, places=4)
            with wallet._engine().connect() as conn:
                row = conn.execute(wallet.select(wallet.ops).where(
                    wallet.ops.c.code_id == self.code_id,
                    wallet.ops.c.op_id == "pptx-image-actual-cost-0001")).first()
            self.assertAlmostEqual(row.real_cost_usd, 0.2016, places=4)
            self.assertAlmostEqual(row.platform_usd, 0.2016, places=4)
        asyncio.run(run())

    def test_wallet_failure_releases_reservation_without_charge(self):
        async def run():
            hold = await wallet.hold(self.row, "powerpoint", 1, "pptx-failure-test-0001", True)
            result = await wallet.settle(hold, False, provider="fake-openrouter", model="fake-model")
            self.assertEqual(result.get("charged", 0), 0)
            totals = wallet.totals(self.row)
            self.assertEqual(totals["held_usd"], 0)
            with wallet._engine().connect() as conn:
                row = conn.execute(wallet.select(wallet.ops).where(wallet.ops.c.op_id == "pptx-failure-test-0001")).first()
            self.assertEqual(row.status, "released")
        asyncio.run(run())

    def test_pptx_quality_gate_rejects_missing_real_media_relationships(self):
        pptx = io.BytesIO()
        with zipfile.ZipFile(pptx, "w") as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            archive.writestr("ppt/presentation.xml", "<p:presentation xmlns:p='http://schemas.openxmlformats.org/presentationml/2006/main'><p:sldSz cx='12192000' cy='6858000'/></p:presentation>")
            archive.writestr("ppt/media/image1.png", b"x" * 3000)
            for i in range(1, 9):
                archive.writestr(f"ppt/slides/slide{i}.xml",
                    f"<p:sld xmlns:p='http://schemas.openxmlformats.org/presentationml/2006/main' "
                    f"xmlns:a='http://schemas.openxmlformats.org/drawingml/2006/main'><p:spTree><p:sp>"
                    f"<a:t>NABIL AI {i}</a:t></p:sp></p:spTree></p:sld>")
                archive.writestr(f"ppt/notesSlides/notesSlide{i}.xml", "<notes/>")
        with self.assertRaisesRegex(RuntimeError, "غير مرتبطة بأي شريحة"):
            osk._pptx_validate_artifact(pptx.getvalue())

    def test_pptx_quality_gate_rejects_duplicate_slides(self):
        pptx = io.BytesIO()
        with zipfile.ZipFile(pptx, "w") as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            archive.writestr("ppt/presentation.xml", "<p:presentation xmlns:p='http://schemas.openxmlformats.org/presentationml/2006/main'><p:sldSz cx='12192000' cy='6858000'/></p:presentation>")
            archive.writestr("ppt/media/image1.png", b"x" * 3000)
            for i in range(1, 9):
                archive.writestr(f"ppt/slides/slide{i}.xml",
                    "<p:sld xmlns:p='http://schemas.openxmlformats.org/presentationml/2006/main' "
                    "xmlns:a='http://schemas.openxmlformats.org/drawingml/2006/main'><p:spTree>"
                    "<p:pic/><p:sp><a:t>NABIL AI repeated</a:t></p:sp></p:spTree></p:sld>")
                archive.writestr(f"ppt/slides/_rels/slide{i}.xml.rels",
                    "<Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'>"
                    "<Relationship Id='rId1' Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/image' Target='../media/image1.png'/>"
                    "</Relationships>")
                archive.writestr(f"ppt/notesSlides/notesSlide{i}.xml", "<notes/>")
        with self.assertRaisesRegex(RuntimeError, "شريحة مكررة"):
            osk._pptx_validate_artifact(pptx.getvalue())

    def test_nested_openrouter_file_reference_is_found(self):
        cid, fid = osk._pptx_find_file({"output": [{"content": [{"container_id": "container_test",
            "files": [{"file_id": "cfile_test"}]}]}]})
        self.assertEqual(cid, "container_test")
        self.assertEqual(fid, "cfile_test")


    def test_mocked_end_to_end_generate_direct_download_and_idempotency(self):
        session = "test-session-token-for-powerpoint"
        with osk._engine().begin() as conn:
            conn.execute(osk._sessions.insert().values(
                code_id=self.code_id, session_hash=osk._sha(session), created_at=osk._now()
            ))
        self.assertIsNotNone(osk.row_by_session(session), "test session must resolve before HTTP request")

        pptx = io.BytesIO()
        with zipfile.ZipFile(pptx, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", "<Types xmlns='http://schemas.openxmlformats.org/package/2006/content-types'/>")
            archive.writestr("ppt/presentation.xml", "<p:presentation xmlns:p='http://schemas.openxmlformats.org/presentationml/2006/main'><p:sldSz cx='12192000' cy='6858000'/></p:presentation>")
            archive.writestr("ppt/media/image1.png", b"fake-image-bytes-one-" * 300)
            archive.writestr("ppt/media/image2.png", b"fake-image-bytes-two-" * 300)
            for i in range(1, 9):
                slide = (
                    "<p:sld xmlns:p='http://schemas.openxmlformats.org/presentationml/2006/main' "
                    "xmlns:a='http://schemas.openxmlformats.org/drawingml/2006/main'>"
                    "<p:cSld><p:spTree><p:pic/>"
                    "<p:sp><p:spPr><a:xfrm><a:off x='384048' y='164592'/><a:ext cx='2057400' cy='384048'/></a:xfrm></p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:pPr rtl='0' algn='l'/><a:r><a:t>NABIL AI</a:t></a:r></a:p></p:txBody></p:sp>"
                    "<p:sp><p:spPr><a:xfrm><a:off x='1000000' y='1000000'/><a:ext cx='5000000' cy='1000000'/></a:xfrm></p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:pPr rtl='0' algn='l'/><a:r><a:t>lesson slide "
                    f"{i}"
                    "</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
                )
                archive.writestr(f"ppt/slides/slide{i}.xml", slide)
                archive.writestr(
                    f"ppt/slides/_rels/slide{i}.xml.rels",
                    "<Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'>"
                    f"<Relationship Id='rId1' Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/image' Target='../media/image{(i - 1) % 2 + 1}.png'/>"
                    "</Relationships>"
                )
                archive.writestr(
                    f"ppt/notesSlides/notesSlide{i}.xml",
                    "<p:notes xmlns:p='http://schemas.openxmlformats.org/presentationml/2006/main'/>"
                )
        pptx_bytes = pptx.getvalue()
        validation = osk._pptx_validate_artifact(pptx_bytes)
        self.assertTrue(validation["valid"])
        self.assertEqual(validation["slides"], 8)
        self.assertEqual(validation["media"], 2)
        self.assertEqual(validation["notes"], 8)

        class ApiResponse:
            status_code = 200
            def __init__(self, body):
                self.body = body
            def json(self):
                return self.body

        async def fake_openrouter(method, path, key, **kwargs):
            if path == "/models":
                return ApiResponse({"data": [{"id": "fake/model", "pricing": {
                    "prompt": "0.0000001", "completion": "0.000001"
                }}]})
            if path == "/key":
                return ApiResponse({"data": {"usage": 0.2316}})
            if path == "/images/models":
                return ApiResponse({"data": [{"id": "google/gemini-nano-banana-3"}]})
            if path == "/images/models/google/gemini-nano-banana-3/endpoints":
                return ApiResponse({"endpoints": [{"supported_parameters": {
                    "resolution": {"values": ["1K", "2K"]},
                    "aspect_ratio": {"values": ["1:1", "16:9"]},
                    "background": {"values": ["auto", "opaque"]}
                }}]})
            raise AssertionError("Unexpected OpenRouter endpoint: " + path)

        class FakeHttpResponse:
            def __init__(self, content=b"", body=None):
                self.content, self.body = content, body or {}
            def raise_for_status(self):
                return None
            def json(self):
                return self.body

        class FakeAsyncClient:
            post_calls = 0
            get_calls = 0
            def __init__(self, *args, **kwargs):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def post(self, *args, **kwargs):
                type(self).post_calls += 1
                url = str(args[0]) if args else ""
                request_body = kwargs.get("json") or {}
                if url.endswith("/images"):
                    image_raw = b"\x89PNG\r\n\x1a\n" + (b"mock-image-data-" * 100)
                    encoded = osk.base64.b64encode(image_raw).decode("ascii")
                    return FakeHttpResponse(body={"data": [{"b64_json": encoded, "media_type": "image/png"}],
                                                  "usage": {"cost": 0.0504}})
                if "tools" not in request_body:
                    plan = {"images": [
                        {"prompt": f"Cinematic educational image {i} about plant transport, realistic high-detail scientific illustration, no text, 16:9."}
                        for i in range(1, 3)
                    ]}
                    return FakeHttpResponse(body={"usage": {"cost": 0.01},
                        "output": [{"type": "message", "content": [{"type": "output_text", "text": osk.json.dumps(plan)}]}]})
                with osk._engine().begin() as conn:
                    job = conn.execute(osk.select(osk._pptx_jobs).where(
                        osk._pptx_jobs.c.op_id == "mock-e2e-powerpoint-op-0001")).first()
                    conn.execute(osk.update(osk._pptx_jobs).where(osk._pptx_jobs.c.id == job.id).values(
                        status="artifact_received", slides=8, media=2))
                self.self_assets = osk._PPTX_IMAGE_ASSETS.get(job.id)
                if not self.self_assets_ready():
                    raise AssertionError("two image assets were not prepared before Shell")
                osk._PPTX_ARTIFACTS[job.id] = (pptx_bytes, osk.time.monotonic() + osk._PPTX_ARTIFACT_TTL_SECONDS)
                return FakeHttpResponse(body={
                    "usage": {"cost": 0.02},
                    "output": [
                        {"type": "shell_call", "call_id": "shell_test", "status": "completed"},
                        {"type": "shell_call_output", "call_id": "shell_test", "status": "completed", "exit_code": 0}
                    ]
                })
            def self_assets_ready(self):
                return bool(self.self_assets and len(self.self_assets[0]) == 2)
            async def get(self, *args, **kwargs):
                type(self).get_calls += 1
                if type(self).get_calls == 1:
                    raise httpx.ReadTimeout("simulated temporary OpenRouter file download timeout")
                return FakeHttpResponse(content=pptx_bytes)

        class FakeCipher:
            def decrypt(self, value):
                return b"fake-openrouter-key"

        app = FastAPI()
        app.include_router(osk.router)
        request = {
            "model": "fake/model", "title": "Plant Transport",
            "grade": "Grade 12 LS", "language": "English"
        }
        headers = {"x-nabil-code-session": session}
        with patch.object(osk, "_cipher", return_value=FakeCipher()), patch.object(osk, "_openrouter", side_effect=fake_openrouter), patch.object(httpx, "AsyncClient", FakeAsyncClient):
            with TestClient(app) as client:
                estimate = client.post("/api/student/code/powerpoint/estimate",
                                        json=request, headers=headers)
                self.assertEqual(estimate.status_code, 200, estimate.text)
                op = "mock-e2e-powerpoint-op-0001"
                generated = client.post("/api/student/code/powerpoint/generate",
                    json={**request, "approved": True,
                          "approved_estimate_usd": estimate.json()["estimated_usd"], "op": op},
                    headers=headers)
                self.assertEqual(generated.status_code, 200, generated.text)
                job_id = generated.json()["job_id"]
                # First poll queues the retry; the next poll observes its completed result.
                retry_poll = client.get(f"/api/student/code/powerpoint/jobs/{job_id}", headers=headers)
                self.assertEqual(retry_poll.status_code, 200, retry_poll.text)
                status = client.get(f"/api/student/code/powerpoint/jobs/{job_id}", headers=headers)
                self.assertEqual(status.status_code, 200, status.text)
                self.assertEqual(status.json()["status"], "completed", status.text)
                self.assertEqual(status.json()["slides"], 8)
                self.assertEqual(status.json()["media"], 2)
                # The PPTX exists only in process memory; no file was persisted in the DB.
                with osk._engine().connect() as conn:
                    stored = conn.execute(osk.select(osk._pptx_jobs).where(osk._pptx_jobs.c.id == job_id)).first()
                self.assertFalse(hasattr(stored, "result"))
                self.assertIsNone(stored.title)
                self.assertIsNone(stored.subject)
                self.assertIsNone(stored.grade)
                self.assertIsNone(stored.language)
                self.assertEqual(FakeAsyncClient.post_calls, 4)

                # A retry with the same operation ID must return the saved job, not call OpenRouter again.
                retry = client.post("/api/student/code/powerpoint/generate",
                    json={**request, "approved": True,
                          "approved_estimate_usd": estimate.json()["estimated_usd"], "op": op},
                    headers=headers)
                self.assertEqual(retry.status_code, 200, retry.text)
                self.assertEqual(retry.json()["job_id"], job_id)
                self.assertEqual(FakeAsyncClient.post_calls, 4)

                # The same in-memory file can be downloaded again without regenerating it.
                with osk._engine().begin() as conn:
                    conn.execute(osk.update(osk._codes).where(osk._codes.c.id == self.code_id)
                                 .values(status="exhausted"))
                download = client.get(f"/api/student/code/powerpoint/jobs/{job_id}/download", headers=headers)
                self.assertEqual(download.status_code, 200, download.text)
                self.assertEqual(download.content, pptx_bytes)
                second_download = client.get(f"/api/student/code/powerpoint/jobs/{job_id}/download", headers=headers)
                self.assertEqual(second_download.status_code, 200, second_download.text)
                self.assertEqual(second_download.content, pptx_bytes)
                library = client.get("/api/student/code/powerpoint/library", headers=headers)
                self.assertEqual(library.status_code, 404)
                self.assertEqual(FakeAsyncClient.post_calls, 4)


if __name__ == "__main__":
    unittest.main()
