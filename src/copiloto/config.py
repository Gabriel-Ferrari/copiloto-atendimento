"""Configurações lidas do ambiente ou do arquivo .env."""

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Configuracoes(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    google_api_key: SecretStr = Field(validation_alias=AliasChoices("GOOGLE_API_KEY", "GEMINI_API_KEY"))
    tavily_api_key: SecretStr | None = None
    modelo: str = "google_genai:gemini-3.5-flash-lite"
    modelo_embeddings: str = "gemini-embedding-001"
    dimensoes_embeddings: int = 768
    database_url: str | None = None
    google_client_id: str | None = None  # sem ele, a API roda sem login
