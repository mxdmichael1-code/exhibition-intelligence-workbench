"""SQLite persistence for every handoff, result, event, cache, and API usage.

Navigation: ``init_schema`` defines the durable record; methods then appear in
workflow order—job/exhibition/company lifecycle, agent traces/artifacts, read
models for the UI, live triage/usage/cache, incremental research, and events.
"""

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .models import AgentContext, ExhibitionInput, RawExhibitor, RunStatus, to_dict


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return "%s_%s" % (prefix, uuid.uuid4().hex[:16])


class ResearchStore:
    """Small, explicit persistence layer.

    A fresh connection is used for each operation so worker threads can safely
    share the store. WAL mode allows the dashboard to read while workers write.
    """

    ARTIFACT_TABLES = {
        "research_reading": "research_memos",
        "profile_structuring": "company_profiles",
        "market_relevance": "market_analyses",
        "outreach_filter": "filter_decisions",
        "outreach_strategy": "outreach_strategies",
        "critic": "critic_reports",
    }

    def __init__(self, path: str):
        self.path = path
        self._schema_lock = threading.Lock()
        self.init_schema()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        return connection

    def init_schema(self) -> None:
        with self._schema_lock, self._connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    exhibition_count INTEGER NOT NULL,
                    company_count INTEGER NOT NULL DEFAULT 0,
                    completed_company_count INTEGER NOT NULL DEFAULT 0,
                    failed_company_count INTEGER NOT NULL DEFAULT 0,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS exhibitions (
                    id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL REFERENCES jobs(id),
                    name TEXT NOT NULL,
                    year INTEGER NOT NULL,
                    industry TEXT NOT NULL,
                    source_package_json TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS companies (
                    id TEXT PRIMARY KEY,
                    exhibition_id TEXT NOT NULL REFERENCES exhibitions(id),
                    raw_name TEXT NOT NULL,
                    confirmed_name TEXT,
                    country TEXT,
                    website TEXT,
                    industry TEXT,
                    research_status TEXT NOT NULL,
                    raw_exhibitor_json TEXT NOT NULL,
                    identity_json TEXT,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS source_documents (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id),
                    url TEXT NOT NULL,
                    title TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    document_date TEXT,
                    extracted_text TEXT NOT NULL,
                    retrieval_error TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS research_memos (
                    company_id TEXT PRIMARY KEY REFERENCES companies(id),
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS company_profiles (
                    company_id TEXT PRIMARY KEY REFERENCES companies(id),
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS market_analyses (
                    company_id TEXT PRIMARY KEY REFERENCES companies(id),
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS filter_decisions (
                    company_id TEXT PRIMARY KEY REFERENCES companies(id),
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS outreach_strategies (
                    company_id TEXT PRIMARY KEY REFERENCES companies(id),
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS critic_reports (
                    company_id TEXT PRIMARY KEY REFERENCES companies(id),
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS market_briefs (
                    exhibition_id TEXT PRIMARY KEY REFERENCES exhibitions(id),
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS company_triage (
                    company_id TEXT PRIMARY KEY REFERENCES companies(id),
                    track TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    score INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS product_opportunities (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id),
                    product_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(company_id, product_id)
                );

                CREATE TABLE IF NOT EXISTS provider_usage (
                    id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL REFERENCES jobs(id),
                    exhibition_id TEXT NOT NULL REFERENCES exhibitions(id),
                    company_id TEXT REFERENCES companies(id),
                    provider TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    request_count INTEGER NOT NULL,
                    search_count INTEGER NOT NULL,
                    input_tokens INTEGER NOT NULL,
                    output_tokens INTEGER NOT NULL,
                    cached_tokens INTEGER NOT NULL,
                    retries INTEGER NOT NULL,
                    latency_ms INTEGER NOT NULL,
                    estimated_cost_usd REAL NOT NULL,
                    estimated_cost_cny REAL NOT NULL,
                    success INTEGER NOT NULL,
                    cache_hit INTEGER NOT NULL,
                    error TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS incremental_research (
                    id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL REFERENCES jobs(id),
                    exhibition_id TEXT NOT NULL REFERENCES exhibitions(id),
                    company_id TEXT NOT NULL REFERENCES companies(id),
                    product_id TEXT,
                    question TEXT NOT NULL,
                    search_budget INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    result_json TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS research_cache (
                    namespace TEXT NOT NULL,
                    cache_key TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(namespace, cache_key)
                );

                CREATE TABLE IF NOT EXISTS artifacts (
                    id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL REFERENCES jobs(id),
                    exhibition_id TEXT NOT NULL REFERENCES exhibitions(id),
                    company_id TEXT REFERENCES companies(id),
                    stage TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS agent_runs (
                    id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL REFERENCES jobs(id),
                    exhibition_id TEXT NOT NULL REFERENCES exhibitions(id),
                    company_id TEXT REFERENCES companies(id),
                    agent_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    input_json TEXT NOT NULL,
                    output_json TEXT,
                    error TEXT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT
                );

                CREATE TABLE IF NOT EXISTS events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL REFERENCES jobs(id),
                    exhibition_id TEXT,
                    company_id TEXT,
                    agent_name TEXT,
                    level TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    message TEXT NOT NULL,
                    payload_json TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_companies_exhibition ON companies(exhibition_id);
                CREATE INDEX IF NOT EXISTS idx_events_job_sequence ON events(job_id, sequence);
                CREATE INDEX IF NOT EXISTS idx_agent_runs_company ON agent_runs(company_id, started_at);
                CREATE INDEX IF NOT EXISTS idx_artifacts_company ON artifacts(company_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_triage_rank ON company_triage(track, tier, score DESC);
                CREATE INDEX IF NOT EXISTS idx_usage_job ON provider_usage(job_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_incremental_company ON incremental_research(company_id, created_at);
                """
            )
            incremental_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(incremental_research)").fetchall()
            }
            if "completed_search_count" not in incremental_columns:
                db.execute(
                    "ALTER TABLE incremental_research "
                    "ADD COLUMN completed_search_count INTEGER NOT NULL DEFAULT 0"
                )

    # STORAGE STAGE 1 — job, exhibition, and company lifecycle writes.
    def create_job(self, exhibition_count: int, mode: str) -> str:
        job_id = new_id("job")
        now = utc_now()
        with self._connect() as db:
            db.execute(
                "INSERT INTO jobs (id,status,mode,exhibition_count,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                (job_id, RunStatus.PENDING.value, mode, exhibition_count, now, now),
            )
        return job_id

    def update_job(self, job_id: str, status: Optional[str] = None, error: Optional[str] = None) -> None:
        fields = ["updated_at = ?"]
        values: List[Any] = [utc_now()]
        if status is not None:
            fields.append("status = ?")
            values.append(status)
        if error is not None:
            fields.append("error = ?")
            values.append(error)
        values.append(job_id)
        with self._connect() as db:
            db.execute("UPDATE jobs SET %s WHERE id = ?" % ", ".join(fields), values)

    def create_exhibition(self, job_id: str, item: ExhibitionInput) -> str:
        exhibition_id = new_id("expo")
        with self._connect() as db:
            db.execute(
                "INSERT INTO exhibitions (id,job_id,name,year,industry,created_at) VALUES (?,?,?,?,?,?)",
                (exhibition_id, job_id, item.name, item.year, item.industry, utc_now()),
            )
        return exhibition_id

    def set_exhibition_source_package(self, exhibition_id: str, package: Any) -> None:
        payload = json.dumps(to_dict(package), ensure_ascii=False)
        with self._connect() as db:
            db.execute("UPDATE exhibitions SET source_package_json = ? WHERE id = ?", (payload, exhibition_id))

    def create_company(self, exhibition_id: str, raw: RawExhibitor) -> str:
        company_id = new_id("co")
        now = utc_now()
        with self._connect() as db:
            db.execute(
                """INSERT INTO companies
                (id,exhibition_id,raw_name,country,website,research_status,raw_exhibitor_json,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    company_id,
                    exhibition_id,
                    raw.company_name,
                    raw.country,
                    raw.website,
                    RunStatus.PENDING.value,
                    json.dumps(to_dict(raw), ensure_ascii=False),
                    now,
                    now,
                ),
            )
            db.execute(
                "UPDATE jobs SET company_count = company_count + 1, updated_at = ? WHERE id = (SELECT job_id FROM exhibitions WHERE id = ?)",
                (now, exhibition_id),
            )
        return company_id

    def set_company_status(self, company_id: str, status: str, error: Optional[str] = None) -> None:
        now = utc_now()
        with self._connect() as db:
            old = db.execute("SELECT research_status, exhibition_id FROM companies WHERE id = ?", (company_id,)).fetchone()
            db.execute(
                "UPDATE companies SET research_status = ?, last_error = ?, updated_at = ? WHERE id = ?",
                (status, error, now, company_id),
            )
            if old and old["research_status"] not in (RunStatus.COMPLETED.value, RunStatus.FAILED.value):
                if status == RunStatus.COMPLETED.value:
                    db.execute(
                        "UPDATE jobs SET completed_company_count = completed_company_count + 1, updated_at = ? WHERE id = (SELECT job_id FROM exhibitions WHERE id = ?)",
                        (now, old["exhibition_id"]),
                    )
                elif status == RunStatus.FAILED.value:
                    db.execute(
                        "UPDATE jobs SET failed_company_count = failed_company_count + 1, updated_at = ? WHERE id = (SELECT job_id FROM exhibitions WHERE id = ?)",
                        (now, old["exhibition_id"]),
                    )

    def reset_failed_company_for_retry(self, company_id: str) -> None:
        """Reopen one failed company without corrupting aggregate job counts."""
        now = utc_now()
        with self._connect() as db:
            old = db.execute("SELECT research_status, exhibition_id FROM companies WHERE id = ?", (company_id,)).fetchone()
            if not old:
                raise ValueError("Company not found: %s" % company_id)
            if old["research_status"] != RunStatus.FAILED.value:
                raise ValueError("Only failed companies can be reset for retry")
            db.execute(
                "UPDATE companies SET research_status=?, last_error=NULL, updated_at=? WHERE id=?",
                (RunStatus.PENDING.value, now, company_id),
            )
            db.execute(
                """UPDATE jobs SET failed_company_count=MAX(0, failed_company_count-1),
                status=?, error=NULL, updated_at=?
                WHERE id=(SELECT job_id FROM exhibitions WHERE id=?)""",
                (RunStatus.RUNNING.value, now, old["exhibition_id"]),
            )

    def set_company_identity(self, company_id: str, identity: Any) -> None:
        data = to_dict(identity)
        with self._connect() as db:
            db.execute(
                """UPDATE companies SET confirmed_name=?, website=?, country=?, industry=?,
                identity_json=?, updated_at=? WHERE id=?""",
                (
                    data.get("confirmed_name"),
                    data.get("website"),
                    data.get("country"),
                    data.get("industry"),
                    json.dumps(data, ensure_ascii=False),
                    utc_now(),
                    company_id,
                ),
            )

    # STORAGE STAGE 2 — observable agent inputs, outputs, failures, and events.
    def start_agent_run(self, context: AgentContext, agent_name: str, input_value: Any) -> str:
        run_id = new_id("run")
        with self._connect() as db:
            db.execute(
                """INSERT INTO agent_runs
                (id,job_id,exhibition_id,company_id,agent_name,status,input_json,started_at)
                VALUES (?,?,?,?,?,?,?,?)""",
                (
                    run_id,
                    context.job_id,
                    context.exhibition_id,
                    context.company_id,
                    agent_name,
                    RunStatus.RUNNING.value,
                    json.dumps(to_dict(input_value), ensure_ascii=False),
                    utc_now(),
                ),
            )
        self.add_event(context, agent_name, "info", "agent_started", "%s started" % agent_name)
        return run_id

    def finish_agent_run(self, run_id: str, context: AgentContext, agent_name: str, output_value: Any) -> None:
        payload = json.dumps(to_dict(output_value), ensure_ascii=False)
        with self._connect() as db:
            db.execute(
                "UPDATE agent_runs SET status=?, output_json=?, finished_at=? WHERE id=?",
                (RunStatus.COMPLETED.value, payload, utc_now(), run_id),
            )
        self.add_event(
            context,
            agent_name,
            "info",
            "agent_completed",
            "%s completed; output persisted" % agent_name,
            to_dict(output_value),
        )

    def fail_agent_run(self, run_id: str, context: AgentContext, agent_name: str, error: str) -> None:
        with self._connect() as db:
            db.execute(
                "UPDATE agent_runs SET status=?, error=?, finished_at=? WHERE id=?",
                (RunStatus.FAILED.value, error, utc_now(), run_id),
            )
        self.add_event(context, agent_name, "error", "agent_failed", "%s failed: %s" % (agent_name, error))

    def add_event(
        self,
        context: AgentContext,
        agent_name: Optional[str],
        level: str,
        event_type: str,
        message: str,
        payload: Optional[Any] = None,
    ) -> None:
        with self._connect() as db:
            db.execute(
                """INSERT INTO events
                (job_id,exhibition_id,company_id,agent_name,level,event_type,message,payload_json,created_at)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    context.job_id,
                    context.exhibition_id,
                    context.company_id,
                    agent_name,
                    level,
                    event_type,
                    message,
                    json.dumps(to_dict(payload), ensure_ascii=False) if payload is not None else None,
                    utc_now(),
                ),
            )

    def save_artifact(self, context: AgentContext, stage: str, value: Any) -> None:
        payload = json.dumps(to_dict(value), ensure_ascii=False)
        now = utc_now()
        with self._connect() as db:
            db.execute(
                "INSERT INTO artifacts (id,job_id,exhibition_id,company_id,stage,payload_json,created_at) VALUES (?,?,?,?,?,?,?)",
                (new_id("artifact"), context.job_id, context.exhibition_id, context.company_id, stage, payload, now),
            )
            if stage == "source_collection" and context.company_id:
                for document in to_dict(value).get("documents", []):
                    db.execute(
                        """INSERT INTO source_documents
                        (id,company_id,url,title,source_type,document_date,extracted_text,retrieval_error,created_at)
                        VALUES (?,?,?,?,?,?,?,?,?)""",
                        (
                            new_id("src"),
                            context.company_id,
                            document.get("url", ""),
                            document.get("title", ""),
                            document.get("source_type", "unknown"),
                            document.get("date"),
                            document.get("extracted_text", ""),
                            document.get("retrieval_error"),
                            now,
                        ),
                    )
            table = self.ARTIFACT_TABLES.get(stage)
            if table and context.company_id:
                db.execute(
                    "INSERT OR REPLACE INTO %s (company_id,payload_json,created_at) VALUES (?,?,?)" % table,
                    (context.company_id, payload, now),
                )

    # STORAGE STAGE 3 — read models consumed by API, dashboard, and export.
    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return dict(row) if row else None

    def list_jobs(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            return [dict(row) for row in rows]

    def list_exhibitions(self, job_id: str) -> List[Dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM exhibitions WHERE job_id=? ORDER BY created_at", (job_id,)
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["source_package_json"] = (
                json.loads(item["source_package_json"])
                if item.get("source_package_json") else None
            )
            result.append(item)
        return result

    def list_companies(self, job_id: str) -> List[Dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute(
                """SELECT c.*, e.name AS exhibition_name,
                ma.payload_json AS market_json, fd.payload_json AS filter_json,
                os.payload_json AS outreach_json, cr.payload_json AS critic_json,
                ct.payload_json AS triage_json, ct.track AS research_track,
                ct.tier AS research_tier, ct.score AS research_score
                FROM companies c JOIN exhibitions e ON e.id=c.exhibition_id
                LEFT JOIN market_analyses ma ON ma.company_id=c.id
                LEFT JOIN filter_decisions fd ON fd.company_id=c.id
                LEFT JOIN outreach_strategies os ON os.company_id=c.id
                LEFT JOIN critic_reports cr ON cr.company_id=c.id
                LEFT JOIN company_triage ct ON ct.company_id=c.id
                WHERE e.job_id=? ORDER BY c.created_at""",
                (job_id,),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            for field in ("market_json", "filter_json", "outreach_json", "critic_json", "triage_json"):
                item[field] = json.loads(item[field]) if item.get(field) else None
            result.append(item)
        return result

    def get_company_detail(self, company_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as db:
            company = db.execute(
                """SELECT c.*, e.name AS exhibition_name, e.year AS exhibition_year, e.job_id,
                e.industry AS exhibition_industry, e.source_package_json
                FROM companies c JOIN exhibitions e ON e.id=c.exhibition_id
                WHERE c.id=?""",
                (company_id,),
            ).fetchone()
            if not company:
                return None
            runs = db.execute(
                "SELECT * FROM agent_runs WHERE company_id=? ORDER BY started_at", (company_id,)
            ).fetchall()
            artifacts = db.execute(
                "SELECT * FROM artifacts WHERE company_id=? ORDER BY created_at", (company_id,)
            ).fetchall()
            sources = db.execute(
                "SELECT * FROM source_documents WHERE company_id=? ORDER BY created_at", (company_id,)
            ).fetchall()
            triage = db.execute(
                "SELECT payload_json FROM company_triage WHERE company_id=?", (company_id,)
            ).fetchone()
            opportunities = db.execute(
                "SELECT payload_json FROM product_opportunities WHERE company_id=? ORDER BY created_at",
                (company_id,),
            ).fetchall()
            usage = db.execute(
                "SELECT * FROM provider_usage WHERE company_id=? ORDER BY created_at", (company_id,)
            ).fetchall()
            incremental = db.execute(
                "SELECT * FROM incremental_research WHERE company_id=? ORDER BY created_at DESC",
                (company_id,),
            ).fetchall()
        result = dict(company)
        for key in ("raw_exhibitor_json", "identity_json", "source_package_json"):
            result[key] = json.loads(result[key]) if result.get(key) else None
        result["agent_runs"] = [self._decode_json_fields(dict(row), ("input_json", "output_json")) for row in runs]
        result["artifacts"] = [self._decode_json_fields(dict(row), ("payload_json",)) for row in artifacts]
        result["source_documents"] = [dict(row) for row in sources]
        result["triage_json"] = json.loads(triage["payload_json"]) if triage else None
        result["opportunities"] = [json.loads(row["payload_json"]) for row in opportunities]
        result["provider_usage"] = [dict(row) for row in usage]
        result["incremental_research"] = [
            self._decode_json_fields(dict(row), ("result_json",)) for row in incremental
        ]
        return result

    # STORAGE STAGE 4 — live pipeline outputs and provider accounting.
    def get_market_brief(self, exhibition_id: str) -> Optional[Dict[str, Any]]:
        """Read the current normalized market brief for supervisor inspection/reruns."""
        with self._connect() as db:
            row = db.execute(
                "SELECT payload_json FROM market_briefs WHERE exhibition_id=?",
                (exhibition_id,),
            ).fetchone()
        return json.loads(row["payload_json"]) if row else None

    def save_market_brief(self, exhibition_id: str, brief: Any) -> None:
        now = utc_now()
        payload = json.dumps(to_dict(brief), ensure_ascii=False)
        with self._connect() as db:
            db.execute(
                """INSERT INTO market_briefs(exhibition_id,payload_json,created_at,updated_at)
                VALUES(?,?,?,?) ON CONFLICT(exhibition_id) DO UPDATE SET
                payload_json=excluded.payload_json, updated_at=excluded.updated_at""",
                (exhibition_id, payload, now, now),
            )

    def save_company_triage(self, context: AgentContext, triage: Any) -> None:
        now = utc_now()
        data = to_dict(triage)
        payload = json.dumps(data, ensure_ascii=False)
        with self._connect() as db:
            db.execute(
                """INSERT INTO company_triage
                (company_id,track,tier,score,payload_json,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?) ON CONFLICT(company_id) DO UPDATE SET
                track=excluded.track,tier=excluded.tier,score=excluded.score,
                payload_json=excluded.payload_json,updated_at=excluded.updated_at""",
                (
                    context.company_id,
                    data.get("track", "unknown"),
                    data.get("tier", "C"),
                    int(data.get("score", 0)),
                    payload,
                    now,
                    now,
                ),
            )
            for opportunity in data.get("opportunities", [])[:3]:
                product_id = str(opportunity.get("product_id") or new_id("product"))
                db.execute(
                    """INSERT INTO product_opportunities
                    (id,company_id,product_id,payload_json,created_at,updated_at)
                    VALUES(?,?,?,?,?,?) ON CONFLICT(company_id,product_id) DO UPDATE SET
                    payload_json=excluded.payload_json,updated_at=excluded.updated_at""",
                    (
                        new_id("opp"), context.company_id, product_id,
                        json.dumps(opportunity, ensure_ascii=False), now, now,
                    ),
                )
            db.execute(
                "INSERT INTO artifacts(id,job_id,exhibition_id,company_id,stage,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                (new_id("artifact"), context.job_id, context.exhibition_id, context.company_id, "company_triage", payload, now),
            )
        self.add_event(
            context, "doubao_triage", "info", "triage_updated",
            "%s · Tier %s · score %s" % (data.get("track"), data.get("tier"), data.get("score")),
            data,
        )

    def save_usage(self, context: AgentContext, usage: Any) -> None:
        data = to_dict(usage)
        with self._connect() as db:
            db.execute(
                """INSERT INTO provider_usage
                (id,job_id,exhibition_id,company_id,provider,operation,request_count,search_count,
                input_tokens,output_tokens,cached_tokens,retries,latency_ms,estimated_cost_usd,
                estimated_cost_cny,success,cache_hit,error,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    new_id("usage"), context.job_id, context.exhibition_id, context.company_id,
                    data.get("provider", "unknown"), data.get("operation", "unknown"),
                    int(data.get("request_count", 0)), int(data.get("search_count", 0)),
                    int(data.get("input_tokens", 0)), int(data.get("output_tokens", 0)),
                    int(data.get("cached_tokens", 0)), int(data.get("retries", 0)),
                    int(data.get("latency_ms", 0)), float(data.get("estimated_cost_usd", 0)),
                    float(data.get("estimated_cost_cny", 0)), 1 if data.get("success", True) else 0,
                    1 if data.get("cache_hit", False) else 0, data.get("error") or None, utc_now(),
                ),
            )

    def get_usage_summary(self, job_id: str) -> Dict[str, Any]:
        with self._connect() as db:
            rows = db.execute(
                """SELECT provider,SUM(request_count) requests,SUM(search_count) searches,
                SUM(input_tokens) input_tokens,SUM(output_tokens) output_tokens,
                SUM(cached_tokens) cached_tokens,SUM(estimated_cost_usd) cost_usd,
                SUM(estimated_cost_cny) cost_cny,SUM(cache_hit) cache_hits
                FROM provider_usage WHERE job_id=? GROUP BY provider""",
                (job_id,),
            ).fetchall()
        providers = {row["provider"]: dict(row) for row in rows}
        return {
            "providers": providers,
            "searches": sum(int(row["searches"] or 0) for row in rows),
            "input_tokens": sum(int(row["input_tokens"] or 0) for row in rows),
            "output_tokens": sum(int(row["output_tokens"] or 0) for row in rows),
            "estimated_cost_usd": round(sum(float(row["cost_usd"] or 0) for row in rows), 6),
            "estimated_cost_cny": round(sum(float(row["cost_cny"] or 0) for row in rows), 6),
        }

    # STORAGE STAGE 5 — TTL cache prevents unnecessary repeated provider calls.
    def get_cached_research(self, namespace: str, cache_key: str) -> Optional[Dict[str, Any]]:
        with self._connect() as db:
            row = db.execute(
                "SELECT payload_json,expires_at FROM research_cache WHERE namespace=? AND cache_key=?",
                (namespace, cache_key),
            ).fetchone()
        if not row or row["expires_at"] <= utc_now():
            return None
        return json.loads(row["payload_json"])

    def set_cached_research(
        self, namespace: str, cache_key: str, payload: Dict[str, Any], ttl_days: int
    ) -> None:
        now = datetime.now(timezone.utc)
        with self._connect() as db:
            db.execute(
                """INSERT INTO research_cache(namespace,cache_key,payload_json,expires_at,created_at)
                VALUES(?,?,?,?,?) ON CONFLICT(namespace,cache_key) DO UPDATE SET
                payload_json=excluded.payload_json,expires_at=excluded.expires_at,created_at=excluded.created_at""",
                (
                    namespace, cache_key, json.dumps(payload, ensure_ascii=False),
                    (now + timedelta(days=ttl_days)).isoformat(), now.isoformat(),
                ),
            )

    # STORAGE STAGE 6 — focused analyst-requested follow-up research lifecycle.
    def create_incremental_research(
        self, company_id: str, product_id: str, question: str, search_budget: int
    ) -> Dict[str, str]:
        detail = self.get_company_detail(company_id)
        if not detail:
            raise ValueError("Company not found: %s" % company_id)
        request_id = new_id("research")
        now = utc_now()
        with self._connect() as db:
            db.execute(
                """INSERT INTO incremental_research
                (id,job_id,exhibition_id,company_id,product_id,question,search_budget,status,
                completed_search_count,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    request_id, detail["job_id"], detail["exhibition_id"], company_id,
                    product_id, question, search_budget, RunStatus.PENDING.value, 0, now, now,
                ),
            )
        return {"request_id": request_id, "job_id": detail["job_id"], "exhibition_id": detail["exhibition_id"]}

    def mark_incremental_progress(self, request_id: str, completed_search_count: int) -> None:
        with self._connect() as db:
            db.execute(
                """UPDATE incremental_research
                SET status=?,completed_search_count=?,updated_at=? WHERE id=?""",
                (RunStatus.RUNNING.value, completed_search_count, utc_now(), request_id),
            )

    def fail_interrupted_incremental_research(self) -> None:
        with self._connect() as db:
            db.execute(
                """UPDATE incremental_research
                SET status=?,error=?,updated_at=?
                WHERE status IN (?,?)""",
                (
                    RunStatus.FAILED.value,
                    "The dashboard restarted before this request finished. Submit it again.",
                    utc_now(),
                    RunStatus.PENDING.value,
                    RunStatus.RUNNING.value,
                ),
            )

    def finish_incremental_research(
        self, request_id: str, status: str, result: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
    ) -> None:
        with self._connect() as db:
            db.execute(
                "UPDATE incremental_research SET status=?,result_json=?,error=?,updated_at=? WHERE id=?",
                (
                    status, json.dumps(result, ensure_ascii=False) if result is not None else None,
                    error, utc_now(), request_id,
                ),
            )

    def upsert_product_opportunity(self, company_id: str, product_id: str, payload: Dict[str, Any]) -> None:
        now = utc_now()
        with self._connect() as db:
            db.execute(
                """INSERT INTO product_opportunities
                (id,company_id,product_id,payload_json,created_at,updated_at)
                VALUES(?,?,?,?,?,?) ON CONFLICT(company_id,product_id) DO UPDATE SET
                payload_json=excluded.payload_json,updated_at=excluded.updated_at""",
                (new_id("opp"), company_id, product_id, json.dumps(payload, ensure_ascii=False), now, now),
            )

    # STORAGE STAGE 7 — append-only event polling used by the live monitor.
    def get_events(self, job_id: str, after: int = 0, limit: int = 500) -> List[Dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM events WHERE job_id=? AND sequence>? ORDER BY sequence LIMIT ?",
                (job_id, after, limit),
            ).fetchall()
        return [self._decode_json_fields(dict(row), ("payload_json",)) for row in rows]

    @staticmethod
    def _decode_json_fields(item: Dict[str, Any], fields: Any) -> Dict[str, Any]:
        for field in fields:
            if item.get(field):
                try:
                    item[field] = json.loads(item[field])
                except json.JSONDecodeError:
                    pass
        return item
