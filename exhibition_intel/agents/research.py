"""Legacy Agents 3A/3B/3C: collect, read, then structure separate handoffs.

Used by ``pipeline.py``. The separation prevents the structuring agent from
quietly bypassing the source-reading memo.
"""

import asyncio
from typing import Any, Dict, List, Tuple
from urllib.parse import urlparse

from ..llm import LLMClient
from ..models import (
    CompanyProfile,
    MemoSection,
    ResearchMemo,
    ResearchPackage,
    SourceDocument,
    VerifiedCompanyIdentity,
    to_dict,
)
from ..tools.base import ToolBundle
from .common import dicts, strings


class SourceCollectionAgent:
    name = "agent_3a_source_collection"

    def __init__(self, tools: ToolBundle, max_documents: int = 10):
        self.tools = tools
        self.max_documents = max_documents

    async def run(self, identity: VerifiedCompanyIdentity) -> ResearchPackage:
        company = identity.confirmed_name
        host = urlparse(identity.website).netloc
        queries = [
            'site:%s about company' % host if host else '"%s" about company' % company,
            'site:%s products solutions services' % host if host else '"%s" products solutions' % company,
            'site:%s news partnerships expansion contact' % host if host else '"%s" partnerships expansion contact' % company,
        ]
        search_batches = await asyncio.gather(*(self.tools.search.search(query, 5) for query in queries))
        news_query = '"%s" partnership expansion funding recent' % company
        news_results = await self.tools.news.search_news(news_query, 5)

        candidates: List[Tuple[str, str, Any]] = []
        if identity.website:
            candidates.append((identity.website, "company_homepage", None))
        for batch in search_batches:
            for result in batch:
                source_type = "company_website" if host and urlparse(result.url).netloc == host else "external"
                candidates.append((result.url, source_type, result))
        for result in news_results:
            candidates.append((result.url, "news", result))

        unique = []
        seen = set()
        for candidate in candidates:
            normalized = candidate[0].rstrip("/")
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            unique.append(candidate)
            if len(unique) >= self.max_documents:
                break

        semaphore = asyncio.Semaphore(4)

        async def retrieve(candidate: Tuple[str, str, Any]) -> SourceDocument:
            url, source_type, result = candidate
            async with semaphore:
                try:
                    page = await self.tools.web.extract(url)
                    return SourceDocument(
                        url=url,
                        title=page.title or (result.title if result else url),
                        date=page.published_date or (result.published_date if result else None),
                        extracted_text=page.text,
                        source_type=source_type,
                    )
                except Exception as exc:
                    return SourceDocument(
                        url=url,
                        title=result.title if result else url,
                        date=result.published_date if result else None,
                        extracted_text=result.snippet if result else "",
                        source_type=source_type,
                        retrieval_error=str(exc),
                    )

        documents = await asyncio.gather(*(retrieve(item) for item in unique))
        notes = []
        failed = sum(1 for document in documents if document.retrieval_error)
        if failed:
            notes.append("%s source(s) could not be fully extracted; snippets were retained when available." % failed)
        if not documents:
            notes.append("No source documents were found; later agents must mark evidence gaps.")
        return ResearchPackage(
            company_name=company,
            documents=list(documents),
            queries=queries + [news_query],
            collection_notes=notes,
        )


class ResearchReadingAgent:
    name = "agent_3b_research_reading"
    SECTION_NAMES = (
        "company_overview",
        "business_model",
        "products_services",
        "target_customers",
        "geographic_presence",
        "competitive_positioning",
        "recent_developments",
        "strategic_signals",
    )

    def __init__(self, llm: LLMClient):
        self.llm = llm

    async def run(self, package: ResearchPackage) -> ResearchMemo:
        documents = []
        for document in package.documents:
            data = to_dict(document)
            data["extracted_text"] = data["extracted_text"][:10000]
            documents.append(data)
        response = await self.llm.complete_json(
            "research_reading",
            "Act as a junior consulting analyst. Read the source material before imposing a profile schema. "
            "Return {sections:{section_name:{verified_facts:[],analyst_interpretation:[]}},information_gaps:[],evidence_index:{claim_key:[urls]}}. "
            "Use exactly these sections: %s. Keep facts separate from interpretation and cite URLs in the evidence index." % ", ".join(self.SECTION_NAMES),
            {"company_name": package.company_name, "documents": documents, "collection_notes": package.collection_notes},
        )
        raw_sections = response.get("sections", {}) if isinstance(response.get("sections"), dict) else {}
        sections = {}
        for name in self.SECTION_NAMES:
            raw = raw_sections.get(name, {}) if isinstance(raw_sections.get(name), dict) else {}
            sections[name] = MemoSection(
                verified_facts=strings(raw.get("verified_facts")),
                analyst_interpretation=strings(raw.get("analyst_interpretation")),
            )
        raw_index = response.get("evidence_index", {})
        evidence_index = {
            str(key): strings(value) for key, value in raw_index.items()
        } if isinstance(raw_index, dict) else {}
        return ResearchMemo(
            company_name=package.company_name,
            sections=sections,
            information_gaps=strings(response.get("information_gaps")),
            evidence_index=evidence_index,
        )


class ProfileStructuringAgent:
    name = "agent_3c_profile_structuring"

    def __init__(self, llm: LLMClient):
        self.llm = llm

    async def run(self, identity: VerifiedCompanyIdentity, memo: ResearchMemo) -> CompanyProfile:
        response = await self.llm.complete_json(
            "profile_structuring",
            "Convert only the supplied research memo into a structured profile. Do not revisit raw webpages and do not infer missing facts. "
            "Output {company_name,country,ownership_type,company_size,products,industries_served,business_model,latest_updates,partnerships,expansion_activities,contacts,evidence_sources}. "
            "Use 'Unknown' when the memo does not support a scalar field.",
            {"verified_identity": to_dict(identity), "research_memo": to_dict(memo)},
        )
        contacts = []
        for item in dicts(response.get("contacts")):
            contacts.append({str(key): str(value) for key, value in item.items() if value is not None})
        evidence_sources = strings(response.get("evidence_sources"))
        if not evidence_sources:
            for urls in memo.evidence_index.values():
                evidence_sources.extend(url for url in urls if url not in evidence_sources)
        return CompanyProfile(
            company_name=str(response.get("company_name") or identity.confirmed_name),
            country=str(response.get("country") or identity.country or "Unknown"),
            ownership_type=str(response.get("ownership_type") or "Unknown"),
            company_size=str(response.get("company_size") or "Unknown"),
            products=strings(response.get("products")),
            industries_served=strings(response.get("industries_served")),
            business_model=str(response.get("business_model") or "Unknown"),
            latest_updates=strings(response.get("latest_updates")),
            partnerships=strings(response.get("partnerships")),
            expansion_activities=strings(response.get("expansion_activities")),
            contacts=contacts,
            evidence_sources=evidence_sources,
        )
