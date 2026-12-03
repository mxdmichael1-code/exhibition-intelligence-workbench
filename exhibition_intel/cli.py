"""CLI entry point; streams persisted intermediate outputs by default.

The dashboard entry point is ``web.py``. This file is useful for scripted demo
runs and for inspecting complete agent handoffs in a terminal.
"""

import argparse
import asyncio
import csv
import json
import os
from typing import List

from .config import Settings, load_env_file
from .demo import DemoLLM, build_demo_tools
from .doubao import DoubaoResearchClient
from .llm import build_llm
from .models import ExhibitionInput
from .pipeline import ResearchPipeline
from .outbound import OutboundResearchPipeline
from .storage import ResearchStore
from .tools.providers import build_live_tools


def load_exhibitions(path: str) -> List[ExhibitionInput]:
    with open(path, newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))
    exhibitions = []
    for number, row in enumerate(rows, start=2):
        name = (row.get("name") or "").strip()
        year = (row.get("year") or "").strip()
        if not name or not year:
            raise ValueError("CSV row %s requires name and year" % number)
        exhibitions.append(ExhibitionInput(name=name, year=int(year), industry=(row.get("industry") or "").strip()))
    if not exhibitions:
        raise ValueError("CSV contains no exhibition rows")
    return exhibitions


async def _stream_events(store: ResearchStore, job_id: str, task: asyncio.Task, compact: bool) -> None:
    sequence = 0
    while not task.done():
        events = store.get_events(job_id, sequence)
        for event in events:
            sequence = event["sequence"]
            company = (event.get("company_id") or "exhibition")[0:22]
            print("[%s] %-9s %-22s %s" % (event["sequence"], event["level"].upper(), company, event["message"]), flush=True)
            if not compact and event.get("payload_json") is not None:
                print(json.dumps(event["payload_json"], ensure_ascii=False, indent=2), flush=True)
        await asyncio.sleep(0.05)
    for event in store.get_events(job_id, sequence):
        print("[%s] %-9s %s" % (event["sequence"], event["level"].upper(), event["message"]), flush=True)
        if not compact and event.get("payload_json") is not None:
            print(json.dumps(event["payload_json"], ensure_ascii=False, indent=2), flush=True)


async def run(args: argparse.Namespace) -> str:
    if args.env_file:
        load_env_file(args.env_file)
    settings = Settings.from_env()
    if args.database:
        settings.database_path = args.database
    if args.workers:
        settings.max_company_workers = args.workers
    exhibitions = load_exhibitions(args.csv)
    store = ResearchStore(settings.database_path)
    if args.mode == "demo":
        tools = build_demo_tools()
        llm = DemoLLM()
    elif args.mode == "mock-live":
        tools = build_demo_tools()
        llm = build_llm(settings)
    else:
        if settings.search_provider != "doubao":
            raise ValueError("SEARCH_PROVIDER must be doubao for the live inbound/outbound workflow")
        tools = build_live_tools(settings)
        llm = build_llm(settings)
    if args.mode == "live":
        pipeline = OutboundResearchPipeline(
            store, tools, DoubaoResearchClient.from_settings(settings), llm,
            settings.max_company_workers, settings.max_foreign_verifications,
            settings.max_kimi_finalists, settings.max_product_clusters,
            settings.kimi_reasoning_effort,
            settings.company_cache_days, settings.market_brief_cache_days,
            settings.news_cache_days,
            settings.kimi_supervisor_enabled, settings.kimi_supervisor_max_rounds,
            settings.kimi_supervisor_max_reruns,
        )
    else:
        pipeline = ResearchPipeline(store, tools, llm, settings.max_company_workers)
    job_id = store.create_job(len(exhibitions), args.mode)
    task = asyncio.create_task(pipeline.run(exhibitions, args.mode, job_id))
    reporter = asyncio.create_task(_stream_events(store, job_id, task, args.compact))
    await task
    await reporter
    job = store.get_job(job_id) or {}
    print("\nJob %s: %s companies completed, %s failed" % (
        job_id, job.get("completed_company_count", 0), job.get("failed_company_count", 0)
    ))
    for company in store.list_companies(job_id):
        triage = company.get("triage_json") or {}
        decision = triage.get("tier") or (company.get("filter_json") or {}).get("decision", "—")
        score = triage.get("score", "—")
        print("- %-34s %-10s tier=%-7s score=%s" % (
            company.get("confirmed_name") or company["raw_name"], company["research_status"], decision, score
        ))
    return job_id


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the exhibition intelligence pipeline")
    parser.add_argument("csv", help="CSV with name, year, and optional industry columns")
    parser.add_argument("--mode", choices=("demo", "mock-live", "live"), default="demo")
    parser.add_argument("--env-file", help="Load KEY=VALUE settings without executing shell code")
    parser.add_argument("--database", help="SQLite database path")
    parser.add_argument("--workers", type=int, help="Parallel company workers")
    parser.add_argument("--compact", action="store_true", help="Show event messages without full artifact payloads")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
