import unittest
from unittest.mock import AsyncMock, patch

from exhibition_intel.config import Settings
from exhibition_intel.llm import LLMTool, KimiLLM, OpenAICompatibleLLM, build_llm


class KimiRequestTest(unittest.TestCase):
    def test_k3_request_uses_supported_parameters(self):
        llm = KimiLLM("test-key", reasoning_effort="low", max_completion_tokens=4096)
        body = llm._build_body("test", "Return a result object.", {"value": 1})
        self.assertEqual(body["model"], "kimi-k3")
        self.assertEqual(body["reasoning_effort"], "low")
        self.assertEqual(body["max_completion_tokens"], 4096)
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertNotIn("temperature", body)
        self.assertNotIn("thinking", body)
        self.assertEqual(llm.max_retries, 4)

    def test_k26_disables_thinking_for_batch_work(self):
        llm = KimiLLM("test-key", model="kimi-k2.6")
        body = llm._build_body("test", "Return JSON.", {})
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertNotIn("reasoning_effort", body)
        self.assertNotIn("temperature", body)

    def test_adaptive_reasoning_matches_task_complexity(self):
        llm = KimiLLM("test-key", reasoning_effort="adaptive")
        discovery = llm._build_body("exhibitor_discovery", "Return JSON.", {})
        analysis = llm._build_body("market_relevance", "Return JSON.", {})
        critique = llm._build_body("critic", "Return JSON.", {})
        self.assertEqual(discovery["reasoning_effort"], "low")
        self.assertEqual(analysis["reasoning_effort"], "high")
        self.assertEqual(critique["reasoning_effort"], "high")
        self.assertNotIn("max_completion_tokens", discovery)

    def test_explicit_reasoning_effort_overrides_adaptive_mapping(self):
        llm = KimiLLM("test-key", reasoning_effort="max")
        body = llm._build_body("exhibitor_discovery", "Return JSON.", {})
        self.assertEqual(body["reasoning_effort"], "max")

    def test_provider_factory_defaults_to_kimi(self):
        settings = Settings(kimi_api_key="test-key")
        self.assertIsInstance(build_llm(settings), KimiLLM)

    def test_generic_provider_retains_temperature(self):
        llm = OpenAICompatibleLLM("test-key", "https://example.test/v1", "example-model")
        body = llm._build_body("test", "Return JSON.", {})
        self.assertEqual(body["temperature"], 0.1)


class RateLimitRetryTest(unittest.IsolatedAsyncioTestCase):
    async def test_kimi_supervisor_executes_and_returns_tool_results(self):
        llm = KimiLLM("test-key", reasoning_effort="low")
        handler = AsyncMock(return_value={"ok": True, "value": 7})
        tool = LLMTool(
            name="inspect_job",
            description="Inspect one job.",
            parameters={
                "type": "object",
                "properties": {"job_id": {"type": "string"}},
                "required": ["job_id"],
                "additionalProperties": False,
            },
            handler=handler,
        )
        first = {
            "choices": [{"message": {
                "role": "assistant", "content": "",
                "reasoning_content": "I should inspect the job.",
                "tool_calls": [{
                    "id": "call-1", "type": "function",
                    "function": {"name": "inspect_job", "arguments": '{"job_id":"job-1"}'},
                }],
            }}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        }
        second = {
            "choices": [{"message": {
                "role": "assistant", "content": '{"status":"complete"}',
            }}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 4},
        }

        with patch("exhibition_intel.llm._http_json", side_effect=[first, second]) as request:
            result = await llm.run_tool_loop(
                "job_supervision", "Inspect and finish.", {"job_id": "job-1"}, [tool]
            )

        handler.assert_awaited_once_with({"job_id": "job-1"})
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["__provider_usage__"]["prompt_tokens"], 30)
        self.assertEqual(result["__tool_trace__"][0]["name"], "inspect_job")
        second_body = request.call_args_list[1].args[3]
        self.assertEqual(second_body["messages"][2]["reasoning_content"], "I should inspect the job.")
        self.assertEqual(second_body["messages"][3]["role"], "tool")
        self.assertEqual(second_body["messages"][3]["tool_call_id"], "call-1")

    async def test_429_is_retried_after_backoff(self):
        llm = OpenAICompatibleLLM(
            "test-key", "https://example.test/v1", "example-model", max_retries=2
        )
        response = {"choices": [{"message": {"content": '{"ok": true}'}}]}
        with patch(
            "exhibition_intel.llm._http_json",
            side_effect=[RuntimeError("HTTP Error 429: Too Many Requests"), response],
        ) as request, patch("exhibition_intel.llm.asyncio.sleep", new_callable=AsyncMock) as sleep:
            result = await llm.complete_json("test", "Return JSON.", {})

        self.assertEqual(result, {"ok": True})
        self.assertEqual(request.call_count, 2)
        sleep.assert_awaited_once_with(5)

    async def test_socket_disconnect_is_retried(self):
        llm = OpenAICompatibleLLM(
            "test-key", "https://example.test/v1", "example-model", max_retries=2
        )
        response = {"choices": [{"message": {"content": '{"ok": true}'}}]}
        with patch(
            "exhibition_intel.llm._http_json",
            side_effect=[ConnectionResetError("Remote end closed connection without response"), response],
        ) as request, patch("exhibition_intel.llm.asyncio.sleep", new_callable=AsyncMock) as sleep:
            result = await llm.complete_json("test", "Return JSON.", {})

        self.assertEqual(result, {"ok": True})
        self.assertEqual(request.call_count, 2)
        sleep.assert_awaited_once_with(5)


if __name__ == "__main__":
    unittest.main()
