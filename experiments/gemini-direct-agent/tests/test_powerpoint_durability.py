import asyncio
import io
import os
import sys
import unittest
import zipfile
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

import accounts
import auth_routes
import openrouter_student_keys as osk
import wallet


class PowerPointDurabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = accounts.Store(url="sqlite://")
        auth_routes.use_store(cls.store)
        osk._engine()
        wallet._engine()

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

    def test_schema_has_persisted_library_metadata(self):
        from sqlalchemy import inspect
        columns = {c["name"] for c in inspect(osk._engine()).get_columns("nabil_powerpoint_jobs")}
        self.assertTrue({"result", "status", "code_id", "op_id", "title", "subject", "grade", "language", "model"} <= columns)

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

    def test_nested_openrouter_file_reference_is_found(self):
        cid, fid = osk._pptx_find_file({"output": [{"content": [{"container_id": "container_test",
            "files": [{"file_id": "cfile_test"}]}]}]})
        self.assertEqual(cid, "container_test")
        self.assertEqual(fid, "cfile_test")


if __name__ == "__main__":
    unittest.main()
