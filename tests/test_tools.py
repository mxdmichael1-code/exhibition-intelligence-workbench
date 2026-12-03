import unittest
from unittest.mock import AsyncMock, patch

from exhibition_intel.config import Settings
from exhibition_intel.models import ProviderUsage
from exhibition_intel.tools.providers import DoubaoSearchTool, build_live_tools


class DoubaoSearchToolTest(unittest.IsolatedAsyncioTestCase):
    async def test_search_uses_doubao_web_search_and_returns_sources(self):
        tool = DoubaoSearchTool("test-key", "https://ark.example/api/v3", "test-model")
        tool.client.complete_json = AsyncMock(
            return_value=(
                {
                    "results": [
                        {
                            "title": "Official company page",
                            "url": "https://company.test/about",
                            "snippet": "Company profile",
                            "published_date": "2026-01-10",
                        }
                    ]
                },
                ProviderUsage(provider="doubao", operation="web_search", search_count=1),
            )
        )

        results = await tool.search("ACME official company", 5)

        self.assertEqual(results[0].url, "https://company.test/about")
        kwargs = tool.client.complete_json.await_args.kwargs
        self.assertTrue(kwargs["use_search"])
        self.assertFalse(kwargs["thinking"])

    def test_live_tools_select_doubao_without_serpapi_key(self):
        settings = Settings(
            search_provider="doubao",
            doubao_api_key="test-key",
            doubao_base_url="https://ark.example/api/v3",
            doubao_model="test-model",
        )
        tools = build_live_tools(settings)
        self.assertIsInstance(tools.search, DoubaoSearchTool)


if __name__ == "__main__":
    unittest.main()
