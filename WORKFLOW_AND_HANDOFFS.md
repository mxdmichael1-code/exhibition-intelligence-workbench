# Live research workflow and handoffs

This document describes the implemented live workflow. It distinguishes AI
operations from deterministic safety code and marks the places reserved for
future agent intervention.

## Dataflow at a glance

```text
Browser request
  -> DashboardApp / background job
  -> Kimi job supervisor (live Kimi mode)
       -> inspect persisted job tool
       -> run one exhibition pipeline tool
       -> inspect every persisted company deliverable
       -> open a focused independent search when a concrete unanswered
          question could change the outreach recommendation
       -> reconcile useful findings through the relevant specialist stage
       -> rerun the precise failing research/verification tool when useful
       -> re-inspect the updated deliverable
       -> submit a complete, enforceable quality audit
  -> supplied company-list establishment
  -> shared market brief (Doubao)
  -> company triage and contact finding (Doubao, one call per company)
  -> normalization and hard evidence safeguards (Python)
  -> provisional run-relative shortlist (Python + advisory AI judgment)
  -> independent company/contact verification (Doubao)
  -> revenue citation validation (page extraction + Python safeguards)
  -> verified finalist review (Kimi)
  -> dashboard / evidence inspector / Excel export
```

Every persistent object is tied together by `AgentContext(job_id,
exhibition_id, company_id)`. The same identifiers are written to artifacts,
events, usage telemetry, and normalized results.

The delegated pipeline writes one compact `workflow_handoff` event at each
major boundary: list ready, market context ready, initial research ready,
verification allocation, independent verification, claim validation, finalist
review, and deliverables ready. These are application-owned checkpoints, not a
claim that Kimi is continuously generating tokens while parallel searches run.
Kimi retains ownership of the job, receives the persisted outputs when its tool
returns, then decides which records need inspection, focused research, or a
specialist rerun.

## Stage 0 — request and job orchestration

**Code:** `exhibition_intel/web.py`, `DashboardHandler.do_POST` and
`DashboardApp.start_job`

**Input**

- exhibition name, year, and optional industry;
- one supplied company name per line;
- mode (`demo`, `mock-live`, or `live`);
- Kimi reasoning effort.

**Action**

- validates the request;
- creates a persistent job;
- starts the pipeline on a background daemon thread;
- returns immediately so the dashboard can poll progress.

**Output / next consumer**

- `job_id` returned to the browser;
- validated `list[ExhibitionInput]` passed to `OutboundResearchPipeline.run` in
  live mode.

The main browser deliberately has no exhibitor-discovery branch: only the
companies supplied in the list are researched. The older CLI CSV path remains
available for backward compatibility and testing, but it is not the dashboard
workflow described here.

**Preserved in**

- `jobs` table for state and counters;
- `events` and `provider_usage` as work progresses.

## Stage 0.5 — Kimi job supervisor

**Code:** `KimiLLM.run_tool_loop` and
`OutboundResearchPipeline._run_with_supervisor`

In live Kimi mode, one senior supervisor is created for each persistent job. It
owns both sequencing and final deliverable quality across all exhibitions and
companies. The supervisor must inspect every company after its most recent
rerun and submit one explicit quality disposition per company.

**Available tools at present**

- `inspect_job` reads job state, inputs, attempted work, and errors;
- `run_exhibition_pipeline` runs one exhibition index exactly once;
- `inspect_exhibition_results` returns concise results plus deterministic
  quality flags;
- `inspect_company_deliverable` reads the normalized record, latest raw
  provider outputs, retrieved source excerpts, and rerun history;
- `research_company_question` gives the supervisor one to three independent
  Doubao searches for a precise missed opportunity, country, decision maker,
  next step, or disputed claim;
- `rerun_market_brief` refreshes shared market and product-cluster research;
- `rerun_company_research` repeats broad company research;
- `rerun_company_verification` repeats independent evidence, contact, country,
  expansion-step, and contradiction verification;
- `rerun_revenue_validation` checks the revenue claim against extracted cited
  passages again;
- `rerun_finalist_review` repeats Kimi's company-specific analytical review;
- `submit_quality_audit` records the final disposition for every company.

The Kimi API is stateless, so the application preserves the assistant's
`tool_calls`, reasoning content, and every `role=tool` result in the next API
round. Tool schemas use strict JSON Schema. The qualitative commercial judgment
remains advisory, but the quality audit is an enforceable completion contract:
the handler rejects incomplete coverage, stale inspections, or a `qualified`
disposition while critical quality issues remain.

The supervisor cannot execute raw SQL or call low-level normalization helpers.
Tool handlers own idempotency, database writes, validation, and evidence
safeguards. If the supervisor protocol fails, only exhibitions it never
attempted fall back to deterministic sequencing; attempted work is never
silently repeated. Reruns are append-only and capped per tool/company to prevent
loops. If the mandatory audit is not completed, all outputs remain available
but are explicitly marked `human_review_required`.

The enforced review areas are identity, inbound/outbound direction,
claim-to-citation alignment, revenue accuracy and scope, verified decision
maker or official contact route, resolved countries, concrete expansion steps,
company-specific reasoning, contradictions, and a supported or clearly
labelled Altios opening. Unavailable public information is not fabricated to
make a record pass.

The supervisor is also the list-level opportunity scout. It is instructed to
look beyond average profile completeness and notice a company with one
exceptional, well-supported signal: unusual capacity, a differentiated offer,
a recent expansion trigger, a concrete operating step, or a new-country need
beyond an established foreign footprint. It can form a new research question
instead of being limited to predefined keywords. Focused research is evidence
input, not an automatic edit: any material finding must be reconciled through
the narrow specialist rerun, then the resulting company record must be
re-inspected before the final audit.

**Output:** a JSON job summary plus a company-complete quality audit using
`qualified`, `qualified_with_caveats`, or `human_review_required`.

**Preserved in:** `kimi_job_supervisor`,
`kimi_job_supervisor_quality_audit`, and per-company
`kimi_company_supervisor_quality_audit` artifacts; each current triage also
contains `classification_basis.supervisor_quality`. Rerun raw outputs are kept
as separate `quality_rerun_*_provider_output` artifacts. Focused investigations
are append-only `supervisor_focused_research` artifacts, with started, progress,
and completed events. The tool trace, company-inspection events,
`supervised_exhibition_completed`/fallback events, and `provider_usage` under
operation `job_supervision` preserve how the supervisor reached its conclusion.

## Stage 1 — establish the supplied company list

**Input:** user-entered company names.

**Output:** one minimal `RawExhibitor` per name.

**Preserved in:** `companies.raw_exhibitor_json`, plus `artifacts` stages
`manual_company_input` and `raw_exhibitor_list`.

### Legacy CLI discovery path

The following two discovery agents remain available only to older CLI flows.
They are not invoked by the list-only dashboard.

#### Discovery Agent 0 — exhibition information

**Code:** `exhibition_intel/agents/exhibition.py`,
`ExhibitionInformationAgent.run`

**Input:** `ExhibitionInput`.

**Action:** searches for the official site, exhibitor directory, and
sponsor/partner page.

**Output:** `ExhibitionSourcePackage` containing selected URLs, available data
fields, evidence URLs, and provisional source confidence.

**Next consumer:** Discovery Agent 1.

**Preserved in:** `exhibitions.source_package_json` and the
`exhibition_source_package` artifact.

The current keyword/host chooser is a provisional fallback. A comment marks the
future source-adjudication agent hook; that future agent should preserve and
explain rejected candidates as well as the selected page.

#### Discovery Agent 1 — exhibitor extraction

**Code:** `ExhibitorDiscoveryAgent.run`

**Input:** `ExhibitionSourcePackage` plus extracted page contents.

**Action:** Kimi extracts every named exhibitor, sponsor, or partner with high
recall and deduplicates exact company-name matches.

**Output:** `list[RawExhibitor]`.

**Next consumer:** company-row creation and shared market research.

**Preserved in:** `companies.raw_exhibitor_json` and the
`raw_exhibitor_list` artifact.

## Stage 2 — shared market context

**Code:** `OutboundResearchPipeline._market_brief`

**Input:** `ExhibitionInput` and the product-cluster limit.

**AI operation:** Doubao `market_brief`, followed by optional
`product_cluster_brief` calls.

**Output:** `MarketBrief` with China-market summary, competitors, gaps,
value-chain opportunities, product clusters, and citations.

**Next consumer:** every company triage in the exhibition receives the same
brief. The prompt explicitly prevents the China brief from being used as proof
of demand in a foreign target market.

**Preserved in**

- normalized `market_briefs` row;
- raw `market_brief_provider_output` and `product_cluster_provider_output`
  artifacts;
- `research_cache` for reuse;
- `provider_usage` and failure `events`.

## Stage 3 — broad company research and initial judgment

**Code:** `_run_exhibition.triage_one`, `_triage_instructions`, and
`triage_from_response`

**Input sent to Doubao**

- raw company record;
- exhibition metadata;
- shared market brief.

**AI operation:** `company_triage` performs one broad, search-enabled pass. It
currently combines several roles in one call:

- company identity and country research;
- product and opportunity research;
- inbound versus outbound direction detection;
- revenue finding;
- overseas/China expansion evidence collection;
- public contact finding;
- likely market-demand analysis;
- practical next-step suggestions;
- a qualitative `qualification_judgment`.

The qualitative judgment contains an advisory disposition (`engage`,
`research_more`, `monitor`, or `not_current_fit`), company-specific reasoning,
supporting and limiting signals, unresolved questions, and confidence. It is
explicitly told not to derive this judgment from a fixed score.

**Raw output:** provider JSON from Doubao.

**Normalization / safeguards**

- invalid URLs and malformed collection items are removed;
- exact revenue is hidden if it lacks public evidence;
- contact details without a direct public source are removed;
- company-evidence claims without citations are downgraded to hypotheses;
- the model's confidence and contact priority are retained when they are
  evidence-backed and explained;
- heuristics are used only when the model omitted a usable judgment;
- legacy score/tier fields are still calculated for database/export
  compatibility but are marked non-authoritative.

**Output:** normalized `CompanyTriage`.

**Next consumer:** provisional run-relative selection.

**Preserved in**

- raw `company_triage_provider_output` artifact, including cache reuses;
- normalized `company_triage` row and a normalized `company_triage` artifact;
- `product_opportunities` rows;
- identity summary in `companies.identity_json`;
- raw provider JSON in `research_cache`;
- contacts in events for live observability;
- request/search telemetry in `provider_usage`.

## Stage 4 — provisional relative selection

**Code:** `_relative_decision_key` and `_fair_relative_selection`

**Input:** every successfully normalized `CompanyTriage` in the current run.

**Action:** creates an initial, capacity-bounded verification allocation by
grouping companies into inbound/outbound directions and ordering them relative
to peers. Evidence of a concrete expansion opportunity and an
Altios-serviceable need are safety gates. The advisory qualitative judgment can
influence ordering after those gates. Contact availability cannot make a
company expansion-relevant on its own.

**Output:** a fair inbound/outbound verification shortlist.

**Next consumer:** independent verification.

**Preserved in:** the selection is reproducible from each saved triage. The
provisional decision context and future-agent contract are stored inside
`CompanyTriage.classification_basis`.

This is an efficient first pass rather than the final commercial verdict. The
Kimi supervisor sees the list and can independently investigate or send any
company through verification/final review when the deterministic allocation
missed a distinctive opportunity. Its final per-company audit and explanation,
not the legacy numeric score or tier, is the authoritative review layer. The
evidence/actionability gates remain hard safeguards.

## Stage 5 — independent verification

**Code:** `_run_exhibition.verify_one`, `_refinement_instructions`, and
`merge_triage`

**Input sent to Doubao**

- the complete current `CompanyTriage`;
- a direction-specific verification query.

**AI operation:** `company_verification` independently searches and reassesses:

- legal identity and company alignment;
- cited expansion strategy, countries, activities, entities, and next steps;
- contact identity, current role, and relevance;
- revenue object;
- demand hypotheses and analyst-recommended next steps;
- qualitative qualification judgment.

**Merge behavior**

- returned fields replace corresponding finder fields;
- explicit empty arrays mean the verifier rejected all earlier candidates;
- missing fields preserve earlier information;
- ambiguity notes are appended to evidence gaps;
- the result becomes `verified=True`.

**Output:** verified `CompanyTriage`.

**Next consumer:** revenue validation and finalist selection.

**Preserved in:** raw `company_verification_provider_output` artifact, updated
normalized triage/artifact, contact-verification events, and provider usage.

## Stage 6 — revenue claim validation

**Code:** `_validate_revenue_evidence`

This is a deterministic safety layer, not an AI agent.

**Input:** the current `RevenueAssessment` and all cited revenue/history URLs.

**Action**

- retrieves cited pages;
- checks that page text matches the company;
- checks that the cited number and scale appear in the text;
- rejects approximate language when the model presented an exact value;
- verifies comparable historical observations before calculating a range;
- hides a number when claim-level support is absent.

QCC and Tianyancha are no longer rejected by domain. They can enter this
claim-level validation like any other source. A registry page is useful only if
its actual text supports the relevant legal entity and field; registered
capital must not be relabelled as revenue.

**Output:** corrected `RevenueAssessment` inside `CompanyTriage`.

**Preserved in:** extracted pages in `source_documents`, a
`source_collection` artifact, and the updated normalized triage.

**Future agent hook:** a source-adjudication agent can assess source suitability
and conflicts by claim. Entity, number, period, scope, and quote matching remain
hard safeguards.

## Stage 7 — finalist review

**Code:** `_run_exhibition.finalize_one`

**Input sent to Kimi:** verified company triage and exhibition metadata.

**AI operation:** direction-specific `outbound_finalist` or
`inbound_finalist`. Kimi reviews only stored evidence, refines opportunities and
gaps, and reassesses the qualitative disposition. It is forbidden to add facts
or URLs absent from the supplied record.

When the supervisor has opened focused research, the relevant specialist rerun
receives that append-only material, checks it against its cited URLs, and may
incorporate supported findings. The final reviewer therefore gains a new angle
without bypassing evidence validation.

**Output:** finalist `CompanyTriage` with `finalist=True`.

**Preserved in:** raw `finalist_review_provider_output` artifact, updated
normalized triage/artifact, and Kimi token/cost telemetry.

## Stage 8 — completion, dashboard, and export

**Input:** all saved company states.

**Action:** marks retained companies completed and updates job counters. The
browser polls the API and renders company-relative signs, evidence, contacts,
next steps, and citations. Export reads the same persisted records and creates
an editable workbook.

**Output:** dashboard views, evidence inspector, and XLSX export.

**Preserved in:** SQLite remains the source of truth. The dashboard and export
do not maintain a separate research result.

## On-demand incremental research

**Code:** `DashboardApp.start_incremental_research`

**Input:** company/product ID, one analyst question, and a search-count control.

**AI operation:** Doubao researches only the focused question and may return an
updated opportunity.

**Output:** answer, evidence URLs, evidence gaps, and optional opportunity.

**Preserved in:** `incremental_research`, associated events/usage, and the
company detail API. It does not erase the main triage.

## Persistence map

| Information | Primary storage | History / trace |
|---|---|---|
| Job state and counts | `jobs` | `events` |
| Exhibition input/source package | `exhibitions` | `artifacts` |
| Raw company input and identity | `companies` | `artifacts` |
| Shared market context | `market_briefs` | raw provider artifacts + cache |
| Current company intelligence | `company_triage` | one normalized artifact per update |
| Product opportunities | `product_opportunities` | triage artifacts |
| Raw AI responses | `artifacts` | stage-specific provider-output names |
| Retrieved revenue pages | `source_documents` | `source_collection` artifact |
| Requests/searches/tokens/cost | `provider_usage` | append-only rows |
| Live progress and warnings | `events` | append-only rows |
| Focused analyst follow-ups | `incremental_research` | events + usage |
| Supervisor opportunity follow-ups | `supervisor_focused_research` artifact | focused-search events + usage + later specialist reruns |
| Reusable provider results | `research_cache` | versioned/context-scoped keys |

## What remains deliberately deterministic

These are safeguards rather than business judgments:

- parsing types and validating URLs;
- requiring public evidence for exact facts and personal contact data;
- checking entity, amount, unit, period, and scope for revenue;
- separating observed company steps from analyst hypotheses;
- preventing a contact alone from qualifying a company;
- retaining unknown direction until company identity is resolved.

The legacy numeric scores, fixed confidence fallback, keyword role fallback,
and relative tuple are explicitly marked as provisional. They provide safe
fallback behavior when provider judgment is absent; they are not the final
commercial recommendation. Kimi's company-specific, list-aware audit is shown
separately and can trigger new research or reruns. Comments beginning
`FUTURE AGENT HOOK` identify where later agent contracts can be inserted without
removing the safeguards or losing prior outputs.
