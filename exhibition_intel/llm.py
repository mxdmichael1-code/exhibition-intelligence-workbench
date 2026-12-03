"""Provider-neutral LLM boundary used by discovery and finalist review.

``LLMClient`` is the pipeline contract, ``OpenAICompatibleLLM`` implements the
transport, and ``KimiLLM`` adds Moonshot-specific reasoning parameters.
"""

import asyncio
import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional

from .config import Settings
from .tools.providers import _http_json


@dataclass
class LLMTool:
    """One application-owned function exposed to an LLM tool loop."""

    name: str
    description: str
    parameters: Dict[str, Any]
    handler: Callable[[Dict[str, Any]], Awaitable[Any]]

    def declaration(self) -> Dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
                "strict": True,
            },
        }


class LLMClient(ABC):
    """Minimal interface that keeps provider details out of agents/pipelines."""
    @abstractmethod
    async def complete_json(self, task: str, instructions: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Send one bounded task and return one parsed JSON object."""
        raise NotImplementedError


class OpenAICompatibleLLM(LLMClient):
    """Minimal provider adapter for OpenAI-compatible chat-completions APIs."""

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        timeout: int = 60,
        temperature: Optional[float] = 0.1,
        max_retries: int = 2,
    ):
        if not api_key:
            raise ValueError("OPENAI_API_KEY is required in live mode")
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.temperature = temperature
        self.max_retries = max(0, max_retries)

    @classmethod
    def from_settings(cls, settings: Settings) -> "OpenAICompatibleLLM":
        return cls(settings.openai_api_key, settings.openai_base_url, settings.openai_model)

    def _build_body(self, task: str, instructions: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        body = {
            "model": self.model,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": "You are one bounded agent in a research pipeline. "
                    "Return JSON only. Preserve evidence URLs. Never invent facts.\n\n" + instructions,
                },
                {
                    "role": "user",
                    "content": json.dumps({"task": task, "input": payload}, ensure_ascii=False),
                },
            ],
        }
        if self.temperature is not None:
            body["temperature"] = self.temperature
        return body

    async def complete_json(self, task: str, instructions: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        body = self._build_body(task, instructions, payload)
        response = await self._request(body)
        result = self._parse_result(response)
        usage = response.get("usage")
        if isinstance(usage, dict) and isinstance(result, dict):
            result["__provider_usage__"] = usage
        return result

    async def _request(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """POST one chat-completions body with the provider retry policy."""
        response = None
        for attempt in range(self.max_retries + 1):
            try:
                response = await asyncio.to_thread(
                    _http_json,
                    self.base_url + "/chat/completions",
                    "POST",
                    {"Authorization": "Bearer " + self.api_key},
                    body,
                    self.timeout,
                )
                break
            except (RuntimeError, OSError) as exc:
                message = str(exc)
                lowered = message.casefold()
                retryable = isinstance(exc, OSError) or any(
                    marker in lowered
                    for marker in (
                        "http error 429",
                        "http error 500",
                        "http error 502",
                        "http error 503",
                        "http error 504",
                        "timed out",
                        "timeout",
                        "remote end closed",
                        "connection reset",
                        "connection aborted",
                        "temporarily unavailable",
                    )
                )
                if not retryable or attempt >= self.max_retries:
                    raise
                await asyncio.sleep(min(5 * (2 ** attempt), 40))
        if response is None:
            raise RuntimeError("LLM request did not return a response")
        return response

    @staticmethod
    def _parse_result(response: Dict[str, Any]) -> Dict[str, Any]:
        try:
            content = response["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("LLM response did not contain message content") from exc
        if isinstance(content, dict):
            result = content
        else:
            try:
                result = json.loads(content)
            except json.JSONDecodeError:
                match = re.search(r"\{.*\}", content, flags=re.DOTALL)
                if not match:
                    raise RuntimeError("LLM response was not valid JSON")
                result = json.loads(match.group(0))
        if not isinstance(result, dict):
            raise RuntimeError("LLM response JSON must be an object")
        return result


class KimiLLM(OpenAICompatibleLLM):
    """Moonshot Kimi adapter with model-specific parameter constraints.

    Kimi K3 fixes temperature at 1.0 and rejects other explicit values, so this
    adapter never sends temperature. K3 always reasons; reasoning_effort controls
    the latency/quality tradeoff without changing the agents' JSON contracts.
    """

    VALID_REASONING_EFFORTS = {"adaptive", "low", "high", "max"}
    HIGH_REASONING_TASKS = {
        "company_identity_verification",
        "research_reading",
        "market_relevance",
        "outreach_strategy",
        "critic",
        "job_supervision",
        "inbound_finalist",
        "outbound_finalist",
    }

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.moonshot.cn/v1",
        model: str = "kimi-k3",
        reasoning_effort: str = "adaptive",
        max_completion_tokens: Optional[int] = None,
        timeout: int = 300,
    ):
        if not api_key:
            raise ValueError("KIMI_API_KEY is required when LLM_PROVIDER=kimi")
        if reasoning_effort not in self.VALID_REASONING_EFFORTS:
            raise ValueError("KIMI_REASONING_EFFORT must be adaptive, low, high, or max")
        super().__init__(api_key, base_url, model, timeout=timeout, temperature=None, max_retries=4)
        self.reasoning_effort = reasoning_effort
        self.max_completion_tokens = max(512, max_completion_tokens) if max_completion_tokens else None

    @classmethod
    def from_settings(cls, settings: Settings) -> "KimiLLM":
        return cls(
            api_key=settings.kimi_api_key,
            base_url=settings.kimi_base_url,
            model=settings.kimi_model,
            reasoning_effort=settings.kimi_reasoning_effort,
            max_completion_tokens=settings.kimi_max_completion_tokens,
        )

    def _build_body(self, task: str, instructions: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        body = super()._build_body(task, instructions, payload)
        if self.max_completion_tokens is not None:
            body["max_completion_tokens"] = self.max_completion_tokens
        if self.model == "kimi-k3":
            body["reasoning_effort"] = self.reasoning_effort_for_task(task)
        elif self.model.startswith("kimi-k2.6"):
            body["thinking"] = {"type": "disabled"}
        return body

    def reasoning_effort_for_task(self, task: str) -> str:
        """Use deeper reasoning only where judgment materially improves output."""
        if self.reasoning_effort != "adaptive":
            return self.reasoning_effort
        return "high" if task in self.HIGH_REASONING_TASKS else "low"

    async def run_tool_loop(
        self,
        task: str,
        instructions: str,
        payload: Dict[str, Any],
        tools: List[LLMTool],
        max_rounds: int = 20,
    ) -> Dict[str, Any]:
        """Run Kimi as a bounded supervisor over application-owned tools.

        Tool handlers remain the only code allowed to mutate pipeline state.
        The model chooses and sequences tools, but cannot bypass handler
        validation, persistence, idempotency, or evidence safeguards.
        """
        if not tools:
            raise ValueError("A Kimi tool loop requires at least one tool")
        by_name = {tool.name: tool for tool in tools}
        if len(by_name) != len(tools):
            raise ValueError("Kimi tool names must be unique")
        messages: List[Dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    "You are the bounded supervisor of a persisted research workflow. "
                    "Use the supplied tools to perform work. Never claim that a stage ran unless its tool result says so. "
                    "Never invent facts, IDs, citations, or completion states. Finish with one JSON object.\n\n"
                    + instructions
                ),
            },
            {
                "role": "user",
                "content": json.dumps({"task": task, "input": payload}, ensure_ascii=False),
            },
        ]
        declarations = [tool.declaration() for tool in tools]
        trace: List[Dict[str, Any]] = []
        aggregate_usage: Dict[str, int] = {}

        for round_number in range(1, max(1, max_rounds) + 1):
            body: Dict[str, Any] = {
                "model": self.model,
                "messages": messages,
                "tools": declarations,
                "response_format": {"type": "json_object"},
            }
            if self.max_completion_tokens is not None:
                body["max_completion_tokens"] = self.max_completion_tokens
            if self.model == "kimi-k3":
                body["reasoning_effort"] = self.reasoning_effort_for_task(task)
            elif self.model.startswith("kimi-k2.6"):
                body["thinking"] = {"type": "disabled"}

            response = await self._request(body)
            usage = response.get("usage")
            if isinstance(usage, dict):
                for key in (
                    "prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens",
                    "input_tokens", "output_tokens",
                ):
                    try:
                        aggregate_usage[key] = aggregate_usage.get(key, 0) + int(usage.get(key, 0) or 0)
                    except (TypeError, ValueError):
                        pass
            try:
                message = response["choices"][0]["message"]
            except (KeyError, IndexError, TypeError) as exc:
                raise RuntimeError("Kimi supervisor response did not contain a message") from exc
            if not isinstance(message, dict):
                raise RuntimeError("Kimi supervisor message must be an object")
            tool_calls = message.get("tool_calls") or []
            if not tool_calls:
                result = self._parse_result(response)
                result["__provider_usage__"] = aggregate_usage
                result["__tool_trace__"] = trace
                return result

            # Preserve the assistant tool-call message (and reasoning_content)
            # verbatim, as required for Kimi multi-turn tool use.
            messages.append(message)
            for call in tool_calls:
                call_id = str(call.get("id") or "")
                function = call.get("function") if isinstance(call, dict) else None
                function = function if isinstance(function, dict) else {}
                name = str(function.get("name") or "")
                raw_arguments = function.get("arguments") or "{}"
                arguments: Dict[str, Any] = {}
                try:
                    arguments = (
                        raw_arguments if isinstance(raw_arguments, dict)
                        else json.loads(str(raw_arguments))
                    )
                    if not isinstance(arguments, dict):
                        raise ValueError("tool arguments must be an object")
                except (json.JSONDecodeError, TypeError, ValueError) as exc:
                    tool_result: Any = {"ok": False, "error": "Invalid tool arguments: %s" % exc}
                else:
                    tool = by_name.get(name)
                    if tool is None:
                        tool_result = {"ok": False, "error": "Unknown tool: %s" % name}
                    else:
                        try:
                            tool_result = await tool.handler(arguments)
                        except Exception as exc:
                            tool_result = {"ok": False, "error": str(exc)}
                trace.append({
                    "round": round_number,
                    "tool_call_id": call_id,
                    "name": name,
                    "arguments": arguments,
                    "result": tool_result,
                })
                messages.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": json.dumps(tool_result, ensure_ascii=False),
                })
        raise RuntimeError("Kimi supervisor exceeded %s tool-call rounds" % max_rounds)


def build_llm(settings: Settings) -> LLMClient:
    """Construct the configured provider while keeping pipeline code provider-free."""
    if settings.llm_provider == "kimi":
        return KimiLLM.from_settings(settings)
    if settings.llm_provider == "openai":
        return OpenAICompatibleLLM.from_settings(settings)
    raise ValueError("LLM_PROVIDER must be kimi or openai")
