import unittest
from unittest.mock import patch

from exhibition_intel.doubao import DoubaoResearchClient, refinement_thinking


class DoubaoRequestTest(unittest.IsolatedAsyncioTestCase):
    async def test_responses_request_uses_search_and_disabled_thinking(self):
        response = {
            "output": [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": '{"confirmed_name":"ACME","country":"Germany"}',
                            "annotations": [{"type": "url_citation", "url": "https://acme.test"}],
                        }
                    ],
                }
            ],
            "usage": {"input_tokens": 5000, "output_tokens": 1000},
        }
        client = DoubaoResearchClient(
            "test-key", "https://ark.example/api/v3", "doubao-seed-2-0-lite-260215"
        )
        with patch("exhibition_intel.doubao._http_json", return_value=response) as request:
            result, usage = await client.complete_json(
                "company_triage", "Return company data.", {"company": "ACME"},
                use_search=True, thinking=False,
            )

        body = request.call_args.args[3]
        self.assertEqual(request.call_args.args[0], "https://ark.example/api/v3/responses")
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertEqual(body["tools"], [{"type": "web_search"}])
        self.assertEqual(body["tool_choice"], "required")
        self.assertEqual(body["text"], {"format": {"type": "json_object"}})
        self.assertEqual(result["confirmed_name"], "ACME")
        self.assertEqual(result["evidence_urls"], ["https://acme.test"])
        self.assertEqual(usage.search_count, 1)
        self.assertEqual(usage.input_tokens, 5000)
        self.assertEqual(usage.output_tokens, 1000)
        self.assertAlmostEqual(usage.estimated_cost_cny, 0.0066)

    async def test_markdown_json_is_accepted(self):
        response = {"output_text": '```json\n{"ok":true}\n```'}
        client = DoubaoResearchClient("test-key", "https://ark.example/api/v3", "model")
        with patch("exhibition_intel.doubao._http_json", return_value=response):
            result, usage = await client.complete_json("test", "Return JSON.", {})
        self.assertEqual(result, {"ok": True})
        self.assertEqual(usage.search_count, 0)

    async def test_malformed_json_is_repaired_without_repeating_search(self):
        malformed = {
            "output_text": '{"confirmed_name":"ACME" "country":"Germany"}',
            "usage": {"input_tokens": 100, "output_tokens": 50},
        }
        repaired = {
            "output_text": '{"confirmed_name":"ACME","country":"Germany"}',
            "usage": {"input_tokens": 60, "output_tokens": 40},
        }
        client = DoubaoResearchClient("test-key", "https://ark.example/api/v3", "model")
        with patch(
            "exhibition_intel.doubao._http_json", side_effect=[malformed, repaired]
        ) as request:
            result, usage = await client.complete_json(
                "company_triage", "Return company data.", {"company": "ACME"},
                use_search=True,
            )

        self.assertEqual(result["country"], "Germany")
        self.assertEqual(request.call_count, 2)
        search_body = request.call_args_list[0].args[3]
        repair_body = request.call_args_list[1].args[3]
        self.assertIn("tools", search_body)
        self.assertNotIn("tools", repair_body)
        self.assertEqual(repair_body["text"], {"format": {"type": "json_object"}})
        self.assertEqual(usage.request_count, 2)
        self.assertEqual(usage.search_count, 1)
        self.assertEqual(usage.retries, 1)
        self.assertEqual(usage.input_tokens, 160)
        self.assertEqual(usage.output_tokens, 90)

    async def test_output_schema_is_advisory_by_default(self):
        response = {"output_text": '{"answer":"yes"}'}
        schema = {
            "type": "object",
            "properties": {"answer": {"type": "string"}},
            "required": ["answer"],
            "additionalProperties": False,
        }
        client = DoubaoResearchClient("test-key", "https://ark.example/api/v3", "model")
        with patch("exhibition_intel.doubao._http_json", return_value=response) as request:
            result, _ = await client.complete_json(
                "incremental_research", "Answer the question.", {}, output_schema=schema
            )

        body = request.call_args.args[3]
        self.assertEqual(result, {"answer": "yes"})
        self.assertEqual(
            body["text"]["format"],
            {
                "type": "json_schema",
                "name": "incremental_research",
                "strict": False,
                "schema": schema,
            },
        )

    async def test_output_schema_can_be_strict_when_explicitly_requested(self):
        response = {"output_text": '{"answer":"yes"}'}
        schema = {
            "type": "object",
            "properties": {"answer": {"type": "string"}},
            "required": ["answer"],
            "additionalProperties": False,
        }
        client = DoubaoResearchClient("test-key", "https://ark.example/api/v3", "model")
        with patch("exhibition_intel.doubao._http_json", return_value=response) as request:
            await client.complete_json(
                "strict_test", "Answer the question.", {},
                output_schema=schema, strict_schema=True,
            )

        self.assertTrue(request.call_args.args[3]["text"]["format"]["strict"])

    async def test_unsupported_native_format_falls_back_once(self):
        unsupported = RuntimeError("HTTP error 400: text.format is unsupported")
        response = {"output_text": '{"ok":true}'}
        client = DoubaoResearchClient("test-key", "https://ark.example/api/v3", "legacy-model")
        with patch(
            "exhibition_intel.doubao._http_json", side_effect=[unsupported, response]
        ) as request:
            result, usage = await client.complete_json("test", "Return JSON.", {})

        self.assertEqual(result, {"ok": True})
        self.assertIn("text", request.call_args_list[0].args[3])
        self.assertNotIn("text", request.call_args_list[1].args[3])
        self.assertEqual(usage.request_count, 2)
        self.assertEqual(usage.retries, 1)

    async def test_ssl_eof_disconnect_is_retried(self):
        response = {"output_text": '{"ok":true}'}
        client = DoubaoResearchClient(
            "test-key", "https://ark.example/api/v3", "model", max_retries=1
        )
        ssl_eof = RuntimeError(
            "HTTP request failed: <urlopen error EOF occurred in violation of protocol>"
        )
        with patch(
            "exhibition_intel.doubao._http_json", side_effect=[ssl_eof, response]
        ) as request, patch("exhibition_intel.doubao.asyncio.sleep") as sleep:
            result, usage = await client.complete_json(
                "market_brief", "Return JSON.", {}, use_search=True
            )

        self.assertEqual(result, {"ok": True})
        self.assertEqual(request.call_count, 2)
        sleep.assert_awaited_once_with(3)
        self.assertEqual(usage.request_count, 2)
        self.assertEqual(usage.search_count, 2)
        self.assertEqual(usage.retries, 1)

    def test_missing_key_and_disabled_search_are_clear_configuration_errors(self):
        with self.assertRaisesRegex(ValueError, "DOUBAO_API_KEY"):
            DoubaoResearchClient("", "https://ark.example/api/v3", "model")
        with self.assertRaisesRegex(ValueError, "DOUBAO_WEB_SEARCH_ENABLED"):
            DoubaoResearchClient("key", "https://ark.example/api/v3", "model", False)

    def test_reasoning_mapping_only_enables_uncertain_refinement(self):
        self.assertFalse(refinement_thinking("low", True))
        self.assertFalse(refinement_thinking("adaptive", False))
        self.assertTrue(refinement_thinking("adaptive", True))
        self.assertTrue(refinement_thinking("high", False))


if __name__ == "__main__":
    unittest.main()
