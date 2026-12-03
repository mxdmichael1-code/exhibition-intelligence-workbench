# Exhibition Intelligence Workbench

An evidence-first system for researching a supplied list of exhibition companies. Foreign companies entering China are classified as **inbound**; Chinese companies expanding overseas are classified as **outbound**. Live runs use one Kimi opportunity-discovery and quality supervisor to execute persisted pipelines, inspect every company deliverable, launch focused independent research when a specific unanswered question could change the outreach decision, selectively rerun specialist stages, and submit a complete quality audit. Doubao performs web research, screening, focused follow-ups, and verification; Kimi compares the list and reviews the most actionable evidence-backed candidates in each direction.

For a 500-company manual list, the automatic budget is capped at 606 Doubao searches: 500 company searches, one exhibition brief plus at most five product-cluster searches, and at most 100 verification searches. Verification and finalist capacity are shared fairly between inbound and outbound candidates; unknown-direction records cannot consume that budget.

The system is intentionally observable. Agent inputs, outputs, source text, retrieval errors, filter rules, and runtime events are persisted and available in both the CLI and dashboard. Intermediate artifacts are not discarded or replaced by only a final recommendation.

> **Code navigation:** start with [`CODE_NAVIGATION.md`](CODE_NAVIGATION.md). It
> maps every live-research stage to its input, output, owning function, stored
> record, and browser view. Search the code for `PIPELINE STAGE` or `UI STAGE`
> to jump directly to a workflow boundary.

## Quick start

No third-party packages are required for the offline demo.

```bash
python3 -m exhibition_intel.cli data/sample_exhibitions.csv --mode demo
```

The CLI streams complete agent output payloads by default. Add `--compact` only when you explicitly want event messages without full JSON payloads.

Start the dashboard:

```bash
python3 -m exhibition_intel.web --host 127.0.0.1 --port 8766 --env-file .env
```

Open [http://127.0.0.1:8766](http://127.0.0.1:8766), choose **Load sample**, and run the offline demo. The sample fills the same company-list box with 10 synthetic companies and performs no network calls.

The dashboard is list-only: provide one exhibition and paste one company name per line. It sends only those companies through identity verification, research, opportunity discovery, relative comparison, verification, and final supervision. The CLI retains exhibition-CSV discovery for backward compatibility, but it is not part of the main browser workflow.

After research, the dashboard compares companies relative to the selected inbound or outbound list. It shows evidence signs rather than fixed scores or tiers, puts the likely decision maker, company next move, target market, and Altios opening first, and keeps analyst hypotheses visibly separate from cited company facts. A completed run can be exported as an editable Excel workbook with a compact decision sheet followed by Contacts, Next Steps, Market Demands, Opportunities, Expansion Evidence, Citations, and the raw audit trail.

For live inbound/outbound runs, bulk Doubao triage always keeps thinking disabled. **Adaptive** enables deeper Doubao reasoning only for uncertain foreign-company verification and uses high Kimi reasoning for finalists. Low, high, and max remain explicit run-level overrides without expanding the search budget.

Run the tests:

```bash
python3 -m unittest discover -s tests -v
```

## Architecture

```mermaid
flowchart LR
  LIST["Pasted company list"] --> SUP["Kimi opportunity + quality supervisor"]
  SUP --> BRIEF["Shared market brief"]
  BRIEF --> TRIAGE["Parallel Doubao company research"]
  TRIAGE --> FIRST["Initial relative verification allocation"]
  FIRST --> VERIFY["Independent verification + revenue validation"]
  VERIFY --> FINAL["Kimi finalist review"]
  FINAL --> INSPECT["Supervisor inspects every company"]
  INSPECT -->|specific unresolved opportunity| FOCUS["1–3 focused Doubao searches"]
  FOCUS --> RECONCILE["Specialist rerun + re-inspection"]
  RECONCILE --> INSPECT
  INSPECT --> AUDIT["Complete per-company quality audit"]
  BRIEF & TRIAGE & VERIFY & FINAL & FOCUS & RECONCILE & AUDIT --> DB["Append-only SQLite artifacts + events"]
  DB --> UI["Dashboard + editable Excel"]
```

Across companies, bounded asynchronous workers run Doubao research and
verification in parallel. Within a company, evidence-producing stages remain
ordered so a later reviewer cannot silently outrun its inputs. A failure is
persisted for that company and does not erase successful work on its peers.

The initial relative allocation is deliberately fast and conservative. Kimi's
list-aware supervisor is the autonomous review layer: it can notice one strong
or unusual signal, formulate a company-specific question, perform a small
independent search, call the relevant rerun tool, and re-inspect the result.
It cannot bypass citation validation or directly overwrite normalized facts.

## Project map

```text
exhibition_intel/
  agents/
    exhibition.py     # Agents 0-1
    company.py        # Agent 2
    research.py       # Agents 3A-3C
    analysis.py       # Agents 4-7 and rule policy
  tools/
    base.py           # SearchTool, NewsSearchTool, WebExtractionTool
    providers.py      # Doubao search, legacy adapters, Firecrawl, basic extractor
  models.py           # Typed handoff contracts
  storage.py          # SQLite schema and persistence
  pipeline.py         # Sequential/parallel orchestration
  llm.py              # OpenAI-compatible LLM interface
  demo.py             # Synthetic offline tools and LLM fixture
  cli.py               # Verbose streaming execution
  web.py               # Dashboard API/server
  static/              # Browser interface
data/
  sample_exhibitions.csv
tests/
```

## Live-provider setup: Doubao Search + Kimi

Live mode uses Doubao for every public-web search and Kimi for finalists. This project keeps settings in `.env`; pass it with `--env-file .env` when using the CLI.

Required:

- `DOUBAO_API_KEY`, plus Web Search activated in the Volcano Engine console
- `KIMI_API_KEY`
- `SEARCH_PROVIDER=doubao`

Recommended live-research configuration:

```bash
DOUBAO_API_KEY=your_volcano_engine_key
DOUBAO_BASE_URL=https://ark.cn-beijing.volces.com/api/v3
DOUBAO_MODEL=doubao-seed-2-0-lite-260215
DOUBAO_WEB_SEARCH_ENABLED=true
SEARCH_PROVIDER=doubao
MAX_FOREIGN_VERIFICATIONS=100
MAX_KIMI_FINALISTS=50
MAX_PRODUCT_CLUSTERS=5
COMPANY_CACHE_DAYS=30
MARKET_BRIEF_CACHE_DAYS=90
NEWS_CACHE_DAYS=7
```

Recommended Kimi configuration:

```bash
export LLM_PROVIDER=kimi
export KIMI_API_KEY=your_moonshot_key
export KIMI_BASE_URL=https://api.moonshot.cn/v1
export KIMI_MODEL=kimi-k3
export KIMI_REASONING_EFFORT=low
# Leave empty to use the provider/model output limit without an application cap.
export KIMI_MAX_COMPLETION_TOKENS=
export KIMI_SUPERVISOR_ENABLED=true
export KIMI_SUPERVISOR_MAX_ROUNDS=60
export KIMI_SUPERVISOR_MAX_RERUNS=3
```

K3 always reasons. `adaptive` keeps extraction work fast and reserves high effort for judgment-heavy stages and job supervision. The supervisor inspects each full deliverable, can open a 1–3 search focused research question, and can rerun market/company/verification/revenue/final-review tools. Focused research is saved separately and cannot silently alter the normalized company record: the supervisor must send it through a specialist rerun and re-inspect the company before submitting its audit. Low-level writes and evidence safeguards remain inside application-owned handlers, and unresolved critical issues can only be marked for human review. `KIMI_SUPERVISOR_MAX_RERUNS` is a per-tool/per-target loop guard, not a research-budget target. Use a fixed `low`, `high`, or `max` override only when consistent speed or depth is more important. The Kimi adapter deliberately omits `temperature`, which K3 fixes internally and rejects when set to a different value.

Optional:

- `FIRECRAWL_API_KEY`; without it, the built-in readable-HTML extractor is used
- `DATABASE_PATH`, `MAX_COMPANY_WORKERS`, `HTTP_TIMEOUT_SECONDS`, `MAX_SOURCE_CHARACTERS`
- Set `LLM_PROVIDER=openai` and configure `OPENAI_API_KEY`, `OPENAI_BASE_URL`, and `OPENAI_MODEL` to use the generic provider instead

Then run:

```bash
python3 -m exhibition_intel.cli your_exhibitions.csv --mode live
```

To test the real Kimi API against the deterministic 10-company fixture—without calling live search or extraction providers—run:

```bash
python3 -m exhibition_intel.cli data/sample_exhibitions.csv \
  --mode mock-live \
  --env-file .env \
  --workers 2
```

`mock-live` uses synthetic source documents but sends every reasoning-agent request to the configured Kimi model. This is the recommended credential, JSON-contract, concurrency, latency, and persistence test before a fully live exhibition run.

Doubao performs grounded exhibition discovery, company research, market research, and capped foreign-company verification through Volcano Engine's Responses API and built-in `web_search`. Kimi receives already verified records and does not browse. Live inbound/outbound runs make no SerpAPI calls.

## Stored artifacts

SQLite contains dedicated tables for:

- `exhibitions` and `companies`
- `source_documents`
- `research_memos`
- `company_profiles`
- `market_analyses`
- `filter_decisions`
- `outreach_strategies`
- `critic_reports`

It also includes:

- `artifacts`: immutable generic handoffs for replay/debugging
- `agent_runs`: exact agent input, output, state, timing, and error
- `events`: ordered live trace consumed by the CLI and dashboard

The filter uses policy rules, not a relevance score. Every `Keep`, `Remove`, or `Review` result includes triggered rules and consequences. The critic is a final gate: a filtered `Remove` cannot become `Proceed`, and a filtered `Review` remains at least `Review`.

## Phase coverage and extension points

- **Phase 1:** complete single-exhibition, 10-company pipeline and example execution
- **Phase 2 foundation:** batch exhibition input, bounded async company workers, isolated company failures
- **Phase 3 foundation:** replaceable search, extraction, news, and OpenAI-compatible LLM providers
- **Phase 4 foundation:** artifact inspector, live trace, filter/critic visibility; approval mutation is intentionally not automated yet

LangGraph and Pydantic are not runtime requirements in this first implementation. The typed dataclasses are the handoff boundary and the explicit orchestrator makes storage timing and failure behavior easy to inspect. If organizational requirements favor those libraries later, the agent contracts and `_execute` boundary are the migration seams; provider and storage code do not need to be rewritten.

## Operational notes

- Official directories often use JavaScript, pagination, or anti-bot controls. Add a purpose-built directory adapter or Firecrawl/Playwright implementation rather than weakening identity or evidence checks.
- The demo is synthetic and must not be used as real company intelligence.
- The system stores explicit evidence and decision rationale. It does not fabricate missing facts; unknowns are retained in the research memo and profile.
