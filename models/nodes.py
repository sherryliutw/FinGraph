"""Pydantic models for Neo4j node types (Section 3.1)."""
from datetime import date
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field


class Exchange(str, Enum):
    TWSE = "TWSE"
    TPEx = "TPEx"
    EMERGING = "EMERGING"   # 興櫃 — TPEx emerging-stock board (pre-listing)
    NYSE = "NYSE"
    NASDAQ = "NASDAQ"
    OTHER = "OTHER"


class MarketCapRange(str, Enum):
    LARGE = "large"    # > $10B
    MID = "mid"        # $1B – $10B
    SMALL = "small"    # < $1B
    UNKNOWN = "unknown"


class Company(BaseModel):
    """Central entity node. Bilingual names; all alias forms collapse to one node."""

    canonical_name_en: str
    canonical_name_zh: str
    ticker: Optional[str] = None          # Primary exchange ticker (e.g. TSM, NVDA)
    ticker_tw: Optional[str] = None       # TWSE/TPEx code (e.g. "2330")
    exchange: Optional[Exchange] = None
    market_cap_range: MarketCapRange = MarketCapRange.UNKNOWN
    country: str = Field(default="TW")
    aliases_en: list[str] = Field(default_factory=list)
    aliases_zh: list[str] = Field(default_factory=list)
    description_en: Optional[str] = None
    description_zh: Optional[str] = None


class Technology(BaseModel):
    """A capability domain that bridges events to companies."""

    name_en: str
    name_zh: str
    domain: str      # e.g. "semiconductor", "display", "AI"
    description: Optional[str] = None


class Product(BaseModel):
    """A specific product or product line, usually named in English."""

    name: str
    company: str     # canonical_name_en of the manufacturing company
    launch_date: Optional[date] = None
    description: Optional[str] = None


class Sector(BaseModel):
    """Industry grouping used for BELONGS_TO edges."""

    name_en: str
    name_zh: str
    description: Optional[str] = None


class EventType(str, Enum):
    PRODUCT_LAUNCH = "product_launch"
    REGULATION = "regulation"
    EARNINGS = "earnings"
    MA = "M&A"
    PARTNERSHIP = "partnership"
    SCANDAL = "scandal"
    SUPPLY_CHAIN_SHIFT = "supply_chain_shift"


class NewsCategory(str, Enum):
    PRODUCT = "product"                  # triggers supply-chain extraction
    COMPANY_POLICY = "company_policy"    # feeds the AI 景氣燈號 only
    NATIONAL_POLICY = "national_policy"  # feeds the AI 景氣燈號 only
    OTHER = "other"                      # dropped before extraction


class Event(BaseModel):
    """A news event created by the crawler pipeline."""

    headline: str
    summary: str
    language: Literal["en", "zh"]
    source_url: str
    published_at: str          # ISO 8601 string; keep as str to match crawler output
    event_type: EventType
    sentiment_score: float = Field(ge=-1.0, le=1.0, default=0.0)
    category: Optional[NewsCategory] = None   # None = ingested before the news gate
