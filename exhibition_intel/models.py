"""Typed handoff contracts shared by tools, agents, storage, and UI.

The project deliberately keeps these schemas dependency-free. Each dataclass is
the exact contract between two agents and can later be replaced by a Pydantic
model without changing the surrounding orchestration.
"""

from dataclasses import asdict, dataclass, field, is_dataclass
from enum import Enum
from typing import Any, Dict, List, Optional


class FilterOutcome(str, Enum):
    KEEP = "Keep"
    REMOVE = "Remove"
    REVIEW = "Review"


class CriticOutcome(str, Enum):
    PROCEED = "Proceed"
    REVIEW = "Review"
    REJECT = "Reject"


class RunStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class ResearchTrack(str, Enum):
    FOREIGN_TO_CHINA = "foreign_to_china"
    CHINA_TO_OVERSEAS = "china_to_overseas"
    UNKNOWN = "unknown"


class ResearchTier(str, Enum):
    A = "A"
    B = "B"
    C = "C"


# CONTRACT GROUP 1 — serialization shared by storage, APIs, and providers.
def to_dict(value: Any) -> Any:
    """Recursively convert handoff models into JSON-safe values."""
    if is_dataclass(value):
        return {key: to_dict(item) for key, item in asdict(value).items()}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, list):
        return [to_dict(item) for item in value]
    if isinstance(value, dict):
        return {str(key): to_dict(item) for key, item in value.items()}
    return value


# CONTRACT GROUP 2 — exhibition discovery inputs and outputs.
@dataclass
class ExhibitionInput:
    name: str
    year: int
    industry: str = ""


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str = ""
    published_date: Optional[str] = None


@dataclass
class ExtractedPage:
    url: str
    title: str
    text: str
    published_date: Optional[str] = None


@dataclass
class ExhibitionSourcePackage:
    exhibition_name: str
    year: int
    official_website: str
    exhibitor_directory_url: str
    sponsor_url: str
    available_data_fields: List[str]
    source_confidence: float
    evidence_urls: List[str] = field(default_factory=list)


@dataclass
class RawExhibitor:
    company_name: str
    country: str = ""
    booth: str = ""
    category: str = ""
    description: str = ""
    website: str = ""
    source_url: str = ""


# CONTRACT GROUP 3 — legacy multi-agent research handoffs.
@dataclass
class VerifiedCompanyIdentity:
    confirmed_name: str
    website: str
    country: str
    industry: str
    confidence_score: float
    ambiguity_notes: List[str] = field(default_factory=list)
    evidence_urls: List[str] = field(default_factory=list)


@dataclass
class SourceDocument:
    url: str
    title: str
    date: Optional[str]
    extracted_text: str
    source_type: str
    retrieval_error: Optional[str] = None


@dataclass
class ResearchPackage:
    company_name: str
    documents: List[SourceDocument]
    queries: List[str]
    collection_notes: List[str] = field(default_factory=list)


@dataclass
class MemoSection:
    verified_facts: List[str] = field(default_factory=list)
    analyst_interpretation: List[str] = field(default_factory=list)


@dataclass
class ResearchMemo:
    company_name: str
    sections: Dict[str, MemoSection]
    information_gaps: List[str]
    evidence_index: Dict[str, List[str]]


@dataclass
class CompanyProfile:
    company_name: str
    country: str
    ownership_type: str
    company_size: str
    products: List[str]
    industries_served: List[str]
    business_model: str
    latest_updates: List[str]
    partnerships: List[str]
    expansion_activities: List[str]
    contacts: List[Dict[str, str]]
    evidence_sources: List[str]


@dataclass
class RelevancePoint:
    observation: str
    evidence: List[str]
    implication: str


@dataclass
class MarketAnalysis:
    company_name: str
    market_category: str
    points: List[RelevancePoint]
    consulting_relevance: str
    confidence: str


@dataclass
class FilterReason:
    rule: str
    finding: str
    consequence: str


@dataclass
class FilterDecision:
    company_name: str
    decision: FilterOutcome
    reasons: List[FilterReason]
    policy_version: str = "2026-07-v1"


@dataclass
class OutreachStrategy:
    company_name: str
    why_approach: str
    relevant_topics: List[str]
    suggested_opening: str
    potential_collaboration_themes: List[str]
    recommended_contact_person: str
    conversation_questions: List[str]
    evidence_sources: List[str]


@dataclass
class CriticReport:
    company_name: str
    problems_found: List[str]
    evidence_gaps: List[str]
    recommendation: CriticOutcome
    checks: Dict[str, bool]


# CONTRACT GROUP 4 — execution context and provider telemetry.
@dataclass
class AgentContext:
    job_id: str
    exhibition_id: str
    company_id: Optional[str] = None


@dataclass
class ProviderUsage:
    provider: str
    operation: str
    request_count: int = 1
    search_count: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    retries: int = 0
    latency_ms: int = 0
    estimated_cost_usd: float = 0.0
    estimated_cost_cny: float = 0.0
    success: bool = True
    cache_hit: bool = False
    error: str = ""


# CONTRACT GROUP 5 — live inbound/outbound company intelligence.
@dataclass
class RevenueAssessment:
    reported_value: Optional[float] = None
    reported_currency: str = ""
    reported_year: Optional[int] = None
    reported_period: str = ""
    source_value: Optional[float] = None
    source_unit: str = ""
    source_quote: str = ""
    source_title: str = ""
    source_url: str = ""
    verification_status: str = "unverified"
    calculation: str = ""
    estimated_range_eur: str = "Unknown"
    confidence: str = "low"
    no_public_revenue: bool = True
    evidence_urls: List[str] = field(default_factory=list)
    scope: str = ""
    estimation_method: str = ""
    historical_values: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class CompanyProduct:
    product_id: str
    name: str
    category: str = ""
    description: str = ""
    evidence_urls: List[str] = field(default_factory=list)


@dataclass
class ProductOpportunity:
    product_id: str
    product_name: str
    market_gap: str = ""
    differentiators: List[str] = field(default_factory=list)
    value_chain_fit: List[str] = field(default_factory=list)
    fit_score: int = 0
    confidence: str = "low"
    outreach_angle: str = ""
    evidence_urls: List[str] = field(default_factory=list)
    evidence_gaps: List[str] = field(default_factory=list)
    confidence_basis: Dict[str, Any] = field(default_factory=dict)


@dataclass
class CompanyTriage:
    company_name: str
    confirmed_name: str
    country: str
    website: str
    track: ResearchTrack
    tier: ResearchTier
    score: int
    score_components: Dict[str, int]
    products: List[CompanyProduct]
    opportunities: List[ProductOpportunity]
    revenue: RevenueAssessment
    china_presence: str
    china_expansion_signal: str
    overseas_expansion_signals: List[str]
    altios_covered: bool
    evidence_confidence: str
    evidence_urls: List[str]
    evidence_gaps: List[str]
    outbound_evidence: Dict[str, Any] = field(default_factory=dict)
    qualification_judgment: Dict[str, Any] = field(default_factory=dict)
    confidence_basis: Dict[str, Any] = field(default_factory=dict)
    classification_basis: Dict[str, Any] = field(default_factory=dict)
    key_contacts: List[Dict[str, Any]] = field(default_factory=list)
    overseas_demand_analysis: List[Dict[str, Any]] = field(default_factory=list)
    recommended_next_steps: List[Dict[str, Any]] = field(default_factory=list)
    status: str = "triaged"
    verified: bool = False
    finalist: bool = False


# CONTRACT GROUP 6 — one shared market context per exhibition.
@dataclass
class MarketBrief:
    exhibition_name: str
    industry: str
    china_market_summary: str
    local_competitors: List[str]
    market_gaps: List[str]
    value_chain_opportunities: List[str]
    product_clusters: List[Dict[str, Any]]
    evidence_urls: List[str]
