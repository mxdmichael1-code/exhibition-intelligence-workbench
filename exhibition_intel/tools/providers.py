"""Low-level search/news/web-extraction provider implementations.

Agents depend on interfaces in ``tools/base.py``; provider construction and raw
HTTP details stay here. Live company research itself uses ``doubao.py``.
"""

import asyncio
import io
import json
import re
from html.parser import HTMLParser
from http.client import HTTPException
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ..config import Settings
from ..models import ExtractedPage, SearchResult
from .base import NewsSearchTool, SearchTool, ToolBundle, WebExtractionTool


def _http_json(
    url: str,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    body: Optional[Dict[str, Any]] = None,
    timeout: int = 25,
) -> Dict[str, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request_headers = {"User-Agent": "ExhibitionIntelligence/0.1"}
    request_headers.update(headers or {})
    if body is not None:
        request_headers.setdefault("Content-Type", "application/json")
    request = Request(url, data=data, headers=request_headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, OSError, HTTPException) as exc:
        raise RuntimeError("HTTP request failed for %s: %s" % (url, exc)) from exc


class TavilySearchTool(SearchTool, NewsSearchTool):
    def __init__(self, api_key: str, timeout: int = 25):
        if not api_key:
            raise ValueError("TAVILY_API_KEY is required for Tavily")
        self.api_key = api_key
        self.timeout = timeout

    async def search(self, query: str, limit: int = 8) -> List[SearchResult]:
        return await self._search(query, limit, "general")

    async def search_news(self, query: str, limit: int = 6) -> List[SearchResult]:
        return await self._search(query, limit, "news")

    async def _search(self, query: str, limit: int, topic: str) -> List[SearchResult]:
        payload = await asyncio.to_thread(
            _http_json,
            "https://api.tavily.com/search",
            "POST",
            None,
            {"api_key": self.api_key, "query": query, "max_results": limit, "topic": topic},
            self.timeout,
        )
        return [
            SearchResult(
                title=item.get("title", ""),
                url=item.get("url", ""),
                snippet=item.get("content", ""),
                published_date=item.get("published_date"),
            )
            for item in payload.get("results", [])
            if item.get("url")
        ]


class SerpAPISearchTool(SearchTool, NewsSearchTool):
    def __init__(self, api_key: str, timeout: int = 25):
        if not api_key:
            raise ValueError("SERPAPI_API_KEY is required for SerpAPI")
        self.api_key = api_key
        self.timeout = timeout

    async def search(self, query: str, limit: int = 8) -> List[SearchResult]:
        params = urlencode({"engine": "google", "q": query, "api_key": self.api_key, "num": limit})
        payload = await asyncio.to_thread(_http_json, "https://serpapi.com/search.json?" + params, "GET", None, None, self.timeout)
        return self._parse(payload.get("organic_results", []), limit)

    async def search_news(self, query: str, limit: int = 6) -> List[SearchResult]:
        params = urlencode({"engine": "google_news", "q": query, "api_key": self.api_key})
        payload = await asyncio.to_thread(_http_json, "https://serpapi.com/search.json?" + params, "GET", None, None, self.timeout)
        return self._parse(payload.get("news_results", []), limit)

    @staticmethod
    def _parse(items: List[Dict[str, Any]], limit: int) -> List[SearchResult]:
        results = []
        for item in items[:limit]:
            if not item.get("link"):
                continue
            results.append(
                SearchResult(
                    title=item.get("title", ""),
                    url=item.get("link", ""),
                    snippet=item.get("snippet", ""),
                    published_date=item.get("date"),
                )
            )
        return results


class DoubaoSearchTool(SearchTool, NewsSearchTool):
    """Search adapter backed by Doubao Responses API's built-in web_search tool."""

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        web_search_enabled: bool = True,
        timeout: int = 180,
    ):
        # Import lazily because the Doubao client reuses this module's HTTP helper.
        from ..doubao import DoubaoResearchClient

        self.client = DoubaoResearchClient(
            api_key,
            base_url,
            model,
            web_search_enabled=web_search_enabled,
            timeout=timeout,
        )

    async def search(self, query: str, limit: int = 8) -> List[SearchResult]:
        return await self._search(query, limit, news=False)

    async def search_news(self, query: str, limit: int = 6) -> List[SearchResult]:
        return await self._search(query, limit, news=True)

    async def _search(self, query: str, limit: int, news: bool) -> List[SearchResult]:
        response, _usage = await self.client.complete_json(
            "news_search" if news else "web_search",
            "Search the public web and return {results:[{title,url,snippet,published_date}]}. "
            "Use direct source URLs, not search-result pages. Return at most %s results. %s"
            % (
                limit,
                "Prioritize recent reporting and include published_date when supported."
                if news
                else "Prioritize official and primary sources.",
            ),
            {"query": query, "limit": limit},
            use_search=True,
            thinking=False,
        )
        results: List[SearchResult] = []
        items = response.get("results", [])
        if isinstance(items, list):
            for item in items[:limit]:
                if not isinstance(item, dict):
                    continue
                url = str(item.get("url") or item.get("link") or "").strip()
                if not url.startswith(("http://", "https://")):
                    continue
                results.append(
                    SearchResult(
                        title=str(item.get("title") or url),
                        url=url,
                        snippet=str(item.get("snippet") or item.get("summary") or ""),
                        published_date=str(item.get("published_date") or item.get("date") or "") or None,
                    )
                )
        if not results:
            for url in response.get("evidence_urls", [])[:limit]:
                if isinstance(url, str) and url.startswith(("http://", "https://")):
                    results.append(SearchResult(title=url, url=url))
        return results


class _ReadableHTMLParser(HTMLParser):
    BLOCKED = {"script", "style", "svg", "noscript"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.parts: List[str] = []
        self.title_parts: List[str] = []
        self.in_title = False

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self.BLOCKED:
            self.depth += 1
        if tag == "title":
            self.in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag in self.BLOCKED and self.depth:
            self.depth -= 1
        if tag == "title":
            self.in_title = False

    def handle_data(self, data: str) -> None:
        clean = re.sub(r"\s+", " ", data).strip()
        if not clean:
            return
        if self.in_title:
            self.title_parts.append(clean)
        if not self.depth:
            self.parts.append(clean)


class BasicWebExtractionTool(WebExtractionTool):
    """Readable-text fallback for sites that do not require a browser."""

    def __init__(self, timeout: int = 25, max_characters: int = 30000):
        self.timeout = timeout
        self.max_characters = max_characters

    async def extract(self, url: str) -> ExtractedPage:
        return await asyncio.to_thread(self._extract_sync, url)

    def _extract_sync(self, url: str) -> ExtractedPage:
        request = Request(url, headers={"User-Agent": "Mozilla/5.0 ExhibitionIntelligence/0.1"})
        try:
            with urlopen(request, timeout=self.timeout) as response:
                content_type = response.headers.get("Content-Type", "")
                read_limit = 20_000_000 if "pdf" in content_type.lower() else self.max_characters * 4
                raw = response.read(read_limit)
        except (HTTPError, URLError, TimeoutError, OSError, HTTPException) as exc:
            raise RuntimeError("Could not extract %s: %s" % (url, exc)) from exc
        if "pdf" in content_type.lower() or raw.startswith(b"%PDF"):
            try:
                from pypdf import PdfReader

                reader = PdfReader(io.BytesIO(raw))
                parts: List[str] = []
                for page in reader.pages:
                    parts.append(page.extract_text() or "")
                    if sum(len(part) for part in parts) >= self.max_characters:
                        break
                return ExtractedPage(
                    url=url,
                    title=url,
                    text="\n".join(parts)[: self.max_characters],
                )
            except Exception as exc:
                raise RuntimeError("Could not extract PDF text from %s: %s" % (url, exc)) from exc
        text = raw.decode("utf-8", errors="replace")
        if "html" not in content_type.lower() and not text.lstrip().lower().startswith("<!doctype"):
            return ExtractedPage(url=url, title=url, text=text[: self.max_characters])
        parser = _ReadableHTMLParser()
        parser.feed(text)
        readable = "\n".join(parser.parts)
        return ExtractedPage(
            url=url,
            title=" ".join(parser.title_parts) or url,
            text=readable[: self.max_characters],
        )


class FirecrawlExtractionTool(WebExtractionTool):
    def __init__(self, api_key: str, timeout: int = 25, max_characters: int = 30000):
        if not api_key:
            raise ValueError("FIRECRAWL_API_KEY is required for Firecrawl")
        self.api_key = api_key
        self.timeout = timeout
        self.max_characters = max_characters

    async def extract(self, url: str) -> ExtractedPage:
        payload = await asyncio.to_thread(
            _http_json,
            "https://api.firecrawl.dev/v1/scrape",
            "POST",
            {"Authorization": "Bearer " + self.api_key},
            {"url": url, "formats": ["markdown"]},
            self.timeout,
        )
        data = payload.get("data", payload)
        metadata = data.get("metadata", {})
        return ExtractedPage(
            url=url,
            title=metadata.get("title", url),
            text=data.get("markdown", "")[: self.max_characters],
            published_date=metadata.get("publishedTime"),
        )


def build_live_tools(settings: Settings) -> ToolBundle:
    if settings.search_provider == "doubao":
        search = DoubaoSearchTool(
            settings.doubao_api_key,
            settings.doubao_base_url,
            settings.doubao_model,
            settings.doubao_web_search_enabled,
            max(180, settings.http_timeout_seconds),
        )
    elif settings.search_provider == "serpapi":
        search = SerpAPISearchTool(settings.serpapi_api_key, settings.http_timeout_seconds)
    elif settings.search_provider == "tavily":
        search = TavilySearchTool(settings.tavily_api_key, settings.http_timeout_seconds)
    else:
        raise ValueError("SEARCH_PROVIDER must be doubao, serpapi, or tavily")
    if settings.firecrawl_api_key:
        web: WebExtractionTool = FirecrawlExtractionTool(
            settings.firecrawl_api_key,
            settings.http_timeout_seconds,
            settings.max_source_characters,
        )
    else:
        web = BasicWebExtractionTool(settings.http_timeout_seconds, settings.max_source_characters)
    return ToolBundle(search=search, news=search, web=web)
