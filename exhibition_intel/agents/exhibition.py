"""Optional company-list discovery before the live company pipeline.

Agent 0 maps official exhibition pages. Agent 1 extracts every named exhibitor,
sponsor, or partner into ``RawExhibitor`` records. Manual-company runs bypass
both agents entirely.
"""

import asyncio
from typing import List
from urllib.parse import urlparse

from ..llm import LLMClient
from ..models import ExhibitionInput, ExhibitionSourcePackage, RawExhibitor, SearchResult, to_dict
from ..tools.base import ToolBundle
from .common import bounded_confidence, dicts, strings


class ExhibitionInformationAgent:
    """Agent 0: find the official site, directory, and sponsor/partner page."""
    name = "agent_0_exhibition_information"

    def __init__(self, tools: ToolBundle):
        self.tools = tools

    async def run(self, item: ExhibitionInput) -> ExhibitionSourcePackage:
        """Input ExhibitionInput; output a cited ExhibitionSourcePackage."""
        queries = [
            '"%s" %s official website' % (item.name, item.year),
            '"%s" %s exhibitor directory' % (item.name, item.year),
            '"%s" %s sponsors partners' % (item.name, item.year),
        ]
        official_results, directory_results, sponsor_results = await asyncio.gather(
            *(self.tools.search.search(query, 6) for query in queries)
        )
        official = self._choose(official_results, ("official", item.name.lower().split()[0]))
        official_host = urlparse(official.url).netloc if official else ""
        directory = self._choose(directory_results, ("exhibitor", "directory"), official_host)
        sponsor = self._choose(sponsor_results, ("sponsor", "partner"), official_host)
        evidence = [result.url for result in (official, directory, sponsor) if result and result.url]
        confidence = 0.25 + 0.25 * len(evidence)
        if official_host and directory and urlparse(directory.url).netloc == official_host:
            confidence += 0.15
        fields = ["company_name", "source_url"]
        directory_text = ((directory.title + " " + directory.snippet) if directory else "").lower()
        for field, tokens in {
            "country": ("country", "location"),
            "booth": ("booth", "hall", "stand"),
            "category": ("category", "sector"),
            "description": ("description", "profile"),
            "website": ("website", "homepage"),
        }.items():
            if any(token in directory_text for token in tokens):
                fields.append(field)
        return ExhibitionSourcePackage(
            exhibition_name=item.name,
            year=item.year,
            official_website=official.url if official else "",
            exhibitor_directory_url=directory.url if directory else "",
            sponsor_url=sponsor.url if sponsor else "",
            available_data_fields=fields,
            source_confidence=bounded_confidence(confidence),
            evidence_urls=evidence,
        )

    @staticmethod
    def _choose(results: List[SearchResult], keywords: tuple, preferred_host: str = "") -> SearchResult:
        # FUTURE AGENT HOOK — exhibition-source adjudication:
        # This keyword/host score is a provisional fallback. A later source-map
        # agent should compare candidate pages, explain why one is official and
        # current for the requested year, and preserve rejected alternatives.
        if not results:
            return None  # type: ignore
        ranked = []
        for result in results:
            haystack = (result.title + " " + result.snippet + " " + result.url).lower()
            score = sum(2 for keyword in keywords if keyword and keyword.lower() in haystack)
            if preferred_host and urlparse(result.url).netloc == preferred_host:
                score += 3
            ranked.append((score, result))
        return max(ranked, key=lambda pair: pair[0])[1]


class ExhibitorDiscoveryAgent:
    """Agent 1: extract a high-recall company list from mapped official pages."""
    name = "agent_1_exhibitor_discovery"

    def __init__(self, tools: ToolBundle, llm: LLMClient):
        self.tools = tools
        self.llm = llm

    async def run(self, package: ExhibitionSourcePackage) -> List[RawExhibitor]:
        """Input source package; output deduplicated unverified exhibitors."""
        urls = [package.exhibitor_directory_url, package.sponsor_url, package.official_website]
        pages = []
        for url in dict.fromkeys(url for url in urls if url):
            try:
                pages.append(await self.tools.web.extract(url))
            except Exception as exc:
                pages.append({"url": url, "title": "retrieval error", "text": "ERROR: %s" % exc})
        payload = await self.llm.complete_json(
            "exhibitor_discovery",
            "Extract every exhibiting, sponsoring, or partner company present in the supplied official pages. "
            "Prioritize recall and do not filter. Output {exhibitors:[{company_name,country,booth,category,description,website,source_url}]}. "
            "Do not treat navigation labels or the exhibition organizer as exhibitors unless explicitly listed.",
            {"source_package": to_dict(package), "pages": to_dict(pages)},
        )
        exhibitors = []
        seen = set()
        for item in dicts(payload.get("exhibitors")):
            name = str(item.get("company_name", "")).strip()
            key = name.casefold()
            if not name or key in seen:
                continue
            seen.add(key)
            exhibitors.append(
                RawExhibitor(
                    company_name=name,
                    country=str(item.get("country", "")),
                    booth=str(item.get("booth", "")),
                    category=str(item.get("category", "")),
                    description=str(item.get("description", "")),
                    website=str(item.get("website", "")),
                    source_url=str(item.get("source_url", package.exhibitor_directory_url)),
                )
            )
        return exhibitors
