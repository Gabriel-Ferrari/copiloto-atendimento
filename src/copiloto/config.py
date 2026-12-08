"""Configurações lidas do ambiente ou do arquivo .env."""

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Configuracoes(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    google_api_key: SecretStr = Field(validation_alias=AliasChoices("GOOGLE_API_KEY", "GEMINI_API_KEY"))
    tavily_api_key: SecretStr | None = None
    modelo: str = "google_genai:gemini-3.5-flash-lite"
    # tentados em ordem quando o anterior falha: os do nível gratuito do Gemini e, por último, o Claude (pago)
    modelos_reserva: str = (
        "google_genai:gemini-3.1-flash-lite,google_genai:gemini-3.8-flash,google_genai:gemini-3.6-flash,"
        "google_genai:gemini-4-hydrogen,google_genai:gemma-4-31b-it,google_genai:gemma-4-26b-a4b-it,"
        "anthropic:claude-haiku-5-5"
    )
    anthropic_api_key: SecretStr | None = None  # sem ela, os modelos do Claude ficam fora da fila
    modelo_embeddings: str = "gemini-embedding-001"
    dimensoes_embeddings: int = 768
    database_url: str | None = None
    google_client_id: str | None = None  # sem ele, a API roda sem login
