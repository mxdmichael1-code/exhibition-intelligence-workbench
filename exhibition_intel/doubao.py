"""Doubao Responses API adapter for grounded expansion research.

Pipeline code calls only ``complete_json``. This module owns request shaping,
web-search activation, retry/backoff, malformed-JSON repair, citation URL
extraction, and provider-usage accounting.
"""

import asyncio
import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from .config import Settings
from .models import ProviderUsage
from .tools.providers import _http_json


class DoubaoResearchClient:
    """Small dependency-free client for Doubao structured research.

    The Responses API can return text in several equivalent shapes.  The parser
    intentionally accepts all documented shapes so provider SDK changes do not
    leak into the pipeline.
    """

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        web_search_enabled: bool = True,
        timeout: int = 180,
        max_retries: int = 3,
    ):
        if not api_key:
            raise ValueError(
                "DOUBAO_API_KEY is required in live mode. Add it to .env and enable "
                "Web Search in the Volcano Engine console."
            )
        if not web_search_enabled:
            raise ValueError(
                "DOUBAO_WEB_SEARCH_ENABLED must be true for the live inbound/outbound workflow."
            )
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.web_search_enabled = web_search_enabled
        self.timeout = timeout
        self.max_retries = max(0, max_retries)

    @classmethod
    def from_settings(cls, settings: Settings) -> "DoubaoResearchClient":
        return cls(
            settings.doubao_api_key,
            settings.doubao_base_url,
            settings.doubao_model,
            settings.doubao_web_search_enabled,
        )

    async def complete_json(
        self,
        operation: str,
        instructions: str,
        payload: Dict[str, Any],
        use_search: bool = False,
        thinking: bool = False,
        output_schema: Optional[Dict[str, Any]] = None,
        strict_schema: bool = False,
    ) -> Tuple[Dict[str, Any], ProviderUsage]:
        """Return native structured output plus request/search telemetry.

        Volcengine Responses API uses ``text.format``. Stable task contracts
        may pass ``output_schema`` for strict ``json_schema`` mode; all other
        calls use native ``json_object`` mode. Schemas are advisory by default
        so evidence-shaped answers are not rejected merely because an optional
        field does not fit; callers may explicitly request strict mode. The
        legacy parser/repair path remains only as a compatibility guard.
        """
        format_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", operation).strip("_") or "research"
        response_format: Dict[str, Any]
        if output_schema:
            response_format = {
                "type": "json_schema",
                "name": format_name[:64],
                "strict": strict_schema,
                "schema": output_schema,
            }
        else:
            response_format = {"type": "json_object"}
        body: Dict[str, Any] = {
            "model": self.model,
            "input": [
                {
                    "type": "message",
                    "role": "system",
                    "content": [
                        {
                            "type": "input_text",
                            "text": (
                                "Use the configured JSON output format. Preserve source URLs, distinguish "
                                "verified facts from inference, and never invent facts.\n\n" + instructions
                            ),
                        }
                    ],
                },
                {
                    "type": "message",
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": json.dumps(payload, ensure_ascii=False),
                        }
                    ],
                },
            ],
            "thinking": {"type": "enabled" if thinking else "disabled"},
            "text": {"format": response_format},
        }
        if use_search:
            body["tools"] = [{"type": "web_search"}]
            body["tool_choice"] = "required"

        started = time.monotonic()
        response: Dict[str, Any] = {}
        responses: List[Dict[str, Any]] = []
        retries = 0
        request_count = 0
        search_count = 0
        native_output_enabled = True

        async def post(request_body: Dict[str, Any], counts_as_search: bool) -> Dict[str, Any]:
            nonlocal retries, request_count, search_count
            for network_attempt in range(self.max_retries + 1):
                request_count += 1
                if counts_as_search:
                    search_count += 1
                try:
                    result = await asyncio.to_thread(
                        _http_json,
                        self.base_url + "/responses",
                        "POST",
                        {"Authorization": "Bearer " + self.api_key},
                        request_body,
                        self.timeout,
                    )
                    responses.append(result)
                    return result
                except (RuntimeError, OSError) as exc:
                    lowered = str(exc).casefold()
                    retryable = isinstance(exc, OSError) or any(
                        marker in lowered
                        for marker in (
                            "http error 429",
                            "http error 500",
                            "http error 502",
                            "http error 503",
                            "http error 504",
                            "timeout",
                            "timed out",
                            "connection reset",
                            "remote end closed",
                            "eof occurred",
                            "violation of protocol",
                            "unexpected eof",
                            "ssl eof",
                        )
                    )
                    if not retryable or network_attempt >= self.max_retries:
                        raise
                    retries += 1
                    await asyncio.sleep(min(3 * (2 ** network_attempt), 30))
            raise RuntimeError("Doubao request did not return a response")

        try:
            data: Dict[str, Any]
            for format_attempt in range(self.max_retries + 1):
                try:
                    response = await post(body, use_search)
                except RuntimeError as exc:
                    # Structured output is beta and unsupported by a small set
                    # of older/deployment-specific models. Fall back once to
                    # the prior prompt+parser behavior without hiding unrelated
                    # 400 errors such as a disabled Web Search tool.
                    if native_output_enabled and self._structured_output_rejected(str(exc)):
                        body = dict(body)
                        body.pop("text", None)
                        native_output_enabled = False
                        retries += 1
                        response = await post(body, use_search)
                    else:
                        raise
                text = self._response_text(response)
                try:
                    data = self._parse_json(text)
                    break
                except RuntimeError:
                    if format_attempt >= self.max_retries:
                        raise
                    retries += 1
                    repair_body = self._repair_body(text)
                    if not native_output_enabled:
                        repair_body.pop("text", None)
                    repair = await post(repair_body, False)
                    try:
                        data = self._parse_json(self._response_text(repair))
                        break
                    except RuntimeError:
                        if format_attempt >= self.max_retries - 1:
                            raise
                        retries += 1
            else:
                raise RuntimeError("Doubao response remained malformed after retries")
            citations = self._collect_urls(response)
            if citations and not data.get("evidence_urls"):
                data["evidence_urls"] = citations
            usage = self._usage(
                responses, operation, search_count, request_count, retries, started
            )
            return data, usage
        except Exception as exc:
            error_text = str(exc)
            if use_search and any(marker in error_text.casefold() for marker in ("http error 400", "http error 403")):
                error_text += (
                    " Verify that Web Search is activated for this Volcano Engine project "
                    "and that the configured model is allowed to use it."
                )
            usage = ProviderUsage(
                provider="doubao",
                operation=operation,
                request_count=request_count,
                search_count=search_count,
                retries=retries,
                latency_ms=int((time.monotonic() - started) * 1000),
                success=False,
                error=error_text,
            )
            setattr(exc, "provider_usage", usage)
            if error_text != str(exc):
                raise RuntimeError(error_text) from exc
            raise

    @staticmethod
    def _structured_output_rejected(error: str) -> bool:
        """Identify only API validation errors for the native output field."""
        lowered = error.casefold()
        return any(code in lowered for code in ("http error 400", "http error 422")) and any(
            marker in lowered
            for marker in (
                "text.format", "body -> text", "unknown field text", "unknown field: text",
                "json_schema", "json_object", "structured output",
            )
        )

    def _repair_body(self, malformed: str) -> Dict[str, Any]:
        return {
            "model": self.model,
            "input": [
                {
                    "type": "message",
                    "role": "system",
                    "content": [
                        {
                            "type": "input_text",
                            "text": (
                                "Repair the supplied malformed JSON. Return exactly one valid JSON object. "
                                "Preserve every fact, number, string, array, and URL; only fix JSON syntax."
                            ),
                        }
                    ],
                },
                {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": malformed}],
                },
            ],
            "thinking": {"type": "disabled"},
            "text": {"format": {"type": "json_object"}},
        }

    @staticmethod
    def _response_text(response: Dict[str, Any]) -> str:
        if isinstance(response.get("output_text"), str):
            return response["output_text"]
        parts: List[str] = []
        for item in response.get("output", []) if isinstance(response.get("output"), list) else []:
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("text"), str):
                parts.append(item["text"])
            for content in item.get("content", []) if isinstance(item.get("content"), list) else []:
                if isinstance(content, dict) and isinstance(content.get("text"), str):
                    parts.append(content["text"])
        if parts:
            return "\n".join(parts)
        try:
            return str(response["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError):
            raise RuntimeError("Doubao response did not contain output text")

    @staticmethod
    def _parse_json(text: str) -> Dict[str, Any]:
        clean = text.strip()
        if clean.startswith("```"):
            clean = re.sub(r"^```(?:json)?\s*|\s*```$", "", clean, flags=re.IGNORECASE)
        match = re.search(r"\{.*\}", clean, flags=re.DOTALL)
        candidate = match.group(0) if match else clean
        candidate = re.sub(r",(\s*[}\]])", r"\1", candidate)
        try:
            value = json.loads(candidate)
        except json.JSONDecodeError as exc:
            raise RuntimeError("Doubao response was malformed JSON: %s" % exc) from exc
        if not isinstance(value, dict):
            raise RuntimeError("Doubao response must be a JSON object")
        return value

    @classmethod
    def _collect_urls(cls, value: Any) -> List[str]:
        urls: List[str] = []

        def walk(item: Any) -> None:
            if isinstance(item, dict):
                for key, child in item.items():
                    if key in ("url", "source_url") and isinstance(child, str) and child.startswith("http"):
                        if child not in urls:
                            urls.append(child)
                    else:
                        walk(child)
            elif isinstance(item, list):
                for child in item:
                    walk(child)

        walk(value)
        return urls

    @staticmethod
    def _usage(
        responses: List[Dict[str, Any]],
        operation: str,
        search_count: int,
        request_count: int,
        retries: int,
        started: float,
    ) -> ProviderUsage:
        input_tokens = 0
        output_tokens = 0
        cached = 0
        for response in responses:
            raw = response.get("usage", {}) if isinstance(response.get("usage"), dict) else {}
            input_tokens += int(raw.get("input_tokens", raw.get("prompt_tokens", 0)) or 0)
            output_tokens += int(raw.get("output_tokens", raw.get("completion_tokens", 0)) or 0)
            cached += int(
                raw.get("cached_tokens", raw.get("input_tokens_details", {}).get("cached_tokens", 0)) or 0
            )
        # Doubao Seed 2.0 Lite public rates: CNY 0.6/M input, 3.6/M output,
        # and 0.12/M cache-hit input. Public-web calls are left at zero because
        # the account-level 20k monthly allowance cannot be known locally.
        cost_cny = (
            max(0, input_tokens - cached) * 0.6 / 1_000_000
            + cached * 0.12 / 1_000_000
            + output_tokens * 3.6 / 1_000_000
        )
        return ProviderUsage(
            provider="doubao",
            operation=operation,
            request_count=request_count,
            search_count=search_count,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=cached,
            retries=retries,
            latency_ms=int((time.monotonic() - started) * 1000),
            estimated_cost_cny=round(cost_cny, 6),
        )


def refinement_thinking(reasoning_effort: str, uncertain: bool) -> bool:
    """Bulk triage never thinks; only uncertain refinement can enable it."""
    return reasoning_effort in ("high", "max") or (reasoning_effort == "adaptive" and uncertain)
