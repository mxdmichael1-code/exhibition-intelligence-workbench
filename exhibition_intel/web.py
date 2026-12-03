"""HTTP boundary for the Exhibition Intelligence Workbench.

Navigation map
--------------
1. ``parse_*`` functions validate browser input.
2. :class:`DashboardApp` starts background research and incremental searches.
3. :class:`DashboardHandler` maps HTTP routes to the app/store.
4. :func:`main` loads configuration and starts the local server.

This module orchestrates requests only. Research decisions live in
``outbound.py``; persistence lives in ``storage.py``; browser rendering lives
in ``static/app.js``.
"""

import argparse
import asyncio
import csv
import io
import json
import mimetypes
import os
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

from .config import Settings, load_env_file
from .demo import DemoLLM, build_demo_tools
from .doubao import DoubaoResearchClient
from .export import export_job_workbook_bytes
from .llm import KimiLLM, build_llm
from .models import AgentContext, ExhibitionInput, RunStatus, to_dict
from .outbound import OutboundResearchPipeline
from .pipeline import ResearchPipeline
from .storage import ResearchStore
from .tools.providers import build_live_tools


STATIC_ROOT = Path(__file__).with_name("static")


# Advisory Volcengine Responses API contract for analyst-requested follow-up
# research. Native structured output guarantees valid JSON, while strict mode
# stays disabled so incomplete evidence can be represented without fabrication.
INCREMENTAL_RESEARCH_OUTPUT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "answer": {
            "type": "string",
            "description": "Direct evidence-based answer to the analyst's focused question.",
        },
        "evidence_urls": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Public source URLs supporting the answer.",
        },
        "evidence_gaps": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Material facts that could not be verified.",
        },
        "opportunity": {
            "description": "Updated opportunity, or null when research finds no supported change.",
            "anyOf": [
                {
                    "type": "object",
                    "properties": {
                        "product_id": {"type": "string"},
                        "product_name": {"type": "string"},
                        "market_gap": {"type": "string"},
                        "differentiators": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "value_chain_fit": {"type": "string"},
                        "confidence": {
                            "type": "string",
                            "enum": ["high", "medium", "low"],
                        },
                        "outreach_angle": {"type": "string"},
                        "evidence_urls": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "evidence_gaps": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                    },
                    "required": [
                        "product_id",
                        "product_name",
                        "market_gap",
                        "differentiators",
                        "value_chain_fit",
                        "confidence",
                        "outreach_angle",
                        "evidence_urls",
                        "evidence_gaps",
                    ],
                    "additionalProperties": False,
                },
                {"type": "null"},
            ],
        },
    },
    "required": ["answer", "evidence_urls", "evidence_gaps", "opportunity"],
    "additionalProperties": False,
}


def parse_exhibition_csv(content: str) -> List[ExhibitionInput]:
    rows = list(csv.DictReader(io.StringIO(content.lstrip("\ufeff"))))
    exhibitions = []
    for number, row in enumerate(rows, start=2):
        name = (row.get("name") or "").strip()
        year = (row.get("year") or "").strip()
        if not name or not year:
            raise ValueError("CSV row %s requires name and year" % number)
        exhibitions.append(ExhibitionInput(name, int(year), (row.get("industry") or "").strip()))
    if not exhibitions:
        raise ValueError("CSV contains no exhibition rows")
    return exhibitions


def parse_exhibition_form(value: Any) -> ExhibitionInput:
    if not isinstance(value, dict):
        raise ValueError("exhibition must be an object")
    name = str(value.get("name", "")).strip()
    year = str(value.get("year", "")).strip()
    industry = str(value.get("industry", "")).strip()
    if not name or not year:
        raise ValueError("Exhibition name and year are required")
    return ExhibitionInput(name=name, year=int(year), industry=industry)


def parse_company_names(value: Any) -> List[str]:
    if value in (None, ""):
        return []
    entries = value if isinstance(value, list) else str(value).splitlines()
    names = []
    seen = set()
    for entry in entries:
        name = str(entry).strip()
        key = name.casefold()
        if not name or key in seen:
            continue
        seen.add(key)
        names.append(name)
    if len(names) > 1000:
        raise ValueError("Manual company input is limited to 1,000 companies per run")
    return names


def parse_incremental_research(value: Any) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Research request must be an object")
    product_id = str(value.get("product_id", "")).strip()
    question = str(value.get("question", "")).strip()
    try:
        search_budget = int(value.get("search_budget", 1))
    except (TypeError, ValueError) as exc:
        raise ValueError("search_budget must be 1, 2, or 3") from exc
    if not product_id or not question:
        raise ValueError("product_id and question are required")
    if search_budget not in (1, 2, 3):
        raise ValueError("search_budget must be 1, 2, or 3")
    return {"product_id": product_id, "question": question, "search_budget": search_budget}


class DashboardApp:
    """Application service joining HTTP requests to pipelines and storage."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.store = ResearchStore(settings.database_path)
        self.store.fail_interrupted_incremental_research()
        self.threads: Dict[str, threading.Thread] = {}

    def start_job(
        self,
        exhibitions: List[ExhibitionInput],
        mode: str,
        manual_company_names: Optional[List[str]] = None,
        reasoning_effort: str = "adaptive",
    ) -> str:
        """Create a job and run its pipeline on a daemon thread.

        Input: validated exhibitions, provider mode, optional manual company
        names, and reasoning effort. Output: a job ID returned immediately to
        the browser; progress/results are subsequently read from the store.
        """
        job_id = self.store.create_job(len(exhibitions), mode)

        def target() -> None:
            try:
                if mode == "live":
                    job_settings = replace(self.settings, kimi_reasoning_effort=reasoning_effort)
                    if job_settings.search_provider != "doubao":
                        raise ValueError(
                            "SEARCH_PROVIDER must be doubao for the live inbound/outbound workflow"
                        )
                    tools = build_live_tools(job_settings)
                    llm = build_llm(job_settings)
                    doubao = DoubaoResearchClient.from_settings(job_settings)
                elif mode == "mock-live":
                    job_settings = replace(self.settings, kimi_reasoning_effort=reasoning_effort)
                    tools = build_demo_tools()
                    llm = build_llm(job_settings)
                else:
                    tools = build_demo_tools()
                    llm = DemoLLM()
                if mode == "live":
                    pipeline = OutboundResearchPipeline(
                        self.store,
                        tools,
                        doubao,
                        llm,
                        self.settings.max_company_workers,
                        self.settings.max_foreign_verifications,
                        self.settings.max_kimi_finalists,
                        self.settings.max_product_clusters,
                        reasoning_effort,
                        self.settings.company_cache_days,
                        self.settings.market_brief_cache_days,
                        self.settings.news_cache_days,
                        self.settings.kimi_supervisor_enabled,
                        self.settings.kimi_supervisor_max_rounds,
                        self.settings.kimi_supervisor_max_reruns,
                    )
                else:
                    pipeline = ResearchPipeline(self.store, tools, llm, self.settings.max_company_workers)
                asyncio.run(
                    pipeline.run(
                        exhibitions,
                        mode,
                        job_id,
                        manual_company_names=manual_company_names,
                    )
                )
            except Exception as exc:
                self.store.update_job(job_id, RunStatus.FAILED.value, str(exc))

        thread = threading.Thread(target=target, name="research-" + job_id, daemon=True)
        self.threads[job_id] = thread
        thread.start()
        return job_id

    def start_incremental_research(
        self, company_id: str, product_id: str, question: str, search_budget: int
    ) -> str:
        """Start a focused 1-3 search follow-up without rerunning the company."""
        request = self.store.create_incremental_research(
            company_id, product_id, question, search_budget
        )
        request_id = request["request_id"]

        def target() -> None:
            context = AgentContext(request["job_id"], request["exhibition_id"], company_id)
            try:
                self.store.mark_incremental_progress(request_id, 0)
                self.store.add_event(
                    context,
                    "incremental_research",
                    "info",
                    "incremental_research_started",
                    "Additional-info search started · 0 of %s searches complete" % search_budget,
                    {
                        "request_id": request_id,
                        "product_id": product_id,
                        "question": question,
                        "search_budget": search_budget,
                    },
                )
                detail = self.store.get_company_detail(company_id)
                client = DoubaoResearchClient.from_settings(self.settings)
                collected: List[Dict[str, Any]] = []
                for number in range(search_budget):
                    response, usage = asyncio.run(
                        client.complete_json(
                            "incremental_research",
                            "Research only the focused question for one company product. Do not "
                            "broaden scope. Separate supported findings from unresolved gaps.",
                            {
                                "company": (detail or {}).get("triage_json"),
                                "product_id": product_id,
                                "question": question,
                                "search_number": number + 1,
                                "prior_results": collected,
                            },
                            use_search=True,
                            thinking=False,
                            output_schema=INCREMENTAL_RESEARCH_OUTPUT_SCHEMA,
                        )
                    )
                    self.store.save_usage(context, usage)
                    collected.append(response)
                    completed_searches = number + 1
                    self.store.mark_incremental_progress(request_id, completed_searches)
                    self.store.add_event(
                        context,
                        "incremental_research",
                        "info",
                        "incremental_search_completed",
                        "Additional-info search %s of %s completed"
                        % (completed_searches, search_budget),
                        {
                            "request_id": request_id,
                            "search_number": completed_searches,
                            "answer": response.get("answer"),
                            "evidence_urls": response.get("evidence_urls", []),
                            "evidence_gaps": response.get("evidence_gaps", []),
                        },
                    )
                result = {
                    "product_id": product_id,
                    "question": question,
                    "searches_used": search_budget,
                    "results": collected,
                }
                opportunity = next(
                    (
                        item.get("opportunity") for item in reversed(collected)
                        if isinstance(item.get("opportunity"), dict)
                    ),
                    None,
                )
                if opportunity:
                    opportunity["product_id"] = product_id
                    self.store.upsert_product_opportunity(company_id, product_id, opportunity)
                self.store.save_artifact(context, "incremental_research", result)
                self.store.finish_incremental_research(
                    request_id, RunStatus.COMPLETED.value, result=result
                )
                self.store.add_event(
                    context,
                    "incremental_research",
                    "info",
                    "incremental_research_completed",
                    "Additional-info request completed · %s of %s searches complete"
                    % (search_budget, search_budget),
                    {"request_id": request_id, "result": result},
                )
            except Exception as exc:
                self.store.finish_incremental_research(
                    request_id, RunStatus.FAILED.value, error=str(exc)
                )
                self.store.add_event(
                    context,
                    "incremental_research",
                    "error",
                    "incremental_research_failed",
                    "Additional-info request failed: %s" % exc,
                    {"request_id": request_id},
                )

        thread = threading.Thread(target=target, name="incremental-" + request_id, daemon=True)
        self.threads[request_id] = thread
        thread.start()
        return request_id


class DashboardHandler(BaseHTTPRequestHandler):
    """Thin JSON/static-file router; business logic belongs in DashboardApp."""
    app: DashboardApp
    server_version = "ExhibitionIntelligence/0.1"

    def log_message(self, format: str, *args: Any) -> None:
        print("dashboard: " + format % args)

    def do_GET(self) -> None:
        """Serve UI assets, job/company reads, events, and completed exports."""
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/":
                return self._file(STATIC_ROOT / "index.html")
            if path.startswith("/static/"):
                filename = path.split("/static/", 1)[1]
                target = (STATIC_ROOT / filename).resolve()
                if STATIC_ROOT.resolve() not in target.parents:
                    return self._json({"error": "Invalid path"}, 400)
                return self._file(target)
            if path == "/api/health":
                return self._json({"ok": True})
            if path == "/api/jobs":
                return self._json({"jobs": self.app.store.list_jobs()})
            parts = [part for part in path.split("/") if part]
            if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "export.xlsx":
                content, filename = export_job_workbook_bytes(self.app.store, parts[2])
                return self._bytes(
                    content,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    {"Content-Disposition": 'attachment; filename="%s"' % filename},
                )
            if len(parts) == 3 and parts[:2] == ["api", "jobs"]:
                job = self.app.store.get_job(parts[2])
                if not job:
                    return self._json({"error": "Job not found"}, 404)
                job["companies"] = self.app.store.list_companies(parts[2])
                job["usage"] = self.app.store.get_usage_summary(parts[2])
                return self._json(job)
            if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "events":
                after = int(parse_qs(parsed.query).get("after", ["0"])[0])
                return self._json({"events": self.app.store.get_events(parts[2], after)})
            if len(parts) == 3 and parts[:2] == ["api", "companies"]:
                company = self.app.store.get_company_detail(parts[2])
                return self._json(company if company else {"error": "Company not found"}, 200 if company else 404)
            return self._json({"error": "Not found"}, 404)
        except Exception as exc:
            return self._json({"error": str(exc)}, 500)

    def do_POST(self) -> None:
        """Accept new jobs and focused incremental-research requests."""
        path = urlparse(self.path).path
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length > 2_000_000:
                return self._json({"error": "Request is too large"}, 413)
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            parts = [part for part in path.split("/") if part]
            if len(parts) == 4 and parts[:2] == ["api", "companies"] and parts[3] == "research":
                research = parse_incremental_research(payload)
                request_id = self.app.start_incremental_research(
                    parts[2], research["product_id"], research["question"], research["search_budget"]
                )
                return self._json({"request_id": request_id}, 202)
            if path != "/api/jobs":
                return self._json({"error": "Not found"}, 404)
            mode = str(payload.get("mode", "demo"))
            if mode not in ("demo", "mock-live", "live"):
                raise ValueError("mode must be demo, mock-live, or live")
            reasoning_effort = str(payload.get("reasoning_effort", "adaptive")).lower()
            if reasoning_effort not in KimiLLM.VALID_REASONING_EFFORTS:
                raise ValueError("reasoning_effort must be adaptive, low, high, or max")
            manual_company_names = parse_company_names(payload.get("companies"))
            if payload.get("exhibition"):
                exhibitions = [parse_exhibition_form(payload["exhibition"])]
            else:
                exhibitions = parse_exhibition_csv(str(payload.get("csv", "")))
            if manual_company_names and len(exhibitions) != 1:
                raise ValueError("Manual company input supports one exhibition per run")
            job_id = self.app.start_job(exhibitions, mode, manual_company_names, reasoning_effort)
            return self._json({"job_id": job_id}, 202)
        except Exception as exc:
            return self._json({"error": str(exc)}, 400)

    def _file(self, path: Path) -> None:
        if not path.is_file():
            return self._json({"error": "File not found"}, 404)
        content = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(str(path))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _json(self, payload: Any, status: int = 200) -> None:
        content = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._bytes(content, "application/json; charset=utf-8", status=status)

    def _bytes(
        self, content: bytes, content_type: str, headers: Optional[Dict[str, str]] = None,
        status: int = 200,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the exhibition intelligence dashboard")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--database")
    parser.add_argument("--env-file", help="Load KEY=VALUE settings without executing shell code")
    args = parser.parse_args()
    if args.env_file:
        load_env_file(args.env_file)
    settings = Settings.from_env()
    if args.database:
        settings.database_path = args.database
    app = DashboardApp(settings)
    DashboardHandler.app = app
    server = ThreadingHTTPServer((args.host, args.port), DashboardHandler)
    print("Dashboard: http://%s:%s" % (args.host, args.port))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
