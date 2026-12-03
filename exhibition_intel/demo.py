"""Offline, deterministic providers for a complete and reproducible demo run.

All organizations and facts in this module are synthetic. The demo exercises
the real orchestration, storage, policies, and UI without making network calls.
"""

from typing import Any, Dict, List, Optional

from .llm import LLMClient
from .models import ExtractedPage, SearchResult
from .tools.base import NewsSearchTool, SearchTool, ToolBundle, WebExtractionTool


DEMO_EXHIBITION_URL = "https://future-industries-expo.example/2026"

DEMO_COMPANIES: List[Dict[str, Any]] = [
    {
        "name": "Aster Robotics GmbH", "country": "Germany", "booth": "H4-B12", "category": "Industrial robotics",
        "website": "https://aster-robotics.example", "description": "Modular robotic cells for mid-market manufacturers.",
        "ownership": "Private", "size": "180 employees", "products": ["modular robotic cells", "vision-guided picking"],
        "industries": ["automotive suppliers", "industrial equipment"], "business_model": "Equipment sales plus integration and support",
        "geography": "Sells in Germany, Austria, Czechia, and Poland.", "development": "Opened a Polish integration center in 2026.",
        "partnerships": ["Partnered with SynMotion Controls on robot safety integration."],
        "expansion": ["Polish integration center supports Central European growth."], "role": "Head of International Business Development",
        "relevance": "Cross-border operating model and channel design are plausible consulting topics.", "confidence": 0.94,
    },
    {
        "name": "Novagrid Controls AG", "country": "Switzerland", "booth": "H7-C03", "category": "Energy controls",
        "website": "https://novagrid.example", "description": "Grid-edge control systems for industrial energy users.",
        "ownership": "Publicly listed", "size": "1,200 employees", "products": ["grid-edge controllers", "energy orchestration software"],
        "industries": ["utilities", "energy-intensive manufacturing"], "business_model": "Hardware, software subscriptions, and services",
        "geography": "Commercial operations across Europe and Southeast Asia.", "development": "Created an ASEAN partner program in 2026.",
        "partnerships": ["Signed a systems-integration partnership in Singapore."],
        "expansion": ["ASEAN partner program targets new regional deployments."], "role": "Regional Strategy Director",
        "relevance": "Partner economics and regional portfolio choices are plausible, but public-company internal capabilities require review.", "confidence": 0.96,
    },
    {
        "name": "MicroForge Labs Ltd", "country": "United Kingdom", "booth": "H2-A19", "category": "Additive manufacturing",
        "website": "https://microforge-labs.example", "description": "Prototype micro-additive manufacturing systems.",
        "ownership": "Private", "size": "7 employees", "products": ["micro-additive prototype platform"],
        "industries": ["research laboratories"], "business_model": "Prototype equipment sales",
        "geography": "Early customers in the United Kingdom and France.", "development": "Released a laboratory beta unit in 2026.",
        "partnerships": [], "expansion": [], "role": "Founder",
        "relevance": "Technical promise exists, but current scale suggests limited consulting budget potential.", "confidence": 0.91,
    },
    {
        "name": "LocalMotion Systems Sp. z o.o.", "country": "Poland", "booth": "H5-D08", "category": "Material handling",
        "website": "https://localmotion.example", "description": "Conveyors and handling systems for Polish food processors.",
        "ownership": "Private", "size": "55 employees", "products": ["conveyor systems", "pallet handling modules"],
        "industries": ["food processing"], "business_model": "Project-based equipment and installation",
        "geography": "Domestic only; the company serves customers in Poland.", "development": "Expanded its domestic service team in 2025.",
        "partnerships": [], "expansion": [], "role": "Managing Director",
        "relevance": "No plausible consulting relevance is evidenced beyond the company's current domestic execution focus.", "confidence": 0.93,
    },
    {
        "name": "QuantaSight Analytics BV", "country": "Netherlands", "booth": "H8-E14", "category": "Industrial AI",
        "website": "https://quantasight.example", "description": "Machine-vision analytics for production quality teams.",
        "ownership": "Private", "size": "Unknown", "products": ["machine-vision quality analytics"],
        "industries": ["electronics", "packaging"], "business_model": "Annual software subscriptions with deployment services",
        "geography": "Customers are referenced in Benelux and Germany.", "development": "Added a packaging inspection module in 2026.",
        "partnerships": ["Technology integration with an industrial camera vendor."],
        "expansion": ["Recruiting German implementation partners."], "role": "VP Business Development",
        "relevance": "Partner-led entry and segment prioritization are plausible consulting topics, subject to confirming company scale.", "confidence": 0.90,
    },
    {
        "name": "HelioTherm Process SAS", "country": "France", "booth": "H1-F05", "category": "Industrial heat",
        "website": "https://heliotherm-process.example", "description": "Electrified process-heat modules for industrial plants.",
        "ownership": "Private", "size": "240 employees", "products": ["electrified process-heat modules", "heat recovery controls"],
        "industries": ["chemicals", "food and beverage"], "business_model": "Engineered systems and lifecycle services",
        "geography": "Projects in France, Spain, Belgium, and Italy.", "development": "Established a Spanish applications office in 2026.",
        "partnerships": ["Joint demonstration project with an industrial boiler integrator."],
        "expansion": ["Spanish office supports Southern European projects."], "role": "Director of Corporate Development",
        "relevance": "Market-entry sequencing and service-model design are plausible consulting themes.", "confidence": 0.95,
    },
    {
        "name": "SinoPulse Sensors Co., Ltd.", "country": "China", "booth": "H6-G22", "category": "Industrial sensors",
        "website": "https://sinopulse-sensors.example", "description": "Condition-monitoring sensors for rotating equipment.",
        "ownership": "Private", "size": "460 employees", "products": ["wireless vibration sensors", "condition monitoring gateways"],
        "industries": ["power generation", "heavy industry"], "business_model": "Sensor hardware, monitoring software, and distributor sales",
        "geography": "Sales in China with distributors in Germany and Türkiye.", "development": "Announced an EU calibration partnership in 2026.",
        "partnerships": ["Calibration-services partnership in Germany."],
        "expansion": ["Building European technical support through partners."], "role": "General Manager, International Business",
        "relevance": "European channel governance and after-sales design are plausible consulting topics.", "confidence": 0.88,
    },
    {
        "name": "Axiom Dynamics", "country": "United States", "booth": "H3-H11", "category": "Digital twins",
        "website": "https://axiom-dynamics-industrial.example", "description": "Industrial digital-twin software for commissioning teams.",
        "ownership": "Private", "size": "95 employees", "products": ["commissioning digital-twin software"],
        "industries": ["industrial automation"], "business_model": "Enterprise software subscriptions and implementation",
        "geography": "Customers referenced in North America; European presence is unclear.", "development": "Presented a simulation connector in 2026.",
        "partnerships": [], "expansion": ["Evaluating European integration partners."], "role": "Chief Commercial Officer",
        "relevance": "European partner selection may be relevant, but the similarly named entities require identity review.", "confidence": 0.56,
    },
    {
        "name": "NordWerk Circular AB", "country": "Sweden", "booth": "H9-J04", "category": "Circular manufacturing",
        "website": "https://nordwerk-circular.example", "description": "Component remanufacturing programs for industrial OEMs.",
        "ownership": "Private", "size": "320 employees", "products": ["remanufacturing operations", "reverse-logistics software"],
        "industries": ["industrial OEMs", "off-highway equipment"], "business_model": "Multi-year remanufacturing service contracts",
        "geography": "Facilities in Sweden and Denmark with customers across Northern Europe.", "development": "Selected a site for a German pilot line in 2026.",
        "partnerships": ["Reverse-logistics partnership with a regional carrier."],
        "expansion": ["German pilot line is planned for 2027."], "role": "VP Strategy and Expansion",
        "relevance": "Network design, pilot economics, and commercial scaling are plausible consulting themes.", "confidence": 0.97,
    },
    {
        "name": "TerraFlux Drives S.r.l.", "country": "Italy", "booth": "H4-K16", "category": "Electric drives",
        "website": "https://terraflux-drives.example", "description": "High-efficiency drives for pumps and compressors.",
        "ownership": "Family-owned private", "size": "210 employees", "products": ["high-efficiency variable-speed drives"],
        "industries": ["water infrastructure", "process industries"], "business_model": "Product sales through OEM and distribution channels",
        "geography": "Distribution in Italy, Greece, and the Middle East.", "development": "Appointed a Gulf-region distributor in 2026.",
        "partnerships": ["Distribution agreement covering three Gulf markets."],
        "expansion": ["Gulf-region distributor broadens service coverage."], "role": "International Sales and Partnerships Director",
        "relevance": "Distributor performance management and regional offer localization are plausible consulting topics.", "confidence": 0.94,
    },
]


def _find_company(text: str) -> Optional[Dict[str, Any]]:
    folded = text.casefold()
    for company in DEMO_COMPANIES:
        if company["name"].casefold() in folded or company["website"].split("//", 1)[1] in folded:
            return company
    return None


class DemoSearchTool(SearchTool, NewsSearchTool):
    async def search(self, query: str, limit: int = 8) -> List[SearchResult]:
        company = _find_company(query)
        if company:
            base = company["website"]
            return [
                SearchResult(company["name"] + " | Official site", base, company["description"]),
                SearchResult("About " + company["name"], base + "/about", company["geography"]),
                SearchResult(company["name"] + " products", base + "/products", ", ".join(company["products"])),
                SearchResult(company["name"] + " news", base + "/news", company["development"], "2026-04-15"),
                SearchResult("Contact " + company["name"], base + "/contact", company["role"]),
            ][:limit]
        return [
            SearchResult("Future Industries Expo 2026 | Official", DEMO_EXHIBITION_URL, "Official exhibition website"),
            SearchResult("Exhibitor directory | Future Industries Expo", DEMO_EXHIBITION_URL + "/exhibitors", "Company, country, booth, category, description, website"),
            SearchResult("Sponsors and partners | Future Industries Expo", DEMO_EXHIBITION_URL + "/partners", "Official sponsor and partner list"),
        ][:limit]

    async def search_news(self, query: str, limit: int = 6) -> List[SearchResult]:
        company = _find_company(query)
        if not company:
            return []
        slug = company["website"].split("//", 1)[1].split(".", 1)[0]
        return [
            SearchResult(
                company["name"] + " development update",
                "https://industry-wire.example/2026/" + slug,
                company["development"],
                "2026-05-03",
            )
        ][:limit]


class DemoWebExtractionTool(WebExtractionTool):
    async def extract(self, url: str) -> ExtractedPage:
        if url == DEMO_EXHIBITION_URL:
            return ExtractedPage(url, "Future Industries Expo 2026", "Official exhibition for industrial technology. Exhibitor directory and partners are linked.")
        if url.endswith("/exhibitors"):
            lines = ["Company | Country | Booth | Category | Description | Website"]
            for company in DEMO_COMPANIES:
                lines.append(" | ".join([company["name"], company["country"], company["booth"], company["category"], company["description"], company["website"]]))
            return ExtractedPage(url, "Official exhibitor directory", "\n".join(lines))
        if url.endswith("/partners"):
            return ExtractedPage(url, "Official partners", "Exhibition ecosystem partners. Exhibiting companies are listed in the directory.")
        company = _find_company(url)
        if not company:
            raise RuntimeError("No demo fixture for URL: " + url)
        text = " ".join(
            [
                company["name"] + ".",
                company["description"],
                "Ownership: " + company["ownership"] + ".",
                "Company size: " + company["size"] + ".",
                "Products: " + ", ".join(company["products"]) + ".",
                "Industries: " + ", ".join(company["industries"]) + ".",
                "Business model: " + company["business_model"] + ".",
                "Geography: " + company["geography"],
                "Recent development: " + company["development"],
                "Partnerships: " + (" ".join(company["partnerships"]) or "None disclosed in this fixture."),
                "Expansion: " + (" ".join(company["expansion"]) or "No expansion activity disclosed."),
                "Contact role: " + company["role"] + ".",
            ]
        )
        return ExtractedPage(url, company["name"] + " source", text, "2026-05-03" if "industry-wire" in url else None)


class DemoLLM(LLMClient):
    def _company(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        company = _find_company(str(payload))
        if not company:
            raise RuntimeError("Demo LLM could not identify a fixture company")
        return company

    async def complete_json(self, task: str, instructions: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        if task == "exhibitor_discovery":
            return {
                "exhibitors": [
                    {
                        "company_name": c["name"], "country": c["country"], "booth": c["booth"],
                        "category": c["category"], "description": c["description"], "website": c["website"],
                        "source_url": DEMO_EXHIBITION_URL + "/exhibitors",
                    }
                    for c in DEMO_COMPANIES
                ]
            }
        company = self._company(payload)
        urls = [company["website"], company["website"] + "/about", company["website"] + "/products", company["website"] + "/news"]
        if task == "company_identity_verification":
            notes = ["Multiple similarly named organizations remain; manual entity confirmation is required."] if company["confidence"] < 0.60 else []
            return {
                "confirmed_name": company["name"], "website": company["website"], "country": company["country"],
                "industry": company["category"], "confidence_score": company["confidence"], "ambiguity_notes": notes,
                "evidence_urls": [company["website"], DEMO_EXHIBITION_URL + "/exhibitors"],
            }
        if task == "research_reading":
            sections = {
                "company_overview": {"verified_facts": [company["description"], "Ownership: " + company["ownership"], "Company size: " + company["size"]], "analyst_interpretation": []},
                "business_model": {"verified_facts": [company["business_model"]], "analyst_interpretation": []},
                "products_services": {"verified_facts": company["products"], "analyst_interpretation": []},
                "target_customers": {"verified_facts": company["industries"], "analyst_interpretation": []},
                "geographic_presence": {"verified_facts": [company["geography"]], "analyst_interpretation": []},
                "competitive_positioning": {"verified_facts": [], "analyst_interpretation": ["The described offer targets a defined industrial workflow; comparative differentiation is not proven."]},
                "recent_developments": {"verified_facts": [company["development"]], "analyst_interpretation": []},
                "strategic_signals": {"verified_facts": company["partnerships"] + company["expansion"], "analyst_interpretation": [company["relevance"]]},
            }
            gaps = ["No independently verified revenue data.", "No supported market-share data."]
            if company["size"] == "Unknown":
                gaps.append("Company size is not disclosed in the collected sources.")
            return {"sections": sections, "information_gaps": gaps, "evidence_index": {"identity": urls[:2], "products": [urls[2]], "development": [urls[3]]}}
        if task == "profile_structuring":
            return {
                "company_name": company["name"], "country": company["country"], "ownership_type": company["ownership"],
                "company_size": company["size"], "products": company["products"], "industries_served": company["industries"],
                "business_model": company["business_model"], "latest_updates": [company["development"]],
                "partnerships": company["partnerships"], "expansion_activities": company["expansion"],
                "contacts": [{"role": company["role"], "name": "Not identified"}], "evidence_sources": urls,
            }
        if task == "market_relevance":
            points = [
                {"observation": company["development"], "evidence": [urls[3]], "implication": company["relevance"]},
            ]
            return {"market_category": company["category"], "points": points, "consulting_relevance": company["relevance"], "confidence": "medium" if company["confidence"] < 0.8 else "high"}
        if task == "outreach_strategy":
            theme = "International growth choices and execution model"
            return {
                "why_approach": company["relevance"],
                "relevant_topics": ["Expansion priorities", "Partner or channel operating model"],
                "suggested_opening": "Your recent development suggests a concrete shift in how you serve new markets. How are you deciding where internal capability ends and partner capability begins?",
                "potential_collaboration_themes": [theme, "Market and partner prioritization"],
                "recommended_contact_person": company["role"],
                "conversation_questions": ["Which market assumption is currently least validated?", "What must a regional partner own versus the central team?", "Which decision needs external evidence this quarter?"],
                "evidence_sources": [urls[3]],
            }
        if task == "critic":
            checks = payload.get("checks", {})
            gaps = [] if checks.get("evidence_sufficient") else ["Source coverage is too thin."]
            problems = [] if checks.get("consulting_relevance_evidenced") else ["Consulting relevance is not evidence-backed."]
            recommendation = "Proceed" if all(checks.values()) else ("Reject" if not checks.get("company_identity_sufficient") else "Review")
            return {"problems_found": problems, "evidence_gaps": gaps, "recommendation": recommendation}
        raise RuntimeError("Demo LLM does not implement task: " + task)


def build_demo_tools() -> ToolBundle:
    provider = DemoSearchTool()
    return ToolBundle(search=provider, news=provider, web=DemoWebExtractionTool())
