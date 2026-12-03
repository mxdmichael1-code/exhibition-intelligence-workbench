"""Legacy Agents 4-7: relevance, rule eligibility, outreach, and critique.

Used by the demo/original ``pipeline.py`` flow. Live direction-specific logic
is implemented in ``outbound.py``.
"""

import re
from typing import Any, Dict, List

from ..llm import LLMClient
from ..models import (
    CompanyProfile,
    CriticOutcome,
    CriticReport,
    ExhibitionSourcePackage,
    FilterDecision,
    FilterOutcome,
    FilterReason,
    MarketAnalysis,
    OutreachStrategy,
    RawExhibitor,
    RelevancePoint,
    ResearchMemo,
    ResearchPackage,
    VerifiedCompanyIdentity,
    to_dict,
)
from .common import dicts, strings


class MarketRelevanceAgent:
    name = "agent_4_market_relevance"

    def __init__(self, llm: LLMClient):
        self.llm = llm

    async def run(self, profile: CompanyProfile, memo: ResearchMemo) -> MarketAnalysis:
        response = await self.llm.complete_json(
            "market_relevance",
            "Assess why the company may matter. Return {market_category,points:[{observation,evidence:[urls],implication}],consulting_relevance,confidence}. "
            "Every implication must follow from an observation with evidence. Do not call a company leader, dominant, or largest unless the evidence explicitly proves it. "
            "Say that evidence is insufficient instead of filling gaps.",
            {"company_profile": to_dict(profile), "research_memo": to_dict(memo)},
        )
        points = []
        for item in dicts(response.get("points")):
            observation = str(item.get("observation", "")).strip()
            implication = str(item.get("implication", "")).strip()
            if observation or implication:
                points.append(
                    RelevancePoint(
                        observation=observation,
                        evidence=strings(item.get("evidence")),
                        implication=implication,
                    )
                )
        return MarketAnalysis(
            company_name=profile.company_name,
            market_category=str(response.get("market_category") or "Unclassified"),
            points=points,
            consulting_relevance=str(response.get("consulting_relevance") or "Evidence insufficient"),
            confidence=str(response.get("confidence") or "low").lower(),
        )


class OutreachFilterAgent:
    """Rule-based policy. No weighted or numeric relevance score is used."""

    name = "agent_5_outreach_filter"

    def run(
        self,
        identity: VerifiedCompanyIdentity,
        profile: CompanyProfile,
        memo: ResearchMemo,
        market: MarketAnalysis,
    ) -> FilterDecision:
        reasons: List[FilterReason] = []
        remove = False
        review = False

        ownership = profile.ownership_type.casefold()
        if any(token in ownership for token in ("public", "listed", "plc")):
            review = True
            reasons.append(FilterReason("public_company", profile.ownership_type, "Review: internal strategy resources may already exist."))

        size = profile.company_size.casefold()
        size_numbers = [int(value) for value in re.findall(r"\d+", size.replace(",", ""))]
        very_small = any(token in size for token in ("micro", "1-10", "1–10", "under 10", "fewer than 10"))
        if size_numbers and max(size_numbers) <= 10:
            very_small = True
        if very_small:
            remove = True
            reasons.append(FilterReason("very_small_company", profile.company_size, "Remove: likely limited consulting budget potential."))
        elif profile.company_size == "Unknown":
            review = True
            reasons.append(FilterReason("company_size_unknown", "No supported size evidence", "Review before assuming budget potential."))

        geography = memo.sections.get("geographic_presence")
        geography_text = " ".join((geography.verified_facts if geography else [])).casefold()
        domestic_only = any(token in geography_text for token in ("domestic only", "only serves", "single-country"))
        if domestic_only and not profile.expansion_activities:
            remove = True
            reasons.append(FilterReason("limited_international_relevance", geography_text, "Remove: no supported cross-border expansion opportunity."))

        relevance = market.consulting_relevance.casefold()
        if any(token in relevance for token in ("explicit mismatch", "no plausible consulting relevance", "not relevant")):
            remove = True
            reasons.append(FilterReason("strategic_mismatch", market.consulting_relevance, "Remove: evidence does not support a relevant engagement."))

        if identity.confidence_score < 0.60:
            review = True
            reasons.append(FilterReason("identity_uncertain", "Identity confidence %.2f" % identity.confidence_score, "Review the entity before outreach."))

        if remove:
            decision = FilterOutcome.REMOVE
        elif review:
            decision = FilterOutcome.REVIEW
        else:
            decision = FilterOutcome.KEEP
            reasons.append(FilterReason("no_exclusion_rule", "No removal or review rule triggered", "Keep for outreach strategy development."))
        return FilterDecision(company_name=profile.company_name, decision=decision, reasons=reasons)


class OutreachStrategyAgent:
    name = "agent_6_outreach_strategy"

    def __init__(self, llm: LLMClient):
        self.llm = llm

    async def run(
        self,
        profile: CompanyProfile,
        market: MarketAnalysis,
        decision: FilterDecision,
    ) -> OutreachStrategy:
        if decision.decision == FilterOutcome.REMOVE:
            return OutreachStrategy(
                company_name=profile.company_name,
                why_approach="Not recommended under the current rule-based eligibility decision.",
                relevant_topics=[],
                suggested_opening="Do not initiate outreach unless the eligibility evidence changes.",
                potential_collaboration_themes=[],
                recommended_contact_person="None while status is Remove",
                conversation_questions=[],
                evidence_sources=profile.evidence_sources,
            )
        response = await self.llm.complete_json(
            "outreach_strategy",
            "Create a realistic consulting conversation approach grounded only in supplied evidence. Avoid generic sales language. "
            "Return {why_approach,relevant_topics,suggested_opening,potential_collaboration_themes,recommended_contact_person,conversation_questions,evidence_sources}. "
            "If no named contact is supported, recommend a role rather than inventing a person.",
            {"company_profile": to_dict(profile), "market_analysis": to_dict(market), "filter_decision": to_dict(decision)},
        )
        return OutreachStrategy(
            company_name=profile.company_name,
            why_approach=str(response.get("why_approach") or "Evidence insufficient for a tailored approach."),
            relevant_topics=strings(response.get("relevant_topics")),
            suggested_opening=str(response.get("suggested_opening") or "Confirm strategic priorities before proposing work."),
            potential_collaboration_themes=strings(response.get("potential_collaboration_themes")),
            recommended_contact_person=str(response.get("recommended_contact_person") or "Strategy or business development lead"),
            conversation_questions=strings(response.get("conversation_questions")),
            evidence_sources=strings(response.get("evidence_sources")) or profile.evidence_sources,
        )


class CriticAgent:
    name = "agent_7_critic"
    SEVERITY = {CriticOutcome.PROCEED: 0, CriticOutcome.REVIEW: 1, CriticOutcome.REJECT: 2}

    def __init__(self, llm: LLMClient):
        self.llm = llm

    async def run(
        self,
        exhibition: ExhibitionSourcePackage,
        raw: RawExhibitor,
        identity: VerifiedCompanyIdentity,
        research: ResearchPackage,
        memo: ResearchMemo,
        profile: CompanyProfile,
        market: MarketAnalysis,
        decision: FilterDecision,
        outreach: OutreachStrategy,
    ) -> CriticReport:
        successful_sources = [document for document in research.documents if document.extracted_text and not document.retrieval_error]
        checks = {
            "exhibition_participation_verified": bool(raw.source_url and raw.company_name),
            "company_identity_sufficient": identity.confidence_score >= 0.60 and bool(identity.website),
            "evidence_sufficient": len(successful_sources) >= 2,
            "consulting_relevance_evidenced": bool(market.points) and any(point.evidence for point in market.points),
            "recommendation_not_overstated": not self._has_unsupported_superlative(outreach, research),
        }
        hard_problems = []
        hard_gaps = []
        if not checks["exhibition_participation_verified"]:
            hard_problems.append("Exhibition participation is not tied to a source URL.")
        if not checks["company_identity_sufficient"]:
            hard_problems.append("Company identity is not reliable enough for outreach.")
        if not checks["evidence_sufficient"]:
            hard_gaps.append("Fewer than two successfully extracted source documents.")
        if not checks["consulting_relevance_evidenced"]:
            hard_gaps.append("Market implications lack URL-backed observations.")
        if not checks["recommendation_not_overstated"]:
            hard_problems.append("Outreach language contains an unsupported market superlative.")

        response = await self.llm.complete_json(
            "critic",
            "Challenge false positives. Return {problems_found,evidence_gaps,recommendation} where recommendation is Proceed, Review, or Reject. "
            "Check participation, identity, evidence sufficiency, realism of consulting relevance, and overstatement. Do not introduce new research facts.",
            {
                "checks": checks,
                "research_memo": to_dict(memo),
                "company_profile": to_dict(profile),
                "market_analysis": to_dict(market),
                "filter_decision": to_dict(decision),
                "outreach_strategy": to_dict(outreach),
            },
        )
        problems = hard_problems + [item for item in strings(response.get("problems_found")) if item not in hard_problems]
        gaps = hard_gaps + [item for item in strings(response.get("evidence_gaps")) if item not in hard_gaps]
        try:
            llm_outcome = CriticOutcome(str(response.get("recommendation", "Review")).title())
        except ValueError:
            llm_outcome = CriticOutcome.REVIEW
        hard_outcome = CriticOutcome.PROCEED
        if not checks["exhibition_participation_verified"] or not checks["company_identity_sufficient"]:
            hard_outcome = CriticOutcome.REJECT
        elif hard_problems or hard_gaps:
            hard_outcome = CriticOutcome.REVIEW
        if decision.decision == FilterOutcome.REMOVE:
            hard_outcome = CriticOutcome.REJECT
        elif decision.decision == FilterOutcome.REVIEW and self.SEVERITY[hard_outcome] < self.SEVERITY[CriticOutcome.REVIEW]:
            hard_outcome = CriticOutcome.REVIEW
        outcome = max((hard_outcome, llm_outcome), key=lambda item: self.SEVERITY[item])
        return CriticReport(
            company_name=profile.company_name,
            problems_found=problems,
            evidence_gaps=gaps,
            recommendation=outcome,
            checks=checks,
        )

    @staticmethod
    def _has_unsupported_superlative(outreach: OutreachStrategy, research: ResearchPackage) -> bool:
        text = " ".join(
            [outreach.why_approach, outreach.suggested_opening]
            + outreach.relevant_topics
            + outreach.potential_collaboration_themes
        ).casefold()
        flagged = [token for token in ("leader", "dominant", "largest") if token in text]
        if not flagged:
            return False
        corpus = " ".join(document.extracted_text for document in research.documents).casefold()
        return any(token not in corpus for token in flagged)
