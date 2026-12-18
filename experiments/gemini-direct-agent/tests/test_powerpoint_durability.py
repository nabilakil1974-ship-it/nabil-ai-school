import asyncio
import io
import json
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

    def test_structured_json_is_rendered_locally_and_charged_twice_actual_cost(self):
        from pptx import Presentation

        op = "pptx-local-renderer-op-0001"
        hold = asyncio.run(wallet.hold(self.row, "powerpoint", 1, op, True, reserve_usd=1.0))
        now = osk._now()
        job_id = "pptx-local-renderer-job-0001"
        with osk._engine().begin() as conn:
            conn.execute(osk._pptx_jobs.insert().values(
                id=job_id, code_id=self.code_id, op_id=op, status="queued", progress=1,
                message="queued", title="Limits and continuity", subject="Mathematics",
                grade="Grade 12", language="French", model="fake/model",
                created_at=now, updated_at=now
            ))

        deck = {
            "title": "Limits and continuity",
            "subject": "Mathematics",
            "grade": "Grade 12",
            "language": "French",
            "slides": [
                {"stage": ((i - 1) // 2) + 1, "section": "Stage " + str(((i - 1) // 2) + 1), "title": "Slide " + str(i),
                 "body": "A clear explanation for students.",
                 "bullets": ["Key concept", "Worked example"],
                 "visual": ({"type": "steps", "items": ["Observe", "Explain"], "left": "", "right": "", "text": "", "rows": []} if i <= 6 else {"type": "none", "items": [], "left": "", "right": "", "text": "", "rows": []}),
                 "teacher_notes": "Explain the idea, ask students to justify their reasoning, and review the expected answer."}
                for i in range(1, 19)
            ]
        }

        class ApiResponse:
            status_code = 200
            headers = {"x-request-id": "mock-request-1", "x-generation-id": "mock-generation-1"}
            text = ""
            def json(self):
                return {"choices": [{"message": {"content": json.dumps(deck)}}],
                        "usage": {"cost": 0.02}}

        calls = []
        async def fake_openrouter(method, endpoint, key, payload=None, *, timeout=60):
            calls.append((method, endpoint, payload, timeout))
            if endpoint == "/chat/completions":
                return ApiResponse()
            if endpoint == "/key":
                response = ApiResponse()
                response.json = lambda: {"data": {"usage": 0.0}}
                return response
            raise AssertionError("Unexpected OpenRouter endpoint: " + endpoint)

        class FakeCipher:
            def decrypt(self, value):
                return b"fake-openrouter-key"

        async def run():
            with patch.object(osk, "_openrouter", side_effect=fake_openrouter), \
                 patch.object(osk, "_cipher", return_value=FakeCipher()):
                await osk._pptx_execute_job(
                    job_id, self.row, "fake-key",
                    osk.PowerPointGenerateRequest(
                        model="fake/model", title="Limits and continuity",
                        subject="Mathematics", grade="Grade 12", language="French",
                        approved=True, approved_estimate_usd=1.0, op=op
                    ), "", hold
                )

        asyncio.run(run())
        self.assertEqual([call[1] for call in calls], ["/chat/completions", "/key"])
        self.assertNotIn("tools", calls[0][2])
        self.assertEqual(calls[0][2]["response_format"]["type"], "json_schema")
        self.assertTrue(calls[0][2]["response_format"]["json_schema"]["strict"])
        self.assertEqual(calls[0][2]["response_format"]["json_schema"]["schema"]["properties"]["slides"]["minItems"], 16)
        with osk._engine().connect() as conn:
            saved = conn.execute(osk.select(osk._pptx_jobs).where(osk._pptx_jobs.c.id == job_id)).first()
            ledger = conn.execute(wallet.select(wallet.ops).where(
                wallet.ops.c.code_id == self.code_id, wallet.ops.c.op_id == op)).first()
        self.assertEqual(saved.status, "completed")
        self.assertEqual(saved.slides, 18)
        self.assertIsNone(saved.container_id)
        self.assertIsNone(saved.file_id)
        self.assertEqual(ledger.status, "charged")
        self.assertAlmostEqual(ledger.real_cost_usd, 0.02, places=6)
        self.assertAlmostEqual(ledger.price_usd, 0.04, places=6)
        presentation = Presentation(io.BytesIO(saved.result))
        self.assertEqual(len(presentation.slides), 18)
        self.assertIn("NABIL AI", presentation.slides[0].shapes[1].text)
        self.assertIn("Explain the idea", presentation.slides[0].notes_slide.notes_text_frame.text)

    def test_invalid_model_json_releases_hold_without_charge(self):
        op = "pptx-invalid-json-op-0001"
        hold = asyncio.run(wallet.hold(self.row, "powerpoint", 1, op, True, reserve_usd=1.0))
        now = osk._now()
        job_id = "pptx-invalid-json-job-0001"
        with osk._engine().begin() as conn:
            conn.execute(osk._pptx_jobs.insert().values(
                id=job_id, code_id=self.code_id, op_id=op, status="queued", progress=1,
                message="queued", title="Bad JSON", subject="Mathematics",
                grade="Grade 12", language="French", model="fake/model",
                created_at=now, updated_at=now
            ))

        class ApiResponse:
            status_code = 200
            headers = {}
            text = ""
            def json(self):
                return {"choices": [{"message": {"content": "not JSON"}}],
                        "usage": {"cost": 0.02}}

        async def fake_openrouter(*args, **kwargs):
            return ApiResponse()

        class FakeCipher:
            def decrypt(self, value):
                return b"fake-openrouter-key"

        async def run():
            with patch.object(osk, "_openrouter", side_effect=fake_openrouter), \
                 patch.object(osk, "_cipher", return_value=FakeCipher()):
                await osk._pptx_execute_job(
                    job_id, self.row, "fake-key",
                    osk.PowerPointGenerateRequest(
                        model="fake/model", title="Bad JSON", subject="Mathematics",
                        grade="Grade 12", language="French", approved=True,
                        approved_estimate_usd=1.0, op=op
                    ), "", hold
                )

        asyncio.run(run())
        with osk._engine().connect() as conn:
            saved = conn.execute(osk.select(osk._pptx_jobs).where(osk._pptx_jobs.c.id == job_id)).first()
            ledger = conn.execute(wallet.select(wallet.ops).where(
                wallet.ops.c.code_id == self.code_id, wallet.ops.c.op_id == op)).first()
        self.assertEqual(saved.status, "failed")
        self.assertIsNone(saved.result)
        self.assertEqual(ledger.status, "released")
        self.assertEqual(float(ledger.price_usd or 0), 0.0)



class PowerPointRendererValidationTests(unittest.TestCase):
    def setUp(self):
        self.deck = {
            "title": "Validation fixture", "subject": "Mathematics",
            "grade": "Grade 12", "language": "English",
            "slides": [
                {
                    "stage": (index // 2) + 1, "section": f"Stage {(index // 2) + 1}", "title": f"Slide {index + 1}",
                    "body": "A short explanation.", "bullets": ["One point"],
                    "visual": ({"type": "steps", "items": ["Observe", "Explain"]}
                               if index < 6 else {"type": "none"}),
                    "teacher_notes": "Explain the concept and check the expected student answer."
                }
                for index in range(18)
            ]
        }

    def test_persistent_header_contains_brand_grade_and_subject_on_every_slide(self):
        from pptx import Presentation
        from pptx_renderer import render_pptx
        raw, count, _ = render_pptx(self.deck)
        presentation = Presentation(io.BytesIO(raw))
        expected = "CRDP • Grade 12 • Mathematics"
        self.assertEqual(count, 18)
        for slide in presentation.slides:
            slide_text = [shape.text for shape in slide.shapes if getattr(shape, "has_text_frame", False)]
            self.assertIn("NABIL AI", slide_text)
            self.assertIn(expected, slide_text)

    def test_missing_persistent_header_metadata_fails_package_gate(self):
        from pptx import Presentation
        from pptx_renderer import _validate_pptx_package, render_pptx
        raw, count, _ = render_pptx(self.deck)
        presentation = Presentation(io.BytesIO(raw))
        for slide in presentation.slides:
            for shape in slide.shapes:
                if getattr(shape, "has_text_frame", False) and shape.text == "CRDP • Grade 12 • Mathematics":
                    shape.text = "CRDP • Grade 12"
        stream = io.BytesIO()
        presentation.save(stream)
        with self.assertRaisesRegex(RuntimeError, "مفقودة أو غير مطابقة"):
            _validate_pptx_package(stream.getvalue(), count, "CRDP • Grade 12 • Mathematics")

    def test_empty_visual_labels_do_not_pass_quality_gate(self):
        from pptx_renderer import validate_deck
        broken = json.loads(json.dumps(self.deck))
        broken["slides"][0]["visual"] = {"type": "steps", "items": []}
        with self.assertRaisesRegex(ValueError, "عنصرين واضحين"):
            validate_deck(broken)

    def test_visual_quality_gate_counts_only_renderable_visuals(self):
        from pptx_renderer import validate_deck
        broken = json.loads(json.dumps(self.deck))
        for slide in broken["slides"][:6]:
            slide["visual"] = {"type": "none"}
        with self.assertRaisesRegex(ValueError, "ست شرائح"):
            validate_deck(broken)

    def test_stages_must_be_in_order(self):
        from pptx_renderer import validate_deck
        broken = json.loads(json.dumps(self.deck))
        broken["slides"][4]["stage"] = 1
        with self.assertRaisesRegex(ValueError, "ترتيب المراحل"):
            validate_deck(broken)


    def test_table_with_inconsistent_columns_is_rejected(self):
        from pptx_renderer import validate_deck
        broken = json.loads(json.dumps(self.deck))
        broken["slides"][0]["visual"] = {
            "type": "table", "rows": [["Term", "Meaning", "Example"], ["Limit", "Boundary"]]
        }
        with self.assertRaisesRegex(ValueError, "عدد أعمدة الجدول"):
            validate_deck(broken)


    def test_slide_text_between_221_and_300_chars_is_accepted(self):
        from pptx_renderer import validate_deck
        expanded = json.loads(json.dumps(self.deck))
        expanded["slides"][0]["body"] = "x" * 250
        normalized = validate_deck(expanded)
        self.assertEqual(len(normalized["slides"][0]["body"]), 250)

    def test_overlong_slide_text_is_rejected_before_rendering(self):
        from pptx_renderer import validate_deck
        broken = json.loads(json.dumps(self.deck))
        broken["slides"][0]["body"] = "x" * 301
        with self.assertRaisesRegex(ValueError, "نص الشريحة"):
            validate_deck(broken)


    def test_crdp_system_prompt_injects_all_lesson_context_fields(self):
        payload = osk.PowerPointGenerateRequest(
            title="Functional Groups",
            subject="Chemistry",
            grade="Grade 12 LS",
            language="English",
            instructions="Explain with verified examples.",
            approved=True,
            approved_estimate_usd=1.0,
            op="pptx-prompt-context-0001",
        )
        rendered = osk._pptx_system_prompt(payload)
        for expected in (
            "Functional Groups", "Chemistry", "Grade 12 LS",
            "English", "Explain with verified examples.",
            "الكفايات", "مخرجات التعلم", "ملاحظات الأستاذ",
        ):
            self.assertIn(expected, rendered)
        self.assertNotIn("{{", rendered)
        self.assertNotIn("}}", rendered)

    def test_all_supported_editable_visual_types_render(self):
        from pptx_renderer import render_pptx
        visuals = [
            {"type": "steps", "items": ["Question", "Method", "Answer"]},
            {"type": "timeline", "items": ["Start", "Develop", "Review"]},
            {"type": "cycle", "items": ["Observe", "Think", "Apply"]},
            {"type": "compare", "left": "Direct proportion", "right": "Inverse proportion"},
            {"type": "equation", "text": "a² + b² = c²"},
            {"type": "table", "rows": [["Term", "Meaning"], ["Domain", "Allowed inputs"]]},
        ]
        deck = json.loads(json.dumps(self.deck))
        for index, visual in enumerate(visuals):
            deck["slides"][index]["visual"] = visual
        raw, count, media = render_pptx(deck)
        self.assertEqual(count, 18)
        self.assertEqual(media, 0)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertIn("ppt/presentation.xml", archive.namelist())


    def test_permanent_visual_quality_lock_v31_is_injected_for_every_powerpoint_request(self):
        payload = osk.PowerPointGenerateRequest(
            model="fake/model", title="Cell Structure", subject="Biology",
            grade="Grade 9", language="Arabic", approved=True,
            approved_estimate_usd=1.0, op="pptx-visual-lock-v31-0001"
        )
        rendered = osk._pptx_system_prompt(payload)
        for required in (
            "قفل الجودة البصرية الدائم V3.1",
            "لا يُعد وجود ملف داخل ppt/media/ دليلاً على الجودة",
            "سجل تدقيق",
            "العلامة المائية",
            "الأخطاء الطباعية",
            "RTL/LTR",
            "لا Deploy ولا تعديل على الخدمة الحية",
        ):
            self.assertIn(required, rendered)
        self.assertNotIn("{{", rendered)
        self.assertNotIn("}}", rendered)


if __name__ == "__main__":
    unittest.main()
