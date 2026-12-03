"""Create editable Excel exports from completed, already-saved research.

``build_export_payload`` reads SQLite only. ``build_job_workbook`` hands that
payload to ``workbook_export.mjs`` for workbook layout. No research API is
called during export.
"""

import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .storage import ResearchStore


BUNDLED_NODE = Path(
    "/Users/macbook/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node"
)
BUNDLED_ARTIFACT_TOOL = Path(
    "/Users/macbook/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/"
    "node_modules/@oai/artifact-tool"
)
WORKBOOK_BUILDER = Path(__file__).with_name("workbook_export.mjs")


def _runtime_path(env_name: str, bundled: Path, fallback: Optional[str] = None) -> Path:
    configured = os.environ.get(env_name)
    if configured:
        return Path(configured).expanduser()
    if bundled.exists():
        return bundled
    discovered = shutil.which(fallback) if fallback else None
    return Path(discovered) if discovered else bundled


def build_export_payload(store: ResearchStore, job_id: str) -> Dict[str, Any]:
    """Collect saved job data without making any external provider calls."""
    job = store.get_job(job_id)
    if not job:
        raise ValueError("Job not found")
    if job.get("status") != "completed":
        raise ValueError("Excel export is available after the research run completes")

    summaries = store.list_companies(job_id)
    companies = []
    for summary in summaries:
        detail = store.get_company_detail(summary["id"]) or {}
        for field in (
            "market_json", "filter_json", "outreach_json", "critic_json",
            "research_track", "research_tier", "research_score",
        ):
            detail[field] = summary.get(field)
        companies.append(detail)

    return {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "job": job,
        "usage": store.get_usage_summary(job_id),
        "exhibitions": store.list_exhibitions(job_id),
        "companies": companies,
    }


def build_job_workbook(
    store: ResearchStore,
    job_id: str,
    output_path: Path,
    verify_dir: Optional[Path] = None,
) -> Path:
    """Render the saved payload into one user-editable XLSX workbook."""
    node = _runtime_path("EXCEL_EXPORT_NODE", BUNDLED_NODE, "node")
    artifact_tool = _runtime_path("ARTIFACT_TOOL_PACKAGE", BUNDLED_ARTIFACT_TOOL)
    if not node.is_file():
        raise RuntimeError(
            "Excel export needs Node.js. Set EXCEL_EXPORT_NODE to a Node executable."
        )
    if not artifact_tool.is_dir():
        raise RuntimeError(
            "Excel export needs @oai/artifact-tool. Set ARTIFACT_TOOL_PACKAGE to its package directory."
        )
    if not WORKBOOK_BUILDER.is_file():
        raise RuntimeError("Excel workbook builder is missing")

    payload = build_export_payload(store, job_id)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="research-excel-") as directory:
        input_path = Path(directory) / "research.json"
        input_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        command = [str(node), str(WORKBOOK_BUILDER), str(input_path), str(output_path)]
        if verify_dir:
            command.extend(["--verify-dir", str(verify_dir)])
        environment = dict(os.environ)
        environment["ARTIFACT_TOOL_PACKAGE"] = str(artifact_tool)
        result = subprocess.run(
            command,
            cwd=str(WORKBOOK_BUILDER.parent),
            env=environment,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    if result.returncode:
        detail = (result.stderr or result.stdout or "Unknown workbook error").strip()
        raise RuntimeError("Excel export failed: %s" % detail[-2000:])
    if not output_path.is_file() or output_path.stat().st_size < 1000:
        raise RuntimeError("Excel export did not produce a valid workbook")
    return output_path


def export_job_workbook_bytes(store: ResearchStore, job_id: str) -> Tuple[bytes, str]:
    """Return a completed job workbook and a safe download filename."""
    with tempfile.TemporaryDirectory(prefix="research-excel-download-") as directory:
        output = Path(directory) / ("research-%s.xlsx" % job_id)
        build_job_workbook(store, job_id, output)
        return output.read_bytes(), output.name
