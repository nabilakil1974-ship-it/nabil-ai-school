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
            conn.execute(osk._pptx_events.delete())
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

    def test_schema_has_persisted_library_metadata(self):
        from sqlalchemy import inspect
        columns = {c["name"] for c in inspect(osk._engine()).get_columns("nabil_powerpoint_jobs")}
        self.assertTrue({"result", "status", "code_id", "op_id", "title", "subject", "grade", "language", "model", "container_id", "file_id", "download_attempts"} <= columns)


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
        self.assertTrue({"actual_cost_usd", "title", "subject", "grade", "language", "model", "container_id", "file_id", "download_attempts"} <= job_columns)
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

    def test_powerpoint_final_charge_is_exactly_twice_actual_provider_cost(self):
        async def run():
            hold = await wallet.hold(self.row, "powerpoint", 1, "pptx-double-cost-test-0001", True,
                                     reserve_usd=1.0)
            self.assertAlmostEqual(hold.held, 1.0, places=6)
            result = await wallet.settle(hold, True, real_cost=0.02, key_cost=0.02,
                                         price_override=0.04, provider="fake-openrouter", model="fake-model")
            self.assertAlmostEqual(result["charged"], 0.04, places=6)
            with wallet._engine().connect() as conn:
                ledger = conn.execute(wallet.select(wallet.ops).where(
                    wallet.ops.c.op_id == "pptx-double-cost-test-0001")).first()
            self.assertEqual(ledger.status, "charged")
            self.assertAlmostEqual(ledger.real_cost_usd, 0.02, places=6)
            self.assertAlmostEqual(ledger.key_cost_usd, 0.02, places=6)
            self.assertAlmostEqual(ledger.platform_usd, 0.02, places=6)
        asyncio.run(run())

    def test_wallet_rejects_final_charge_above_reserve_without_deducting(self):
        async def run():
            hold = await wallet.hold(self.row, "powerpoint", 1, "pptx-reserve-limit-test-0001", True,
                                     reserve_usd=0.50)
            with self.assertRaisesRegex(ValueError, "تتجاوز الحجز المؤقت"):
                await wallet.settle(hold, True, real_cost=0.30, key_cost=0.30,
                                    price_override=0.60, provider="fake-openrouter", model="fake-model")
            with wallet._engine().connect() as conn:
                ledger = conn.execute(wallet.select(wallet.ops).where(
                    wallet.ops.c.op_id == "pptx-reserve-limit-test-0001")).first()
            self.assertEqual(ledger.status, "held")
            self.assertIsNone(ledger.price_usd)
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

    def test_finalization_routes_unsettled_artifact_to_review_and_releases_hold(self):
        async def run():
            op = "pptx-finalize-failure-review-0001"
            hold = await wallet.hold(self.row, "powerpoint", 1, op, True, reserve_usd=1.0)
            now = osk._now()
            with osk._engine().begin() as conn:
                conn.execute(osk._pptx_jobs.insert().values(
                    id="pptx-finalize-failure-job-0001", code_id=self.code_id, op_id=op,
                    status="finalizing", progress=98, message="ready",
                    result=b"validated-pptx-fixture", actual_cost_usd=0.02,
                    created_at=now, updated_at=now
                ))
                job = conn.execute(osk.select(osk._pptx_jobs).where(
                    osk._pptx_jobs.c.id == "pptx-finalize-failure-job-0001")).first()
            original_settle = wallet.settle
            async def fail_charge_but_allow_release(h, ok, **kwargs):
                if ok:
                    raise RuntimeError("simulated settlement outage")
                return await original_settle(h, ok, **kwargs)
            with patch.object(wallet, "settle", side_effect=fail_charge_but_allow_release):
                saved = await osk._pptx_finalize_job(job, self.row)
            self.assertEqual(saved.status, "billing_review")
            self.assertEqual(saved.result, b"validated-pptx-fixture")
            self.assertEqual(saved.charged_usd or 0, 0)
            with wallet._engine().connect() as conn:
                ledger = conn.execute(wallet.select(wallet.ops).where(
                    wallet.ops.c.code_id == self.code_id, wallet.ops.c.op_id == op)).first()
            self.assertEqual(ledger.status, "released")
            self.assertIsNone(ledger.price_usd)

        asyncio.run(run())

    def test_finalization_routes_preexisting_wrong_charge_to_review_without_recharging(self):
        async def run():
            op = "pptx-finalize-wrong-charge-0001"
            hold = await wallet.hold(self.row, "powerpoint", 1, op, True, reserve_usd=1.0)
            await wallet.settle(hold, True, real_cost=0.02, key_cost=0.02,
                                price_override=0.03, provider="fake-openrouter", model="fake-model")
            now = osk._now()
            with osk._engine().begin() as conn:
                conn.execute(osk._pptx_jobs.insert().values(
                    id="pptx-finalize-wrong-charge-job-0001", code_id=self.code_id, op_id=op,
                    status="finalizing", progress=98, message="ready",
                    result=b"validated-pptx-fixture", actual_cost_usd=0.02,
                    created_at=now, updated_at=now
                ))
                job = conn.execute(osk.select(osk._pptx_jobs).where(
                    osk._pptx_jobs.c.id == "pptx-finalize-wrong-charge-job-0001")).first()
            saved = await osk._pptx_finalize_job(job, self.row)
            self.assertEqual(saved.status, "billing_review")
            self.assertEqual(saved.result, b"validated-pptx-fixture")
            self.assertAlmostEqual(saved.charged_usd, 0.03, places=6)
            with wallet._engine().connect() as conn:
                rows = conn.execute(wallet.select(wallet.ops).where(
                    wallet.ops.c.code_id == self.code_id, wallet.ops.c.op_id == op)).fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].status, "charged")
            self.assertAlmostEqual(rows[0].price_usd, 0.03, places=6)

        asyncio.run(run())

    def test_finalization_completes_if_charge_committed_but_balance_refresh_fails(self):
        async def run():
            op = "pptx-finalize-refresh-failure-0001"
            await wallet.hold(self.row, "powerpoint", 1, op, True, reserve_usd=1.0)
            now = osk._now()
            with osk._engine().begin() as conn:
                conn.execute(osk._pptx_jobs.insert().values(
                    id="pptx-finalize-refresh-job-0001", code_id=self.code_id, op_id=op,
                    status="finalizing", progress=98, message="ready",
                    result=b"validated-pptx-fixture", actual_cost_usd=0.02,
                    created_at=now, updated_at=now
                ))
                job = conn.execute(osk.select(osk._pptx_jobs).where(
                    osk._pptx_jobs.c.id == "pptx-finalize-refresh-job-0001")).first()
            with patch.object(osk, "_refresh", side_effect=RuntimeError("simulated balance refresh outage")):
                saved = await osk._pptx_finalize_job(job, self.row)
            self.assertEqual(saved.status, "completed")
            self.assertAlmostEqual(saved.charged_usd, 0.04, places=6)
            self.assertIn("تعذّر تحديث عرض الرصيد", saved.message)
            with wallet._engine().connect() as conn:
                ledger = conn.execute(wallet.select(wallet.ops).where(
                    wallet.ops.c.code_id == self.code_id, wallet.ops.c.op_id == op)).first()
            self.assertEqual(ledger.status, "charged")
            self.assertAlmostEqual(ledger.price_usd, 0.04, places=6)

        asyncio.run(run())

    def test_nested_openrouter_file_reference_is_found(self):
        cid, fid = osk._pptx_find_file({"output": [{"content": [{"container_id": "container_test",
            "files": [{"file_id": "cfile_test"}]}]}]})
        self.assertEqual(cid, "container_test")
        self.assertEqual(fid, "cfile_test")


    def test_mocked_end_to_end_generate_save_retry_download_and_library(self):
        session = "test-session-token-for-powerpoint"
        with osk._engine().begin() as conn:
            conn.execute(osk._sessions.insert().values(
                code_id=self.code_id, session_hash=osk._sha(session), created_at=osk._now()
            ))
        self.assertIsNotNone(osk.row_by_session(session), "test session must resolve before HTTP request")

        # Build a structurally valid OOXML fixture with real package parts and relationships.
        pptx = io.BytesIO()
        with zipfile.ZipFile(pptx, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
 <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
 <Default Extension="xml" ContentType="application/xml"/>
 <Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>
 <Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>
</Types>""")
            archive.writestr("_rels/.rels", """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>
</Relationships>""")
            archive.writestr("ppt/presentation.xml", """<?xml version="1.0" encoding="UTF-8"?>
<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
 <p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst>
 <p:sldSz cx="9144000" cy="5143500" type="wide"/><p:notesSz cx="6858000" cy="9144000"/>
</p:presentation>""")
            archive.writestr("ppt/_rels/presentation.xml.rels", """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>
</Relationships>""")
            archive.writestr("ppt/slides/slide1.xml", """<?xml version="1.0" encoding="UTF-8"?>
<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
 <p:cSld><p:spTree>
  <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
  <p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>
  <p:sp><p:nvSpPr><p:cNvPr id="2" name="Plant Transport"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>
   <p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="en-US" sz="2400"/><a:t>Plant Transport — Integration Test</a:t></a:r><a:endParaRPr lang="en-US"/></a:p></p:txBody>
  </p:sp>
 </p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>
</p:sld>""")
        pptx_bytes = pptx.getvalue()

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
                return ApiResponse({"data": {"usage": 0.02}})
            raise AssertionError("Unexpected OpenRouter endpoint: " + path)

        class FakeHttpResponse:
            status_code = 200
            headers = {"content-type": "text/event-stream"}
            def __init__(self, content=b"", body=None):
                self.content, self.body = content, body or {}
            def raise_for_status(self):
                return None
            def json(self):
                return self.body
            async def aiter_lines(self):
                output = [
                    {"type": "shell_call", "call_id": "shell_test", "status": "completed"},
                    {"type": "shell_call_output", "call_id": "shell_test", "status": "completed", "exit_code": 0},
                    {"content": [{"container_id": "container_test",
                        "files": [{"file_id": "cfile_test"}]}]}
                ]
                events = [
                    {"type": "response.created", "response": {"id": "resp_test", "model": "fake/model"}},
                    {"type": "response.in_progress"},
                    {"type": "response.output_item.added", "item": output[0]},
                    {"type": "response.output_item.done", "item": output[1]},
                    {"type": "response.completed", "response": {"status": "completed",
                        "usage": {"cost": 0.02}, "output": output}},
                ]
                import json
                for event in events:
                    yield "data: " + json.dumps(event)
                    yield ""
                yield "data: [DONE]"
                yield ""

        class FakeStreamContext:
            def __init__(self, response):
                self.response = response
            async def __aenter__(self):
                return self.response
            async def __aexit__(self, *args):
                return False

        class FakeAsyncClient:
            post_calls = 0
            get_calls = 0
            def __init__(self, *args, **kwargs):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            def stream(self, *args, **kwargs):
                type(self).post_calls += 1
                return FakeStreamContext(FakeHttpResponse())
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
            "model": "fake/model", "title": "Plant Transport", "subject": "Biology",
            "grade": "Grade 12 LS", "language": "English", "instructions": ""
        }
        headers = {"x-nabil-code-session": session}
        with patch.object(osk, "_cipher", return_value=FakeCipher()), patch.object(osk, "_openrouter", side_effect=fake_openrouter), patch.object(httpx, "AsyncClient", FakeAsyncClient):
            with TestClient(app) as client:
                estimate = client.post("/api/student/code/powerpoint/estimate",
                                        json=request, headers=headers)
                self.assertEqual(estimate.status_code, 200, estimate.text)
                self.assertAlmostEqual(estimate.json()["estimated_usd"],
                                       2 * estimate.json()["estimated_openrouter_usd"], places=4)
                self.assertGreaterEqual(estimate.json()["temporary_reserve_usd"],
                                        estimate.json()["estimated_usd"])
                # Estimation is read-only: it must not create a wallet charge or hold.
                with wallet._engine().connect() as conn:
                    self.assertEqual(conn.execute(wallet.select(wallet.ops)).fetchall(), [])
                op = "mock-e2e-powerpoint-op-0001"
                generated = client.post("/api/student/code/powerpoint/generate",
                    json={**request, "approved": True,
                          "approved_estimate_usd": estimate.json()["estimated_usd"], "op": op},
                    headers=headers)
                self.assertEqual(generated.status_code, 200, generated.text)
                job_id = generated.json()["job_id"]
                # First provider-file download fails: the wallet must remain HELD, not CHARGED.
                with wallet._engine().connect() as conn:
                    held_ledger = conn.execute(wallet.select(wallet.ops).where(
                        wallet.ops.c.code_id == self.code_id, wallet.ops.c.op_id == op)).first()
                self.assertEqual(held_ledger.status, "held")
                self.assertIsNone(held_ledger.price_usd)
                # Retry the same saved cfile after the simulated timeout; no second generation is allowed.
                retry_poll = client.get(f"/api/student/code/powerpoint/jobs/{job_id}", headers=headers)
                self.assertEqual(retry_poll.status_code, 200, retry_poll.text)
                status = client.get(f"/api/student/code/powerpoint/jobs/{job_id}", headers=headers)
                self.assertEqual(status.status_code, 200, status.text)
                self.assertEqual(status.json()["status"], "completed", status.text)
                self.assertEqual(status.json()["slides"], 1)
                self.assertEqual(status.json()["media"], 0)
                self.assertEqual(FakeAsyncClient.get_calls, 2)
                # Settlement is complete as soon as the validated PPTX is ready on-page,
                # before the student requests or downloads the file.
                with wallet._engine().connect() as conn:
                    page_ready_ledger = conn.execute(wallet.select(wallet.ops).where(
                        wallet.ops.c.code_id == self.code_id, wallet.ops.c.op_id == op)).first()
                self.assertEqual(page_ready_ledger.status, "charged")
                self.assertAlmostEqual(page_ready_ledger.real_cost_usd, 0.02, places=6)
                self.assertAlmostEqual(page_ready_ledger.price_usd, 0.04, places=6)
                first_delivery = client.get(f"/api/student/code/powerpoint/jobs/{job_id}/download", headers=headers)
                self.assertEqual(first_delivery.status_code, 200, first_delivery.text)
                self.assertEqual(first_delivery.content, pptx_bytes)
                with osk._engine().connect() as conn:
                    saved_job = conn.execute(osk.select(osk._pptx_jobs).where(osk._pptx_jobs.c.id == job_id)).first()
                self.assertEqual(saved_job.container_id, "container_test")
                self.assertEqual(saved_job.file_id, "cfile_test")
                trace = client.get(f"/api/student/code/powerpoint/jobs/{job_id}/trace", headers=headers)
                self.assertEqual(trace.status_code, 200, trace.text)
                stages = [event["stage"] for event in trace.json()["events"]]
                self.assertIn("job_queued", stages)
                self.assertIn("openrouter_request_started", stages)
                self.assertIn("openrouter_http_response", stages)
                self.assertIn("openrouter_stream_open", stages)
                self.assertIn("openrouter_request_accepted", stages)
                self.assertIn("model_processing", stages)
                self.assertIn("shell_call_issued", stages)
                self.assertIn("shell_execution_result", stages)
                self.assertIn("model_response_completed", stages)
                self.assertIn("artifact_identified", stages)
                self.assertIn("artifact_downloaded", stages)
                self.assertIn("pptx_structure_validated", stages)
                self.assertIn("artifact_ready_for_student", stages)
                self.assertIn("billing_calculated", stages)
                self.assertIn("job_completed", stages)
                with wallet._engine().connect() as conn:
                    charged_ledger = conn.execute(wallet.select(wallet.ops).where(
                        wallet.ops.c.code_id == self.code_id, wallet.ops.c.op_id == op)).first()
                self.assertEqual(charged_ledger.status, "charged")
                self.assertAlmostEqual(charged_ledger.real_cost_usd, 0.02, places=6)
                self.assertAlmostEqual(charged_ledger.price_usd, 0.04, places=6)
                self.assertAlmostEqual(charged_ledger.platform_usd, 0.02, places=6)

                # A retry with the same operation ID must return the saved job, not call OpenRouter again.
                retry = client.post("/api/student/code/powerpoint/generate",
                    json={**request, "approved": True,
                          "approved_estimate_usd": estimate.json()["estimated_usd"], "op": op},
                    headers=headers)
                self.assertEqual(retry.status_code, 200, retry.text)
                self.assertEqual(retry.json()["job_id"], job_id)
                self.assertEqual(FakeAsyncClient.post_calls, 1)

                # Saved files remain downloadable after the subscription is exhausted.
                with osk._engine().begin() as conn:
                    conn.execute(osk.update(osk._codes).where(osk._codes.c.id == self.code_id)
                                 .values(status="exhausted"))
                download = client.get(f"/api/student/code/powerpoint/jobs/{job_id}/download",
                                      headers=headers)
                self.assertEqual(download.status_code, 200, download.text)
                self.assertEqual(download.content, pptx_bytes)
                # Verify the delivered OOXML package and the actual slide XML content.
                with zipfile.ZipFile(io.BytesIO(download.content)) as delivered:
                    self.assertIsNone(delivered.testzip())
                    self.assertIn("[Content_Types].xml", delivered.namelist())
                    slide_xml = delivered.read("ppt/slides/slide1.xml").decode("utf-8")
                    self.assertIn("Plant Transport", slide_xml)
                library = client.get("/api/student/code/powerpoint/library", headers=headers)
                self.assertEqual(library.status_code, 200, library.text)
                self.assertEqual(len(library.json()["items"]), 1)
                self.assertEqual(library.json()["items"][0]["title"], "Plant Transport")

                # A validated artifact awaiting manual billing review must remain
                # visible in the student library and downloadable without a charge.
                review_values = dict(saved_job._mapping)
                review_values.update({
                    "id": "mock-billing-review-job-0001",
                    "op_id": "mock-billing-review-op-0001",
                    "status": "billing_review",
                    "progress": 96,
                    "message": "ملف محفوظ بانتظار مراجعة التكلفة؛ لم يُخصم شيء.",
                    "error": "test billing review",
                })
                with osk._engine().begin() as conn:
                    conn.execute(osk._pptx_jobs.insert().values(**review_values))
                review_library = client.get("/api/student/code/powerpoint/library", headers=headers)
                self.assertEqual(review_library.status_code, 200, review_library.text)
                review_items = review_library.json()["items"]
                self.assertEqual(len(review_items), 2)
                review_item = next(item for item in review_items
                                   if item["job_id"] == "mock-billing-review-job-0001")
                self.assertEqual(review_item["status"], "billing_review")
                self.assertIn("مراجعة التكلفة", review_item["message"])
                review_download = client.get(
                    "/api/student/code/powerpoint/jobs/mock-billing-review-job-0001/download",
                    headers=headers)
                self.assertEqual(review_download.status_code, 200, review_download.text)
                self.assertEqual(review_download.content, pptx_bytes)
                with wallet._engine().connect() as conn:
                    review_ledger = conn.execute(wallet.select(wallet.ops).where(
                        wallet.ops.c.code_id == self.code_id,
                        wallet.ops.c.op_id == "mock-billing-review-op-0001")).first()
                self.assertIsNone(review_ledger, "billing_review must not create a charge")

    def test_openrouter_total_timeout_is_recorded_and_stops_waiting(self):
        async def slow_stream(job_id, key, body):
            await asyncio.sleep(1)

        async def run():
            with patch.object(osk, "_pptx_stream_response_inner", slow_stream), \
                 patch.object(osk, "PPTX_OPENROUTER_TOTAL_TIMEOUT_SECONDS", 0.01):
                with self.assertRaisesRegex(RuntimeError, "الحد الأقصى الكلي"):
                    await osk._pptx_stream_response("timeout-test-job", "fake-key", {})
            with osk._engine().connect() as conn:
                events = conn.execute(osk.select(osk._pptx_events).where(
                    osk._pptx_events.c.job_id == "timeout-test-job")).fetchall()
            self.assertTrue(any(e.stage == "openrouter_total_timeout" for e in events))

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
