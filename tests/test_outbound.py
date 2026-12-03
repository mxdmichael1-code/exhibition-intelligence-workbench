import asyncio
import tempfile
import unittest
from pathlib import Path

from exhibition_intel.models import (
    AgentContext, ExtractedPage, ExhibitionInput, ProviderUsage, RawExhibitor, SearchResult,
)
from exhibition_intel.llm import KimiLLM
from exhibition_intel.outbound import (
    OutboundResearchPipeline,
    _eligible_revenue_url,
    _fair_relative_selection,
    _is_exact_revenue_claim,
    _relative_decision_key,
    merge_triage,
    triage_from_response,
)
from exhibition_intel.storage import ResearchStore
from exhibition_intel.tools.base import NewsSearchTool, SearchTool, ToolBundle, WebExtractionTool


class FakeSearch(SearchTool, NewsSearchTool):
    def __init__(self):
        self.queries = []

    async def search(self, query, limit=8):
        self.queries.append(query)
        return [SearchResult("Official source", "https://source.test/%s" % len(self.queries), "Evidence")]

    async def search_news(self, query, limit=6):
        return await self.search(query, limit)


class FakeWeb(WebExtractionTool):
    async def extract(self, url):
        return ExtractedPage(url, "Official source", "Verified public evidence")


class FakeDoubao:
    def __init__(self):
        self.operations = []

    async def complete_json(self, operation, instructions, payload, use_search=False, thinking=False):
        self.operations.append((operation, use_search, payload))
        usage = ProviderUsage(
            provider="doubao", operation=operation, search_count=1 if use_search else 0,
            input_tokens=100, output_tokens=50,
        )
        if operation == "market_brief":
            return {
                "china_market_summary": "Growing market",
                "local_competitors": ["LocalCo"],
                "market_gaps": ["Efficiency"],
                "value_chain_opportunities": ["Distribution"],
                "product_clusters": [
                    {"name": "Cluster %s" % number, "description": "Test"}
                    for number in range(1, 6)
                ],
                "evidence_urls": ["https://market.test"],
            }, usage
        if operation == "product_cluster_brief":
            cluster = payload["cluster"]
            return {
                "name": cluster["name"], "description": "China cluster brief",
                "market_gaps": ["Gap"], "evidence_urls": ["https://cluster.test"],
            }, usage
        if operation == "company_verification":
            current = payload["current_triage"]
            return {
                "confirmed_name": current["confirmed_name"],
                "country": current["country"],
                "website": current["website"],
                "evidence_confidence": "high",
                "evidence_urls": current["evidence_urls"] + ["https://verified.test"],
            }, usage
        name = payload["company"]["company_name"]
        chinese = name.startswith("CN-")
        products = [
            {"product_id": "p%s" % number, "name": "Product %s" % number,
             "evidence_urls": ["https://products.test/%s" % number]}
            for number in range(1, 5)
        ]
        return {
            "confirmed_name": name,
            "country": "China" if chinese else "Germany",
            "website": "https://%s.test" % name.lower(),
            "products": products,
            "opportunities": [
                {
                    "product_id": "p%s" % number, "product_name": "Product %s" % number,
                    "market_gap": "Gap", "fit_score": 90 - number,
                    "confidence": "high", "evidence_urls": ["https://fit.test/%s" % number],
                }
                for number in range(1, 4)
            ],
            "revenue": {
                "reported_value": 12_000_000, "reported_currency": "EUR",
                "reported_year": 2025, "confidence": "high", "no_public_revenue": False,
                "evidence_urls": ["https://revenue.test"],
            },
            "china_presence": "absent",
            "china_expansion_signal": "strong",
            "overseas_expansion_signals": ["Export activity"] if chinese else [],
            "outbound_evidence": {
                "foreign_investor_openness": "open",
                "foreign_investors": [{
                    "investor_name": "Global Growth Fund", "country": "United States",
                    "investment_type": "equity", "status": "existing",
                    "evidence_url": "https://%s.test/investors" % name.lower(),
                }],
                "strategy_signals": [{
                    "claim": "Expand international operations", "target_countries": ["Germany", "United Kingdom"],
                    "timeframe": "2026", "evidence_url": "https://%s.test/global-strategy" % name.lower(),
                }],
                "overseas_sales": [{
                    "product": "Product 1", "country": "Germany", "channel": "distributor",
                    "status": "selling", "evidence_url": "https://%s.test/germany-sales" % name.lower(),
                }],
                "foreign_entities": [{
                    "entity_name": "%s Singapore Pte Ltd" % name, "country": "Singapore",
                    "entity_type": "subsidiary", "status": "active",
                    "evidence_url": "https://%s.test/singapore" % name.lower(),
                }],
                "foreign_activities": [{
                    "activity": "Launch a German distributor pilot", "activity_type": "distribution",
                    "country": "Germany", "counterparty_or_entity": "Example Distributor GmbH",
                    "status": "pilot", "timeframe": "2026",
                    "evidence_url": "https://%s.test/german-pilot" % name.lower(),
                }],
                "intervention_needs": [{
                    "need": "Set up a local sales entity", "country": "United Kingdom",
                    "service": "entity registration", "trigger": "Public 2026 UK entry plan",
                    "timeframe": "2026", "evidence_url": "https://%s.test/uk-plan" % name.lower(),
                }],
                "next_steps": [{
                    "action": "Register a local company", "country": "United Kingdom",
                    "entity_name": "", "timeframe": "2026",
                    "evidence_url": "https://%s.test/uk-plan" % name.lower(),
                }],
            } if chinese else {},
            "market_fit_score": 30,
            "evidence_confidence": "high",
            "evidence_urls": ["https://company.test"],
            "evidence_gaps": [],
        }, usage


class FocusedResearchDoubao(FakeDoubao):
    async def complete_json(self, operation, instructions, payload, use_search=False, thinking=False):
        if operation == "supervisor_focused_research":
            return {
                "answer": "The company named Poland as a market under evaluation.",
                "opportunity_signals": ["Poland market evaluation without a local entity"],
                "countries_mentioned": ["Poland"],
                "decision_makers_or_contact_routes": [],
                "next_steps": ["Validate the planned Poland operating model"],
                "limitations": ["No committed entry date was found"],
                "evidence_urls": ["https://company.test/poland-plan"],
                "evidence_gaps": ["Internal owner is not public"],
            }, ProviderUsage(
                provider="doubao",
                operation=operation,
                request_count=1,
                search_count=1,
            )
        return await super().complete_json(operation, instructions, payload, use_search, thinking)


class ClusterFailureDoubao(FakeDoubao):
    def __init__(self):
        super().__init__()
        self.failed_cluster = False

    async def complete_json(self, operation, instructions, payload, use_search=False, thinking=False):
        if operation == "product_cluster_brief" and not self.failed_cluster:
            self.failed_cluster = True
            exc = RuntimeError("temporary SSL EOF after retries")
            setattr(exc, "provider_usage", ProviderUsage(
                provider="doubao", operation=operation, request_count=4,
                search_count=4, retries=3, success=False, error=str(exc),
            ))
            raise exc
        return await super().complete_json(operation, instructions, payload, use_search, thinking)


class FakeKimi:
    def __init__(self):
        self.calls = []

    async def complete_json(self, task, instructions, payload):
        self.calls.append(payload["company"]["confirmed_name"])
        opportunities = payload["company"]["opportunities"]
        for opportunity in opportunities:
            opportunity["outreach_angle"] = "Discuss China market entry"
        return {
            "opportunities": opportunities,
            "evidence_gaps": [],
            "__provider_usage__": {"prompt_tokens": 100, "completion_tokens": 50},
        }


class FakeSupervisorKimi(KimiLLM):
    def __init__(self):
        super().__init__("test-key", reasoning_effort="low")
        self.supervised = False

    async def complete_json(self, task, instructions, payload):
        return {"opportunities": payload["company"]["opportunities"], "evidence_gaps": []}

    async def run_tool_loop(self, task, instructions, payload, tools, max_rounds=20):
        self.supervised = True
        by_name = {tool.name: tool for tool in tools}
        await by_name["inspect_job"].handler({})
        run_result = await by_name["run_exhibition_pipeline"].handler({"exhibition_index": 0})
        inspect_result = await by_name["inspect_exhibition_results"].handler(
            {"exhibition_index": 0}
        )
        return {
            "status": "complete",
            "completed_indices": [0],
            "job_summary": "One exhibition completed under supervision.",
            "systemic_concerns": [],
            "human_followups": [],
            "__provider_usage__": {"prompt_tokens": 30, "completion_tokens": 10},
            "__tool_trace__": [
                {"round": 1, "name": "inspect_job", "result": {"ok": True}},
                {"round": 2, "name": "run_exhibition_pipeline", "result": run_result},
                {"round": 3, "name": "inspect_exhibition_results", "result": inspect_result},
            ],
        }


class QualityGateSupervisorKimi(FakeSupervisorKimi):
    """Exercise the company-level inspection, rerun, and final-audit contract."""

    async def complete_json(self, task, instructions, payload):
        company = payload["company"]
        return {
            "opportunities": company["opportunities"],
            "evidence_gaps": company.get("evidence_gaps", []),
            "qualification_judgment": {
                "recommended_disposition": "engage",
                "reasoning": "The cited expansion plan creates a specific serviceable opening.",
                "positive_signals": ["A named-country expansion action is cited."],
                "limiting_signals": ["No verified named decision maker was retained."],
                "unresolved_questions": ["Confirm the internal owner and timing."],
                "confidence": "medium",
            },
            "__provider_usage__": {"prompt_tokens": 20, "completion_tokens": 10},
        }

    async def run_tool_loop(self, task, instructions, payload, tools, max_rounds=20):
        self.supervised = True
        by_name = {tool.name: tool for tool in tools}
        await by_name["inspect_job"].handler({})
        run_result = await by_name["run_exhibition_pipeline"].handler(
            {"exhibition_index": 0}
        )
        summary = await by_name["inspect_exhibition_results"].handler(
            {"exhibition_index": 0}
        )
        company_id = summary["companies"][0]["company_id"]
        await by_name["inspect_company_deliverable"].handler({"company_id": company_id})
        await by_name["rerun_finalist_review"].handler({
            "company_id": company_id,
            "reason": "Add a balanced company-specific qualification judgment.",
            "focus_areas": ["qualification_reasoning"],
        })
        inspected = await by_name["inspect_company_deliverable"].handler(
            {"company_id": company_id}
        )
        disposition = (
            "qualified"
            if inspected["quality"]["critical_issue_count"] == 0
            else "human_review_required"
        )
        audit = await by_name["submit_quality_audit"].handler({
            "companies": [{
                "company_id": company_id,
                "disposition": disposition,
                "reasoning": "Full record was re-inspected after the targeted rerun.",
                "remaining_issues": [],
            }]
        })
        return {
            "status": "complete",
            "completed_indices": [0],
            "audit": audit,
            "__provider_usage__": {"prompt_tokens": 30, "completion_tokens": 10},
            "__tool_trace__": [{"round": 1, "name": "inspect_job", "result": run_result}],
        }


class OpportunityDiscoverySupervisorKimi(QualityGateSupervisorKimi):
    """Exercise autonomous focused research and downstream reconciliation."""

    def __init__(self):
        super().__init__()
        self.focused_research_reached_finalist = False

    async def complete_json(self, task, instructions, payload):
        if task in {"outbound_finalist", "inbound_finalist"}:
            self.focused_research_reached_finalist = bool(
                payload.get("supervisor_focused_research")
            )
        return await super().complete_json(task, instructions, payload)

    async def run_tool_loop(self, task, instructions, payload, tools, max_rounds=20):
        self.supervised = True
        by_name = {tool.name: tool for tool in tools}
        await by_name["inspect_job"].handler({})
        await by_name["run_exhibition_pipeline"].handler({"exhibition_index": 0})
        summary = await by_name["inspect_exhibition_results"].handler(
            {"exhibition_index": 0}
        )
        company_id = summary["companies"][0]["company_id"]
        await by_name["inspect_company_deliverable"].handler({"company_id": company_id})
        focused = await by_name["research_company_question"].handler({
            "company_id": company_id,
            "purpose": "opportunity_discovery",
            "question": "Is Poland a new market-entry opportunity beyond the existing footprint?",
            "target_countries": ["Poland"],
            "search_budget": 1,
            "reason": "A Poland-specific next step could change the booth-conversation recommendation.",
        })
        await by_name["rerun_finalist_review"].handler({
            "company_id": company_id,
            "reason": "Reconcile the cited Poland opportunity into the final judgment.",
            "focus_areas": ["Poland", "next_step", "Altios_opening"],
        })
        inspected = await by_name["inspect_company_deliverable"].handler(
            {"company_id": company_id}
        )
        disposition = (
            "qualified"
            if inspected["quality"]["critical_issue_count"] == 0
            else "human_review_required"
        )
        audit = await by_name["submit_quality_audit"].handler({
            "companies": [{
                "company_id": company_id,
                "disposition": disposition,
                "reasoning": "Focused Poland research was reconciled and the result was re-inspected.",
                "remaining_issues": [],
            }]
        })
        return {
            "status": "complete",
            "focused": focused,
            "audit": audit,
            "__provider_usage__": {"prompt_tokens": 30, "completion_tokens": 10},
            "__tool_trace__": [
                {"round": 1, "name": "research_company_question", "result": focused}
            ],
        }


class OutboundBudgetTest(unittest.TestCase):
    def test_kimi_supervisor_sequences_the_job_through_tools(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ResearchStore(str(Path(directory) / "supervisor.db"))
            kimi = FakeSupervisorKimi()
            pipeline = OutboundResearchPipeline(
                store,
                ToolBundle(FakeSearch(), FakeSearch(), FakeWeb()),
                FakeDoubao(),
                kimi,
                max_workers=1,
                max_foreign_verifications=0,
                max_kimi_finalists=0,
                max_product_clusters=1,
                supervisor_enabled=True,
            )
            job_id = asyncio.run(
                pipeline.run(
                    [ExhibitionInput("Supervisor Expo", 2026, "Industrial")],
                    manual_company_names=["CN-001"],
                )
            )
            job = store.get_job(job_id)
            usage = store.get_usage_summary(job_id)

        self.assertTrue(kimi.supervised)
        self.assertEqual(job["status"], "completed")
        self.assertEqual(job["completed_company_count"], 1)
        self.assertEqual(usage["providers"]["kimi"]["requests"], 4)

    def test_registry_sources_are_candidates_for_claim_level_validation(self):
        self.assertTrue(_eligible_revenue_url("https://www.qcc.com/firm/example.html"))
        self.assertTrue(_eligible_revenue_url("https://www.tianyancha.com/company/example"))

    def test_supervisor_can_rerun_and_persist_company_quality_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ResearchStore(str(Path(directory) / "quality-supervisor.db"))
            pipeline = OutboundResearchPipeline(
                store,
                ToolBundle(FakeSearch(), FakeSearch(), FakeWeb()),
                FakeDoubao(),
                QualityGateSupervisorKimi(),
                max_workers=1,
                max_foreign_verifications=0,
                max_kimi_finalists=0,
                max_product_clusters=1,
                supervisor_enabled=True,
            )
            job_id = asyncio.run(
                pipeline.run(
                    [ExhibitionInput("Quality Expo", 2026, "Industrial")],
                    manual_company_names=["CN-001"],
                )
            )
            company = store.list_companies(job_id)[0]
            detail = store.get_company_detail(company["id"])

        stages = [row["stage"] for row in detail["artifacts"]]
        self.assertIn("quality_rerun_finalist_review_provider_output", stages)
        self.assertIn("kimi_company_supervisor_quality_audit", stages)
        self.assertEqual(
            detail["triage_json"]["classification_basis"]["supervisor_quality"]["audited_by"],
            "kimi_supervisor",
        )
        self.assertFalse(_eligible_revenue_url("https://example.test/cjoblist/123"))

    def test_supervisor_can_discover_and_reconcile_a_focused_opportunity(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ResearchStore(str(Path(directory) / "opportunity-supervisor.db"))
            kimi = OpportunityDiscoverySupervisorKimi()
            pipeline = OutboundResearchPipeline(
                store,
                ToolBundle(FakeSearch(), FakeSearch(), FakeWeb()),
                FocusedResearchDoubao(),
                kimi,
                max_workers=1,
                max_foreign_verifications=0,
                max_kimi_finalists=0,
                max_product_clusters=1,
                supervisor_enabled=True,
            )
            job_id = asyncio.run(
                pipeline.run(
                    [ExhibitionInput("Opportunity Expo", 2026, "Industrial")],
                    manual_company_names=["CN-001"],
                )
            )
            company = store.list_companies(job_id)[0]
            detail = store.get_company_detail(company["id"])
            event_types = [
                row["event_type"] for row in store.get_events(job_id, 0)
            ]
            workflow_stages = [
                row["payload_json"]["stage"]
                for row in store.get_events(job_id, 0)
                if row["event_type"] == "workflow_handoff"
            ]

        stages = [row["stage"] for row in detail["artifacts"]]
        self.assertIn("supervisor_focused_research", stages)
        self.assertIn("supervisor_focused_research_started", event_types)
        self.assertIn("supervisor_focused_research_completed", event_types)
        self.assertIn("initial_research_ready", workflow_stages)
        self.assertIn("pipeline_deliverables_ready", workflow_stages)
        self.assertTrue(kimi.focused_research_reached_finalist)
        focused = next(
            row["payload_json"] for row in detail["artifacts"]
            if row["stage"] == "supervisor_focused_research"
        )
        self.assertEqual(focused["results"][0]["countries_mentioned"], ["Poland"])

    def test_qualitative_judgment_is_preserved_as_advisory(self):
        triage = triage_from_response("Judgment Co", {
            "confirmed_name": "Judgment Co", "country": "China",
            "website": "https://judgment.test", "revenue": {"no_public_revenue": True},
            "overseas_expansion_signals": ["Preparing overseas market entry"],
            "qualification_judgment": {
                "recommended_disposition": "research_more",
                "reasoning": "A target country is not yet confirmed.",
                "positive_signals": ["Management stated overseas intent"],
                "limiting_signals": ["No named destination"],
                "unresolved_questions": ["Which market is next?"],
                "confidence": "medium",
            },
            "evidence_urls": ["https://judgment.test/strategy"],
        })

        self.assertEqual(
            triage.qualification_judgment["recommended_disposition"], "research_more"
        )
        self.assertTrue(triage.qualification_judgment["advisory_only"])
        self.assertTrue(triage.classification_basis["legacy_score_only"])
        self.assertEqual(
            triage.classification_basis["future_agent_hook"]["status"], "not_implemented"
        )

    def test_explained_contact_priority_is_retained(self):
        triage = triage_from_response("Contact Judgment Co", {
            "confirmed_name": "Contact Judgment Co", "country": "China",
            "website": "https://contact-judgment.test",
            "revenue": {"no_public_revenue": True},
            "key_contacts": [{
                "name": "Regional Operations Lead", "title": "Operations Director",
                "priority": "primary",
                "why_relevant": "Owns the cited France entity-establishment project.",
                "evidence_url": "https://contact-judgment.test/france-project",
            }],
            "evidence_urls": ["https://contact-judgment.test/france-project"],
        })

        self.assertEqual(triage.key_contacts[0]["priority"], "primary")
        self.assertEqual(
            triage.key_contacts[0]["priority_basis"], "explained_model_judgment"
        )

    def test_decision_makers_are_prioritized_and_unsourced_contact_data_is_removed(self):
        finder_triage = triage_from_response("CN-Contact", {
            "confirmed_name": "CN-Contact",
            "country": "China",
            "website": "https://contact.test",
            "revenue": {"no_public_revenue": True},
            "key_contacts": [
                {
                    "name": "Sales Coordinator", "title": "Sales Coordinator",
                    "priority": "primary", "public_email": "guessed@contact.test",
                    "verification_status": "verified", "confidence": "high",
                },
                {
                    "name": "Li Wei", "title": "Head of International Business",
                    "decision_area": "Overseas expansion", "priority": "supporting",
                    "evidence_url": "https://contact.test/leadership",
                    "verification_status": "corroborated", "confidence": "high",
                },
            ],
            "overseas_demand_analysis": [{
                "need": "European distributor validation", "basis": "industry_inference",
                "target_countries": ["Germany"], "altios_service": "partner search",
                "recommended_next_step": "Validate channel requirements",
                "evidence_urls": ["https://industry.test/europe"],
            }],
            "recommended_next_steps": [{
                "action": "Contact the international business lead", "owner_role": "Head of International Business",
                "country": "Germany", "altios_role": "partner search",
                "evidence_urls": ["https://contact.test/leadership"],
            }],
        })

        finder_li = next(
            contact for contact in finder_triage.key_contacts if contact["name"] == "Li Wei"
        )
        self.assertEqual(finder_li["verification_status"], "candidate")
        unsourced = next(
            contact for contact in finder_triage.key_contacts
            if contact["name"] == "Sales Coordinator"
        )
        self.assertEqual(unsourced["verification_status"], "unverified")
        self.assertEqual(unsourced["public_email"], "")
        triage = merge_triage(finder_triage, {
            "key_contacts": [{
                "name": "Li Wei", "title": "Head of International Business",
                "decision_area": "Overseas expansion", "priority": "supporting",
                "evidence_url": "https://contact.test/leadership",
                "verification_status": "corroborated", "confidence": "high",
            }],
        })
        self.assertEqual(triage.key_contacts[0]["name"], "Li Wei")
        self.assertEqual(triage.key_contacts[0]["priority"], "primary")
        self.assertEqual(triage.key_contacts[0]["verification_status"], "corroborated")
        self.assertEqual(triage.overseas_demand_analysis[0]["basis"], "industry_inference")
        self.assertEqual(triage.recommended_next_steps[0]["altios_role"], "partner search")

    def test_verifier_can_clear_all_finder_contacts_demands_and_suggested_steps(self):
        finder_triage = triage_from_response("CN-Stale", {
            "confirmed_name": "CN-Stale", "country": "China",
            "website": "https://stale.test", "revenue": {"no_public_revenue": True},
            "key_contacts": [{
                "name": "Former Executive", "title": "CEO",
                "evidence_url": "https://stale.test/old-team",
                "verification_status": "candidate",
            }],
            "overseas_demand_analysis": [{
                "need": "Old inferred demand", "basis": "industry_inference",
                "evidence_urls": ["https://industry.test/old"],
            }],
            "recommended_next_steps": [{
                "action": "Call the former executive", "basis": "analyst_recommendation",
            }],
            "evidence_urls": ["https://stale.test/about"],
        })

        verified = merge_triage(finder_triage, {
            "key_contacts": [],
            "overseas_demand_analysis": [],
            "recommended_next_steps": [],
        })

        self.assertEqual(verified.key_contacts, [])
        self.assertEqual(verified.overseas_demand_analysis, [])
        self.assertEqual(verified.recommended_next_steps, [])

    def test_contact_and_industry_sources_do_not_inflate_core_company_confidence(self):
        triage = triage_from_response("No Company Evidence", {
            "confirmed_name": "No Company Evidence", "country": "China",
            "website": "https://no-company-evidence.test",
            "revenue": {"no_public_revenue": True},
            "key_contacts": [{
                "name": "A Person", "title": "CEO",
                "evidence_url": "https://no-company-evidence.test/leadership",
                "verification_status": "verified",
            }],
            "overseas_demand_analysis": [{
                "need": "Partner search", "basis": "industry_inference",
                "altios_service": "partner search",
                "evidence_urls": [
                    "https://industry-one.test/report",
                    "https://industry-two.test/report",
                    "https://industry-three.test/report",
                ],
            }],
            "evidence_urls": [],
        })

        self.assertEqual(triage.evidence_confidence, "low")
        self.assertEqual(triage.evidence_urls, [])
        self.assertEqual(triage.key_contacts[0]["verification_status"], "candidate")
        self.assertIn("No URL-backed company evidence", triage.evidence_gaps[-1])

    def test_verified_official_channel_is_not_counted_as_named_decision_maker(self):
        finder = triage_from_response("Channel Only", {
            "confirmed_name": "Channel Only", "country": "China",
            "website": "https://channel-only.test", "revenue": {"no_public_revenue": True},
            "evidence_urls": ["https://channel-only.test/about"],
        })
        verified = merge_triage(finder, {
            "key_contacts": [{
                "name": "", "title": "", "department": "Corporate contact",
                "contact_page": "https://channel-only.test/contact",
                "verification_status": "verified",
            }],
        })

        self.assertEqual(verified.key_contacts[0]["verification_status"], "verified")
        self.assertTrue(any("named decision-maker" in gap for gap in verified.evidence_gaps))
        self.assertEqual(_relative_decision_key(verified)[4], 0)

    def test_expansion_suitability_gates_contact_readiness_in_relative_order(self):
        contact_only = triage_from_response("Contact Only", {
            "confirmed_name": "Contact Only", "country": "China",
            "website": "https://contact-only.test", "revenue": {"no_public_revenue": True},
            "key_contacts": [{
                "name": "Chief Executive", "title": "CEO",
                "evidence_url": "https://contact-only.test/team",
                "verification_status": "candidate",
            }],
            "evidence_urls": ["https://contact-only.test/team"],
        })
        expansion_clue = triage_from_response("Expansion Clue", {
            "confirmed_name": "Expansion Clue", "country": "China",
            "website": "https://expansion-clue.test", "revenue": {"no_public_revenue": True},
            "overseas_expansion_signals": ["Company plans overseas expansion"],
            "evidence_urls": ["https://expansion-clue.test/news"],
        })

        self.assertGreater(
            _relative_decision_key(expansion_clue),
            _relative_decision_key(contact_only),
        )

    def test_relative_selection_excludes_unknown_direction(self):
        outbound = triage_from_response("Outbound", {
            "country": "China", "revenue": {"no_public_revenue": True},
            "overseas_expansion_signals": ["Planning overseas expansion"],
            "evidence_urls": ["https://outbound.test/news"],
        })
        inbound = triage_from_response("Inbound", {
            "country": "Germany", "revenue": {"no_public_revenue": True},
            "china_expansion_signal": "strong",
            "evidence_urls": ["https://inbound.test/news"],
        })
        unknown = triage_from_response("Unknown", {
            "country": "Unknown", "revenue": {"no_public_revenue": True},
            "evidence_urls": ["https://unknown.test/about"],
        })
        rows = [
            (AgentContext("job", "expo", "out"), RawExhibitor("Outbound"), outbound),
            (AgentContext("job", "expo", "in"), RawExhibitor("Inbound"), inbound),
            (AgentContext("job", "expo", "unknown"), RawExhibitor("Unknown"), unknown),
        ]

        selected = _fair_relative_selection(rows, 3)

        self.assertEqual({item[0].company_id for item in selected}, {"out", "in"})

    def test_product_cluster_failure_does_not_abort_company_research(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ResearchStore(str(Path(directory) / "outbound.db"))
            doubao = ClusterFailureDoubao()
            pipeline = OutboundResearchPipeline(
                store, ToolBundle(FakeSearch(), FakeSearch(), FakeWeb()), doubao, FakeKimi(),
                max_workers=1, max_foreign_verifications=1,
                max_kimi_finalists=0, max_product_clusters=2,
            )
            job_id = asyncio.run(
                pipeline.run(
                    [ExhibitionInput("Test Expo", 2026, "Industrial")],
                    manual_company_names=["CN-001"],
                )
            )
            job = store.get_job(job_id)
            events = store.get_events(job_id)

        self.assertEqual(job["status"], "completed")
        self.assertTrue(any(event["event_type"] == "product_cluster_brief_failed" for event in events))

    def test_500_company_run_enforces_search_and_model_gates(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ResearchStore(str(Path(directory) / "outbound.db"))
            search = FakeSearch()
            doubao = FakeDoubao()
            kimi = FakeKimi()
            pipeline = OutboundResearchPipeline(
                store, ToolBundle(search, search, FakeWeb()), doubao, kimi,
                max_workers=20, max_foreign_verifications=100,
                max_kimi_finalists=50, max_product_clusters=5,
            )
            companies = ["EU-%03d" % number for number in range(400)] + [
                "CN-%03d" % number for number in range(100)
            ]
            job_id = asyncio.run(
                pipeline.run(
                    [ExhibitionInput("Test Expo", 2026, "Industrial")],
                    manual_company_names=companies,
                )
            )

            job = store.get_job(job_id)
            self.assertEqual(job["completed_company_count"], 500)
            self.assertEqual(job["failed_company_count"], 0)
            summary = store.get_usage_summary(job_id)
            self.assertEqual(summary["providers"]["doubao"]["searches"], 606)
            self.assertNotIn("serpapi", summary["providers"])
            self.assertEqual(summary["searches"], 606)
            self.assertEqual(search.queries, [])
            verifications = [call for call in doubao.operations if call[0] == "company_verification"]
            self.assertEqual(len(verifications), 100)
            self.assertTrue(all(call[1] for call in verifications))
            self.assertEqual(len(kimi.calls), 50)
            self.assertEqual(sum(name.startswith("CN-") for name in kimi.calls), 25)
            self.assertEqual(sum(name.startswith("EU-") for name in kimi.calls), 25)

            rows = store.list_companies(job_id)
            chinese = [row for row in rows if row["triage_json"]["track"] == "china_to_overseas"]
            foreign = [row for row in rows if row["triage_json"]["track"] == "foreign_to_china"]
            self.assertEqual(len(chinese), 100)
            self.assertEqual(len(foreign), 400)
            self.assertTrue(all(row["triage_json"]["tier"] in ("A", "B") for row in chinese))
            sample = foreign[0]["triage_json"]
            self.assertEqual(len(sample["products"]), 4)
            self.assertLessEqual(len(sample["opportunities"]), 3)

    def test_tier_and_confidence_have_deterministic_basis(self):
        response = {
            "confirmed_name": "Evidence Co",
            "country": "Germany",
            "website": "https://evidence.example",
            "products": [
                {"product_id": "p1", "name": "Product", "evidence_urls": ["https://evidence.example/product"]}
            ],
            "opportunities": [
                {
                    "product_id": "p1", "product_name": "Product", "market_gap": "Gap",
                    "differentiators": ["Difference"], "value_chain_fit": ["Fit"],
                    "evidence_urls": ["https://evidence.example/product", "https://trade.example/report"],
                    "evidence_gaps": [],
                }
            ],
            "revenue": {
                "reported_value": 12_000_000, "reported_currency": "EUR",
                "reported_year": 2025, "no_public_revenue": False,
                "verification_status": "verified",
                "evidence_urls": ["https://evidence.example/annual", "https://registry.example/filing"],
            },
            "china_presence": "absent",
            "china_expansion_signal": "strong",
            "evidence_urls": ["https://evidence.example/about", "https://news.example/story"],
            "evidence_gaps": [],
        }
        triage = triage_from_response("Evidence Co", response)
        self.assertEqual(triage.evidence_confidence, "high")
        self.assertEqual(triage.revenue.confidence, "high")
        self.assertEqual(triage.opportunities[0].confidence, "high")
        self.assertEqual(triage.tier.value, "A")
        self.assertGreaterEqual(triage.confidence_basis["source_count"], 4)
        self.assertTrue(triage.confidence_basis["official_source_present"])
        self.assertEqual(
            triage.classification_basis["components"]["market_fit"], 10
        )

    def test_chinese_company_uses_separate_outbound_algorithm(self):
        response = {
            "confirmed_name": "Outbound Co",
            "country": "China",
            "website": "https://outbound.example",
            "products": [],
            "opportunities": [],
            "revenue": {"no_public_revenue": True},
            "outbound_evidence": {
                "foreign_investor_openness": "open",
                "foreign_investors": [{
                    "investor_name": "Euro Ventures", "country": "France",
                    "investment_type": "equity", "status": "existing",
                    "evidence_url": "https://outbound.example/investors",
                }],
                "strategy_signals": [{
                    "claim": "Build a European operating platform",
                    "target_countries": ["Germany", "France"], "timeframe": "2026",
                    "evidence_url": "https://outbound.example/strategy",
                }],
                "overseas_sales": [{
                    "product": "Industrial platform", "country": "Germany", "channel": "direct",
                    "status": "selling", "evidence_url": "https://outbound.example/germany",
                }],
                "foreign_entities": [{
                    "entity_name": "Outbound Europe GmbH", "country": "Germany",
                    "entity_type": "subsidiary", "status": "active",
                    "evidence_url": "https://outbound.example/europe-gmbh",
                }],
                "foreign_activities": [{
                    "activity": "Operate a distributor-led market pilot",
                    "activity_type": "distribution", "country": "Germany",
                    "counterparty_or_entity": "Europe Distribution GmbH", "status": "pilot",
                    "timeframe": "2026", "evidence_url": "https://outbound.example/pilot",
                }],
                "intervention_needs": [{
                    "need": "Establish the planned French sales company", "country": "France",
                    "service": "entity registration", "trigger": "Announced France expansion",
                    "timeframe": "2026", "evidence_url": "https://outbound.example/france-plan",
                }],
                "next_steps": [{
                    "action": "Register a sales company", "country": "France",
                    "entity_name": "Outbound France SAS", "timeframe": "2026",
                    "evidence_url": "https://outbound.example/france-plan",
                }],
            },
            "evidence_urls": ["https://outbound.example/about"],
            "evidence_gaps": [],
        }
        triage = triage_from_response("Outbound Co", response)
        self.assertEqual(triage.track.value, "china_to_overseas")
        self.assertEqual(triage.classification_basis["algorithm"], "outbound_expansion_readiness")
        self.assertEqual(triage.tier.value, "A")
        self.assertEqual(triage.score_components["expansion_intent"], 20)
        self.assertEqual(triage.score_components["existing_overseas_execution"], 10)
        self.assertEqual(triage.score_components["specific_next_step"], 20)
        self.assertEqual(triage.score_components["explicit_foreign_activity"], 5)
        self.assertEqual(triage.score_components["altios_intervention_fit"], 20)
        self.assertEqual(triage.score_components["target_market_whitespace"], 15)
        self.assertNotIn("revenue_capacity", triage.score_components)
        self.assertEqual(triage.outbound_evidence["foreign_entities"][0]["country"], "Germany")
        self.assertEqual(triage.outbound_evidence["foreign_activities"][0]["activity_type"], "distribution")

    def test_planning_stage_company_outranks_stable_foreign_office(self):
        planning = triage_from_response(
            "Planning Co",
            {
                "confirmed_name": "Planning Co", "country": "China",
                "website": "https://planning.example", "products": [], "opportunities": [],
                "revenue": {"no_public_revenue": True},
                "outbound_evidence": {
                    "foreign_investor_openness": "unclear", "foreign_investors": [],
                    "strategy_signals": [{
                        "claim": "Prepare entry into Germany and France",
                        "target_countries": ["Germany", "France"], "timeframe": "2026",
                        "evidence_url": "https://planning.example/strategy",
                    }],
                    "overseas_sales": [], "foreign_entities": [], "foreign_activities": [], "intervention_needs": [],
                    "next_steps": [],
                },
                "evidence_urls": ["https://planning.example/strategy"], "evidence_gaps": [],
            },
        )
        stable = triage_from_response(
            "Stable Office Co",
            {
                "confirmed_name": "Stable Office Co", "country": "China",
                "website": "https://stable.example", "products": [], "opportunities": [],
                "revenue": {"no_public_revenue": True},
                "outbound_evidence": {
                    "foreign_investor_openness": "unclear", "foreign_investors": [],
                    "strategy_signals": [], "overseas_sales": [],
                    "foreign_entities": [{
                        "entity_name": "Stable Europe GmbH", "country": "Germany",
                        "entity_type": "office", "status": "active", "maturity": "stable",
                        "established_year": "2018", "evidence_url": "https://stable.example/office",
                    }],
                    "foreign_activities": [], "intervention_needs": [], "next_steps": [],
                },
                "evidence_urls": ["https://stable.example/office"], "evidence_gaps": [],
            },
        )
        self.assertGreater(planning.score, stable.score)
        self.assertEqual(planning.score_components["altios_intervention_fit"], 16)
        self.assertEqual(planning.score_components["target_market_whitespace"], 15)
        self.assertEqual(stable.score_components["altios_intervention_fit"], 0)
        self.assertEqual(stable.tier.value, "C")
        self.assertIn("Human-review safeguard", stable.classification_basis["override"])
        self.assertEqual(stable.classification_basis["preliminary_audit"]["status"], "monitor")

    def test_existing_country_a_does_not_cancel_new_target_country_b(self):
        triage = triage_from_response(
            "A to B Expansion Co",
            {
                "confirmed_name": "A to B Expansion Co", "country": "China",
                "website": "https://a-to-b.example", "products": [], "opportunities": [],
                "revenue": {"no_public_revenue": True},
                "outbound_evidence": {
                    "foreign_investor_openness": "unclear", "foreign_investors": [],
                    "strategy_signals": [{
                        "claim": "Enter the French market after establishing Germany",
                        "target_countries": ["France"], "timeframe": "2026",
                        "evidence_url": "https://a-to-b.example/france-strategy",
                    }],
                    "overseas_sales": [{
                        "product": "Industrial platform", "country": "Germany", "channel": "direct",
                        "status": "selling", "evidence_url": "https://a-to-b.example/germany-sales",
                    }],
                    "foreign_entities": [{
                        "entity_name": "A to B Germany GmbH", "country": "Germany",
                        "entity_type": "subsidiary", "status": "active", "maturity": "stable",
                        "established_year": "2019", "evidence_url": "https://a-to-b.example/germany-office",
                    }],
                    "foreign_activities": [],
                    "intervention_needs": [{
                        "need": "Find and validate a French distribution partner", "country": "France",
                        "service": "partner search", "trigger": "Announced France entry",
                        "timeframe": "2026", "evidence_url": "https://a-to-b.example/france-strategy",
                    }],
                    "next_steps": [{
                        "action": "Appoint a local distribution partner", "country": "France",
                        "entity_name": "", "timeframe": "2026",
                        "evidence_url": "https://a-to-b.example/france-next-step",
                    }],
                },
                "evidence_urls": ["https://a-to-b.example/about"], "evidence_gaps": [],
            },
        )
        self.assertEqual(triage.outbound_evidence["established_countries"], ["Germany"])
        self.assertEqual(triage.outbound_evidence["new_target_countries"], ["France"])
        self.assertEqual(triage.score_components["target_market_whitespace"], 15)
        self.assertEqual(triage.score_components["altios_intervention_fit"], 20)
        self.assertEqual(triage.tier.value, "A")
        self.assertNotIn("override", triage.classification_basis)

    def test_vague_outbound_intent_remains_research_only(self):
        triage = triage_from_response(
            "Vague Outbound Co",
            {
                "confirmed_name": "Vague Outbound Co",
                "country": "China",
                "website": "https://vague.example",
                "products": [],
                "opportunities": [],
                "revenue": {"no_public_revenue": True},
                "outbound_evidence": {
                    "foreign_investor_openness": "unclear",
                    "strategy_signals": [{
                        "claim": "The company wants to globalize",
                        "target_countries": [], "timeframe": "",
                        "evidence_url": "https://vague.example/interview",
                    }],
                    "foreign_investors": [], "overseas_sales": [],
                    "foreign_entities": [], "next_steps": [],
                },
                "evidence_urls": ["https://vague.example/interview"],
                "evidence_gaps": [],
            },
        )
        self.assertEqual(triage.tier.value, "C")
        self.assertIn("Human-review safeguard", triage.classification_basis["override"])
        self.assertEqual(
            triage.classification_basis["preliminary_audit"]["status"], "human_review"
        )

    def test_narrative_outbound_signal_is_visible_for_human_review(self):
        triage = triage_from_response(
            "Preliminary Planning Co",
            {
                "confirmed_name": "Preliminary Planning Co",
                "country": "China",
                "website": "https://preliminary.example",
                "products": [],
                "opportunities": [],
                "revenue": {"no_public_revenue": True},
                "overseas_expansion_signals": [
                    "公司计划在德国设立销售办公室，并进一步拓展欧洲市场"
                ],
                "outbound_evidence": {
                    "foreign_investor_openness": "unclear",
                    "foreign_investors": [], "strategy_signals": [], "overseas_sales": [],
                    "foreign_entities": [], "foreign_activities": [],
                    "intervention_needs": [], "next_steps": [],
                },
                "evidence_urls": ["https://preliminary.example/global-plan"],
                "evidence_gaps": [],
            },
        )
        audit = triage.classification_basis["preliminary_audit"]
        self.assertEqual(audit["status"], "human_review")
        self.assertEqual(audit["unmapped_signal_count"], 1)
        self.assertGreater(triage.score_components["expansion_intent"], 0)
        self.assertGreater(triage.score_components["specific_next_step"], 0)
        self.assertTrue(any("not mapped" in flag for flag in audit["flags"]))

    def test_generic_overseas_claim_requests_country_resolution(self):
        triage = triage_from_response(
            "Country Resolution Co",
            {
                "confirmed_name": "Country Resolution Co",
                "country": "China",
                "website": "https://country-resolution.example",
                "products": [], "opportunities": [],
                "revenue": {"no_public_revenue": True},
                "overseas_expansion_signals": ["公司正在拓展海外市场"],
                "outbound_evidence": {
                    "foreign_investor_openness": "unclear",
                    "foreign_investors": [], "strategy_signals": [], "overseas_sales": [],
                    "foreign_entities": [], "foreign_activities": [],
                    "intervention_needs": [], "next_steps": [],
                },
                "evidence_urls": ["https://country-resolution.example/news"],
                "evidence_gaps": [],
            },
        )
        audit = triage.classification_basis["preliminary_audit"]
        self.assertEqual(audit["status"], "human_review")
        self.assertTrue(any("Which country" in question for question in audit["human_questions"]))

    def test_revenue_units_are_normalized_into_base_currency(self):
        triage = triage_from_response(
            "北京华博创科科技股份有限公司",
            {
                "confirmed_name": "北京华博创科科技股份有限公司",
                "country": "China",
                "products": [],
                "opportunities": [],
                "revenue": {
                    "reported_value": 2458.94,
                    "reported_currency": "CNY",
                    "reported_unit": "ten_thousand",
                    "reported_year": 2025,
                    "reported_period": "annual",
                    "no_public_revenue": False,
                    "evidence_urls": ["https://finance.example/annual"],
                },
                "evidence_urls": [],
                "evidence_gaps": [],
            },
        )
        self.assertEqual(triage.revenue.reported_value, 24_589_400)
        self.assertEqual(triage.revenue.reported_currency, "CNY")
        self.assertEqual(triage.revenue.source_value, 2458.94)
        self.assertEqual(triage.revenue.source_unit, "ten_thousand")
        self.assertEqual(triage.revenue.reported_period, "annual")
        self.assertEqual(triage.revenue.confidence, "low")

    def test_legacy_combined_currency_unit_is_normalized(self):
        triage = triage_from_response(
            "Revenue Co",
            {
                "confirmed_name": "Revenue Co",
                "country": "China",
                "products": [],
                "opportunities": [],
                "revenue": {
                    "reported_value": 2.62,
                    "reported_currency": "亿元人民币",
                    "reported_year": 2025,
                    "no_public_revenue": False,
                    "evidence_urls": ["https://finance.example/report"],
                },
                "evidence_urls": [],
                "evidence_gaps": [],
            },
        )
        self.assertEqual(triage.revenue.reported_value, 262_000_000)
        self.assertEqual(triage.revenue.reported_currency, "CNY")

    def test_approximate_source_language_cannot_support_an_exact_value(self):
        self.assertFalse(_is_exact_revenue_claim("2024年营收突破4亿元人民币"))
        self.assertFalse(_is_exact_revenue_claim("Revenue was approximately EUR 40 million"))
        self.assertTrue(_is_exact_revenue_claim("营业收入为2458.94万元"))

    def test_conflicting_revenue_is_removed_and_historical_range_is_explained(self):
        historical_values = [
            {
                "year": year, "value": value, "currency": "USD", "unit": "million",
                "scope": "Parent company consolidated net sales proxy",
                "evidence_url": "https://official.example/annual-report",
            }
            for year, value in (
                (2024, 6107.1), (2023, 5867.9), (2022, 5375.6),
                (2021, 5190.0), (2020, 4900.0),
            )
        ]
        triage = triage_from_response(
            "Brand Co",
            {
                "confirmed_name": "Brand Co",
                "country": "United States",
                "website": "https://brand.example",
                "products": [],
                "opportunities": [],
                "revenue": {
                    "reported_value": 611.3,
                    "reported_currency": "Billion USD",
                    "reported_year": 2023,
                    "no_public_revenue": False,
                    "estimated_range_eur": "500-650 Billion EUR",
                    "historical_values": historical_values,
                    "evidence_urls": ["https://official.example/annual-report"],
                },
                "china_presence": "distributor",
                "china_expansion_signal": "strong",
                "evidence_urls": ["https://brand.example"],
                "evidence_gaps": [
                    "The 611.3 billion revenue value is incorrect and is parent-company revenue."
                ],
            },
        )
        self.assertIsNone(triage.revenue.reported_value)
        self.assertTrue(triage.revenue.no_public_revenue)
        self.assertEqual(triage.revenue.estimated_range_eur, "USD 4.90B–6.11B")
        self.assertIn("2020–2024", triage.revenue.estimation_method)
        self.assertEqual(len(triage.revenue.historical_values), 5)
        self.assertIn("Parent company", triage.revenue.scope)

    def test_verification_ambiguity_note_revokes_stale_revenue(self):
        current = triage_from_response(
            "Brand Co",
            {
                "confirmed_name": "Brand Co",
                "country": "United States",
                "website": "https://brand.example",
                "products": [],
                "opportunities": [],
                "revenue": {
                    "reported_value": 611.3,
                    "reported_currency": "Billion USD",
                    "reported_year": 2023,
                    "no_public_revenue": False,
                    "evidence_urls": ["https://source.example/revenue"],
                },
                "china_presence": "distributor",
                "china_expansion_signal": "strong",
                "evidence_urls": ["https://brand.example"],
                "evidence_gaps": [],
            },
        )
        corrected = merge_triage(
            current,
            {
                "ambiguity_notes": [
                    "The 611.3 billion revenue value is incorrect and has a major magnitude error."
                ]
            },
        )
        self.assertIsNone(corrected.revenue.reported_value)
        self.assertTrue(corrected.revenue.no_public_revenue)
        self.assertIn("incorrect", " ".join(corrected.evidence_gaps))

    def test_cache_reuse_avoids_doubao_company_and_market_searches(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ResearchStore(str(Path(directory) / "cache.db"))
            search = FakeSearch()
            doubao = FakeDoubao()
            kimi = FakeKimi()
            pipeline = OutboundResearchPipeline(
                store, ToolBundle(search, search, FakeWeb()), doubao, kimi,
                max_workers=4, max_foreign_verifications=0, max_kimi_finalists=0,
            )
            companies = ["EU-1", "EU-2"]
            asyncio.run(pipeline.run([ExhibitionInput("Cache Expo", 2026)], manual_company_names=companies))
            second_job = asyncio.run(
                pipeline.run([ExhibitionInput("Cache Expo", 2026)], manual_company_names=companies)
            )
            summary = store.get_usage_summary(second_job)
            self.assertEqual(summary["searches"], 0)
            self.assertEqual(summary["providers"]["doubao"]["cache_hits"], 3)

    def test_company_cache_is_scoped_to_schema_exhibition_industry_and_year(self):
        raw = RawExhibitor(company_name="Scoped Company")
        base = OutboundResearchPipeline._company_cache_key(
            raw, ExhibitionInput("Expo A", 2026, "Battery")
        )
        self.assertNotEqual(
            base,
            OutboundResearchPipeline._company_cache_key(
                raw, ExhibitionInput("Expo B", 2026, "Battery")
            ),
        )
        self.assertNotEqual(
            base,
            OutboundResearchPipeline._company_cache_key(
                raw, ExhibitionInput("Expo A", 2026, "Cloud services")
            ),
        )
        self.assertNotEqual(
            base,
            OutboundResearchPipeline._company_cache_key(
                raw, ExhibitionInput("Expo A", 2027, "Battery")
            ),
        )

    def test_market_demand_prompt_is_direction_aware(self):
        instructions = OutboundResearchPipeline._triage_instructions()
        self.assertIn("foreign company", instructions)
        self.assertIn("China-entry", instructions)
        self.assertIn("Chinese company", instructions)
        self.assertIn("foreign target countries", instructions)
        self.assertIn("analyst_recommendation", instructions)

    def test_company_observed_step_requires_company_evidence_url(self):
        triage = triage_from_response("Step Semantics", {
            "confirmed_name": "Step Semantics", "country": "Germany",
            "website": "https://steps.test", "revenue": {"no_public_revenue": True},
            "evidence_urls": ["https://steps.test/about"],
            "recommended_next_steps": [
                {"action": "Open a China office", "basis": "company_evidence"},
                {
                    "action": "Recruit a China manager", "basis": "company_evidence",
                    "evidence_urls": ["https://steps.test/china-plan"],
                },
                {
                    "action": "Validate distribution partners",
                    "basis": "analyst_recommendation",
                    "evidence_urls": ["https://industry.test/china-distribution"],
                },
            ],
        })

        by_action = {step["action"]: step for step in triage.recommended_next_steps}
        self.assertEqual(
            by_action["Open a China office"]["basis"], "analyst_recommendation"
        )
        self.assertEqual(
            by_action["Recruit a China manager"]["basis"], "company_evidence"
        )
        self.assertEqual(
            by_action["Validate distribution partners"]["basis"],
            "analyst_recommendation",
        )


if __name__ == "__main__":
    unittest.main()
