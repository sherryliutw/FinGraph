from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # Neo4j
    neo4j_uri: str = Field(..., description="Neo4j Aura connection URI (bolt+ssc://...)")
    neo4j_username: str = Field(default="neo4j")
    neo4j_password: str = Field(..., description="Neo4j Aura password")

    # Ollama (local LLM — Qwen 3 8B)
    ollama_base_url: str = Field(default="http://localhost:11434")
    ollama_model: str = Field(default="qwen3:8b")

    # Anthropic (Claude Sonnet — query-time reasoning only)
    anthropic_api_key: str = Field(..., description="Anthropic API key")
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
