"""Legacy/demo orchestration: parallel companies, sequential agents per company.

Live inbound/outbound jobs use ``outbound.py``. This pipeline remains the
offline-demo and original Agents 0-7 workflow.
"""

import asyncio
import inspect
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, List, Optional, Tuple

from .agents import (
    CompanyIdentityAgent,
    CriticAgent,
    ExhibitionInformationAgent,
    ExhibitorDiscoveryAgent,
    MarketRelevanceAgent,
    OutreachFilterAgent,
    OutreachStrategyAgent,
    ProfileStructuringAgent,
    ResearchReadingAgent,
    SourceCollectionAgent,
)
from .llm import LLMClient
from .models import AgentContext, ExhibitionInput, RawExhibitor, RunStatus, to_dict
from .storage import ResearchStore
from .tools.base import ToolBundle


@dataclass
class CompanyWorkItem:
    context: AgentContext
    exhibition: Any
    raw: RawExhibitor


class ResearchPipeline:
    def __init__(self, store: ResearchStore, tools: ToolBundle, llm: LLMClient, max_workers: int = 4):
        self.store = store
        self.max_workers = max(1, max_workers)
        self.agent_0 = ExhibitionInformationAgent(tools)
        self.agent_1 = ExhibitorDiscoveryAgent(tools, llm)
        self.agent_2 = CompanyIdentityAgent(tools, llm)
        self.agent_3a = SourceCollectionAgent(tools)
        self.agent_3b = ResearchReadingAgent(llm)
        self.agent_3c = ProfileStructuringAgent(llm)
        self.agent_4 = MarketRelevanceAgent(llm)
        self.agent_5 = OutreachFilterAgent()
        self.agent_6 = OutreachStrategyAgent(llm)
        self.agent_7 = CriticAgent(llm)

    async def run(
        self,
        exhibitions: List[ExhibitionInput],
        mode: str = "demo",
        job_id: Optional[str] = None,
        manual_company_names: Optional[List[str]] = None,
    ) -> str:
        if not exhibitions:
            raise ValueError("At least one exhibition is required")
        job_id = job_id or self.store.create_job(len(exhibitions), mode)
        self.store.update_job(job_id, RunStatus.RUNNING.value)
        queue: asyncio.Queue = asyncio.Queue()
        first_context: Optional[AgentContext] = None
        try:
            for item in exhibitions:
                exhibition_id = self.store.create_exhibition(job_id, item)
                context = AgentContext(job_id=job_id, exhibition_id=exhibition_id)
                first_context = first_context or context
                source_package = await self._execute(
                    context,
                    self.agent_0.name,
                    "exhibition_information",
                    item,
                    lambda: self.agent_0.run(item),
                )
                self.store.set_exhibition_source_package(exhibition_id, source_package)
                if manual_company_names:
                    source_url = source_package.exhibitor_directory_url or source_package.official_website
                    raw_exhibitors = [
                        RawExhibitor(company_name=name, source_url=source_url)
                        for name in manual_company_names
                    ]
                    self.store.save_artifact(context, "manual_company_input", raw_exhibitors)
                    self.store.add_event(
                        context,
                        self.agent_1.name,
                        "info",
                        "manual_company_input",
                        "%s manually entered companies queued; directory discovery skipped." % len(raw_exhibitors),
                        to_dict(raw_exhibitors),
                    )
                else:
                    raw_exhibitors = await self._execute(
                        context,
                        self.agent_1.name,
                        "exhibitor_discovery",
                        source_package,
                        lambda: self.agent_1.run(source_package),
                    )
                if not raw_exhibitors:
                    self.store.add_event(
                        context,
                        self.agent_1.name,
                        "warning",
                        "no_exhibitors_found",
                        "No exhibitors were extracted; verify the directory source or provider access.",
                    )
                for raw in raw_exhibitors:
                    company_id = self.store.create_company(exhibition_id, raw)
                    company_context = AgentContext(job_id=job_id, exhibition_id=exhibition_id, company_id=company_id)
                    await queue.put(CompanyWorkItem(company_context, source_package, raw))

            worker_count = min(self.max_workers, max(1, queue.qsize()))
            workers = [asyncio.create_task(self._worker(queue, number + 1)) for number in range(worker_count)]
            await queue.join()
            for _ in workers:
                await queue.put(None)
            await asyncio.gather(*workers)
            job = self.store.get_job(job_id) or {}
            failed = int(job.get("failed_company_count", 0))
            error = "%s company pipeline(s) failed; inspect events and agent runs." % failed if failed else None
            self.store.update_job(job_id, RunStatus.COMPLETED.value, error=error)
            if first_context:
                self.store.add_event(
                    first_context,
                    None,
                    "warning" if failed else "info",
                    "job_completed",
                    "Job completed with %s failed company pipeline(s)." % failed if failed else "Job completed successfully.",
                )
            return job_id
        except Exception as exc:
            self.store.update_job(job_id, RunStatus.FAILED.value, str(exc))
            if first_context:
                self.store.add_event(first_context, None, "error", "job_failed", "Job failed: %s" % exc)
            raise

    async def _worker(self, queue: asyncio.Queue, worker_number: int) -> None:
        while True:
            item = await queue.get()
            if item is None:
                queue.task_done()
                return
            try:
                self.store.add_event(
                    item.context,
                    None,
                    "info",
                    "company_worker_started",
                    "Worker %s started sequential company pipeline for %s" % (worker_number, item.raw.company_name),
                )
                await self._process_company(item)
                self.store.set_company_status(item.context.company_id, RunStatus.COMPLETED.value)
            except Exception as exc:
                self.store.set_company_status(item.context.company_id, RunStatus.FAILED.value, str(exc))
                self.store.add_event(
                    item.context,
                    None,
                    "error",
                    "company_pipeline_failed",
                    "Sequential company pipeline stopped: %s" % exc,
                )
            finally:
                queue.task_done()

    async def _process_company(self, item: CompanyWorkItem) -> None:
        context, raw, exhibition = item.context, item.raw, item.exhibition
        self.store.set_company_status(context.company_id, RunStatus.RUNNING.value)

        identity = await self._execute(
            context, self.agent_2.name, "company_identity", raw, lambda: self.agent_2.run(raw)
        )
        self.store.set_company_identity(context.company_id, identity)
        research = await self._execute(
            context, self.agent_3a.name, "source_collection", identity, lambda: self.agent_3a.run(identity)
        )
        memo = await self._execute(
            context, self.agent_3b.name, "research_reading", research, lambda: self.agent_3b.run(research)
        )
        profile = await self._execute(
            context,
            self.agent_3c.name,
            "profile_structuring",
            {"identity": identity, "memo": memo},
            lambda: self.agent_3c.run(identity, memo),
        )
        market = await self._execute(
            context,
            self.agent_4.name,
            "market_relevance",
            {"profile": profile, "memo": memo},
            lambda: self.agent_4.run(profile, memo),
        )
        decision = await self._execute(
            context,
            self.agent_5.name,
            "outreach_filter",
            {"identity": identity, "profile": profile, "memo": memo, "market": market},
            lambda: self.agent_5.run(identity, profile, memo, market),
        )
        outreach = await self._execute(
            context,
            self.agent_6.name,
            "outreach_strategy",
            {"profile": profile, "market": market, "decision": decision},
            lambda: self.agent_6.run(profile, market, decision),
        )
        await self._execute(
            context,
            self.agent_7.name,
            "critic",
            {
                "exhibition": exhibition,
                "raw": raw,
                "identity": identity,
                "research": research,
                "memo": memo,
                "profile": profile,
                "market": market,
                "decision": decision,
                "outreach": outreach,
            },
            lambda: self.agent_7.run(exhibition, raw, identity, research, memo, profile, market, decision, outreach),
        )

    async def _execute(
        self,
        context: AgentContext,
        agent_name: str,
        stage: str,
        input_value: Any,
        operation: Callable[[], Any],
    ) -> Any:
        run_id = self.store.start_agent_run(context, agent_name, input_value)
        try:
            result = operation()
            if inspect.isawaitable(result):
                result = await result
            self.store.save_artifact(context, stage, result)
            self.store.finish_agent_run(run_id, context, agent_name, result)
            return result
        except Exception as exc:
            self.store.fail_agent_run(run_id, context, agent_name, str(exc))
            raise
