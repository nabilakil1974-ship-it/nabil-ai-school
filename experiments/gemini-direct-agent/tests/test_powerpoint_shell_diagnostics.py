import json
import unittest
from unittest.mock import AsyncMock, patch

import openrouter_student_keys as osk


def diagnostic(items):
    return osk._pptx_diagnostics_v5_1({"output": items}, "ctr_test", None)


class PowerPointShellDiagnosticsTests(unittest.TestCase):
    def test_paired_shell_call_and_output_succeed(self):
        result = diagnostic([
            {"type": "shell_call", "call_id": "c1", "status": "completed"},
            {"type": "shell_call_output", "call_id": "c1", "status": "completed", "exit_code": 0},
        ])
        self.assertTrue(result["shell_executed"])
        self.assertTrue(result["shell_completed_ok"])

    def test_nonzero_first_output_cannot_be_hidden_by_later_zero(self):
        result = diagnostic([
            {"type": "shell_call", "call_id": "c1", "status": "completed"},
            {"type": "shell_call_output", "call_id": "c1", "status": "failed", "exit_code": 7},
            {"type": "shell_call_output", "call_id": "c1", "status": "completed", "exit_code": 0},
        ])
        self.assertFalse(result["shell_completed_ok"])
        self.assertEqual(result["shell_calls"][0]["paired_outputs_count"], 2)

    def test_error_output_cannot_be_hidden_by_later_clean_output(self):
        result = diagnostic([
            {"type": "shell_call", "call_id": "c1", "status": "completed"},
            {"type": "shell_call_output", "call_id": "c1", "status": "completed", "exit_code": 0,
             "error": {"message": "earlier shell error"}},
            {"type": "shell_call_output", "call_id": "c1", "status": "completed", "exit_code": 0},
        ])
        self.assertFalse(result["shell_completed_ok"])

    def test_running_and_unknown_call_statuses_block_success(self):
        for status in ("running", "in_progress", "queued", "pending", "mystery"):
            with self.subTest(status=status):
                result = diagnostic([
                    {"type": "shell_call", "call_id": "c1", "status": status},
                    {"type": "shell_call_output", "call_id": "c1", "status": "completed", "exit_code": 0},
                ])
                self.assertFalse(result["shell_completed_ok"])
                self.assertFalse(result["shell_calls"][0]["succeeded"])

    def test_allowed_call_statuses_are_explicit(self):
        for status in ("", "completed", "ok", "succeeded"):
            with self.subTest(status=status):
                result = diagnostic([
                    {"type": "shell_call", "call_id": "c1", "status": status},
                    {"type": "shell_call_output", "call_id": "c1", "status": "completed", "exit_code": 0},
                ])
                self.assertTrue(result["shell_completed_ok"])

    def test_unknown_output_status_blocks_success(self):
        result = diagnostic([
            {"type": "shell_call", "call_id": "c1", "status": "completed"},
            {"type": "shell_call_output", "call_id": "c1", "status": "in_progress", "exit_code": 0},
        ])
        self.assertFalse(result["shell_completed_ok"])

    def test_exit_code_must_be_integer_zero_not_bool_or_string(self):
        for exit_code in (None, "0", False, True, 1):
            with self.subTest(exit_code=exit_code):
                result = diagnostic([
                    {"type": "shell_call", "call_id": "c1", "status": "completed"},
                    {"type": "shell_call_output", "call_id": "c1", "status": "completed", "exit_code": exit_code},
                ])
                self.assertFalse(result["shell_completed_ok"])

    def test_duplicate_call_ids_block_success(self):
        result = diagnostic([
            {"type": "shell_call", "call_id": "c1", "status": "completed"},
            {"type": "shell_call", "call_id": "c1", "status": "completed"},
            {"type": "shell_call_output", "call_id": "c1", "status": "completed", "exit_code": 0},
        ])
        self.assertFalse(result["shell_completed_ok"])
        self.assertEqual(result["duplicate_call_ids"], ["c1"])

    def test_orphan_shell_output_blocks_success(self):
        result = diagnostic([
            {"type": "shell_call", "call_id": "c1", "status": "completed"},
            {"type": "shell_call_output", "call_id": "orphan", "status": "completed", "exit_code": 0},
            {"type": "shell_call_output", "call_id": "c1", "status": "completed", "exit_code": 0},
        ])
        self.assertFalse(result["shell_completed_ok"])
        self.assertEqual(result["orphan_shell_outputs_count"], 1)

    def test_unknown_exec_type_is_preserved_but_not_counted_as_shell(self):
        result = diagnostic([
            {"type": "custom_sandbox_exec", "stdout": "done", "exit_code": 0},
            {"type": "shell_call", "call_id": "c1", "status": "completed"},
            {"type": "shell_call_output", "call_id": "c1", "status": "completed", "exit_code": 0},
        ])
        self.assertEqual(result["unknown_exec_types"], ["custom_sandbox_exec"])
        self.assertEqual(len(result["shell_calls"]), 1)
        self.assertTrue(result["shell_completed_ok"])

    def test_shell_call_without_id_requires_explicit_zero_exit(self):
        good = diagnostic([{"type": "shell_call", "status": "completed", "exit_code": 0}])
        bad = diagnostic([{"type": "shell_call", "status": "completed"}])
        self.assertTrue(good["shell_completed_ok"])
        self.assertFalse(bad["shell_completed_ok"])

    def test_secret_redaction_covers_headers_keys_and_nested_fields(self):
        safe = osk._redact_value({
            "authorization": "Bearer abc.def",
            "nested": {"api_key": "sk-or-v1-verysecret", "message": "token=supersecret"},
            "stdout": "Authorization: Basic dXNlcjpwYXNz",
        }, max_str_len=1500)
        rendered = str(safe)
        self.assertNotIn("abc.def", rendered)
        self.assertNotIn("verysecret", rendered)
        self.assertNotIn("supersecret", rendered)
        self.assertNotIn("dXNlcjpwYXNz", rendered)

    def test_nested_container_file_pair_is_found(self):
        pair = osk._pptx_find_file({
            "output": [{"content": [{"container_id": "ctr_1", "files": [{"file_id": "cfile_1"}]}]}]
        })
        self.assertEqual(pair, ("ctr_1", "cfile_1"))

    def test_unrelated_container_and_file_siblings_are_not_paired(self):
        pair = osk._pptx_find_file({
            "output": [
                {"container_id": "ctr_wrong", "content": [{"type": "message"}]},
                {"files": [{"file_id": "cfile_unrelated"}]},
            ]
        })
        self.assertEqual(pair, (None, None))

    def test_ambiguous_distinct_file_pairs_are_rejected(self):
        pair = osk._pptx_find_file({
            "output": [
                {"container_id": "ctr_1", "files": [{"file_id": "cfile_1"}]},
                {"container_id": "ctr_2", "files": [{"file_id": "cfile_2"}]},
            ]
        })
        self.assertEqual(pair, (None, None))

    def test_same_file_pair_repeated_in_nested_representation_is_deduplicated(self):
        pair = osk._pptx_find_file({
            "output": [{"container_id": "ctr_1", "files": [{"file_id": "cfile_1", "container_id": "ctr_1"}]}]
        })
        self.assertEqual(pair, ("ctr_1", "cfile_1"))

    def test_timeout_settings_default_and_bound_values(self):
        self.assertEqual(osk._pptx_timeout_seconds(None, 900, 120, 1800), 900)
        self.assertEqual(osk._pptx_timeout_seconds("bad", 900, 120, 1800), 900)
        self.assertEqual(osk._pptx_timeout_seconds("45", 900, 120, 1800), 120)
        self.assertEqual(osk._pptx_timeout_seconds("9999", 900, 120, 1800), 1800)
        self.assertGreaterEqual(osk.PPTX_JOB_STALE_TIMEOUT_SECONDS,
                                osk.PPTX_OPENROUTER_TOTAL_TIMEOUT_SECONDS + 120)

    def test_actual_cost_comes_only_from_this_response_usage(self):
        self.assertEqual(osk._pptx_reported_actual_cost({"usage": {"cost": 0.25}}), 0.25)
        for data in (
            {},
            {"usage": {}},
            {"usage": {"cost": None}},
            {"usage": {"cost": 0}},
            {"usage": {"cost": -0.2}},
            {"usage": {"cost": "not-a-number"}},
            {"usage": {"cost": float("nan")}},
            {"usage": {"cost": float("inf")}},
            {"usage": {"total_cost": 0.25}},
        ):
            with self.subTest(data=data):
                self.assertEqual(osk._pptx_reported_actual_cost(data), 0.0)

    def test_final_price_requires_a_real_positive_provider_cost(self):
        self.assertEqual(osk._pptx_final_price_from_actual_cost(0.25), 0.5)
        for invalid in (None, 0, -0.1, float("nan"), float("inf")):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    osk._pptx_final_price_from_actual_cost(invalid)

    def test_openrouter_shell_bundle_with_command_outcome_succeeds(self):
        item = {
            "type": "openrouter:shell",
            "id": "st_1",
            "call_id": "call_1",
            "status": "completed",
            "container_id": "ctr_1",
            "action": {"commands": ["python make_pptx.py"]},
            "output": [{
                "stdout": "created",
                "stderr": "",
                "outcome": {"type": "exit", "exit_code": 0},
            }],
            "files": [{"file_id": "cfile_pptx"}],
        }
        result = diagnostic([item])
        self.assertTrue(result["shell_executed"])
        self.assertTrue(result["shell_completed_ok"])
        self.assertEqual(result["shell_calls"][0]["paired_outputs_count"], 1)
        self.assertEqual(osk._pptx_find_file({"output": [item]}), ("ctr_1", "cfile_pptx"))

    def test_openrouter_shell_bundle_requires_every_command_to_succeed(self):
        item = {
            "type": "openrouter:shell",
            "id": "st_2",
            "call_id": "call_2",
            "status": "completed",
            "action": {"commands": ["first", "second"]},
            "output": [
                {"stdout": "ok", "stderr": "", "outcome": {"type": "exit", "exit_code": 0}},
                {"stdout": "", "stderr": "failed", "outcome": {"type": "exit", "exit_code": 2}},
            ],
        }
        result = diagnostic([item])
        self.assertTrue(result["shell_executed"])
        self.assertFalse(result["shell_completed_ok"])
        self.assertEqual(result["shell_calls"][0]["paired_outputs_count"], 2)

    def test_openrouter_shell_timeout_blocks_success(self):
        item = {
            "type": "openrouter:shell",
            "call_id": "call_timeout",
            "status": "completed",
            "action": {"commands": ["long_running_command"]},
            "output": [{"stdout": "", "stderr": "", "outcome": {"type": "timeout"}}],
        }
        result = diagnostic([item])
        self.assertFalse(result["shell_completed_ok"])

    def test_openrouter_shell_without_command_results_is_not_success(self):
        item = {
            "type": "openrouter:shell",
            "call_id": "call_empty",
            "status": "completed",
            "action": {"commands": ["python make_pptx.py"]},
            "output": [],
        }
        result = diagnostic([item])
        self.assertFalse(result["shell_completed_ok"])


    def test_generation_prompt_requests_structured_json_and_never_shell_code(self):
        prompt = osk._pptx_prompt(osk.PowerPointRequest(
            title="Limits", subject="Mathematics", grade="Grade 12", language="French"
        ))
        self.assertIn("كائن JSON فقط", prompt)
        self.assertIn('"slides"', prompt)
        self.assertIn('"teacher_notes"', prompt)
        self.assertIn("لا تُنشئ ملفاً ولا تكتب شيفرة برمجية", prompt)
        self.assertNotIn("PptxGenJS", prompt)
        self.assertNotIn("OpenRouter hosted Linux shell", prompt)


class PowerPointSSEStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_sse_event_sequence_preserves_shell_bundle_and_file_reference(self):
        shell_item = {
            "type": "openrouter:shell", "id": "st_sse", "call_id": "call_sse",
            "status": "completed", "container_id": "ctr_sse",
            "action": {"commands": ["python make_pptx.py"]},
            "output": [{"stdout": "created", "stderr": "",
                        "outcome": {"type": "exit", "exit_code": 0}}],
            "files": [{"file_id": "cfile_sse"}],
        }
        response_data = {"id": "resp_sse", "status": "completed",
                         "usage": {"cost": 0.125}, "output": [shell_item]}
        events = [
            {"type": "response.created", "response": {"id": "resp_sse", "model": "test-model"}},
            {"type": "response.output_item.added", "item": shell_item},
            {"type": "response.output_item.done", "item": shell_item},
            {"type": "response.completed", "response": response_data},
        ]
        lines = []
        for event in events:
            lines.extend(["data: " + json.dumps(event), ""])

        class FakeResponse:
            status_code = 200
            headers = {"content-type": "text/event-stream", "x-request-id": "req_sse"}
            async def aiter_lines(self):
                for line in lines:
                    yield line

        class FakeStream:
            async def __aenter__(self):
                return FakeResponse()
            async def __aexit__(self, *args):
                return False

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            def stream(self, *args, **kwargs):
                return FakeStream()

        with (
            patch.object(osk.httpx, "AsyncClient", FakeClient),
            patch.object(osk, "_pptx_event"),
            patch.object(osk, "_pptx_update_job", new=AsyncMock()),
        ):
            final = await osk._pptx_stream_response_inner("job_sse", "test-key", {"model": "test-model"})

        self.assertEqual(final["id"], "resp_sse")
        self.assertEqual(osk._pptx_find_file(final), ("ctr_sse", "cfile_sse"))
        diagnostics = osk._pptx_diagnostics_v5_1(final, "ctr_sse", "cfile_sse")
        self.assertTrue(diagnostics["shell_executed"])
        self.assertTrue(diagnostics["shell_completed_ok"])
        self.assertEqual(osk._pptx_reported_actual_cost(final), 0.125)


if __name__ == "__main__":
    unittest.main()
