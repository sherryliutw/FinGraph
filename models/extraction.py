"""Output model for the LLM extraction step (one article → entities + relationships)."""
from pydantic import BaseModel, Field

from models.nodes import Company, Event, Product, Sector, Technology
from models.relationships import Relationship


class ExtractionResult(BaseModel):
    """
    Everything the LLM extraction pipeline produces from a single article.

    `article_url` ties the result back to its source for deduplication and
    confidence attribution.
    """

    article_url: str

    companies: list[Company] = Field(default_factory=list)
    technologies: list[Technology] = Field(default_factory=list)
    products: list[Product] = Field(default_factory=list)
    sectors: list[Sector] = Field(default_factory=list)
    events: list[Event] = Field(default_factory=list)
    relationships: list[Relationship] = Field(default_factory=list)
