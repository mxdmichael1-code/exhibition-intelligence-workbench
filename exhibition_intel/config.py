"""Configuration boundary: `.env` loading, defaults, provider keys, and caps.

Start here when changing model names, API endpoints, concurrency, verification
budgets, cache lifetimes, or the database path.
"""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


def optional_positive_int(value: str) -> Optional[int]:
    value = value.strip()
    if not value:
        return None
    parsed = int(value)
    return parsed if parsed > 0 else None


def load_env_file(path: str, override: bool = False) -> None:
    """Load simple KEY=VALUE entries without evaluating shell expressions."""
    env_path = Path(path).expanduser()
    if not env_path.is_file():
        raise FileNotFoundError("Environment file not found: %s" % env_path)
    for number, raw_line in enumerate(env_path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            raise ValueError("Invalid environment entry on line %s" % number)
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key.replace("_", "").isalnum() or key[0].isdigit():
            raise ValueError("Invalid environment key on line %s" % number)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if override or key not in os.environ:
            os.environ[key] = value


@dataclass
class Settings:
    database_path: str = "exhibition_intel.db"
    max_company_workers: int = 2
    http_timeout_seconds: int = 25
    max_source_characters: int = 30000
    llm_provider: str = "kimi"
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4.1-mini"
    kimi_api_key: str = ""
    kimi_base_url: str = "https://api.moonshot.cn/v1"
    kimi_model: str = "kimi-k3"
    kimi_reasoning_effort: str = "adaptive"
    kimi_max_completion_tokens: Optional[int] = None
    kimi_supervisor_enabled: bool = True
    kimi_supervisor_max_rounds: int = 60
    kimi_supervisor_max_reruns: int = 3
    search_provider: str = "doubao"
    tavily_api_key: str = ""
    serpapi_api_key: str = ""
    firecrawl_api_key: str = ""
    doubao_api_key: str = ""
    doubao_base_url: str = "https://ark.cn-beijing.volces.com/api/v3"
    doubao_model: str = "doubao-seed-2-0-lite-260215"
    doubao_web_search_enabled: bool = True
    max_foreign_verifications: int = 100
    max_kimi_finalists: int = 50
    max_product_clusters: int = 5
    company_cache_days: int = 30
    market_brief_cache_days: int = 90
    news_cache_days: int = 7

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_path=os.getenv("DATABASE_PATH", "exhibition_intel.db"),
            max_company_workers=max(1, int(os.getenv("MAX_COMPANY_WORKERS", "2"))),
            http_timeout_seconds=max(5, int(os.getenv("HTTP_TIMEOUT_SECONDS", "25"))),
            max_source_characters=max(1000, int(os.getenv("MAX_SOURCE_CHARACTERS", "30000"))),
            llm_provider=os.getenv("LLM_PROVIDER", "kimi").lower(),
            openai_api_key=os.getenv("OPENAI_API_KEY", ""),
            openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            openai_model=os.getenv("OPENAI_MODEL", "gpt-4.1-mini"),
            kimi_api_key=os.getenv("KIMI_API_KEY", ""),
            kimi_base_url=os.getenv("KIMI_BASE_URL", "https://api.moonshot.cn/v1").rstrip("/"),
            kimi_model=os.getenv("KIMI_MODEL", "kimi-k3"),
            kimi_reasoning_effort=os.getenv("KIMI_REASONING_EFFORT", "adaptive").lower(),
            kimi_max_completion_tokens=optional_positive_int(os.getenv("KIMI_MAX_COMPLETION_TOKENS", "")),
            kimi_supervisor_enabled=os.getenv("KIMI_SUPERVISOR_ENABLED", "true").lower()
            in ("1", "true", "yes", "on"),
            kimi_supervisor_max_rounds=max(3, int(os.getenv("KIMI_SUPERVISOR_MAX_ROUNDS", "60"))),
            kimi_supervisor_max_reruns=max(1, int(os.getenv("KIMI_SUPERVISOR_MAX_RERUNS", "3"))),
            search_provider=os.getenv("SEARCH_PROVIDER", "doubao").lower(),
            tavily_api_key=os.getenv("TAVILY_API_KEY", ""),
            serpapi_api_key=os.getenv("SERPAPI_API_KEY", ""),
            firecrawl_api_key=os.getenv("FIRECRAWL_API_KEY", ""),
            doubao_api_key=os.getenv("DOUBAO_API_KEY", ""),
            doubao_base_url=os.getenv(
                "DOUBAO_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3"
            ).rstrip("/"),
            doubao_model=os.getenv("DOUBAO_MODEL", "doubao-seed-2-0-lite-260215"),
            doubao_web_search_enabled=os.getenv("DOUBAO_WEB_SEARCH_ENABLED", "true").lower()
            in ("1", "true", "yes", "on"),
            max_foreign_verifications=max(0, int(os.getenv("MAX_FOREIGN_VERIFICATIONS", "100"))),
            max_kimi_finalists=max(0, int(os.getenv("MAX_KIMI_FINALISTS", "50"))),
            max_product_clusters=max(1, int(os.getenv("MAX_PRODUCT_CLUSTERS", "5"))),
            company_cache_days=max(1, int(os.getenv("COMPANY_CACHE_DAYS", "30"))),
            market_brief_cache_days=max(1, int(os.getenv("MARKET_BRIEF_CACHE_DAYS", "90"))),
            news_cache_days=max(1, int(os.getenv("NEWS_CACHE_DAYS", "7"))),
        )
