from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # Neo4j
    neo4j_uri: str = Field(..., description="Neo4j Aura connection URI")
    neo4j_username: str = Field(default="neo4j")
    neo4j_password: str = Field(..., description="Neo4j Aura password")
    neo4j_database: str = Field(default="neo4j", description="Neo4j database name (Aura uses instance ID)")

    # Ollama (local LLM — Qwen 3.5 9B)
    ollama_base_url: str = Field(default="http://localhost:11434")
    ollama_model: str = Field(default="mistral:7b")

    # Extraction provider — ollama (local Mistral) or openai (cloud, for CI)
    extraction_provider: str = Field(
        default="ollama", description="Extraction provider: ollama | openai"
    )
    extraction_openai_model: str = Field(
        default="gpt-4o-mini", description="OpenAI model used when extraction_provider=openai"
    )

    # Query-time reasoning LLM provider: "openai" or "anthropic"
    llm_provider: str = Field(default="openai", description="Query LLM provider: openai | anthropic")

    # OpenAI (default query-time reasoning)
    openai_api_key: str = Field(default="", description="OpenAI API key")
    query_llm_model: str = Field(default="gpt-4o-mini", description="Query LLM model name")

    # Anthropic (alternative query-time reasoning)
    anthropic_api_key: str = Field(default="", description="Anthropic API key")
    anthropic_model: str = Field(default="claude-sonnet-4-6")

    # News APIs (optional supplements)
    finnhub_api_key: str = Field(default="", description="Finnhub API key (optional)")
    newsapi_api_key: str = Field(default="", description="NewsAPI key (optional)")

    # Google Sheets backup
    google_service_account_json: str = Field(
        default="", description="Path to Google service account JSON file"
    )
    google_sheets_spreadsheet_id: str = Field(
        default="", description="Google Sheets spreadsheet ID for backup export"
    )

    # Pipeline
    pipeline_log_level: str = Field(default="INFO")


settings = Settings()
