# Code navigation guide

This is the shortest path through the live research system. The numbered
markers below also appear as comments in the source, so an editor search for
`PIPELINE STAGE 4` lands on the corresponding implementation.

For the complete input/output/persistence contract at every handoff, see
`WORKFLOW_AND_HANDOFFS.md`.

## End-to-end live workflow

| Stage | Purpose | Input | Output | Main code |
|---|---|---|---|---|
| 0 | Accept and validate a list-only dashboard run | Exhibition fields, supplied company names, provider mode, reasoning effort | `job_id` and background worker | `exhibition_intel/web.py` → `DashboardHandler.do_POST`, `DashboardApp.start_job` |
| 0.5 | Discover opportunities, supervise execution, and enforce quality | Whole-job records plus bounded inspect, focused-search, and rerun tools | Tool trace, append-only research/reruns, company-complete quality audit | `llm.py` → `KimiLLM.run_tool_loop`; `outbound.py` → `_run_with_supervisor`, `research_company_question`, `_deliverable_quality_snapshot` |
| 1 | Establish the supplied company list | One company name per line | `list[RawExhibitor]` | `exhibition_intel/outbound.py` → `_run_exhibition` |
| 2 | Research shared market context | `ExhibitionInput` | `MarketBrief` | `outbound.py` → `_market_brief` |
| 3 | Broad company screening | Raw company + exhibition + market brief | Normalized `CompanyTriage` | `outbound.py` → `triage_one`, `triage_from_response` |
| 4 | Rank relatively and select verification set | All successful triages | Fair inbound/outbound shortlist | `outbound.py` → `_relative_decision_key`, `_fair_relative_selection` |
| 5 | Independently verify company and contacts | Current triage + focused query | Merged, verified `CompanyTriage` | `outbound.py` → `verify_one`, `merge_triage` |
| 6 | Validate revenue evidence | Triage revenue + cited pages | Corrected or hidden `RevenueAssessment` | `outbound.py` → `_validate_revenue_evidence` |
| 7 | Review strongest finalists | Verified shortlist and saved evidence | Kimi-refined opportunities/gaps | `outbound.py` → `finalize_one` |
| 8 | Persist completion and serve results | Company/job state | SQLite records, events, API JSON | `storage.py`; `web.py` → `DashboardHandler` |
| 9 | Render and export | API company detail | Dashboard and editable XLSX | `static/app.js`; `export.py` |

## Which file owns what?

- `web.py` — HTTP routes, input validation, background threads.
- `outbound.py` — live inbound/outbound research, normalization, evidence rules,
  internal scoring, relative selection, verification, and finalist review.
- `agents/exhibition.py` — optional exhibition-source and exhibitor discovery.
- `doubao.py` — Doubao Responses API call, JSON parsing/repair, URL and usage extraction.
- `llm.py` — Kimi/OpenAI-compatible model adapter used for discovery/finalists.
- `models.py` — typed contracts passed between every stage.
- `storage.py` — SQLite schema and all reads/writes/events/cache/usage.
- `static/app.js` — browser state, relative presentation, evidence inspector,
  incremental-research controls.
- `export.py` and `workbook_export.mjs` — export data assembly and workbook layout.
- `config.py` — `.env` names, defaults, and provider limits.

## Important data contracts

- `ExhibitionInput`: the run's exhibition name, year, and industry.
- `RawExhibitor`: an unverified company candidate.
- `MarketBrief`: shared China-market context and product clusters.
- `CompanyTriage`: the main company record: identity, direction, revenue,
  contacts, expansion evidence, demands, recommended steps, and opportunities.
- `ProviderUsage`: request/search/token/cost telemetry.
- `AgentContext`: IDs tying every artifact/event to its job, exhibition, company.
- `classification_basis.supervisor_quality`: final per-company quality
  disposition, reasoning, remaining issues, deterministic snapshot, and reruns.
- `supervisor_focused_research`: append-only independent research opened by the
  supervisor and awaiting or recording specialist reconciliation.

## Finding browser behavior

Search `static/app.js` for:

- `UI STAGE 1` — input and run submission.
- `UI STAGE 2` — polling and job-level monitoring.
- `UI STAGE 3` — relative company-list presentation.
- `UI STAGE 4` — company evidence inspector.
- `UI STAGE 5` — focused additional-info research.

The job-level monitor filters `workflow_handoff`, `kimi_job_supervisor`, and
`supervisor_*` events, so the browser shows pipeline boundaries, inspections,
focused searches, reruns, and completion without expanding every company's raw
trace. Search `_run_exhibition` for `workflow_handoff` to find those checkpoints.

## Persistence trail

The main write sequence is:

`create_job` → `create_exhibition` → `create_company` →
`save_company_triage` / `save_artifact` → `save_usage` / `add_event` →
`set_company_status` → `update_job`.

All are in `storage.py`. WAL mode lets the dashboard read these records while
research workers continue writing.

For a supervisor-created lead, follow this chain:

`research_company_question` → `supervisor_focused_research` artifact →
`rerun_company_research` / `rerun_company_verification` /
`rerun_finalist_review` → `inspect_company_deliverable` →
`submit_quality_audit`.

## A useful implementation note

The live backend still computes fixed scores/tiers for database and export
compatibility. They are explicitly marked non-authoritative. Relative selection
is only an efficient first-pass allocation: the Kimi supervisor can investigate
an overlooked company, rerun the relevant specialist, and record a different
company-specific disposition. Evidence validation and bounded reruns remain
application-owned safeguards. Search for `FUTURE AGENT HOOK` to find the planned
source, qualification, confidence, and contact-agent insertion points.
