"""Cost-bounded Doubao-first inbound and outbound research orchestration.

Navigation: helpers above ``OutboundResearchPipeline`` normalize evidence and
derive internal selection signals. ``_run_exhibition`` contains the numbered
end-to-end workflow; search for ``PIPELINE STAGE``. Methods below it implement
market research, revenue validation, persistence, prompts, and query building.

Despite the historical class name, this handles both inbound and outbound.
"""

import asyncio
import re
import time
from dataclasses import replace
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

from .agents import ExhibitorDiscoveryAgent, ExhibitionInformationAgent
from .doubao import DoubaoResearchClient, refinement_thinking
from .llm import LLMTool, KimiLLM, LLMClient
from .models import (
    AgentContext,
    CompanyProduct,
    CompanyTriage,
    ExhibitionInput,
    ExhibitionSourcePackage,
    MarketBrief,
    ProductOpportunity,
    ProviderUsage,
    RawExhibitor,
    ResearchPackage,
    ResearchTier,
    ResearchTrack,
    RevenueAssessment,
    RunStatus,
    SourceDocument,
    VerifiedCompanyIdentity,
    to_dict,
)
from .storage import ResearchStore
from .tools.base import ToolBundle


ALTIOS_COUNTRIES = {
    "united kingdom", "uk", "france", "belgium", "germany", "poland",
    "czech republic", "czechia", "switzerland", "italy", "spain",
    "united arab emirates", "uae", "saudi arabia", "united states", "usa",
    "canada", "mexico", "brazil", "india", "bangladesh", "china",
    "singapore", "vietnam", "malaysia", "thailand", "australia", "new zealand",
}


# Increment this whenever the structured company-research contract changes.  A
# versioned, context-scoped cache prevents a pre-contact or unrelated-industry
# response from silently bypassing the current workflow.
COMPANY_TRIAGE_CACHE_VERSION = "v4-qualitative-judgment"


def _strings(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _bounded(value: Any, maximum: int) -> int:
    try:
        return max(0, min(maximum, int(round(float(value)))))
    except (TypeError, ValueError):
        return 0


def _slug(value: str, fallback: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return clean[:60] or fallback


def _is_chinese_country(country: str) -> bool:
    normalized = country.casefold().strip()
    return normalized in {"china", "cn", "prc", "people's republic of china", "中国", "中国大陆"}


def _valid_urls(values: Iterable[Any]) -> List[str]:
    result: List[str] = []
    for value in values:
        url = str(value or "").strip()
        if url.startswith(("http://", "https://")) and url not in result:
            result.append(url)
    return result


_REVENUE_UNIT_MULTIPLIERS = {
    "": 1.0,
    "base": 1.0,
    "unit": 1.0,
    "元": 1.0,
    "thousand": 1_000.0,
    "k": 1_000.0,
    "千": 1_000.0,
    "ten_thousand": 10_000.0,
    "ten thousand": 10_000.0,
    "万元": 10_000.0,
    "万": 10_000.0,
    "million": 1_000_000.0,
    "millions": 1_000_000.0,
    "m": 1_000_000.0,
    "百万": 1_000_000.0,
    "hundred_million": 100_000_000.0,
    "hundred million": 100_000_000.0,
    "亿元": 100_000_000.0,
    "亿": 100_000_000.0,
    "billion": 1_000_000_000.0,
    "billions": 1_000_000_000.0,
    "b": 1_000_000_000.0,
    "十亿": 1_000_000_000.0,
}


def _canonical_currency(value: Any) -> str:
    raw = str(value or "").upper().strip()
    for code, aliases in {
        "CNY": ("CNY", "RMB", "人民币", "元"),
        "EUR": ("EUR", "EURO", "欧元", "€"),
        "USD": ("USD", "US DOLLAR", "美元", "$"),
        "GBP": ("GBP", "POUND", "英镑", "£"),
        "CAD": ("CAD", "CANADIAN", "加元"),
        "NZD": ("NZD", "NEW ZEALAND", "新西兰元"),
    }.items():
        if any(alias in raw for alias in aliases):
            return code
    match = re.search(r"\b[A-Z]{3}\b", raw)
    return match.group(0) if match else ""


def _revenue_multiplier(currency_text: Any, unit_text: Any) -> Tuple[float, str]:
    raw_unit = str(unit_text or "").casefold().strip().replace("-", "_")
    raw_currency = str(currency_text or "").casefold()
    candidates = [raw_unit, raw_unit.replace("_", " ")]
    for marker in ("万元", "亿元", "百万", "十亿"):
        if marker in raw_currency:
            candidates.insert(0, marker)
    for marker in ("billion", "million"):
        if marker in raw_currency:
            candidates.insert(0, marker)
    for candidate in candidates:
        if candidate in _REVENUE_UNIT_MULTIPLIERS:
            return _REVENUE_UNIT_MULTIPLIERS[candidate], candidate or "base"
    return 1.0, "base"


def _normalize_reported_revenue(revenue_raw: Dict[str, Any]) -> Dict[str, Any]:
    normalized = dict(revenue_raw)
    raw_value = revenue_raw.get("source_value", revenue_raw.get("reported_value"))
    try:
        source_value = float(raw_value) if raw_value not in (None, "") else None
    except (TypeError, ValueError):
        source_value = None
    raw_currency = revenue_raw.get("reported_currency") or revenue_raw.get("currency") or ""
    raw_unit = revenue_raw.get("source_unit") or revenue_raw.get("reported_unit") or ""
    currency = _canonical_currency(raw_currency)
    multiplier, unit = _revenue_multiplier(raw_currency, raw_unit)
    normalized["source_value"] = source_value
    normalized["source_unit"] = str(raw_unit or unit)
    normalized["reported_currency"] = currency
    normalized["reported_value"] = source_value * multiplier if source_value is not None else None
    if source_value is not None and currency:
        normalized["calculation"] = str(revenue_raw.get("calculation") or (
            "%s %s × %s = %s %s in base units"
            % ("%g" % source_value, unit, "%g" % multiplier,
               "%g" % (source_value * multiplier), currency)
        ))
    return normalized


def _eligible_revenue_url(url: str) -> bool:
    """Return whether a URL is eligible for evidence-level validation.

    This deliberately does not maintain a fixed domain allow/block list. QCC,
    Tianyancha, and similar registries can be useful for legal identity,
    registered capital, or a clearly labelled financial field. Whether the
    page actually supports a revenue claim is decided later from the retrieved
    text, entity match, period, scope, and quoted number.

    FUTURE AGENT HOOK — source adjudication:
    Replace or supplement this coarse path filter with an evidence-review agent
    that returns claim-level source suitability and its reasons. The hard
    quote/entity/number checks below must remain as safety invariants.
    """
    host = _hostname(url)
    path = urlparse(url).path.casefold()
    if any(marker in path for marker in ("csusong", "cjoblist", "ccomment", "ctender", "brand")):
        return False
    return bool(host)


def _number_matches_text(base_value: float, text: str) -> bool:
    compact = re.sub(r"[\s,，]", "", str(text or "")).casefold()
    if not compact:
        return False
    checks = (
        (base_value, ("",)),
        (base_value / 1_000, ("千", "thousand", "k")),
        (base_value / 10_000, ("万", "万元", "ten-thousand")),
        (base_value / 1_000_000, ("百万", "million", "m")),
        (base_value / 100_000_000, ("亿", "亿元", "hundred-million")),
        (base_value / 1_000_000_000, ("十亿", "billion", "bn", "b")),
    )
    for scaled, units in checks:
        variants = {
            "%g" % scaled,
            "%.0f" % scaled,
            "%.1f" % scaled,
            "%.2f" % scaled,
            "%.4f" % scaled,
        }
        for variant in variants:
            stripped = variant.rstrip("0").rstrip(".")
            if not stripped:
                continue
            if units == ("",) and len(re.sub(r"\D", "", stripped)) < 5:
                continue
            if any(stripped + unit in compact for unit in units):
                return True
    return False


def _company_matches_text(company_name: str, text: str) -> bool:
    compact = re.sub(r"\s+", "", str(text or "")).casefold()
    name = re.sub(r"[\s（）()·.,，。]", "", str(company_name or "")).casefold()
    if name and name in compact:
        return True
    chinese = "".join(re.findall(r"[\u4e00-\u9fff]", name))
    if len(chinese) >= 6 and chinese[:6] in compact:
        return True
    tokens = [token for token in re.findall(r"[a-z0-9]+", name) if len(token) >= 4]
    return bool(tokens) and sum(token in compact for token in tokens) >= min(2, len(tokens))


def _is_exact_revenue_claim(text: str) -> bool:
    lowered = str(text or "").casefold()
    approximate_markers = (
        "约", "大约", "近", "超过", "超亿元", "突破", "逾", "估计", "估算",
        "approximately", "approx.", "about ", "around ", "nearly", "more than",
        "over ", "at least", "estimated",
    )
    return not any(marker in lowered for marker in approximate_markers)


def _hostname(value: str) -> str:
    candidate = str(value or "").strip()
    if not candidate:
        return ""
    if "://" not in candidate:
        candidate = "https://" + candidate
    host = (urlparse(candidate).hostname or "").casefold()
    return host[4:] if host.startswith("www.") else host


def _matches_website(url: str, website: str) -> bool:
    source_host = _hostname(url)
    website_host = _hostname(website)
    if not source_host or not website_host:
        return False
    return (
        source_host == website_host
        or source_host.endswith("." + website_host)
        or website_host.endswith("." + source_host)
    )


def _opportunity_market_fit(opportunities: Iterable[ProductOpportunity]) -> int:
    points = 0
    for opportunity in list(opportunities)[:3]:
        complete = bool(
            opportunity.market_gap
            and opportunity.differentiators
            and opportunity.value_chain_fit
        )
        sourced = bool(_valid_urls(opportunity.evidence_urls))
        points += 10 if complete and sourced else 5 if complete or sourced else 0
    return min(30, points)


def _opportunity_confidence(
    proposed: Any, evidence_urls: Iterable[Any], evidence_gaps: Iterable[Any]
) -> Tuple[str, Dict[str, Any]]:
    """Calibrate a model judgment without replacing it with URL arithmetic.

    A cited model assessment is retained. Only the hard no-evidence guard can
    force it to low confidence. When the model omits a usable judgment, a small
    heuristic fallback keeps legacy records sortable until a future evidence-
    confidence agent is introduced.
    """
    source_count = len(_valid_urls(evidence_urls))
    gap_count = len([gap for gap in evidence_gaps if str(gap or "").strip()])
    proposed_level = str(proposed or "").strip().lower()
    if source_count == 0:
        level = "low"
        mode = "hard_evidence_guard"
    elif proposed_level in {"high", "medium", "low"}:
        level = proposed_level
        mode = "model_judgment"
    elif source_count >= 2 and gap_count == 0:
        level = "high"
        mode = "heuristic_fallback"
    else:
        level = "medium"
        mode = "heuristic_fallback"
    return level, {
        "proposed_confidence": proposed_level or "not_provided",
        "source_count": source_count,
        "evidence_gap_count": gap_count,
        "assessment_mode": mode,
        "future_agent_hook": "claim_level_evidence_confidence_review",
    }


def _outbound_rows(value: Any, fields: Iterable[str]) -> List[Dict[str, Any]]:
    if not isinstance(value, list):
        return []
    rows: List[Dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        row: Dict[str, Any] = {}
        for field_name in fields:
            field_value = item.get(field_name)
            if field_name == "target_countries":
                row[field_name] = _strings(field_value)
            else:
                row[field_name] = str(field_value or "").strip()
        evidence_url = str(item.get("evidence_url") or "").strip()
        row["evidence_url"] = evidence_url if evidence_url.startswith(("http://", "https://")) else ""
        if any(value for key, value in row.items() if key != "evidence_url"):
            rows.append(row)
    return rows


def _normalize_key_contacts(
    value: Any, allow_verified_status: bool = False
) -> List[Dict[str, Any]]:
    if not isinstance(value, list):
        return []
    contacts: List[Dict[str, Any]] = []
    executive_terms = (
        "ceo", "chief executive", "chairman", "president", "founder", "co-founder",
        "vice president", "vp", "general manager", "head of international", "head of overseas",
        "global business", "international business", "corporate development", "strategy",
        "business development", "首席执行官", "董事长", "总裁", "创始人", "副总裁", "总经理",
        "海外业务", "国际业务", "战略", "业务发展",
    )
    manager_terms = ("director", "head", "manager", "负责人", "总监", "经理")
    for item in value:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        title = str(item.get("title") or "").strip()
        department = str(item.get("department") or "").strip()
        contact_page = str(item.get("contact_page") or "").strip()
        linkedin_url = str(item.get("linkedin_url") or "").strip()
        evidence_url = str(item.get("evidence_url") or "").strip()
        for key, url in (("contact_page", contact_page), ("linkedin_url", linkedin_url), ("evidence_url", evidence_url)):
            if url and not url.startswith(("http://", "https://")):
                if key == "contact_page": contact_page = ""
                elif key == "linkedin_url": linkedin_url = ""
                else: evidence_url = ""
        role_text = "%s %s %s" % (title, department, item.get("decision_area") or "")
        lowered = role_text.casefold()
        requested_priority = str(item.get("priority") or "").strip().lower()
        has_explained_priority = bool(str(item.get("why_relevant") or "").strip())
        if requested_priority in {"primary", "secondary", "supporting"} and has_explained_priority:
            # Preserve the research model's company-specific judgment. The
            # keyword table below is only a compatibility fallback for missing
            # judgments, not an authority that automatically turns every CEO
            # into the best expansion contact.
            priority = requested_priority
            priority_basis = "explained_model_judgment"
        elif any(term in lowered for term in executive_terms):
            priority = "primary"
            priority_basis = "role_keyword_fallback"
        elif any(term in lowered for term in manager_terms):
            priority = "secondary"
            priority_basis = "role_keyword_fallback"
        else:
            priority = "supporting"
            priority_basis = "default_fallback"
        verification_status = str(item.get("verification_status") or "candidate").strip().lower()
        if verification_status not in {"verified", "corroborated", "candidate", "unverified", "rejected"}:
            verification_status = "candidate"
        has_direct_source = bool(evidence_url or contact_page or linkedin_url)
        if not has_direct_source:
            verification_status = "unverified"
        elif not allow_verified_status and verification_status in {"verified", "corroborated"}:
            # The first research pass is a finder, not a verifier.  Model-provided
            # verification labels are downgraded until the independent refinement
            # pass has checked the current person, role, and company alignment.
            verification_status = "candidate"
        confidence = str(item.get("confidence") or "low").strip().lower()
        if confidence not in {"high", "medium", "low"}:
            confidence = "low"
        row = {
            "name": name,
            "title": title,
            "department": department,
            "decision_area": str(item.get("decision_area") or "").strip(),
            "priority": priority,
            "priority_basis": priority_basis,
            "why_relevant": str(item.get("why_relevant") or "").strip(),
            "public_email": str(item.get("public_email") or "").strip() if has_direct_source else "",
            "public_phone": str(item.get("public_phone") or "").strip() if has_direct_source else "",
            "contact_page": contact_page,
            "linkedin_url": linkedin_url,
            "evidence_url": evidence_url,
            "verification_status": verification_status,
            "confidence": confidence,
            "verification_note": str(item.get("verification_note") or "").strip(),
        }
        if name or title or department or contact_page or row["public_email"] or row["public_phone"]:
            contacts.append(row)
    priority_order = {"primary": 0, "secondary": 1, "supporting": 2}
    verification_order = {"verified": 0, "corroborated": 1, "candidate": 2, "unverified": 3, "rejected": 4}
    # FUTURE AGENT HOOK — contact qualification:
    # A later contact agent should rank candidates from the evidenced expansion
    # mandate, decision authority, geography, and next step. This fallback sort
    # remains deterministic only to keep incomplete/legacy records stable.
    return sorted(
        contacts,
        key=lambda row: (
            priority_order.get(row["priority"], 3),
            verification_order.get(row["verification_status"], 5),
            row["name"].casefold(),
        ),
    )[:5]


def _is_verified_named_contact(contact: Dict[str, Any]) -> bool:
    return bool(
        contact.get("verification_status") in {"verified", "corroborated"}
        and str(contact.get("name") or "").strip()
        and str(contact.get("title") or contact.get("department") or "").strip()
    )


def _normalize_overseas_demands(value: Any) -> List[Dict[str, Any]]:
    if not isinstance(value, list):
        return []
    rows: List[Dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        need = str(item.get("need") or item.get("demand") or "").strip()
        if not need:
            continue
        basis = str(item.get("basis") or "industry_inference").strip().lower()
        if basis not in {"company_evidence", "industry_inference", "mixed"}:
            basis = "industry_inference"
        confidence = str(item.get("confidence") or "low").strip().lower()
        if confidence not in {"high", "medium", "low"}:
            confidence = "low"
        evidence_urls = _valid_urls(
            _strings(item.get("evidence_urls")) + [item.get("evidence_url")]
        )
        assumptions = _strings(item.get("assumptions"))
        if basis in {"company_evidence", "mixed"} and not evidence_urls:
            basis = "industry_inference"
            confidence = "low"
        if basis == "industry_inference":
            if confidence == "high":
                confidence = "medium"
            if not assumptions:
                assumptions = [
                    "Industry-derived hypothesis; the company has not publicly confirmed this demand."
                ]
        rows.append({
            "need": need,
            "why_now": str(item.get("why_now") or "").strip(),
            "industry_trigger": str(item.get("industry_trigger") or "").strip(),
            "target_countries": _strings(item.get("target_countries")),
            "altios_service": str(item.get("altios_service") or "").strip(),
            "recommended_next_step": str(item.get("recommended_next_step") or "").strip(),
            "basis": basis,
            "confidence": confidence,
            "market_scope": str(item.get("market_scope") or "").strip(),
            "evidence_urls": evidence_urls,
            "assumptions": assumptions,
        })
    confidence_order = {"high": 0, "medium": 1, "low": 2}
    basis_order = {"company_evidence": 0, "mixed": 1, "industry_inference": 2}
    return sorted(rows, key=lambda row: (basis_order[row["basis"]], confidence_order[row["confidence"]]))[:3]


def _normalize_recommended_steps(value: Any) -> List[Dict[str, Any]]:
    if not isinstance(value, list):
        return []
    rows: List[Dict[str, Any]] = []
    for item in value:
        if isinstance(item, str):
            item = {"action": item}
        if not isinstance(item, dict) or not str(item.get("action") or "").strip():
            continue
        evidence_urls = _valid_urls(
            _strings(item.get("evidence_urls")) + [item.get("evidence_url")]
        )
        raw_basis = str(item.get("basis") or "analyst_recommendation").strip().lower()
        observed_markers = {
            "company_evidence", "observed", "observed_company_step", "company_statement"
        }
        basis = (
            "company_evidence"
            if raw_basis in observed_markers and evidence_urls
            else "analyst_recommendation"
        )
        rows.append({
            "action": str(item.get("action") or "").strip(),
            "owner_role": str(item.get("owner_role") or "").strip(),
            "country": str(item.get("country") or "").strip(),
            "timeframe": str(item.get("timeframe") or "").strip(),
            "altios_role": str(item.get("altios_role") or "").strip(),
            "basis": basis,
            "evidence_urls": evidence_urls,
            "assumptions": _strings(item.get("assumptions")),
        })
    return rows[:3]


def _normalize_qualification_judgment(value: Any) -> Dict[str, Any]:
    """Preserve an AI's qualitative recommendation as advisory metadata.

    The recommendation never creates evidence and never bypasses the URL-backed
    safety gates. Unknown labels are preserved in ``model_label`` so later
    workflow redesigns can learn from them instead of silently dropping them.
    """
    raw = value if isinstance(value, dict) else {}
    model_label = str(
        raw.get("recommended_disposition") or raw.get("disposition") or ""
    ).strip().lower()
    canonical = model_label if model_label in {
        "engage", "research_more", "monitor", "not_current_fit"
    } else "unclassified"
    confidence = str(raw.get("confidence") or "unknown").strip().lower()
    if confidence not in {"high", "medium", "low", "unknown"}:
        confidence = "unknown"
    return {
        "recommended_disposition": canonical,
        "model_label": model_label,
        "reasoning": str(raw.get("reasoning") or raw.get("rationale") or "").strip(),
        "positive_signals": _strings(raw.get("positive_signals")),
        "limiting_signals": _strings(raw.get("limiting_signals")),
        "unresolved_questions": _strings(raw.get("unresolved_questions")),
        "confidence": confidence,
        "advisory_only": True,
    }


def _deliverable_quality_snapshot(triage: CompanyTriage) -> Dict[str, Any]:
    """Return enforceable completeness checks for supervisor inspection.

    These checks do not decide whether Altios should approach the company. They
    only test whether the deliverable is internally coherent, evidence-backed,
    and explicit about uncertainty. A Kimi supervisor may rerun tools to repair
    issues, but cannot waive a critical safeguard by prose alone.
    """
    critical: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []

    def issue(target: List[Dict[str, str]], code: str, message: str, rerun_tool: str) -> None:
        target.append({"code": code, "message": message, "suggested_tool": rerun_tool})

    if not triage.confirmed_name or not triage.country or triage.country.casefold() in {"unknown", "unclear"}:
        issue(critical, "identity_unresolved", "Legal identity or home country is unresolved.", "rerun_company_research")
    if triage.track == ResearchTrack.UNKNOWN:
        issue(critical, "direction_unresolved", "Inbound/outbound direction is unresolved.", "rerun_company_research")
    if not triage.evidence_urls:
        issue(critical, "company_evidence_missing", "No URL-backed company evidence is retained.", "rerun_company_research")

    judgment = triage.qualification_judgment
    if not judgment.get("reasoning"):
        issue(critical, "qualification_reasoning_missing", "The company-specific qualification reasoning is missing.", "rerun_finalist_review")
    if not judgment.get("positive_signals") and not judgment.get("limiting_signals"):
        issue(warnings, "qualification_balance_missing", "The audit does not state both support and limitations.", "rerun_finalist_review")

    revenue = triage.revenue
    if revenue.reported_value is not None:
        if revenue.verification_status != "verified" or not revenue.evidence_urls:
            issue(critical, "revenue_not_verified", "Displayed exact revenue lacks claim-level verification.", "rerun_revenue_validation")
        if not revenue.source_quote or not revenue.source_url:
            issue(critical, "revenue_quote_missing", "Displayed revenue lacks a matching quote and direct source URL.", "rerun_company_verification")
    elif not revenue.no_public_revenue and revenue.estimated_range_eur in {"", "Unknown"}:
        issue(warnings, "revenue_state_unclear", "Revenue is neither verified nor explicitly unavailable/estimated.", "rerun_company_verification")

    named_verified_contacts = [
        contact for contact in triage.key_contacts if _is_verified_named_contact(contact)
    ]
    official_channels = [
        contact for contact in triage.key_contacts
        if contact.get("contact_page") or contact.get("public_email") or contact.get("public_phone")
    ]
    if not named_verified_contacts and not official_channels:
        issue(warnings, "contact_route_missing", "No verified decision maker or official contact route is retained.", "rerun_company_verification")

    if triage.track == ResearchTrack.CHINA_TO_OVERSEAS:
        outbound = triage.outbound_evidence
        structured_rows = sum(
            len(outbound.get(key, []))
            for key in (
                "strategy_signals", "overseas_sales", "foreign_entities",
                "foreign_activities", "intervention_needs", "next_steps",
            )
        )
        if triage.overseas_expansion_signals and structured_rows == 0:
            issue(critical, "outbound_signals_unstructured", "Narrative overseas signals were not resolved into cited activities, countries, or plans.", "rerun_company_verification")
        if triage.overseas_expansion_signals and not outbound.get("established_countries") and not outbound.get("target_countries"):
            issue(critical, "outbound_country_unresolved", "Overseas activity is mentioned but no country is resolved.", "rerun_company_verification")
        if judgment.get("recommended_disposition") == "engage":
            if not outbound.get("intervention_needs") and not triage.overseas_demand_analysis:
                issue(critical, "altios_opening_unsupported", "Engage recommendation lacks an evidenced or clearly labelled Altios opening.", "rerun_company_verification")
    elif triage.track == ResearchTrack.FOREIGN_TO_CHINA:
        supported = [opportunity for opportunity in triage.opportunities if opportunity.evidence_urls]
        if judgment.get("recommended_disposition") == "engage" and not supported:
            issue(critical, "inbound_opportunity_unsupported", "Engage recommendation lacks a cited China opportunity.", "rerun_company_research")
        if triage.china_presence == "unclear":
            issue(warnings, "china_presence_unclear", "Current China presence remains unclear.", "rerun_company_verification")

    contradictory = [
        gap for gap in triage.evidence_gaps
        if any(marker in str(gap).casefold() for marker in (
            "conflict", "contradict", "mismatch", "错误", "冲突", "不一致",
        ))
    ]
    if contradictory:
        issue(warnings, "contradiction_recorded", "The record contains unresolved contradictory evidence.", "rerun_company_verification")

    return {
        "status": "rerun_required" if critical else "reviewable" if warnings else "qualified_candidate",
        "critical_issues": critical,
        "warnings": warnings,
        "critical_issue_count": len(critical),
        "warning_count": len(warnings),
        "checked_areas": [
            "identity", "direction", "company_evidence", "qualification_reasoning",
            "revenue", "contact_route", "direction_specific_opportunity", "contradictions",
        ],
    }


def _normalize_outbound_evidence(response: Dict[str, Any]) -> Dict[str, Any]:
    raw = response.get("outbound_evidence")
    raw = raw if isinstance(raw, dict) else {}
    openness = str(raw.get("foreign_investor_openness") or "unclear").strip().lower()
    if openness not in {"open", "likely", "unclear", "not_evidenced", "closed"}:
        openness = "unclear"
    evidence = {
        "foreign_investor_openness": openness,
        "foreign_investors": _outbound_rows(
            raw.get("foreign_investors"),
            ("investor_name", "country", "investment_type", "status"),
        ),
        "strategy_signals": _outbound_rows(
            raw.get("strategy_signals"),
            ("claim", "target_countries", "timeframe"),
        ),
        "overseas_sales": _outbound_rows(
            raw.get("overseas_sales"),
            ("product", "country", "channel", "status"),
        ),
        "foreign_entities": _outbound_rows(
            raw.get("foreign_entities"),
            ("entity_name", "country", "entity_type", "status", "maturity", "established_year"),
        ),
        "foreign_activities": _outbound_rows(
            raw.get("foreign_activities"),
            ("activity", "activity_type", "country", "counterparty_or_entity", "status", "timeframe"),
        ),
        "intervention_needs": _outbound_rows(
            raw.get("intervention_needs"),
            ("need", "country", "service", "trigger", "timeframe"),
        ),
        "next_steps": _outbound_rows(
            raw.get("next_steps"),
            ("action", "country", "entity_name", "timeframe"),
        ),
    }
    countries: List[str] = []
    for row in evidence["strategy_signals"]:
        countries.extend(row.get("target_countries", []))
    for key in ("foreign_investors", "overseas_sales", "foreign_entities", "foreign_activities", "intervention_needs", "next_steps"):
        countries.extend(str(row.get("country") or "") for row in evidence[key])
    evidence["named_countries"] = list(dict.fromkeys(
        country.strip() for country in countries if country and country.strip()
    ))
    return evidence


def _outbound_evidence_urls(evidence: Dict[str, Any]) -> List[str]:
    urls: List[Any] = []
    for key in ("foreign_investors", "strategy_signals", "overseas_sales", "foreign_entities", "foreign_activities", "intervention_needs", "next_steps"):
        urls.extend(row.get("evidence_url") for row in evidence.get(key, []))
    return _valid_urls(urls)


def _complete_outbound_rows(
    evidence: Dict[str, Any], key: str, required: Iterable[str]
) -> List[Dict[str, Any]]:
    return [
        row for row in evidence.get(key, [])
        if row.get("evidence_url") and all(row.get(field_name) for field_name in required)
    ]


def score_outbound(
    response: Dict[str, Any], website: str, evidence: Dict[str, Any]
) -> Tuple[int, Dict[str, int], Optional[str]]:
    """Build a legacy compatibility score, never the final qualification.

    FUTURE AGENT HOOK — this component ladder should be retired once a
    comparative qualification agent supplies explained, run-relative decisions.
    Until then it supports old database/export fields only; shortlist ordering
    uses evidence/actionability signals and advisory qualitative judgment.
    """
    strategies = _complete_outbound_rows(evidence, "strategy_signals", ("claim",))
    specific_strategies = [row for row in strategies if row.get("target_countries")]
    sales = _complete_outbound_rows(evidence, "overseas_sales", ("product", "country"))
    partial_sales = _complete_outbound_rows(evidence, "overseas_sales", ("product",))
    entities = _complete_outbound_rows(
        evidence, "foreign_entities", ("entity_name", "country", "entity_type")
    )
    next_steps = _complete_outbound_rows(evidence, "next_steps", ("action", "country"))
    partial_steps = _complete_outbound_rows(evidence, "next_steps", ("action",))
    investors = _complete_outbound_rows(
        evidence, "foreign_investors", ("investor_name", "country")
    )
    partial_investors = _complete_outbound_rows(evidence, "foreign_investors", ("investor_name",))
    activities = _complete_outbound_rows(
        evidence, "foreign_activities", ("activity", "activity_type", "country")
    )
    partial_activities = _complete_outbound_rows(evidence, "foreign_activities", ("activity",))
    intervention_needs = _complete_outbound_rows(
        evidence, "intervention_needs", ("need", "country", "service")
    )
    urls = _outbound_evidence_urls(evidence)
    company_urls = _valid_urls(_strings(response.get("evidence_urls")) + urls)
    preliminary_signals = _strings(response.get("overseas_expansion_signals"))
    preliminary_text = " ".join(preliminary_signals).casefold()
    planning_signal = bool(re.search(
        r"(?:plan(?:ned|ning)?|intend|target|expand|entry|enter|next market|strategy|"
        r"计划.{0,24}(?:进入|拓展|扩大|设立|注册|开设|建设|招聘|投资|收购)|"
        r"拟.{0,20}(?:进入|拓展|设立|注册|开设|建设|招聘|投资|收购)|"
        r"出海战略|海外战略|拓展海外|扩大海外|进入海外|开拓海外)",
        preliminary_text,
    ))
    action_signal = bool(re.search(
        r"(?:launch(?:ed|ing)?|open(?:ed|ing)?|register(?:ed|ing)?|hire|build|invest|acquir|"
        r"签署|落地|上线|开放|设立|注册|开设|建设|招聘|投资|收购|部署|扩容|升级)",
        preliminary_text,
    ))
    execution_signal = bool(re.search(
        r"(?:overseas sales|foreign office|foreign subsidiar|global network|"
        r"海外销售|境外子公司|海外办公室|海外机构|全球.{0,8}(?:业务|网络|客户)|"
        r"覆盖.{0,12}(?:国家|市场)|已.{0,12}(?:落地|销售|运营|设立|开放))",
        preliminary_text,
    ))

    mature_terms = {"stable", "established", "mature", "longstanding", "long-standing"}
    early_terms = {"planned", "planning", "forming", "opening", "early", "new", "pilot"}
    mature_entities = [
        row for row in entities
        if str(row.get("maturity") or row.get("status") or "").strip().lower() in mature_terms
    ]
    early_entities = [
        row for row in entities
        if str(row.get("maturity") or row.get("status") or "").strip().lower() in early_terms
    ]
    established_by_key: Dict[str, str] = {}
    for row in sales:
        country = str(row.get("country") or "").strip()
        if country:
            established_by_key.setdefault(country.casefold(), country)
    for row in entities:
        country = str(row.get("country") or "").strip()
        maturity = str(row.get("maturity") or row.get("status") or "").strip().lower()
        if country and maturity not in early_terms:
            established_by_key.setdefault(country.casefold(), country)
    for row in activities:
        country = str(row.get("country") or "").strip()
        status = str(row.get("status") or "").strip().lower()
        if country and status not in early_terms:
            established_by_key.setdefault(country.casefold(), country)

    target_by_key: Dict[str, str] = {}
    for row in specific_strategies:
        for country in row.get("target_countries", []):
            country = str(country or "").strip()
            if country:
                target_by_key.setdefault(country.casefold(), country)
    for rows in (next_steps, intervention_needs):
        for row in rows:
            country = str(row.get("country") or "").strip()
            if country:
                target_by_key.setdefault(country.casefold(), country)

    new_target_keys = set(target_by_key) - set(established_by_key)
    existing_target_keys = set(target_by_key) & set(established_by_key)
    evidence["established_countries"] = list(established_by_key.values())
    evidence["target_countries"] = list(target_by_key.values())
    evidence["new_target_countries"] = [target_by_key[key] for key in target_by_key if key in new_target_keys]
    evidence["existing_market_expansion_countries"] = [
        target_by_key[key] for key in target_by_key if key in existing_target_keys
    ]

    has_expansion_mandate = bool(strategies or next_steps or intervention_needs)
    if intervention_needs:
        intervention_score = 20
    elif not has_expansion_mandate:
        intervention_score = 0
    elif new_target_keys:
        intervention_score = 16
    elif existing_target_keys and next_steps:
        intervention_score = 12
    elif early_entities and not mature_entities:
        intervention_score = 8
    elif planning_signal and company_urls:
        # A preliminary scan should preserve an incomplete but cited planning-stage
        # opportunity for human review instead of silently assigning zero.
        intervention_score = 8
    else:
        intervention_score = 0

    if new_target_keys:
        target_whitespace_score = 15
    elif existing_target_keys and (next_steps or intervention_needs):
        target_whitespace_score = 10
    elif existing_target_keys and specific_strategies:
        target_whitespace_score = 6
    elif planning_signal and company_urls:
        target_whitespace_score = 5
    else:
        target_whitespace_score = 0

    if sales and entities:
        execution_score = 10
    elif sales or entities:
        execution_score = 7
    elif partial_sales:
        execution_score = 3
    elif execution_signal and company_urls:
        execution_score = 4
    else:
        execution_score = 0

    components = {
        "expansion_intent": (
            20 if specific_strategies else 14 if strategies
            else 14 if planning_signal and company_urls
            else 4 if preliminary_signals and company_urls else 0
        ),
        "specific_next_step": (
            20 if next_steps else 10 if partial_steps
            else 8 if planning_signal and action_signal and company_urls else 0
        ),
        "altios_intervention_fit": intervention_score,
        "target_market_whitespace": target_whitespace_score,
        "existing_overseas_execution": execution_score,
        "explicit_foreign_activity": (
            5 if activities else 2 if partial_activities
            else 2 if action_signal and company_urls else 0
        ),
        "foreign_investor_openness": (
            5 if investors and evidence.get("foreign_investor_openness") in {"open", "likely"}
            else 2 if partial_investors else 0
        ),
        "evidence_quality": (
            5 if len(company_urls) >= 4 and any(_matches_website(url, website) for url in company_urls)
            else 3 if len(company_urls) >= 2 else 1 if company_urls else 0
        ),
    }
    score = sum(components.values())
    override: Optional[str] = None
    if not specific_strategies and not next_steps:
        override = (
            "Human-review safeguard: no fully structured country-specific strategy or next step was retained. "
            "Preliminary overseas signals remain visible and may contribute limited points, but require human validation."
        )
    elif (mature_entities or len(entities) >= 3) and not new_target_keys:
        override = (
            "Existing-footprint safeguard: mature foreign operations support execution credibility, but do not "
            "by themselves establish a new Altios-serviceable expansion mandate."
        )
    return score, components, override


def outbound_preliminary_audit(
    response: Dict[str, Any], website: str, evidence: Dict[str, Any], score: int
) -> Dict[str, Any]:
    """Create a high-recall review layer without treating weak signals as verified facts."""
    signals = _strings(response.get("overseas_expansion_signals"))
    urls = _valid_urls(
        _strings(response.get("evidence_urls")) + _outbound_evidence_urls(evidence)
    )
    structured_rows = sum(
        len(evidence.get(key, []))
        for key in (
            "strategy_signals", "overseas_sales", "foreign_entities",
            "foreign_activities", "intervention_needs", "next_steps",
        )
    )
    text = " ".join(signals).casefold()
    planning_signal = bool(re.search(
        r"(?:plan(?:ned|ning)?|intend|target|expand|entry|enter|strategy|"
        r"计划|拟|出海战略|海外战略|拓展海外|扩大海外|进入海外|开拓海外)", text
    ))
    action_signal = bool(re.search(
        r"(?:launch(?:ed|ing)?|open(?:ed|ing)?|register(?:ed|ing)?|hire|build|invest|acquir|"
        r"签署|落地|上线|开放|设立|注册|开设|建设|招聘|投资|收购|部署|扩容|升级)", text
    ))
    mature_signal = bool(re.search(
        r"(?:mature|established|longstanding|stable|成熟|稳定|长期|已覆盖|全球布局)", text
    ))
    has_next_step = bool(evidence.get("next_steps"))
    has_intervention = bool(evidence.get("intervention_needs"))
    has_strategy = bool(evidence.get("strategy_signals"))
    has_execution = bool(
        evidence.get("overseas_sales") or evidence.get("foreign_entities")
        or evidence.get("foreign_activities")
    )
    mature_structured_footprint = any(
        str(row.get("maturity") or row.get("status") or "").strip().lower()
        in {"stable", "established", "mature", "longstanding", "long-standing"}
        for row in evidence.get("foreign_entities", [])
    )
    unmapped_signals = len(signals) if signals and structured_rows == 0 else 0

    qualification = _normalize_qualification_judgment(
        response.get("qualification_judgment")
    )
    # A qualitative, evidence-backed judgment can support review ordering, but
    # a legacy numeric threshold no longer promotes a company by itself.
    if has_next_step or has_intervention or (
        has_strategy and qualification.get("recommended_disposition") == "engage"
    ):
        status = "priority"
        label = "Priority candidate"
    elif has_strategy or planning_signal or action_signal:
        status = "human_review"
        label = "Human review suggested"
    elif has_execution or signals:
        status = "monitor" if mature_signal or mature_structured_footprint else "human_review"
        label = "Monitor existing footprint" if status == "monitor" else "Human review suggested"
    else:
        status = "no_signal"
        label = "No outbound signal found"

    reasons: List[str] = []
    flags: List[str] = []
    questions: List[str] = []
    if signals:
        reasons.append("%s preliminary overseas signal(s) were retained for human review." % len(signals))
    if has_next_step:
        reasons.append("A cited next step is stored in the structured outbound evidence.")
    if has_intervention:
        reasons.append("A cited Altios-serviceable intervention need is stored.")
    if has_execution:
        reasons.append("The record contains structured evidence of overseas execution.")
    if unmapped_signals:
        flags.append(
            "%s signal(s) were found in narrative research but not mapped into strategy, next-step, activity, sales, or entity fields."
            % unmapped_signals
        )
    if signals and not urls:
        flags.append("Overseas signals have no company-level source URL and must not be treated as verified.")
    if score == 0 and signals:
        flags.append("Legacy-score disagreement: overseas signals were retained for qualitative review.")
    if planning_signal and not has_next_step:
        questions.append("Which country or region is the next expansion target, and what is the next operational action?")
    if (signals or has_execution) and not has_intervention:
        questions.append("Can Altios support partner search, entity setup, hiring, market validation, site selection, investment, or M&A in a named market?")
    if mature_signal and not has_next_step:
        questions.append("Is the company deepening an existing market or entering a different market not yet captured here?")
    if not any(_matches_website(url, website) for url in urls):
        flags.append("No first-party company source is attached to the outbound opportunity record.")

    return {
        "status": status,
        "label": label,
        "preliminary_signal_count": len(signals),
        "structured_outbound_row_count": structured_rows,
        "unmapped_signal_count": unmapped_signals,
        "source_count": len(urls),
        "reasons": reasons,
        "flags": flags,
        "human_questions": questions,
        "signals": signals,
        "qualification_judgment": qualification,
        "rule": (
            "This is a high-recall preliminary scan. Priority requires structured, cited actionability or an "
            "evidence-backed advisory judgment; "
            "incomplete but plausible expansion signals are surfaced for human review instead of being hidden."
        ),
    }


def _evidence_confidence(
    response: Dict[str, Any], website: str, products: Iterable[CompanyProduct],
    opportunities: Iterable[ProductOpportunity], revenue: RevenueAssessment,
    require_revenue: bool = True,
) -> Tuple[str, Dict[str, Any]]:
    all_urls: List[Any] = list(response.get("evidence_urls", []))
    for product in products:
        all_urls.extend(product.evidence_urls)
    for opportunity in opportunities:
        all_urls.extend(opportunity.evidence_urls)
    all_urls.extend(revenue.evidence_urls)
    urls = _valid_urls(all_urls)
    gaps = _strings(response.get("evidence_gaps"))
    for opportunity in opportunities:
        gaps.extend(opportunity.evidence_gaps)
    if require_revenue and revenue.no_public_revenue:
        gaps.append("No supported public revenue figure.")
    gap_count = len({gap.casefold() for gap in gaps if gap.strip()})
    official_source = any(_matches_website(url, website) for url in urls)
    proposed = str(response.get("evidence_confidence") or "").strip().lower()
    if not urls:
        level = "low"
        assessment_mode = "hard_evidence_guard"
        rule = "No URL-backed company evidence was available."
    elif proposed in {"high", "medium", "low"}:
        level = proposed
        assessment_mode = "model_judgment"
        rule = "The model's evidence judgment was retained because URL-backed evidence is present."
    elif len(urls) >= 4 and official_source and gap_count <= 1:
        level = "high"
        assessment_mode = "heuristic_fallback"
        rule = "Fallback estimate: broad evidence, a first-party source, and few recorded gaps."
    elif len(urls) >= 2 and gap_count <= 3:
        level = "medium"
        assessment_mode = "heuristic_fallback"
        rule = "Fallback estimate: multiple sources and a manageable number of recorded gaps."
    else:
        level = "low"
        assessment_mode = "heuristic_fallback"
        rule = "Fallback estimate: limited sources or substantial recorded gaps."
    return level, {
        "source_count": len(urls),
        "official_source_present": official_source,
        "evidence_gap_count": gap_count,
        "proposed_confidence": proposed or "not_provided",
        "assessment_mode": assessment_mode,
        "rule": rule,
        "future_agent_hook": "claim_level_evidence_confidence_review",
    }


def _historical_revenue_values(value: Any) -> List[Dict[str, Any]]:
    if not isinstance(value, list):
        return []
    rows: List[Dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        try:
            year = int(item.get("year"))
            amount = float(item.get("value"))
        except (TypeError, ValueError):
            continue
        currency = str(item.get("currency") or "").upper().strip()
        unit = str(item.get("unit") or "").lower().strip()
        scope = str(item.get("scope") or "").strip()
        evidence_url = str(item.get("evidence_url") or "").strip()
        if not (1900 <= year <= 2100 and amount > 0 and currency):
            continue
        rows.append(
            {
                "year": year,
                "value": amount,
                "currency": currency,
                "unit": unit,
                "scope": scope,
                "evidence_url": evidence_url if evidence_url.startswith(("http://", "https://")) else "",
            }
        )
    rows.sort(key=lambda row: row["year"], reverse=True)
    return rows[:5]


def _historical_revenue_estimate(
    rows: List[Dict[str, Any]],
) -> Tuple[str, str, str]:
    if len(rows) < 3:
        return "Unknown", "", ""
    newest = rows[0]
    comparable = [
        row for row in rows
        if row["currency"] == newest["currency"]
        and row["unit"] == newest["unit"]
        and row["scope"] == newest["scope"]
    ]
    if len(comparable) < 3:
        return "Unknown", "", ""
    values = [float(row["value"]) for row in comparable]
    minimum, maximum = min(values), max(values)
    currency = newest["currency"]
    unit = newest["unit"]
    if unit in ("million", "millions", "m") and maximum >= 1000:
        display = "%s %.2fB–%.2fB" % (currency, minimum / 1000, maximum / 1000)
    else:
        suffix = " %s" % unit if unit else ""
        display = "%s %s–%s%s" % (currency, "%g" % minimum, "%g" % maximum, suffix)
    years = sorted(row["year"] for row in comparable)
    method = (
        "Observed historical range using the minimum and maximum of %s sourced annual values "
        "from %s–%s; no trend extrapolation."
        % (len(comparable), years[0], years[-1])
    )
    return display, method, newest["scope"]


def _has_revenue_conflict(response: Dict[str, Any]) -> bool:
    notes = _strings(response.get("evidence_gaps")) + _strings(response.get("ambiguity_notes"))
    text = " ".join(notes).casefold()
    revenue_markers = ("revenue", "sales", "turnover", "营收", "销售额")
    conflict_markers = (
        "incorrect", "wrong", "error", "misstated", "discrepancy", "conflict",
        "错误", "不准确", "偏差", "冲突", "量级",
    )
    return any(marker in text for marker in revenue_markers) and any(
        marker in text for marker in conflict_markers
    )


def _revenue_points(revenue: RevenueAssessment) -> int:
    if revenue.reported_value is not None:
        currency = revenue.reported_currency.casefold()
        value = float(revenue.reported_value)
        if currency in ("eur", "€") and value >= 10_000_000:
            return 15
        if currency in ("usd", "$") and value >= 10_000_000:
            return 13
        return 6 if value > 0 else 0
    text = revenue.estimated_range_eur.replace(",", "").casefold()
    numbers = [float(value) for value in re.findall(r"\d+(?:\.\d+)?", text)]
    multiplier = 1_000_000 if "million" in text or "m" in text else 1
    if numbers and max(numbers) * multiplier >= 10_000_000:
        return 12 if revenue.confidence == "high" else 9
    return 3 if numbers else 0


def score_triage(raw: Dict[str, Any], country: str, revenue: RevenueAssessment) -> Tuple[int, Dict[str, int]]:
    """Build the legacy inbound compatibility score.

    FUTURE AGENT HOOK — replace with explained, comparative inbound judgment.
    The score remains populated for schema/export compatibility and is not the
    authority used by the relative shortlist.
    """
    presence = str(raw.get("china_presence", "unclear")).casefold()
    presence_points = {
        "absent": 15,
        "distributor": 12,
        "retailer": 12,
        "office": 8,
        "unclear": 5,
        "factory": 2,
        "established operations": 0,
        "established": 0,
    }.get(presence, 5)
    signal = str(raw.get("china_expansion_signal", "none")).casefold()
    expansion_points = 20 if signal == "strong" else 10 if signal in ("medium", "weak") else 0
    confidence = str(raw.get("evidence_confidence", "low")).casefold()
    confidence_points = {"high": 10, "medium": 5, "low": 0}.get(confidence, 0)
    components = {
        "market_fit": _bounded(raw.get("market_fit_score"), 30),
        "expansion_signal": expansion_points,
        "revenue_capacity": _revenue_points(revenue),
        "china_presence_white_space": presence_points,
        "altios_coverage": 10 if country.casefold().strip() in ALTIOS_COUNTRIES else 0,
        "evidence_confidence": confidence_points,
    }
    return sum(components.values()), components


def tier_for_score(score: int) -> ResearchTier:
    """Map a legacy score into the historical A/B/C storage field only."""
    return ResearchTier.A if score >= 70 else ResearchTier.B if score >= 45 else ResearchTier.C


def _relative_decision_key(
    triage: CompanyTriage,
) -> Tuple[int, int, int, int, int, int, int]:
    """Order companies within one direction by expansion usefulness.

    Expansion suitability is deliberately the first gate. Contact readiness is
    valuable only after there is an observed or plausible expansion opportunity;
    a well-sourced CEO page must not outrank an actual expansion clue by itself.

    FUTURE AGENT HOOK — comparative qualification:
    Replace this provisional tuple with a run-level reviewer that sees all
    companies, explains pairwise/relative priorities, and returns a reversible
    ordering. Keep the first two evidence/actionability gates as safeguards.
    """
    contacts = [
        contact for contact in triage.key_contacts
        if contact.get("verification_status") != "rejected"
    ]
    verified_contacts = [
        contact for contact in contacts
        if _is_verified_named_contact(contact)
    ]
    primary_contacts = [
        contact for contact in contacts
        if contact.get("priority") == "primary"
        and str(contact.get("name") or "").strip()
    ]
    demands = triage.overseas_demand_analysis
    cited_demands = [demand for demand in demands if demand.get("evidence_urls")]
    disposition = str(
        triage.qualification_judgment.get("recommended_disposition") or ""
    ).strip().lower()
    judgment_level = {
        "engage": 3,
        "research_more": 2,
        "monitor": 1,
        "not_current_fit": 0,
    }.get(disposition, 0)
    if triage.track == ResearchTrack.CHINA_TO_OVERSEAS:
        outbound = triage.outbound_evidence
        next_steps = _complete_outbound_rows(outbound, "next_steps", ("action", "country"))
        interventions = _complete_outbound_rows(
            outbound, "intervention_needs", ("need", "country", "service")
        )
        strategies = _complete_outbound_rows(
            outbound, "strategy_signals", ("claim", "target_countries")
        )
        activities = _complete_outbound_rows(
            outbound, "foreign_activities", ("activity", "activity_type", "country")
        )
        direct_company_demands = [
            demand for demand in cited_demands if demand.get("basis") in {"company_evidence", "mixed"}
        ]
        if next_steps or interventions:
            expansion_level = 3
        elif strategies or direct_company_demands:
            expansion_level = 2
        elif activities or triage.overseas_expansion_signals:
            expansion_level = 1
        else:
            expansion_level = 0
        serviceable = int(bool(interventions or direct_company_demands))
        return (
            expansion_level,
            serviceable,
            max(judgment_level, min(3, len(next_steps) + len(interventions))),
            len(strategies) + len(direct_company_demands) + len(activities),
            len(verified_contacts),
            len(primary_contacts),
            len(triage.evidence_urls),
        )
    supported_opportunities = [
        opportunity for opportunity in triage.opportunities if opportunity.evidence_urls
    ]
    direct_company_demands = [
        demand for demand in cited_demands if demand.get("basis") in {"company_evidence", "mixed"}
    ]
    observed_steps = [
        step for step in triage.recommended_next_steps
        if step.get("basis") == "company_evidence" and step.get("evidence_urls")
    ]
    signal = str(triage.china_expansion_signal or "none").strip().lower()
    if signal == "strong" or observed_steps:
        expansion_level = 3
    elif signal in {"medium", "moderate", "weak"} or direct_company_demands:
        expansion_level = 2
    elif supported_opportunities:
        expansion_level = 1
    else:
        expansion_level = 0
    serviceable = int(bool(supported_opportunities or direct_company_demands or observed_steps))
    return (
        expansion_level,
        serviceable,
        max(judgment_level, min(3, len(observed_steps) + len(direct_company_demands))),
        len(supported_opportunities),
        len(verified_contacts),
        len(primary_contacts),
        len(triage.evidence_urls),
    )


def _fair_relative_selection(
    items: List[Tuple[AgentContext, RawExhibitor, CompanyTriage]], limit: int
) -> List[Tuple[AgentContext, RawExhibitor, CompanyTriage]]:
    """Select within each direction, then interleave the two ranked lists.

    This prevents one direction from consuming a shared verification/finalist
    budget merely because its signal tuple has different semantics. Unknown-
    direction records are intentionally excluded until identity is resolved.
    """
    if limit <= 0:
        return []
    groups: Dict[ResearchTrack, List[Tuple[AgentContext, RawExhibitor, CompanyTriage]]] = {
        ResearchTrack.CHINA_TO_OVERSEAS: [],
        ResearchTrack.FOREIGN_TO_CHINA: [],
    }
    for item in items:
        track = item[2].track
        if track in groups:
            groups[track].append(item)
    for rows in groups.values():
        rows.sort(key=lambda item: _relative_decision_key(item[2]), reverse=True)

    selected: List[Tuple[AgentContext, RawExhibitor, CompanyTriage]] = []
    track_order = (ResearchTrack.CHINA_TO_OVERSEAS, ResearchTrack.FOREIGN_TO_CHINA)
    offsets = {track: 0 for track in track_order}
    while len(selected) < limit:
        added = False
        for track in track_order:
            rows = groups[track]
            offset = offsets[track]
            if offset < len(rows) and len(selected) < limit:
                selected.append(rows[offset])
                offsets[track] = offset + 1
                added = True
        if not added:
            break
    return selected


def triage_from_response(
    raw_name: str,
    response: Dict[str, Any],
    allow_verified_contacts: bool = False,
) -> CompanyTriage:
    """Convert provider JSON into the canonical, sanitized company contract."""
    confirmed = str(response.get("confirmed_name") or raw_name).strip()
    country = str(response.get("country") or "Unknown").strip()
    website = str(response.get("website") or "").strip()
    revenue_input = response.get("revenue") if isinstance(response.get("revenue"), dict) else {}
    revenue_raw = _normalize_reported_revenue(revenue_input)
    historical_values = _historical_revenue_values(revenue_raw.get("historical_values"))
    historical_range, historical_method, historical_scope = _historical_revenue_estimate(
        historical_values
    )
    revenue_urls = _valid_urls(
        _strings(revenue_raw.get("evidence_urls"))
        + [revenue_raw.get("source_url")]
        + [row.get("evidence_url") for row in historical_values]
    )
    reported_value = revenue_raw.get("reported_value")
    try:
        reported_value = float(reported_value) if reported_value not in (None, "") else None
    except (TypeError, ValueError):
        reported_value = None
    reported_year = revenue_raw.get("reported_year")
    try:
        reported_year = int(reported_year) if reported_year not in (None, "") else None
    except (TypeError, ValueError):
        reported_year = None
    revenue = RevenueAssessment(
        reported_value=reported_value,
        reported_currency=str(revenue_raw.get("reported_currency") or ""),
        reported_year=reported_year,
        reported_period=str(revenue_raw.get("reported_period") or revenue_raw.get("period_type") or "").strip().lower(),
        source_value=revenue_raw.get("source_value"),
        source_unit=str(revenue_raw.get("source_unit") or "").strip(),
        source_quote=str(revenue_raw.get("source_quote") or "").strip(),
        source_title=str(revenue_raw.get("source_title") or "").strip(),
        source_url=str(revenue_raw.get("source_url") or "").strip(),
        verification_status=str(revenue_raw.get("verification_status") or "unverified").strip().lower(),
        calculation=str(revenue_raw.get("calculation") or "").strip(),
        estimated_range_eur=str(revenue_raw.get("estimated_range_eur") or "Unknown"),
        confidence=str(revenue_raw.get("confidence") or "low").lower(),
        no_public_revenue=bool(revenue_raw.get("no_public_revenue", reported_value is None)),
        evidence_urls=revenue_urls,
        scope=str(revenue_raw.get("scope") or historical_scope or "").strip(),
        estimation_method=str(
            revenue_raw.get("estimation_method") or historical_method or ""
        ).strip(),
        historical_values=historical_values,
    )
    if revenue.reported_value is not None and (
        revenue.no_public_revenue or not revenue.evidence_urls or not revenue.reported_currency
    ):
        # An exact figure is never retained without a public source.
        revenue.reported_value = None
        revenue.reported_currency = ""
        revenue.reported_year = None
        revenue.verification_status = "unverified"
        revenue.no_public_revenue = True
    if _has_revenue_conflict(response):
        revenue.reported_value = None
        revenue.reported_currency = ""
        revenue.reported_year = None
        revenue.verification_status = "conflict"
        revenue.no_public_revenue = True
        revenue.estimated_range_eur = historical_range
        revenue.estimation_method = historical_method or (
            "Conflicting reported revenue was removed; no supported multi-year estimate is available."
        )
        revenue.scope = historical_scope or revenue.scope
    elif revenue.reported_value is None and historical_range != "Unknown":
        revenue.estimated_range_eur = historical_range
        revenue.estimation_method = historical_method
        revenue.scope = historical_scope or revenue.scope
    if revenue.reported_value is not None:
        eligible_urls = [url for url in revenue.evidence_urls if _eligible_revenue_url(url)]
        proposed_revenue_confidence = str(
            revenue_raw.get("confidence") or ""
        ).strip().lower()
        if revenue.verification_status == "verified" and eligible_urls:
            revenue.confidence = (
                proposed_revenue_confidence
                if proposed_revenue_confidence in {"high", "medium", "low"}
                else "high" if len(eligible_urls) >= 2 else "medium"
            )
        else:
            revenue.confidence = "low"
    else:
        revenue.confidence = "low"
    products: List[CompanyProduct] = []
    for index, item in enumerate(response.get("products", []) if isinstance(response.get("products"), list) else []):
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict) or not str(item.get("name", "")).strip():
            continue
        name = str(item["name"]).strip()
        products.append(
            CompanyProduct(
                product_id=str(item.get("product_id") or _slug(name, "product-%s" % (index + 1))),
                name=name,
                category=str(item.get("category") or ""),
                description=str(item.get("description") or ""),
                evidence_urls=_strings(item.get("evidence_urls")),
            )
        )
    opportunities: List[ProductOpportunity] = []
    allowed_ids = {product.product_id for product in products}
    for index, item in enumerate(response.get("opportunities", []) if isinstance(response.get("opportunities"), list) else []):
        if not isinstance(item, dict):
            continue
        name = str(item.get("product_name") or "").strip()
        product_id = str(item.get("product_id") or _slug(name, "opportunity-%s" % (index + 1)))
        if allowed_ids and product_id not in allowed_ids:
            match = next((product for product in products if product.name.casefold() == name.casefold()), None)
            product_id = match.product_id if match else product_id
        opportunity = ProductOpportunity(
                product_id=product_id,
                product_name=name or product_id,
                market_gap=str(item.get("market_gap") or ""),
                differentiators=_strings(item.get("differentiators")),
                value_chain_fit=_strings(item.get("value_chain_fit")),
                fit_score=0,
                confidence="low",
                outreach_angle=str(item.get("outreach_angle") or ""),
                evidence_urls=_strings(item.get("evidence_urls")),
                evidence_gaps=_strings(item.get("evidence_gaps")),
            )
        opportunity.confidence, opportunity.confidence_basis = _opportunity_confidence(
            item.get("confidence"), opportunity.evidence_urls, opportunity.evidence_gaps
        )
        opportunities.append(opportunity)
    confidence_order = {"high": 2, "medium": 1, "low": 0}
    opportunities = sorted(
        opportunities,
        key=lambda item: (
            confidence_order.get(item.confidence, 0),
            len(_valid_urls(item.evidence_urls)),
        ),
        reverse=True,
    )[:3]
    track = (
        ResearchTrack.CHINA_TO_OVERSEAS
        if _is_chinese_country(country)
        else ResearchTrack.UNKNOWN if country.casefold() in ("", "unknown")
        else ResearchTrack.FOREIGN_TO_CHINA
    )
    outbound_evidence = _normalize_outbound_evidence(response)
    outbound_urls = _outbound_evidence_urls(outbound_evidence)
    key_contacts = _normalize_key_contacts(
        response.get("key_contacts"), allow_verified_status=allow_verified_contacts
    )
    overseas_demand_analysis = _normalize_overseas_demands(
        response.get("overseas_demand_analysis")
    )
    recommended_next_steps = _normalize_recommended_steps(
        response.get("recommended_next_steps")
    )
    qualification_judgment = _normalize_qualification_judgment(
        response.get("qualification_judgment")
    )
    # Contact, industry-demand, and analyst-recommendation citations remain on
    # their own rows.  They must not inflate the confidence of the underlying
    # company qualification or satisfy its company-evidence safeguard.
    evidence_response = dict(response)
    evidence_response["evidence_urls"] = _valid_urls(
        _strings(response.get("evidence_urls")) + outbound_urls
    )
    evidence_confidence, confidence_basis = _evidence_confidence(
        evidence_response, website, products, opportunities, revenue,
        require_revenue=track != ResearchTrack.CHINA_TO_OVERSEAS,
    )
    normalized_response = dict(response)
    normalized_response["market_fit_score"] = _opportunity_market_fit(opportunities)
    normalized_response["evidence_confidence"] = evidence_confidence
    classification_override: Optional[str] = None
    if track == ResearchTrack.CHINA_TO_OVERSEAS:
        score, components, classification_override = score_outbound(
            normalized_response, website, outbound_evidence
        )
        algorithm = "outbound_expansion_readiness"
        tier_rule = (
            "A: 70+ with a supported expansion mandate and clear Altios intervention opportunity; B: 45-69; "
            "C: below 45. A C-tier company can still enter the preliminary human-review queue when overseas signals "
            "are plausible but incomplete. Existing operations in one country do not reduce whitespace in a different cited target country."
        )
    else:
        score, components = score_triage(normalized_response, country, revenue)
        algorithm = "inbound_china_market_entry"
        tier_rule = "A: 70 or above; B: 45-69; C: below 45."
    company_evidence_urls = _valid_urls(
        _strings(response.get("evidence_urls")) + outbound_urls
    )
    evidence_gaps = _strings(response.get("evidence_gaps"))
    contact_gap = "No public named decision-maker contact was verified; use the official company contact channel."
    evidence_gaps = [
        gap for gap in evidence_gaps
        if not str(gap).startswith((
            "No public decision-maker contact", "No public named decision-maker contact",
        ))
    ]
    if not any(_is_verified_named_contact(contact) for contact in key_contacts):
        evidence_gaps.append(contact_gap)
    triage = CompanyTriage(
        company_name=raw_name,
        confirmed_name=confirmed,
        country=country,
        website=website,
        track=track,
        tier=tier_for_score(score),
        score=score,
        score_components=components,
        products=products,
        opportunities=opportunities,
        revenue=revenue,
        china_presence=str(response.get("china_presence") or "unclear").lower(),
        china_expansion_signal=str(response.get("china_expansion_signal") or "none").lower(),
        overseas_expansion_signals=_strings(response.get("overseas_expansion_signals")),
        altios_covered=country.casefold().strip() in ALTIOS_COUNTRIES,
        evidence_confidence=evidence_confidence,
        evidence_urls=company_evidence_urls,
        evidence_gaps=list(dict.fromkeys(evidence_gaps)),
        outbound_evidence=outbound_evidence,
        qualification_judgment=qualification_judgment,
        confidence_basis=confidence_basis,
        classification_basis={
            "algorithm": algorithm,
            "total_score": score,
            "tier_rule": tier_rule,
            "components": components,
            "legacy_score_only": True,
            "legacy_score_note": (
                "Retained for database and export compatibility; it does not have final decision authority."
            ),
            "decision_authority": "human_or_future_qualification_agent",
            "heuristic_role": "provisional_ordering_only",
            "qualification_judgment": qualification_judgment,
            "future_agent_hook": {
                "name": "comparative_qualification_review",
                "input": "normalized triage, raw provider output, cited evidence, and peer companies in this run",
                "output": "relative disposition, company-specific reasoning, contradictions, and follow-up questions",
                "status": "not_implemented",
            },
            "outbound_evidence": outbound_evidence if track == ResearchTrack.CHINA_TO_OVERSEAS else {},
        },
        key_contacts=key_contacts,
        overseas_demand_analysis=overseas_demand_analysis,
        recommended_next_steps=recommended_next_steps,
    )
    if track == ResearchTrack.CHINA_TO_OVERSEAS:
        triage.classification_basis["preliminary_audit"] = outbound_preliminary_audit(
            normalized_response, website, outbound_evidence, score
        )
    if classification_override:
        triage.classification_basis["override"] = classification_override
    if (
        track != ResearchTrack.CHINA_TO_OVERSEAS
        and revenue.no_public_revenue
        and "No supported public revenue figure." not in triage.evidence_gaps
    ):
        triage.evidence_gaps.append("No supported public revenue figure.")
    if not triage.evidence_urls:
        triage.score = min(triage.score, 44)
        triage.tier = ResearchTier.C
        triage.evidence_gaps.append("No URL-backed company evidence; automatic escalation blocked.")
        triage.classification_basis["override"] = (
            "Tier C enforced because no company-level evidence URL was returned."
        )
        triage.classification_basis["total_score"] = triage.score
    for opportunity in triage.opportunities:
        wording = (opportunity.outreach_angle + " " + opportunity.market_gap).casefold()
        if any(token in wording for token in ("market leader", "dominant", "largest")):
            opportunity.outreach_angle = "Confirm the claimed market position before outreach."
            opportunity.evidence_gaps.append("Unsupported market superlative removed by deterministic review.")
    return triage


def merge_triage(current: CompanyTriage, response: Dict[str, Any]) -> CompanyTriage:
    merged = to_dict(current)
    replaceable_collections = {
        "key_contacts", "overseas_demand_analysis", "recommended_next_steps",
    }
    for key in (
        "confirmed_name", "country", "website", "revenue", "china_presence",
        "china_expansion_signal", "overseas_expansion_signals", "evidence_confidence",
        "evidence_urls", "evidence_gaps", "products", "opportunities", "outbound_evidence",
        "key_contacts", "overseas_demand_analysis", "recommended_next_steps",
        "qualification_judgment",
    ):
        if key in replaceable_collections and key in response and isinstance(response[key], list):
            # An explicit empty array is a verifier decision: all finder-stage
            # candidates were rejected. Missing keys still preserve prior data.
            merged[key] = response[key]
        elif response.get(key) not in (None, "", []):
            merged[key] = response[key]
    ambiguity_notes = _strings(response.get("ambiguity_notes"))
    if ambiguity_notes:
        merged["evidence_gaps"] = list(
            dict.fromkeys(_strings(merged.get("evidence_gaps")) + ambiguity_notes)
        )
    result = triage_from_response(
        current.company_name, merged, allow_verified_contacts=True
    )
    result.verified = True
    result.status = "verified"
    return result


class OutboundResearchPipeline:
    """Live research pipeline with explicit global budgets and ranking gates."""

    def __init__(
        self,
        store: ResearchStore,
        tools: ToolBundle,
        doubao: DoubaoResearchClient,
        kimi: LLMClient,
        max_workers: int = 4,
        max_foreign_verifications: int = 100,
        max_kimi_finalists: int = 50,
        max_product_clusters: int = 5,
        reasoning_effort: str = "adaptive",
        company_cache_days: int = 30,
        market_brief_cache_days: int = 90,
        news_cache_days: int = 7,
        supervisor_enabled: bool = True,
        supervisor_max_rounds: int = 60,
        supervisor_max_reruns: int = 3,
    ):
        self.store = store
        self.tools = tools
        self.doubao = doubao
        self.kimi = kimi
        self.max_workers = max(1, max_workers)
        self.max_foreign_verifications = max(0, max_foreign_verifications)
        self.max_kimi_finalists = max(0, max_kimi_finalists)
        self.max_product_clusters = max(1, min(5, max_product_clusters))
        self.reasoning_effort = reasoning_effort
        self.company_cache_days = max(1, company_cache_days)
        self.market_brief_cache_days = max(1, market_brief_cache_days)
        self.news_cache_days = max(1, news_cache_days)
        self.supervisor_enabled = supervisor_enabled
        self.supervisor_max_rounds = max(3, supervisor_max_rounds)
        self.supervisor_max_reruns = max(1, supervisor_max_reruns)
        self.agent_0 = ExhibitionInformationAgent(tools)
        self.agent_1 = ExhibitorDiscoveryAgent(tools, kimi)

    async def run(
        self,
        exhibitions: List[ExhibitionInput],
        mode: str = "live",
        job_id: Optional[str] = None,
        manual_company_names: Optional[List[str]] = None,
    ) -> str:
        """Run every exhibition sequentially and return the persistent job ID."""
        if not exhibitions:
            raise ValueError("At least one exhibition is required")
        job_id = job_id or self.store.create_job(len(exhibitions), mode)
        self.store.update_job(job_id, RunStatus.RUNNING.value)
        try:
            if self.supervisor_enabled and isinstance(self.kimi, KimiLLM):
                await self._run_with_supervisor(
                    job_id, exhibitions, manual_company_names
                )
            else:
                for item in exhibitions:
                    await self._run_exhibition(job_id, item, manual_company_names)
            failed = int((self.store.get_job(job_id) or {}).get("failed_company_count", 0))
            self.store.update_job(
                job_id,
                RunStatus.COMPLETED.value,
                "%s company triage(s) failed" % failed if failed else None,
            )
            return job_id
        except Exception as exc:
            self.store.update_job(job_id, RunStatus.FAILED.value, str(exc))
            raise

    async def _run_with_supervisor(
        self,
        job_id: str,
        exhibitions: List[ExhibitionInput],
        manual_company_names: Optional[List[str]],
    ) -> None:
        """Run one Kimi supervisor as an enforceable deliverable-quality gate.

        Kimi can inspect every persisted deliverable and selectively rerun the
        market, company-research, verification, revenue-validation, or finalist
        tool. Each handler preserves raw output and usage before updating the
        normalized current record. Deterministic safeguards still own citation
        validity and prevent the supervisor from declaring a broken record
        qualified merely by saying so.
        """
        completed: Dict[int, str] = {}
        attempted: set = set()
        stage_errors: Dict[int, str] = {}
        rerun_counts: Dict[Tuple[str, str], int] = {}
        rerun_log: List[Dict[str, Any]] = []
        company_revision: Dict[str, int] = {}
        inspected_revision: Dict[str, int] = {}
        quality_audit: Dict[str, Any] = {}

        def parse_index(arguments: Dict[str, Any]) -> int:
            try:
                index = int(arguments.get("exhibition_index"))
            except (TypeError, ValueError) as exc:
                raise ValueError("exhibition_index must be an integer") from exc
            if index < 0 or index >= len(exhibitions):
                raise ValueError("exhibition_index is outside this job")
            return index

        def load_company(company_id: Any) -> Dict[str, Any]:
            detail = self.store.get_company_detail(str(company_id or ""))
            if not detail or detail.get("job_id") != job_id:
                raise ValueError("company_id is outside this job")
            return detail

        def load_triage(detail: Dict[str, Any]) -> CompanyTriage:
            payload = detail.get("triage_json")
            if not isinstance(payload, dict):
                raise ValueError("Company does not yet have a research deliverable")
            triage = triage_from_response(
                str(detail.get("raw_name") or ""), payload, allow_verified_contacts=True
            )
            triage.status = str(payload.get("status") or triage.status)
            triage.verified = bool(payload.get("verified", triage.verified))
            triage.finalist = bool(payload.get("finalist", triage.finalist))
            return triage

        def context_for(detail: Dict[str, Any]) -> AgentContext:
            return AgentContext(job_id, str(detail["exhibition_id"]), str(detail["id"]))

        def item_for(detail: Dict[str, Any]) -> ExhibitionInput:
            return ExhibitionInput(
                str(detail.get("exhibition_name") or ""),
                int(detail.get("exhibition_year") or 0),
                str(detail.get("exhibition_industry") or ""),
            )

        def raw_for(detail: Dict[str, Any]) -> RawExhibitor:
            raw = detail.get("raw_exhibitor_json") or {}
            return RawExhibitor(
                company_name=str(raw.get("company_name") or detail.get("raw_name") or ""),
                country=str(raw.get("country") or ""),
                booth=str(raw.get("booth") or ""),
                category=str(raw.get("category") or ""),
                description=str(raw.get("description") or ""),
                website=str(raw.get("website") or ""),
                source_url=str(raw.get("source_url") or ""),
            )

        def focused_research_for(detail: Dict[str, Any]) -> List[Dict[str, Any]]:
            """Return preserved supervisor-initiated research for downstream agents.

            Focused research is append-only evidence, not an automatic fact
            update. A specialist rerun must still reconcile it against the
            current deliverable and normal citation safeguards.
            """
            rows: List[Dict[str, Any]] = []
            for artifact in detail.get("artifacts", []):
                if str(artifact.get("stage") or "") != "supervisor_focused_research":
                    continue
                payload = artifact.get("payload_json")
                if isinstance(payload, dict):
                    rows.append(payload)
            return rows[-6:]

        def reserve_rerun(tool_name: str, target_id: str, arguments: Dict[str, Any]) -> None:
            key = (tool_name, target_id)
            count = rerun_counts.get(key, 0)
            if count >= self.supervisor_max_reruns:
                raise RuntimeError(
                    "%s already reached its safe rerun limit (%s) for this target"
                    % (tool_name, self.supervisor_max_reruns)
                )
            rerun_counts[key] = count + 1
            rerun_log.append({
                "tool": tool_name,
                "target_id": target_id,
                "attempt": count + 1,
                "reason": str(arguments.get("reason") or "").strip(),
                "focus_areas": _strings(arguments.get("focus_areas")),
            })

        def bump_revision(company_id: str) -> None:
            company_revision[company_id] = company_revision.get(company_id, 0) + 1

        def save_kimi_usage(
            context: AgentContext, operation: str, response: Dict[str, Any]
        ) -> Dict[str, Any]:
            clean = dict(response)
            usage_raw = clean.pop("__provider_usage__", {})
            if usage_raw:
                input_tokens = int(
                    usage_raw.get("prompt_tokens", usage_raw.get("input_tokens", 0)) or 0
                )
                output_tokens = int(
                    usage_raw.get("completion_tokens", usage_raw.get("output_tokens", 0)) or 0
                )
                self.store.save_usage(
                    context,
                    ProviderUsage(
                        provider="kimi",
                        operation=operation,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        estimated_cost_usd=round(
                            input_tokens * 3.0 / 1_000_000
                            + output_tokens * 15.0 / 1_000_000,
                            6,
                        ),
                    ),
                )
            return clean

        def company_summary(exhibition_id: str) -> List[Dict[str, Any]]:
            rows = [
                row for row in self.store.list_companies(job_id)
                if row.get("exhibition_id") == exhibition_id
            ]
            summaries: List[Dict[str, Any]] = []
            for row in rows:
                payload = row.get("triage_json")
                quality: Dict[str, Any]
                if isinstance(payload, dict):
                    try:
                        detail = self.store.get_company_detail(str(row.get("id"))) or row
                        quality = _deliverable_quality_snapshot(load_triage(detail))
                    except Exception as exc:
                        quality = {
                            "status": "rerun_required",
                            "critical_issue_count": 1,
                            "warning_count": 0,
                            "critical_issues": [{
                                "code": "deliverable_unreadable",
                                "message": str(exc),
                                "suggested_tool": "rerun_company_research",
                            }],
                            "warnings": [],
                        }
                else:
                    quality = {
                        "status": "rerun_required",
                        "critical_issue_count": 1,
                        "warning_count": 0,
                        "critical_issues": [{
                            "code": "research_output_missing",
                            "message": "No normalized company research deliverable exists.",
                            "suggested_tool": "rerun_company_research",
                        }],
                        "warnings": [],
                    }
                summaries.append({
                    "company_id": row.get("id"),
                    "name": row.get("confirmed_name") or row.get("raw_name"),
                    "status": row.get("research_status"),
                    "track": (payload or {}).get("track"),
                    "qualification_judgment": (payload or {}).get(
                        "qualification_judgment", {}
                    ),
                    "quality": quality,
                    "revision": company_revision.get(str(row.get("id")), 0),
                    "fully_inspected_after_last_rerun": inspected_revision.get(
                        str(row.get("id")), -1
                    ) >= company_revision.get(str(row.get("id")), 0),
                })
            return summaries

        async def inspect_job(_arguments: Dict[str, Any]) -> Dict[str, Any]:
            return {
                "ok": True,
                "job": self.store.get_job(job_id),
                "exhibitions": [
                    {"index": index, **to_dict(item)}
                    for index, item in enumerate(exhibitions)
                ],
                "completed_indices": sorted(completed),
                "attempted_indices": sorted(attempted),
                "stage_errors": stage_errors,
                "quality_audit_submitted": bool(quality_audit),
                "quality_standard": {
                    "minimum": "Every deliverable is inspected after its latest rerun.",
                    "qualified": "No critical quality issue remains.",
                    "uncertainty": "Unresolved material issues are labelled for human review, never hidden.",
                    "history": "All rerun outputs are appended; previous artifacts are preserved.",
                },
            }

        async def run_exhibition(arguments: Dict[str, Any]) -> Dict[str, Any]:
            index = parse_index(arguments)
            if index in completed:
                return {
                    "ok": True,
                    "already_completed": True,
                    "exhibition_index": index,
                    "exhibition_id": completed[index],
                }
            if index in attempted:
                return {
                    "ok": False,
                    "already_attempted": True,
                    "exhibition_index": index,
                    "error": stage_errors.get(index, "The prior attempt did not complete."),
                }
            attempted.add(index)
            before_ids = {row["id"] for row in self.store.list_exhibitions(job_id)}
            try:
                await self._run_exhibition(
                    job_id, exhibitions[index], manual_company_names
                )
            except Exception as exc:
                stage_errors[index] = str(exc)
                raise
            after = self.store.list_exhibitions(job_id)
            created = [row for row in after if row["id"] not in before_ids]
            if not created:
                message = "Exhibition pipeline returned without a persisted exhibition"
                stage_errors[index] = message
                raise RuntimeError(message)
            exhibition_id = created[-1]["id"]
            completed[index] = exhibition_id
            self.store.add_event(
                AgentContext(job_id, exhibition_id),
                "kimi_job_supervisor",
                "info",
                "supervised_exhibition_completed",
                "Kimi supervisor completed exhibition pipeline index %s" % index,
            )
            summaries = company_summary(exhibition_id)
            for row in summaries:
                company_revision.setdefault(str(row["company_id"]), 0)
            return {
                "ok": True,
                "exhibition_index": index,
                "exhibition_id": exhibition_id,
                "company_count": len(summaries),
                "completed_company_count": sum(
                    row.get("status") == RunStatus.COMPLETED.value for row in summaries
                ),
                "failed_company_count": sum(
                    row.get("status") == RunStatus.FAILED.value for row in summaries
                ),
            }

        async def inspect_results(arguments: Dict[str, Any]) -> Dict[str, Any]:
            index = parse_index(arguments)
            exhibition_id = completed.get(index)
            if not exhibition_id:
                return {
                    "ok": False,
                    "exhibition_index": index,
                    "error": "Run this exhibition pipeline before inspecting it.",
                }
            return {
                "ok": True,
                "exhibition_index": index,
                "exhibition_id": exhibition_id,
                "companies": company_summary(exhibition_id),
            }

        async def inspect_company(arguments: Dict[str, Any]) -> Dict[str, Any]:
            detail = load_company(arguments.get("company_id"))
            company_id = str(detail["id"])
            inspected_revision[company_id] = company_revision.get(company_id, 0)
            relevant_stages = {
                "company_triage_provider_output",
                "company_verification_provider_output",
                "finalist_review_provider_output",
                "quality_rerun_company_research_provider_output",
                "quality_rerun_company_verification_provider_output",
                "quality_rerun_finalist_review_provider_output",
                "supervisor_focused_research",
                "source_collection",
            }
            latest_artifacts: Dict[str, Any] = {}
            for artifact in detail.get("artifacts", []):
                stage = str(artifact.get("stage") or "")
                if stage in relevant_stages:
                    latest_artifacts[stage] = artifact.get("payload_json")
            sources = []
            for source in detail.get("source_documents", [])[-12:]:
                sources.append({
                    "url": source.get("url"),
                    "title": source.get("title"),
                    "date": source.get("document_date"),
                    "retrieval_error": source.get("retrieval_error"),
                    "text_excerpt": str(source.get("extracted_text") or "")[:1600],
                })
            result = {
                "ok": True,
                "company_id": company_id,
                "latest_raw_outputs": latest_artifacts,
                "retrieved_sources": sources,
                "revision": company_revision.get(company_id, 0),
                "reruns": [row for row in rerun_log if row["target_id"] == company_id],
                "supervisor_focused_research": focused_research_for(detail),
            }
            if isinstance(detail.get("triage_json"), dict):
                triage = load_triage(detail)
                result["company"] = to_dict(triage)
                result["quality"] = _deliverable_quality_snapshot(triage)
            else:
                result["company"] = {
                    "company_name": detail.get("raw_name"),
                    "research_status": detail.get("research_status"),
                    "research_error": detail.get("research_error"),
                }
                result["quality"] = {
                    "status": "rerun_required",
                    "critical_issue_count": 1,
                    "warning_count": 0,
                    "critical_issues": [{
                        "code": "research_output_missing",
                        "message": "No normalized company research deliverable exists.",
                        "suggested_tool": "rerun_company_research",
                    }],
                    "warnings": [],
                }
            self.store.add_event(
                context_for(detail),
                "kimi_job_supervisor",
                "info",
                "supervisor_company_inspected",
                "Kimi supervisor inspected %s at revision %s"
                % (
                    detail.get("confirmed_name") or detail.get("raw_name"),
                    company_revision.get(company_id, 0),
                ),
                {
                    "tool": "inspect_company_deliverable",
                    "revision": company_revision.get(company_id, 0),
                    "quality": result.get("quality", {}),
                },
            )
            return result

        async def research_company_question(arguments: Dict[str, Any]) -> Dict[str, Any]:
            """Let the supervisor open a narrow, independent web-research angle."""
            detail = load_company(arguments.get("company_id"))
            company_id = str(detail["id"])
            question = str(arguments.get("question") or "").strip()
            if not question:
                raise ValueError("question is required")
            try:
                search_budget = int(arguments.get("search_budget", 1))
            except (TypeError, ValueError) as exc:
                raise ValueError("search_budget must be 1, 2, or 3") from exc
            if search_budget not in (1, 2, 3):
                raise ValueError("search_budget must be 1, 2, or 3")
            purpose = str(arguments.get("purpose") or "opportunity_discovery").strip()
            reason = str(arguments.get("reason") or "").strip()
            target_countries = _strings(arguments.get("target_countries"))
            reserve_rerun("research_company_question", company_id, arguments)
            bump_revision(company_id)
            context = context_for(detail)
            current = load_triage(detail) if isinstance(detail.get("triage_json"), dict) else None
            self.store.add_event(
                context,
                "kimi_job_supervisor",
                "info",
                "supervisor_focused_research_started",
                "Supervisor opened focused research: %s" % question,
                {
                    "tool": "research_company_question",
                    "purpose": purpose,
                    "question": question,
                    "target_countries": target_countries,
                    "search_budget": search_budget,
                    "reason": reason,
                },
            )
            collected: List[Dict[str, Any]] = []
            for number in range(search_budget):
                response, usage = await self.doubao.complete_json(
                    "supervisor_focused_research",
                    "Research only the supervisor's focused question for this company. Exercise independent "
                    "commercial judgment and search beyond the current framing when useful. Return "
                    "{answer, opportunity_signals, countries_mentioned, decision_makers_or_contact_routes, "
                    "next_steps, limitations, evidence_urls, evidence_gaps}. Every factual claim must be "
                    "supported by a returned public URL. Distinguish established foreign operations from a "
                    "new market, next operating step, localization gap, or Altios-addressable mandate. Do not "
                    "rewrite the full company record and do not treat missing search results as negative evidence.",
                    {
                        "company": to_dict(current) if current else to_dict(raw_for(detail)),
                        "exhibition": to_dict(item_for(detail)),
                        "purpose": purpose,
                        "question": question,
                        "target_countries": target_countries,
                        "supervisor_reason": reason,
                        "search_number": number + 1,
                        "prior_results": collected,
                    },
                    use_search=True,
                    thinking=refinement_thinking(self.reasoning_effort, True),
                )
                collected.append(response)
                self.store.save_usage(context, usage)
                self.store.add_event(
                    context,
                    "kimi_job_supervisor",
                    "info",
                    "supervisor_focused_research_progress",
                    "Focused research completed search %s of %s" % (number + 1, search_budget),
                    {"tool": "research_company_question", "question": question},
                )
            artifact = {
                "purpose": purpose,
                "question": question,
                "target_countries": target_countries,
                "reason": reason,
                "search_budget": search_budget,
                "results": collected,
                "integration_status": "awaiting_specialist_reconciliation",
            }
            self.store.save_artifact(context, "supervisor_focused_research", artifact)
            self.store.add_event(
                context,
                "kimi_job_supervisor",
                "info",
                "supervisor_focused_research_completed",
                "Supervisor saved focused research for specialist reconciliation",
                artifact,
            )
            return {
                "ok": True,
                "company_id": company_id,
                "focused_research": artifact,
                "next_required_action": (
                    "If findings materially affect the deliverable, call the narrowest relevant rerun tool, "
                    "then inspect the company again."
                ),
            }

        async def rerun_market_brief(arguments: Dict[str, Any]) -> Dict[str, Any]:
            index = parse_index(arguments)
            exhibition_id = completed.get(index)
            if not exhibition_id:
                raise ValueError("Run the exhibition pipeline before rerunning its market brief")
            reserve_rerun("rerun_market_brief", exhibition_id, arguments)
            context = AgentContext(job_id, exhibition_id)
            brief = await self._market_brief(
                context,
                exhibitions[index],
                self.max_product_clusters,
                force_refresh=True,
            )
            self.store.add_event(
                context,
                "kimi_job_supervisor",
                "info",
                "quality_rerun_completed",
                "Supervisor refreshed the market brief: %s" % arguments.get("reason", ""),
                {"tool": "rerun_market_brief", "focus_areas": arguments.get("focus_areas", [])},
            )
            return {"ok": True, "exhibition_id": exhibition_id, "market_brief": to_dict(brief)}

        async def rerun_company_research(arguments: Dict[str, Any]) -> Dict[str, Any]:
            detail = load_company(arguments.get("company_id"))
            company_id = str(detail["id"])
            reserve_rerun("rerun_company_research", company_id, arguments)
            bump_revision(company_id)
            context = context_for(detail)
            current = load_triage(detail) if isinstance(detail.get("triage_json"), dict) else None
            response, usage = await self.doubao.complete_json(
                "company_triage",
                self._triage_instructions()
                + " This is a supervisor-requested quality or opportunity rerun. Repair the specified defects, "
                "reconcile any supervisor_focused_research against its cited URLs, return the complete record, "
                "and preserve uncertainty where evidence remains unavailable.",
                {
                    "exhibition": to_dict(item_for(detail)),
                    "company": to_dict(raw_for(detail)),
                    "shared_market_brief": self.store.get_market_brief(str(detail["exhibition_id"])) or {},
                    "current_deliverable": to_dict(current) if current else None,
                    "supervisor_focused_research": focused_research_for(detail),
                    "quality_rerun_reason": str(arguments.get("reason") or ""),
                    "focus_areas": _strings(arguments.get("focus_areas")),
                },
                use_search=True,
                thinking=refinement_thinking(self.reasoning_effort, True),
            )
            self.store.save_artifact(
                context, "quality_rerun_company_research_provider_output", response
            )
            refined = triage_from_response(
                str(detail.get("raw_name") or ""), response, allow_verified_contacts=True
            )
            if current:
                original_verified, original_finalist, original_status = (
                    current.verified, current.finalist, current.status
                )
                refined = merge_triage(current, response)
                refined.verified = original_verified
                refined.finalist = original_finalist
                refined.status = original_status
            self._save_triage(context, refined)
            self.store.set_company_status(company_id, RunStatus.COMPLETED.value)
            self.store.save_usage(context, usage)
            self.store.add_event(
                context, "kimi_job_supervisor", "info", "quality_rerun_completed",
                "Supervisor reran broad company research: %s" % arguments.get("reason", ""),
                {"tool": "rerun_company_research", "focus_areas": arguments.get("focus_areas", [])},
            )
            return {"ok": True, "company_id": company_id, "quality": _deliverable_quality_snapshot(refined)}

        async def rerun_company_verification(arguments: Dict[str, Any]) -> Dict[str, Any]:
            detail = load_company(arguments.get("company_id"))
            company_id = str(detail["id"])
            reserve_rerun("rerun_company_verification", company_id, arguments)
            bump_revision(company_id)
            context = context_for(detail)
            current = load_triage(detail)
            response, usage = await self.doubao.complete_json(
                "company_verification",
                self._refinement_instructions()
                + " This is a supervisor-requested independent quality or opportunity rerun. Focus on the named "
                "gaps, independently verify any supervisor_focused_research, and return the complete corrected fields.",
                {
                    "current_triage": to_dict(current),
                    "supervisor_focused_research": focused_research_for(detail),
                    "verification_query": self._verification_query(current),
                    "quality_rerun_reason": str(arguments.get("reason") or ""),
                    "focus_areas": _strings(arguments.get("focus_areas")),
                },
                use_search=True,
                thinking=refinement_thinking(self.reasoning_effort, True),
            )
            self.store.save_artifact(
                context, "quality_rerun_company_verification_provider_output", response
            )
            refined = merge_triage(current, response)
            self._save_triage(context, refined)
            self.store.set_company_status(company_id, RunStatus.COMPLETED.value)
            self.store.save_usage(context, usage)
            self.store.add_event(
                context, "kimi_job_supervisor", "info", "quality_rerun_completed",
                "Supervisor reran independent company verification: %s" % arguments.get("reason", ""),
                {"tool": "rerun_company_verification", "focus_areas": arguments.get("focus_areas", [])},
            )
            return {"ok": True, "company_id": company_id, "quality": _deliverable_quality_snapshot(refined)}

        async def rerun_revenue_validation(arguments: Dict[str, Any]) -> Dict[str, Any]:
            detail = load_company(arguments.get("company_id"))
            company_id = str(detail["id"])
            reserve_rerun("rerun_revenue_validation", company_id, arguments)
            bump_revision(company_id)
            context = context_for(detail)
            validated = await self._validate_revenue_evidence(context, load_triage(detail))
            self._save_triage(context, validated)
            self.store.set_company_status(company_id, RunStatus.COMPLETED.value)
            self.store.add_event(
                context, "kimi_job_supervisor", "info", "quality_rerun_completed",
                "Supervisor reran claim-level revenue validation: %s" % arguments.get("reason", ""),
                {"tool": "rerun_revenue_validation", "focus_areas": arguments.get("focus_areas", [])},
            )
            return {"ok": True, "company_id": company_id, "revenue": to_dict(validated.revenue), "quality": _deliverable_quality_snapshot(validated)}

        async def rerun_finalist_review(arguments: Dict[str, Any]) -> Dict[str, Any]:
            detail = load_company(arguments.get("company_id"))
            company_id = str(detail["id"])
            reserve_rerun("rerun_finalist_review", company_id, arguments)
            bump_revision(company_id)
            context = context_for(detail)
            current = load_triage(detail)
            operation = (
                "outbound_finalist"
                if current.track == ResearchTrack.CHINA_TO_OVERSEAS
                else "inbound_finalist"
            )
            response = await self.kimi.complete_json(
                operation,
                "Perform a high-standard, company-specific final review of the supplied evidence. Return complete "
                "opportunities, evidence_gaps, and qualification_judgment. Repair the supervisor-named reasoning "
                "defects, reconcile focused-research findings only when their supplied URLs support them, discuss "
                "both support and limitations, preserve contradictions, and never add a fact or URL absent from "
                "the supplied record.",
                {
                    "company": to_dict(current),
                    "exhibition": to_dict(item_for(detail)),
                    "supervisor_focused_research": focused_research_for(detail),
                    "quality_rerun_reason": str(arguments.get("reason") or ""),
                    "focus_areas": _strings(arguments.get("focus_areas")),
                },
            )
            self.store.save_artifact(
                context, "quality_rerun_finalist_review_provider_output", response
            )
            clean = save_kimi_usage(context, operation, response)
            refined = merge_triage(current, clean)
            refined.finalist = True
            refined.verified = True
            refined.status = "finalist"
            self._save_triage(context, refined)
            self.store.set_company_status(company_id, RunStatus.COMPLETED.value)
            self.store.add_event(
                context, "kimi_job_supervisor", "info", "quality_rerun_completed",
                "Supervisor reran final analytical review: %s" % arguments.get("reason", ""),
                {"tool": "rerun_finalist_review", "focus_areas": arguments.get("focus_areas", [])},
            )
            return {"ok": True, "company_id": company_id, "quality": _deliverable_quality_snapshot(refined)}

        def persist_audit(entries: List[Dict[str, Any]], source: str) -> Dict[str, Any]:
            nonlocal quality_audit
            expected = {str(row["id"]) for row in self.store.list_companies(job_id)}
            received = [str(row.get("company_id") or "") for row in entries]
            if set(received) != expected or len(received) != len(expected):
                raise ValueError("Quality audit must contain every company exactly once")
            normalized: List[Dict[str, Any]] = []
            for entry in entries:
                company_id = str(entry.get("company_id") or "")
                detail = load_company(company_id)
                disposition = str(entry.get("disposition") or "").strip().lower()
                if disposition not in {
                    "qualified", "qualified_with_caveats", "human_review_required"
                }:
                    raise ValueError("Invalid quality disposition for %s" % company_id)
                reasoning = str(entry.get("reasoning") or "").strip()
                if not reasoning:
                    raise ValueError("Quality reasoning is required for %s" % company_id)
                if inspected_revision.get(company_id, -1) < company_revision.get(company_id, 0):
                    raise ValueError(
                        "%s must be fully inspected after its latest rerun before audit submission"
                        % company_id
                    )
                if isinstance(detail.get("triage_json"), dict):
                    triage = load_triage(detail)
                    snapshot = _deliverable_quality_snapshot(triage)
                else:
                    triage = None
                    snapshot = {
                        "status": "rerun_required",
                        "critical_issue_count": 1,
                        "warning_count": 0,
                        "critical_issues": [{
                            "code": "research_output_missing",
                            "message": "No normalized company research deliverable exists.",
                            "suggested_tool": "rerun_company_research",
                        }],
                        "warnings": [],
                    }
                if snapshot.get("critical_issue_count", 0) and disposition != "human_review_required":
                    raise ValueError(
                        "%s still has critical issues and cannot be marked qualified" % company_id
                    )
                audit_row = {
                    "company_id": company_id,
                    "company_name": detail.get("confirmed_name") or detail.get("raw_name"),
                    "disposition": disposition,
                    "reasoning": reasoning,
                    "remaining_issues": _strings(entry.get("remaining_issues")),
                    "quality_snapshot": snapshot,
                    "reruns": [row for row in rerun_log if row["target_id"] == company_id],
                    "audited_by": source,
                }
                normalized.append(audit_row)
                if triage is not None:
                    triage.classification_basis["supervisor_quality"] = audit_row
                    company_context = context_for(detail)
                    self._save_triage(company_context, triage)
                    self.store.save_artifact(
                        company_context, "kimi_company_supervisor_quality_audit", audit_row
                    )
            counts = {
                label: sum(row["disposition"] == label for row in normalized)
                for label in (
                    "qualified", "qualified_with_caveats", "human_review_required"
                )
            }
            quality_audit = {
                "job_id": job_id,
                "standard": "evidence-backed, internally coherent, company-specific, uncertainty-explicit",
                "companies": normalized,
                "counts": counts,
                "rerun_count": len(rerun_log),
                "source": source,
            }
            stored = self.store.list_exhibitions(job_id)
            if stored:
                audit_context = AgentContext(job_id, str(stored[0]["id"]))
                self.store.save_artifact(
                    audit_context, "kimi_job_supervisor_quality_audit", quality_audit
                )
                self.store.add_event(
                    audit_context,
                    "kimi_job_supervisor",
                    "info" if not counts["human_review_required"] else "warning",
                    "quality_audit_completed",
                    "Supervisor quality audit completed: %s qualified, %s caveated, %s human review"
                    % (
                        counts["qualified"], counts["qualified_with_caveats"],
                        counts["human_review_required"],
                    ),
                    quality_audit,
                )
            return quality_audit

        async def submit_quality_audit(arguments: Dict[str, Any]) -> Dict[str, Any]:
            entries = arguments.get("companies")
            if not isinstance(entries, list):
                raise ValueError("companies must be an array")
            return {"ok": True, "quality_audit": persist_audit(entries, "kimi_supervisor")}

        index_schema = {
            "type": "object",
            "properties": {"exhibition_index": {"type": "integer", "minimum": 0}},
            "required": ["exhibition_index"],
            "additionalProperties": False,
        }
        rerun_schema = {
            "type": "object",
            "properties": {
                "company_id": {"type": "string"},
                "reason": {"type": "string"},
                "focus_areas": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["company_id", "reason", "focus_areas"],
            "additionalProperties": False,
        }
        focused_research_schema = {
            "type": "object",
            "properties": {
                "company_id": {"type": "string"},
                "purpose": {
                    "type": "string",
                    "enum": [
                        "opportunity_discovery",
                        "validate_claim",
                        "resolve_country",
                        "find_contact",
                        "identify_next_step",
                        "other",
                    ],
                },
                "question": {"type": "string"},
                "target_countries": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "search_budget": {"type": "integer", "minimum": 1, "maximum": 3},
                "reason": {"type": "string"},
            },
            "required": [
                "company_id",
                "purpose",
                "question",
                "target_countries",
                "search_budget",
                "reason",
            ],
            "additionalProperties": False,
        }
        tools = [
            LLMTool(
                "inspect_job",
                "Read the persistent job state, exhibition inputs, completed work, and errors.",
                {"type": "object", "properties": {}, "additionalProperties": False},
                inspect_job,
            ),
            LLMTool(
                "run_exhibition_pipeline",
                "Run one complete persisted exhibition intelligence pipeline exactly once.",
                index_schema,
                run_exhibition,
            ),
            LLMTool(
                "inspect_exhibition_results",
                "Inspect concise persisted results and deterministic quality flags after an exhibition completes.",
                index_schema,
                inspect_results,
            ),
            LLMTool(
                "inspect_company_deliverable",
                "Inspect one complete company deliverable, latest raw provider outputs, retrieved source excerpts, quality flags, and rerun history.",
                {
                    "type": "object",
                    "properties": {"company_id": {"type": "string"}},
                    "required": ["company_id"],
                    "additionalProperties": False,
                },
                inspect_company,
            ),
            LLMTool(
                "research_company_question",
                "Launch 1-3 focused independent web searches for a company when a missed opportunity, country, "
                "next step, contact, or material claim could change the outreach decision. The result is preserved "
                "and must be reconciled by a specialist rerun before it changes the normalized deliverable.",
                focused_research_schema,
                research_company_question,
            ),
            LLMTool(
                "rerun_market_brief",
                "Refresh an exhibition market brief and product-cluster research without deleting the prior brief artifacts.",
                {
                    "type": "object",
                    "properties": {
                        "exhibition_index": {"type": "integer", "minimum": 0},
                        "reason": {"type": "string"},
                        "focus_areas": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["exhibition_index", "reason", "focus_areas"],
                    "additionalProperties": False,
                },
                rerun_market_brief,
            ),
            LLMTool(
                "rerun_company_research",
                "Rerun broad web research for one company, preserving the raw prior and new outputs.",
                rerun_schema,
                rerun_company_research,
            ),
            LLMTool(
                "rerun_company_verification",
                "Rerun independent evidence, country, contact, expansion-step, and contradiction verification for one company.",
                rerun_schema,
                rerun_company_verification,
            ),
            LLMTool(
                "rerun_revenue_validation",
                "Re-extract and validate the company's revenue claim against its cited source passages.",
                rerun_schema,
                rerun_revenue_validation,
            ),
            LLMTool(
                "rerun_finalist_review",
                "Rerun Kimi's company-specific analytical review and qualitative recommendation from persisted evidence only.",
                rerun_schema,
                rerun_finalist_review,
            ),
            LLMTool(
                "submit_quality_audit",
                "Submit the final quality disposition for every company. Critical issues can only be human_review_required.",
                {
                    "type": "object",
                    "properties": {
                        "companies": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "company_id": {"type": "string"},
                                    "disposition": {
                                        "type": "string",
                                        "enum": [
                                            "qualified", "qualified_with_caveats",
                                            "human_review_required",
                                        ],
                                    },
                                    "reasoning": {"type": "string"},
                                    "remaining_issues": {
                                        "type": "array", "items": {"type": "string"}
                                    },
                                },
                                "required": [
                                    "company_id", "disposition", "reasoning", "remaining_issues"
                                ],
                                "additionalProperties": False,
                            },
                        },
                    },
                    "required": ["companies"],
                    "additionalProperties": False,
                },
                submit_quality_audit,
            ),
        ]
        supervisor_result: Dict[str, Any] = {}
        supervisor_error = ""
        try:
            supervisor_result = await self.kimi.run_tool_loop(
                "job_supervision",
                "You are the senior Altios opportunity-discovery and quality owner for the entire research job, not "
                "merely a scheduler or compliance checker. First inspect "
                "the job and run every exhibition exactly once. Inspect each exhibition summary, then call "
                "inspect_company_deliverable for every company. Evaluate identity, direction, claim-to-citation "
                "alignment, revenue accuracy and scope, named decision makers or official contact route, resolved "
                "countries, concrete expansion steps, company-specific qualification reasoning, contradictions, "
                "and whether an Altios opening is evidenced or clearly labelled as an analyst hypothesis. Also look "
                "across the full list for overlooked or contrarian opportunities: one exceptional capacity, a recent "
                "international trigger, a validated differentiated offer, a new country beyond an established foreign "
                "footprint, or a concrete operating step where Altios could intervene. Existing stable overseas "
                "offices prove experience but are not by themselves a new mandate; identify the next market, next "
                "operating decision, or unresolved localization need. If a specific unanswered question could "
                "materially change the outreach decision, call research_company_question instead of leaving a vague "
                "recommendation. Use focused searches selectively, state the expected decision change in the reason, "
                "and avoid generic research. When focused research finds material evidence, call the narrowest "
                "specialist rerun that can reconcile it into the deliverable, then inspect that company again. Use the "
                "most targeted rerun tool when a material defect is repairable. Reruns are not mandatory when the "
                "public record is genuinely unavailable; uncertainty must remain visible. After every rerun, inspect "
                "that company again. Never use a legacy score as proof of quality, never invent evidence to pass a "
                "gate, and never suppress an adverse fact. A qualified deliverable must have no critical quality "
                "issue. Use qualified_with_caveats only for non-critical limitations; otherwise require human review. "
                "The final audit reasoning should state the strongest company-specific outreach opening, what makes "
                "it distinctive within this list, and what a consultant must still validate. Finally call "
                "submit_quality_audit exactly once with every company, then finish with "
                "{status,completed_indices,job_summary,systemic_concerns,human_followups}.",
                {
                    "job_id": job_id,
                    "exhibitions": [
                        {"index": index, **to_dict(item)}
                        for index, item in enumerate(exhibitions)
                    ],
                    "manual_company_count": len(manual_company_names or []),
                },
                tools,
                max_rounds=self.supervisor_max_rounds,
            )
        except Exception as exc:
            supervisor_error = str(exc)

        # A supervisor protocol problem must not abandon work it never started.
        for index, item in enumerate(exhibitions):
            if index not in attempted:
                await self._run_exhibition(job_id, item, manual_company_names)
                latest = self.store.list_exhibitions(job_id)[-1]
                completed[index] = latest["id"]
                for row in company_summary(latest["id"]):
                    company_revision.setdefault(str(row["company_id"]), 0)

        if stage_errors:
            raise RuntimeError(
                "Supervisor-managed exhibition stage failed: %s"
                % "; ".join("%s: %s" % pair for pair in sorted(stage_errors.items()))
            )

        stored_exhibitions = self.store.list_exhibitions(job_id)
        if stored_exhibitions:
            context = AgentContext(job_id, stored_exhibitions[0]["id"])
            if not quality_audit:
                # Protocol or model early-exit fallback: retain all deliverables,
                # but never pretend the high-standard review happened.
                fallback_entries: List[Dict[str, Any]] = []
                for row in self.store.list_companies(job_id):
                    company_id = str(row["id"])
                    inspected_revision[company_id] = company_revision.get(company_id, 0)
                    fallback_entries.append({
                        "company_id": company_id,
                        "disposition": "human_review_required",
                        "reasoning": (
                            "The supervisor did not complete the mandatory company-level quality audit; "
                            "the preserved research remains preliminary."
                        ),
                        "remaining_issues": ["Supervisor quality audit incomplete"],
                    })
                persist_audit(fallback_entries, "protocol_fallback")
            if supervisor_result:
                self.store.save_artifact(context, "kimi_job_supervisor", supervisor_result)
                usage_raw = supervisor_result.get("__provider_usage__", {})
                trace = supervisor_result.get("__tool_trace__", [])
                self.store.save_usage(
                    context,
                    ProviderUsage(
                        provider="kimi",
                        operation="job_supervision",
                        request_count=max(
                            1,
                            max(
                                (int(row.get("round", 0)) for row in trace if isinstance(row, dict)),
                                default=0,
                            ) + 1,
                        ),
                        input_tokens=int(
                            usage_raw.get("prompt_tokens", usage_raw.get("input_tokens", 0)) or 0
                        ),
                        output_tokens=int(
                            usage_raw.get("completion_tokens", usage_raw.get("output_tokens", 0)) or 0
                        ),
                        cached_tokens=int(usage_raw.get("cached_tokens", 0) or 0),
                    ),
                )
            if supervisor_error:
                self.store.add_event(
                    context,
                    "kimi_job_supervisor",
                    "warning",
                    "supervisor_fallback",
                    "Supervisor protocol failed; unattempted exhibitions continued deterministically: %s"
                    % supervisor_error,
                )

    async def _run_exhibition(
        self, job_id: str, item: ExhibitionInput, manual_company_names: Optional[List[str]]
    ) -> None:
        """Execute PIPELINE STAGES 1-8 for one exhibition."""
        # PIPELINE STAGE 1 — establish the company list.
        # Manual names become RawExhibitor records directly. Discovery mode
        # asks Agents 0 and 1 to locate and parse official exhibition sources.
        exhibition_id = self.store.create_exhibition(job_id, item)
        base_context = AgentContext(job_id, exhibition_id)

        def workflow_handoff(stage: str, message: str, payload: Optional[Dict[str, Any]] = None) -> None:
            """Persist a compact stage boundary for live monitoring and later audit.

            These events report application-owned handoffs; they do not imply
            that Kimi made a decision at every line of Python. The supervisor
            receives the resulting artifacts after the delegated pipeline tool
            returns and can then research, rerun, or reject the deliverable.
            """
            event_payload: Dict[str, Any] = {"stage": stage}
            if payload:
                event_payload.update(payload)
            self.store.add_event(
                base_context,
                "workflow_orchestrator",
                "info",
                "workflow_handoff",
                message,
                event_payload,
            )

        workflow_handoff(
            "pipeline_started",
            "Supervisor delegated the persisted exhibition pipeline.",
            {"exhibition": item.name, "year": item.year},
        )
        if manual_company_names:
            source_package = ExhibitionSourcePackage(
                exhibition_name=item.name,
                year=item.year,
                official_website="",
                exhibitor_directory_url="",
                sponsor_url="",
                available_data_fields=["company_name"],
                source_confidence=0.5,
                evidence_urls=[],
            )
            raw_exhibitors = [RawExhibitor(company_name=name) for name in manual_company_names]
            self.store.save_artifact(base_context, "manual_company_input", raw_exhibitors)
            cluster_limit = self.max_product_clusters
        else:
            started = time.monotonic()
            source_package = await self.agent_0.run(item)
            self.store.save_usage(
                base_context,
                ProviderUsage(
                    provider="doubao", operation="exhibition_source_map", request_count=3,
                    search_count=3,
                    latency_ms=int((time.monotonic() - started) * 1000),
                ),
            )
            raw_exhibitors = await self.agent_1.run(source_package)
            # Three source-map searches + market brief + two clusters = six
            # shared searches, preserving the same cap as manual-list runs.
            cluster_limit = min(self.max_product_clusters, 2)
        self.store.set_exhibition_source_package(exhibition_id, source_package)
        self.store.save_artifact(base_context, "exhibition_source_package", source_package)
        self.store.save_artifact(base_context, "raw_exhibitor_list", raw_exhibitors)
        workflow_handoff(
            "company_list_ready",
            "%s supplied company name(s) entered the research queue." % len(raw_exhibitors),
            {"company_count": len(raw_exhibitors), "input_mode": "manual" if manual_company_names else "legacy_discovery"},
        )

        # PIPELINE STAGE 2 — research one market brief shared by all companies.
        brief = await self._market_brief(base_context, item, cluster_limit)
        workflow_handoff(
            "market_context_ready",
            "Shared market context is saved and ready for parallel company research.",
            {"product_cluster_count": len(brief.product_clusters)},
        )

        # PIPELINE STAGE 3A — create persistent rows before company API work.
        company_items: List[Tuple[AgentContext, RawExhibitor]] = []
        for raw in raw_exhibitors:
            company_id = self.store.create_company(exhibition_id, raw)
            company_items.append((AgentContext(job_id, exhibition_id, company_id), raw))

        semaphore = asyncio.Semaphore(self.max_workers)

        # PIPELINE STAGE 3B — broad Doubao screening, bounded by max_workers.
        # Input: raw company + exhibition + shared brief.
        # Output: normalized CompanyTriage saved immediately for observability.
        async def triage_one(context: AgentContext, raw: RawExhibitor) -> Optional[CompanyTriage]:
            async with semaphore:
                self.store.set_company_status(context.company_id, RunStatus.RUNNING.value)
                try:
                    cache_key = self._company_cache_key(raw, item)
                    cached = self.store.get_cached_research("company", cache_key)
                    if cached:
                        provider_output = cached
                        triage = triage_from_response(raw.company_name, cached)
                        usage = ProviderUsage(
                            provider="doubao", operation="company_triage", request_count=0,
                            search_count=0, cache_hit=True,
                        )
                    else:
                        response, usage = await self.doubao.complete_json(
                            "company_triage",
                            self._triage_instructions(),
                            {
                                "exhibition": to_dict(item),
                                "company": to_dict(raw),
                                "shared_market_brief": to_dict(brief),
                            },
                            use_search=True,
                            thinking=False,
                        )
                        provider_output = response
                        triage = triage_from_response(raw.company_name, response)
                        self.store.set_cached_research(
                            "company", cache_key, response,
                            ttl_days=self.company_cache_days,
                        )
                    # Preserve the unnormalized provider output (including a
                    # cache reuse) so a future audit agent can inspect what
                    # normalization, verification, or safety guards changed.
                    self.store.save_artifact(
                        context, "company_triage_provider_output", provider_output
                    )
                    self._save_triage(context, triage)
                    self.store.save_usage(context, usage)
                    if triage.key_contacts:
                        self.store.add_event(
                            context,
                            "contact_finder",
                            "info",
                            "contact_candidates_found",
                            "%s public contact candidate(s) found; independent verification pending"
                            % len(triage.key_contacts),
                            {"contacts": triage.key_contacts},
                        )
                    return triage
                except Exception as exc:
                    usage = getattr(exc, "provider_usage", None)
                    if usage:
                        self.store.save_usage(context, usage)
                    self.store.set_company_status(context.company_id, RunStatus.FAILED.value, str(exc))
                    self.store.add_event(
                        context, "doubao_triage", "error", "company_triage_failed", str(exc)
                    )
                    return None

        triage_results = await asyncio.gather(*(triage_one(*pair) for pair in company_items))
        by_company = {
            context.company_id: triage
            for (context, _), triage in zip(company_items, triage_results)
            if triage is not None
        }
        workflow_handoff(
            "initial_research_ready",
            "Initial company research saved: %s ready, %s failed."
            % (len(by_company), len(company_items) - len(by_company)),
            {
                "researched_count": len(by_company),
                "failed_count": len(company_items) - len(by_company),
            },
        )
        # PIPELINE STAGE 4 — rank relative to this run and choose a fair,
        # capped inbound/outbound verification set.
        eligible = _fair_relative_selection(
            [
                (context, raw, by_company[context.company_id])
                for context, raw in company_items
                if context.company_id in by_company
            ],
            self.max_foreign_verifications,
        )
        selected_tracks: Dict[str, int] = {}
        for _context, _raw, triage in eligible:
            track = getattr(triage.track, "value", str(triage.track))
            selected_tracks[track] = selected_tracks.get(track, 0) + 1
        workflow_handoff(
            "verification_allocation_ready",
            "%s company record(s) selected for deeper independent verification."
            % len(eligible),
            {"selected_count": len(eligible), "track_counts": selected_tracks},
        )

        # PIPELINE STAGE 5 — independently verify identity, expansion evidence,
        # country-specific next steps, and named decision-maker contacts.
        async def verify_one(
            context: AgentContext, raw: RawExhibitor, triage: CompanyTriage
        ) -> CompanyTriage:
            async with semaphore:
                query = self._verification_query(triage)
                try:
                    response, usage = await self.doubao.complete_json(
                        "company_verification",
                        self._refinement_instructions()
                        + " Run an independent public-web search for the supplied verification query.",
                        {
                            "current_triage": to_dict(triage),
                            "verification_query": query,
                        },
                        use_search=True,
                        thinking=refinement_thinking(
                            self.reasoning_effort, triage.evidence_confidence != "high"
                        ),
                    )
                    self.store.save_artifact(
                        context, "company_verification_provider_output", response
                    )
                    refined = merge_triage(triage, response)
                    self._save_triage(context, refined)
                    self.store.save_usage(context, usage)
                    verified_contacts = [
                        contact for contact in refined.key_contacts
                        if _is_verified_named_contact(contact)
                    ]
                    self.store.add_event(
                        context,
                        "contact_verifier",
                        "info" if verified_contacts else "warning",
                        "contact_verification_completed",
                        "%s verified/corroborated decision-maker contact(s) retained"
                        % len(verified_contacts),
                        {"contacts": refined.key_contacts},
                    )
                    return refined
                except Exception as exc:
                    usage = getattr(exc, "provider_usage", None)
                    if usage:
                        self.store.save_usage(context, usage)
                    self.store.add_event(
                        context, "company_verification", "warning", "verification_failed", str(exc)
                    )
                    return triage

        verified = await asyncio.gather(*(verify_one(*item) for item in eligible))
        for item, triage in zip(eligible, verified):
            by_company[item[0].company_id] = triage
        workflow_handoff(
            "independent_verification_ready",
            "Independent verification saved for %s of %s selected company record(s)."
            % (sum(bool(triage.verified) for triage in verified), len(eligible)),
            {
                "verified_count": sum(bool(triage.verified) for triage in verified),
                "selected_count": len(eligible),
            },
        )

        # PIPELINE STAGE 6 — validate revenue against cited source text; correct,
        # range-estimate, or hide a number that lacks exact company-level support.
        async def validate_one(context: AgentContext, raw: RawExhibitor) -> None:
            triage = by_company.get(context.company_id)
            if triage is None:
                return
            async with semaphore:
                validated = await self._validate_revenue_evidence(context, triage)
                by_company[context.company_id] = validated
                self._save_triage(context, validated)

        await asyncio.gather(*(validate_one(context, raw) for context, raw in company_items))
        workflow_handoff(
            "claim_validation_ready",
            "Revenue and claim-level citation safeguards completed for researched companies.",
            {"company_count": len(by_company)},
        )

        # PIPELINE STAGE 7A — select only verified, actionable finalists.
        finalist_items = _fair_relative_selection(
            [
                (context, raw, by_company[context.company_id])
                for context, raw, _ in eligible
                if by_company[context.company_id].verified
                and _relative_decision_key(by_company[context.company_id])[:2] != (0, 0)
            ],
            self.max_kimi_finalists,
        )

        # PIPELINE STAGE 7B — Kimi reviews stored evidence only and may refine
        # opportunities/gaps without adding unsupported facts or URLs.
        async def finalize_one(
            context: AgentContext, raw: RawExhibitor, triage: CompanyTriage
        ) -> CompanyTriage:
            async with semaphore:
                try:
                    finalist_operation = (
                        "outbound_finalist"
                        if triage.track == ResearchTrack.CHINA_TO_OVERSEAS
                        else "inbound_finalist"
                    )
                    response = await self.kimi.complete_json(
                        finalist_operation,
                        "Review the verified company, its direction-specific qualification evidence, and "
                        "its top three product opportunities. Return "
                        "{opportunities:[{product_id,product_name,market_gap,differentiators,value_chain_fit,"
                        "confidence,outreach_angle,evidence_urls,evidence_gaps}],evidence_gaps:[],"
                        "qualification_judgment:{recommended_disposition,reasoning,positive_signals,"
                        "limiting_signals,unresolved_questions,confidence}}. Reassess the qualitative disposition "
                        "from company-specific actionability and evidence; treat the fields as an output contract, not a "
                        "scorecard. Challenge the earlier framing, surface one strongest supported opening or explicitly say "
                        "none is ready, and do not convert the legacy score into a decision. "
                        "Do not add facts or URLs absent from the supplied record.",
                        {"company": to_dict(triage), "exhibition": to_dict(item)},
                    )
                    self.store.save_artifact(
                        context, "finalist_review_provider_output", response
                    )
                    usage_raw = response.pop("__provider_usage__", {})
                    if usage_raw:
                        input_tokens = int(usage_raw.get("prompt_tokens", usage_raw.get("input_tokens", 0)) or 0)
                        output_tokens = int(usage_raw.get("completion_tokens", usage_raw.get("output_tokens", 0)) or 0)
                        self.store.save_usage(
                            context,
                            ProviderUsage(
                                provider="kimi", operation=finalist_operation,
                                input_tokens=input_tokens, output_tokens=output_tokens,
                                estimated_cost_usd=round(
                                    input_tokens * 3.0 / 1_000_000
                                    + output_tokens * 15.0 / 1_000_000,
                                    6,
                                ),
                            ),
                        )
                    merged = merge_triage(triage, response)
                    merged.finalist = True
                    merged.verified = True
                    merged.status = "finalist"
                    self._save_triage(context, merged)
                    return merged
                except Exception as exc:
                    self.store.add_event(
                        context, "kimi_finalist", "warning", "finalist_analysis_failed", str(exc)
                    )
                    return triage

        finalists = await asyncio.gather(*(finalize_one(*item) for item in finalist_items))
        for item, triage in zip(finalist_items, finalists):
            by_company[item[0].company_id] = triage
        workflow_handoff(
            "finalist_review_ready",
            "Kimi finalist review saved for %s of %s selected company record(s)."
            % (sum(bool(triage.finalist) for triage in finalists), len(finalist_items)),
            {
                "finalist_count": sum(bool(triage.finalist) for triage in finalists),
                "selected_count": len(finalist_items),
            },
        )

        # PIPELINE STAGE 8 — mark retained companies complete. Dashboard job
        # counters are derived from these persistent company statuses.
        for context, _ in company_items:
            if context.company_id in by_company:
                self.store.set_company_status(context.company_id, RunStatus.COMPLETED.value)
        workflow_handoff(
            "pipeline_deliverables_ready",
            "Persisted company deliverables are ready for supervisor inspection and intervention.",
            {"completed_count": len(by_company)},
        )

    async def _market_brief(
        self,
        context: AgentContext,
        item: ExhibitionInput,
        cluster_limit: int,
        force_refresh: bool = False,
    ) -> MarketBrief:
        """Research/cache the exhibition market context shared by all companies."""
        cache_key = "%s:%s:%s:%s" % (
            item.name.casefold(), item.year, item.industry.casefold(), cluster_limit
        )
        cached = None if force_refresh else self.store.get_cached_research("market_brief", cache_key)
        if cached:
            brief = self._brief_from_response(item, cached)
            self.store.save_artifact(context, "market_brief_provider_output", cached)
            self.store.save_usage(
                context,
                ProviderUsage(
                    provider="doubao", operation="market_brief", request_count=0,
                    search_count=0, cache_hit=True,
                ),
            )
            self.store.save_market_brief(context.exhibition_id, brief)
            return brief
        response, usage = await self.doubao.complete_json(
            "market_brief",
            "Research the Chinese market context for this exhibition. Return "
            "{china_market_summary,local_competitors,market_gaps,value_chain_opportunities,"
            "product_clusters:[{name,description}],evidence_urls}. Limit product_clusters to five.",
            {"exhibition": to_dict(item)},
            use_search=True,
            thinking=False,
        )
        self.store.save_artifact(context, "market_brief_provider_output", response)
        clusters = response.get("product_clusters", []) if isinstance(response.get("product_clusters"), list) else []
        enriched = []
        for cluster in clusters[:cluster_limit]:
            if not isinstance(cluster, dict):
                continue
            try:
                cluster_response, cluster_usage = await self.doubao.complete_json(
                    "product_cluster_brief",
                    "Research this product cluster in China with minimal searching. Return "
                    "{name,description,local_competitors,market_gaps,value_chain_opportunities,evidence_urls}.",
                    {"exhibition": to_dict(item), "cluster": cluster},
                    use_search=True,
                    thinking=False,
                )
                self.store.save_artifact(
                    context, "product_cluster_provider_output", cluster_response
                )
                enriched.append(cluster_response)
                self.store.save_usage(context, cluster_usage)
            except Exception as exc:
                failed_usage = getattr(exc, "provider_usage", None)
                if failed_usage:
                    self.store.save_usage(context, failed_usage)
                enriched.append(cluster)
                self.store.add_event(
                    context,
                    "doubao_market_brief",
                    "warning",
                    "product_cluster_brief_failed",
                    "Product-cluster enrichment failed; continuing with the base market brief: %s" % exc,
                    {"cluster": cluster},
                )
        response["product_clusters"] = enriched or clusters[:cluster_limit]
        brief = self._brief_from_response(item, response)
        self.store.save_usage(context, usage)
        self.store.save_market_brief(context.exhibition_id, brief)
        self.store.set_cached_research(
            "market_brief", cache_key, response, ttl_days=self.market_brief_cache_days
        )
        return brief

    @staticmethod
    def _brief_from_response(item: ExhibitionInput, response: Dict[str, Any]) -> MarketBrief:
        return MarketBrief(
            exhibition_name=item.name,
            industry=item.industry,
            china_market_summary=str(response.get("china_market_summary") or ""),
            local_competitors=_strings(response.get("local_competitors")),
            market_gaps=_strings(response.get("market_gaps")),
            value_chain_opportunities=_strings(response.get("value_chain_opportunities")),
            product_clusters=response.get("product_clusters", [])
            if isinstance(response.get("product_clusters"), list) else [],
            evidence_urls=_strings(response.get("evidence_urls")),
        )

    def _save_triage(self, context: AgentContext, triage: CompanyTriage) -> None:
        identity = VerifiedCompanyIdentity(
            confirmed_name=triage.confirmed_name,
            website=triage.website,
            country=triage.country,
            industry="",
            confidence_score={"high": 0.9, "medium": 0.7, "low": 0.45}.get(
                triage.evidence_confidence, 0.45
            ),
            ambiguity_notes=triage.evidence_gaps,
            evidence_urls=triage.evidence_urls,
        )
        self.store.set_company_identity(context.company_id, identity)
        self.store.save_company_triage(context, triage)

    @staticmethod
    def _company_cache_key(raw: RawExhibitor, item: ExhibitionInput) -> str:
        return "%s:%s:%s:%s:%s" % (
            COMPANY_TRIAGE_CACHE_VERSION,
            raw.company_name.casefold().strip(),
            item.name.casefold().strip(),
            item.industry.casefold().strip(),
            item.year,
        )

    async def _validate_revenue_evidence(
        self, context: AgentContext, triage: CompanyTriage
    ) -> CompanyTriage:
        revenue = triage.revenue
        urls = _valid_urls(
            revenue.evidence_urls
            + [row.get("evidence_url") for row in revenue.historical_values]
        )
        eligible_urls = [url for url in urls if _eligible_revenue_url(url)][:5]
        documents: List[SourceDocument] = []
        document_text: Dict[str, str] = {}

        async def retrieve(url: str) -> SourceDocument:
            try:
                page = await self.tools.web.extract(url)
                document_text[url] = "%s\n%s" % (page.title, page.text)
                return SourceDocument(
                    url=url,
                    title=page.title or url,
                    date=page.published_date,
                    extracted_text=page.text,
                    source_type="revenue_evidence",
                )
            except Exception as exc:
                return SourceDocument(
                    url=url,
                    title=url,
                    date=None,
                    extracted_text="",
                    source_type="revenue_evidence",
                    retrieval_error=str(exc),
                )

        if eligible_urls:
            documents = list(await asyncio.gather(*(retrieve(url) for url in eligible_urls)))
            self.store.save_artifact(
                context,
                "source_collection",
                ResearchPackage(
                    company_name=triage.confirmed_name,
                    documents=documents,
                    queries=["Revenue evidence validation"],
                    collection_notes=[],
                ),
            )

        verified_urls: List[str] = []
        if revenue.reported_value is not None:
            for url in eligible_urls:
                text = document_text.get(url, "")
                quote_matches_url = revenue.source_url.rstrip("/") == url.rstrip("/")
                quote_usable = bool(
                    revenue.source_quote
                    and (quote_matches_url or (not revenue.source_url and len(eligible_urls) == 1))
                )
                if quote_usable:
                    text = "%s\n%s\n%s" % (text, revenue.source_title, revenue.source_quote)
                claim_text = revenue.source_quote if quote_usable else text
                if (
                    _company_matches_text(triage.confirmed_name, text)
                    and _number_matches_text(float(revenue.reported_value), text)
                    and _is_exact_revenue_claim(claim_text)
                ):
                    verified_urls.append(url)
            if verified_urls:
                revenue.verification_status = "verified"
                revenue.evidence_urls = verified_urls
                revenue.no_public_revenue = False
                revenue.confidence = "high" if len(verified_urls) >= 2 else "medium"
            else:
                rejected_value = revenue.source_value or revenue.reported_value
                revenue.reported_value = None
                revenue.reported_currency = ""
                revenue.reported_year = None
                revenue.no_public_revenue = True
                revenue.verification_status = "unverified"
                revenue.confidence = "low"
                revenue.estimated_range_eur = "Unknown"
                revenue.estimation_method = (
                    "A model returned %s, but no extracted cited passage matched both the company "
                    "and the amount. The figure is hidden pending verification."
                    % ("%g" % float(rejected_value))
                )
                triage.evidence_gaps = list(dict.fromkeys(
                    triage.evidence_gaps
                    + ["Revenue citation did not match both the company identity and reported amount."]
                ))
        elif revenue.historical_values:
            verified_history: List[Dict[str, Any]] = []
            for row in revenue.historical_values:
                url = str(row.get("evidence_url") or "")
                raw_row = {
                    "reported_value": row.get("value"),
                    "reported_currency": row.get("currency"),
                    "reported_unit": row.get("unit"),
                }
                normalized_row = _normalize_reported_revenue(raw_row)
                amount = normalized_row.get("reported_value")
                text = document_text.get(url, "")
                if (
                    url in eligible_urls
                    and amount is not None
                    and _company_matches_text(triage.confirmed_name, text)
                    and _number_matches_text(float(amount), text)
                ):
                    verified_history.append(row)
            historical_range, method, scope = _historical_revenue_estimate(verified_history)
            if historical_range != "Unknown":
                revenue.historical_values = verified_history
                revenue.estimated_range_eur = historical_range
                revenue.estimation_method = method
                revenue.scope = scope or revenue.scope
                revenue.verification_status = "verified_estimate"
                revenue.evidence_urls = _valid_urls(row.get("evidence_url") for row in verified_history)
            else:
                revenue.historical_values = []
                revenue.estimated_range_eur = "Unknown"
                revenue.estimation_method = (
                    "No estimate is displayed because fewer than three comparable annual values "
                    "were matched to extracted source passages."
                )
                revenue.verification_status = "unverified"
                revenue.confidence = "low"
        else:
            revenue.estimated_range_eur = "Unknown"
            revenue.verification_status = "unverified"
            revenue.confidence = "low"

        if triage.track != ResearchTrack.CHINA_TO_OVERSEAS:
            triage.score_components["revenue_capacity"] = _revenue_points(revenue)
            triage.score = sum(triage.score_components.values())
            triage.tier = tier_for_score(triage.score)
            triage.classification_basis["total_score"] = triage.score
            triage.classification_basis["components"] = triage.score_components
        return triage

    @staticmethod
    def _triage_instructions() -> str:
        return (
            "Research one exhibitor for inbound market-entry or outbound international-expansion "
            "consulting. Treat the requested JSON fields as a recording contract, not a checklist or scoring rubric. "
            "Choose the search path autonomously: resolve identity first, then pursue the evidence most likely to change "
            "an Altios outreach decision. Follow a strong or unusual lead more deeply, seek contradictory evidence, and "
            "do not spend equal effort filling low-value fields. Reuse a source across claims when it truly supports them, "
            "avoid near-duplicate searches, and stop broadening when another search is unlikely to change the decision. "
            "A single exceptional supported signal can be commercially important even when other fields are sparse; make "
            "that distinctiveness explicit in qualification_judgment rather than averaging it away. "
            "Return {confirmed_name,country,"
            "website,products:[{product_id,name,category,description,evidence_urls}],"
            "opportunities:[{product_id,product_name,market_gap,differentiators,value_chain_fit,"
            "confidence,outreach_angle,evidence_urls,evidence_gaps}],revenue:{reported_value,"
            "reported_currency,reported_unit,reported_year,reported_period,source_quote,source_title,source_url,"
            "estimated_range_eur,confidence,no_public_revenue,scope,estimation_method,"
            "historical_values:[{year,value,currency,unit,scope,evidence_url}],evidence_urls},"
            "china_presence,china_expansion_signal,overseas_expansion_signals,"
            "outbound_evidence:{foreign_investor_openness,"
            "foreign_investors:[{investor_name,country,investment_type,status,evidence_url}],"
            "strategy_signals:[{claim,target_countries,timeframe,evidence_url}],"
            "overseas_sales:[{product,country,channel,status,evidence_url}],"
            "foreign_entities:[{entity_name,country,entity_type,status,maturity,established_year,evidence_url}],"
            "foreign_activities:[{activity,activity_type,country,counterparty_or_entity,status,timeframe,evidence_url}],"
            "intervention_needs:[{need,country,service,trigger,timeframe,evidence_url}],"
            "next_steps:[{action,country,entity_name,timeframe,evidence_url}]},"
            "key_contacts:[{name,title,department,decision_area,priority,why_relevant,public_email,"
            "public_phone,contact_page,linkedin_url,evidence_url,verification_status,confidence,verification_note}],"
            "overseas_demand_analysis:[{need,why_now,industry_trigger,target_countries,market_scope,altios_service,"
            "recommended_next_step,basis,confidence,evidence_urls,assumptions}],"
            "recommended_next_steps:[{action,owner_role,country,timeframe,altios_role,basis,evidence_urls,assumptions}],"
            "qualification_judgment:{recommended_disposition,reasoning,positive_signals,limiting_signals,"
            "unresolved_questions,confidence},"
            "evidence_confidence,evidence_urls,evidence_gaps}. china_presence must be absent, distributor, "
            "office, factory, established operations, or unclear. china_expansion_signal must be strong, "
            "weak, or none. Inventory all supported products but provide at most three opportunities. "
            "For revenue, copy the numeric value exactly as printed in the cited source; reported_currency "
            "must be an ISO code such as CNY, EUR, or USD; reported_unit must be base, thousand, ten_thousand, "
            "million, hundred_million, or billion; and reported_period must be annual, half_year, quarter, "
            "month, or unclear. Include a short verbatim source_quote containing the amount, source_title, "
            "and the exact matching source_url. "
            "Never annualize a quarterly figure and label it reported annual revenue. Never perform currency "
            "conversion inside reported_value. Never cite lawsuit, jobs, comments, tenders, or generic company-"
            "profile pages as revenue evidence. Never attribute a parent company's revenue to a brand or "
            "subsidiary. If standalone revenue is unavailable, collect up to five years of sourced annual "
            "values; do not create an estimate from employee count, funding, market share, or assumed growth."
            " The supplied shared_market_brief describes China and may support inbound analysis. Do not use it as "
            "evidence of demand in a foreign target market; outbound demand claims need their own target-market URLs."
            " For a Chinese company, outbound_evidence is mandatory. Look specifically for: foreign investors "
            "or stated openness to foreign investment; an explicit overseas strategy; products already sold "
            "outside China; every named foreign subsidiary, office, warehouse, factory, or registered company "
            "with its exact legal/entity name, country, and whether it is planned, early, stable, or mature; "
            "every explicit foreign activity or business operation such as a distribution agreement, project, "
            "partnership, local service operation, investment, registration, or market launch; and the next planned step such as registering a "
            "company, opening an office, hiring locally, or entering a new named country. A vague globalization "
            "statement is not a next step. Preserve and enumerate all specific foreign activities instead of "
            "compressing them into a generic international-presence statement. Also identify where Altios can "
            "concretely intervene: entity registration, distributor/partner search, market validation, local hiring, "
            "site selection, investor access, M&A support, or execution in a named country. Do not invent a need; "
            "tie each intervention need to a cited trigger. Every outbound row must have its own direct evidence_url."
            " If any source only says overseas, global, international, or 出海, perform follow-up research to identify "
            "the actual countries through official office/contact pages, annual-report geographic disclosures, "
            "foreign subsidiaries, partners, projects, registrations, and local hiring. Populate the relevant country "
            "fields for every supported row; if no destination can be verified, retain the narrative signal and add "
            "an explicit unresolved-country evidence gap."
            " Keep established markets separate from target markets: an office or sales operation in Country A "
            "must not be treated as evidence that Country B is already covered when the company cites Country B as its next target. "
            "Act as a contact finder using the same bounded web-search call. Return at most three public professional "
            "contacts. Prioritize, in order: the executive explicitly responsible for overseas/international expansion; "
            "the CEO, founder, chairman, president, or general manager; then strategy, corporate-development, business-"
            "development, sales, market-entry, or regional leadership. For inbound companies, prioritize China/APAC decision "
            "makers; for outbound Chinese companies, prioritize overseas/international decision makers. Every named person "
            "must have a direct public source showing both name and current role. Never infer an email pattern, guess a phone "
            "number, or return private contact data. If no person is found, return a department-level official contact page or "
            "public company channel with an empty name and explain the gap. Mark these initial rows as candidate or unverified. "
            "Also act as a preliminary direction-aware market-demand analyst. For a foreign company, analyze likely China-entry "
            "or China-expansion needs and set market_scope to China. For a Chinese company, analyze likely needs in supported "
            "foreign target countries and set market_scope to those countries or regions. Return at most three needs that connect "
            "the company's actual products and current industry conditions to a specific Altios service and a practical discussion "
            "point. Set basis to company_evidence only for a direct cited company statement, industry_inference for a hypothesis, "
            "or mixed. Clearly list assumptions and do not present an industry-derived hypothesis as a confirmed company plan. "
            "Each demand needs URLs. In recommended_next_steps, use basis=company_evidence only for a cited action publicly stated "
            "by the company; otherwise use basis=analyst_recommendation and state assumptions. For outbound companies, put every "
            "observed company action in outbound_evidence.next_steps; recommended_next_steps is the analyst's proposed outreach or "
            "validation action and must not be described as a verified company next step. In qualification_judgment, make a "
            "company-specific advisory recommendation using recommended_disposition=engage, research_more, monitor, or "
            "not_current_fit. Explain both supporting and limiting evidence and list unresolved questions. Do not derive the "
            "recommendation from a fixed score or source count; reason from timing, geographic whitespace, the concrete next "
            "step, Altios's ability to intervene, contrary evidence, and evidence quality. This judgment is advisory and must "
            "not invent facts. If the search reveals a decision-relevant angle that does not fit the anticipated categories, "
            "preserve it in the reasoning, the closest evidence-backed field, and an unresolved question instead of discarding it."
        )

    @staticmethod
    def _refinement_instructions() -> str:
        return (
            "Independently verify the existing company triage using public sources. Treat the existing framing as a hypothesis, "
            "not an instruction to confirm it. Choose the most decision-relevant verification path, actively seek disconfirming "
            "evidence, and pursue an overlooked country, operating step, decision maker, or serviceable gap when it could change "
            "the outreach recommendation. Avoid repeating equivalent searches. Required fields are the handoff contract, not a "
            "mechanical rubric, and unsupported fields may remain empty with an explicit gap. Always return the complete "
            "revenue object, even when unchanged: {reported_value,reported_currency,reported_unit,reported_year,"
            "reported_period,source_quote,source_title,source_url,estimated_range_eur,confidence,no_public_revenue,scope,"
            "estimation_method,historical_values,evidence_urls}. The source_quote must reproduce the source's "
            "amount and unit. Use ISO currency codes and keep the printed scale in reported_unit. Prefer audited "
            "annual reports, exchange filings, government registries, or the company's official disclosures. "
            "Reject sources for another legal entity or ticker and reject lawsuit, jobs, comments, tender, and "
            "generic company-profile pages as revenue evidence. If a prior value, unit, period, or entity is "
            "contradicted, set reported_value and reported_year to null. Never annualize a quarterly value as a "
            "reported FY value. Only retain an estimate when at least three comparable annual observations each "
            "have a direct citation; use their observed min-max range without assumed growth. Never assign parent-"
            "company revenue to a brand or subsidiary. For Chinese companies, always return the complete "
            "outbound_evidence object. Independently verify foreign investor openness, named foreign investors, "
            "products already selling abroad, exact overseas legal entities/offices and their countries, the "
            "maturity of those operations, every explicit foreign activity/business operation, the number of "
            "countries reached, a concrete next expansion step with its destination country, and each cited "
            "serviceable gap where Altios can intervene. "
            "Explicitly distinguish countries with established operations from newly targeted countries and from deeper-expansion plans in existing markets. "
            "Whenever any source says overseas, global, international, or 出海 without naming countries, do not stop at the generic claim. "
            "Search again for official global-office/contact pages, annual-report geographic disclosures, foreign subsidiaries, local partners, projects, hiring, and registrations. "
            "Resolve and list every supported country, separating established_countries, target_countries, new_target_countries, and existing_market_expansion_countries. "
            "If no country can be verified after follow-up research, retain the signal but explicitly state that the destination country is unresolved. "
            "Remove any outbound row without a direct supporting URL. Do not promote unsupported market claims. "
            "Act independently as the contact verifier. Always return the complete key_contacts array. Verify each person's "
            "current role against a public source, reject outdated/departed or identity-mismatched people, and retain at most "
            "three contacts. Give primary priority to an overseas/international/China/APAC mandate owner or a senior executive "
            "with authority over the stated next step. A generic employee is not a key decision maker. Use verified or "
            "corroborated only when the name, current title, company, and source align. Never infer private emails or phone numbers. "
            "If no named person can be verified, retain only an official department/company channel and state the limitation. "
            "Also independently review and return the complete overseas_demand_analysis and recommended_next_steps arrays. "
            "For inbound, demands must concern China entry or China expansion; for outbound, demands must concern supported foreign "
            "target markets. Separate confirmed company next steps from industry-derived hypotheses: basis=company_evidence requires "
            "a direct company citation, while analyst_recommendation is a proposed outreach or validation action. Connect each demand "
            "to cited industry/company evidence, name likely countries only when supported, state assumptions, and state exactly "
            "where Altios could intervene. Return an explicit empty array when every prior contact, demand, or suggested step is rejected. "
            "Also return a complete qualification_judgment using engage, research_more, monitor, or not_current_fit. Reassess it "
            "from the verified company-specific evidence rather than copying a numeric score; explain supporting evidence, "
            "limitations, contradictions, and the questions a human should resolve."
        )

    @staticmethod
    def _verification_query(triage: CompanyTriage) -> str:
        if triage.track == ResearchTrack.CHINA_TO_OVERSEAS:
            return (
                '"%s" 海外战略 海外销售 境外子公司 海外办公室 注册公司 外资股东 目标国家 '
                '全球办公室 联系方式 年报 分地区收入 海外合作伙伴 当地招聘 foreign investor '
                'overseas sales subsidiary office named countries expansion plan target market '
                'global locations contact annual report geographic revenue local partner hiring register company '
                'CEO 董事长 总裁 创始人 海外业务负责人 国际业务负责人 战略负责人 商务负责人 '
                'leadership management team head of international head of overseas global business director LinkedIn'
                % triage.confirmed_name
            )
        return (
            '"%s" revenue sales annual report last five years products China office distributor factory expansion '
            'CEO founder chairman president China APAC director international business development leadership contact LinkedIn'
            % triage.confirmed_name
        )
