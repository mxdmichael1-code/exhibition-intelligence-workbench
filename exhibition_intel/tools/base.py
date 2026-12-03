"""Tool contracts. Agents depend on these interfaces, never on providers."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import List

from ..models import ExtractedPage, SearchResult


class SearchTool(ABC):
    @abstractmethod
    async def search(self, query: str, limit: int = 8) -> List[SearchResult]:
        raise NotImplementedError


class NewsSearchTool(ABC):
    @abstractmethod
    async def search_news(self, query: str, limit: int = 6) -> List[SearchResult]:
        raise NotImplementedError


class WebExtractionTool(ABC):
    @abstractmethod
    async def extract(self, url: str) -> ExtractedPage:
        raise NotImplementedError


@dataclass
class ToolBundle:
    search: SearchTool
    news: NewsSearchTool
    web: WebExtractionTool

