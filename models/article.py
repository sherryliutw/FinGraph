import hashlib
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, computed_field, model_validator


class Article(BaseModel):
    """A crawled news article from any source, in its original language."""

    title: str
    source: str
    url: str
    published_at: datetime
    body_text: str
    language: Literal["en", "zh"]
    # content_hash is auto-computed from url + title + body_text; override only in tests
    content_hash: str = Field(default="")

    @model_validator(mode="after")
    def _compute_hash(self) -> "Article":
        if not self.content_hash:
            raw = f"{self.url}|{self.title}|{self.body_text}"
            self.content_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        return self
