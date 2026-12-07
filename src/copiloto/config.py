"""Configurações lidas do ambiente ou do arquivo .env."""

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Configuracoes(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    google_api_key: SecretStr = Field(validation_alias=AliasChoices("GOOGLE_API_KEY", "GEMINI_API_KEY"))
    tavily_api_key: SecretStr | None = None  # sem a chave, os agentes ficam sem busca na web
    modelo: str = "google_genai:gemini-3.5-flash-lite"
    modelo_embeddings: str = "gemini-embedding-001"
    dimensoes_embeddings: int = (
        768  # o gemini-embedding-001 aceita 768, 1536 ou 3072; o índice HNSW do pgvector vai até 2000
    )
    database_url: str | None = None  # sem: checkpointer e store em memória, que somem ao reiniciar
