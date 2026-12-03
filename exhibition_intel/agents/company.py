"""Legacy Agent 2: resolve legal/company identity before deeper research.

Used by ``pipeline.py`` (demo/original flow), not live ``outbound.py`` triage.
"""

from ..llm import LLMClient
from ..models import RawExhibitor, VerifiedCompanyIdentity, to_dict
from ..tools.base import ToolBundle
from .common import bounded_confidence, strings


class CompanyIdentityAgent:
    name = "agent_2_company_identity"

    def __init__(self, tools: ToolBundle, llm: LLMClient):
        self.tools = tools
        self.llm = llm

    async def run(self, raw: RawExhibitor) -> VerifiedCompanyIdentity:
        query = '"%s" official company website %s' % (raw.company_name, raw.country)
        results = await self.tools.search.search(query, 8)
        response = await self.llm.complete_json(
            "company_identity_verification",
            "Resolve the exhibitor to one company identity. Prefer the exhibitor source and official company domain. "
            "Output {confirmed_name,website,country,industry,confidence_score,ambiguity_notes,evidence_urls}. "
            "Use a lower confidence and explain ambiguity when similarly named entities remain.",
            {"raw_exhibitor": to_dict(raw), "search_results": to_dict(results)},
        )
        return VerifiedCompanyIdentity(
            confirmed_name=str(response.get("confirmed_name") or raw.company_name),
            website=str(response.get("website") or raw.website),
            country=str(response.get("country") or raw.country),
            industry=str(response.get("industry") or raw.category),
            confidence_score=bounded_confidence(response.get("confidence_score")),
            ambiguity_notes=strings(response.get("ambiguity_notes")),
            evidence_urls=strings(response.get("evidence_urls")) or [result.url for result in results[:3]],
        )
