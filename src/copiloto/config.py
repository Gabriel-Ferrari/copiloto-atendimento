"""Configurações lidas do ambiente ou do arquivo .env."""

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Configuracoes(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    google_api_key: SecretStr = Field(validation_alias=AliasChoices("GOOGLE_API_KEY", "GEMINI_API_KEY"))
    tavily_api_key: SecretStr | None = None
    # o Amazon Nova pelo Bedrock: credenciais da AWS (role da tarefa, ou `aws login` na máquina), sem chave aqui.
    # Os modelos da Anthropic no Bedrock passam pelo Marketplace, que o plano Free da AWS não libera.
    modelo: str = "bedrock_converse:global.amazon.nova-2-lite-v1:0"
    # tentados em ordem quando o anterior falha. Primeiro o Mistral Large 3, também no Bedrock: foi o melhor reserva
    # no eval da triagem (56/58). Depois, os do nível gratuito do Gemini, um ponto de atenção: saem quando o Bedrock
    # provar que dá conta sozinho. A IAM da AWS (infra/lib/api.ts) libera só o Nova e o Mistral.
    modelos_reserva: str = (
        "bedrock_converse:mistral.mistral-large-3-675b-instruct,"
        "google_genai:gemini-3.5-flash-lite,google_genai:gemini-3.1-flash-lite,google_genai:gemini-3.8-flash,"
        "google_genai:gemini-3.6-flash,google_genai:gemini-4-hydrogen,google_genai:gemma-4-31b-it,"
        "google_genai:gemma-4-26b-a4b-it"
    )
    modelo_embeddings: str = "gemini-embedding-001"
    dimensoes_embeddings: int = 768
    database_url: str | None = None
    google_client_id: str | None = None  # sem ele, a API roda sem login
    # mensagens por dia, no horário de Brasília; vazio é sem teto (o uso local). Na AWS, o link público tem teto.
    teto_diario_visitantes: int | None = None  # todos os visitantes juntos
    teto_diario_por_atendente: int | None = None  # cada visitante ou conta Google
    # Especialistas em workers atrás de filas: o pedido vai pelo SNS para a fila SQS do assunto e a resposta volta pelo
    # Redis. Desligado, rodam no processo do grafo. Os padrões são os do docker compose (`make filas`).
    especialistas_remotos: bool = False
    # o servidor MCP do banco em outro processo (`copiloto-mcp --http`); vazio, ele roda dentro da API e do worker
    mcp_url: str | None = None
    redis_url: str = "redis://localhost:6379/0"
    # o ElastiCache Serverless só aceita cliente que fala o protocolo de cluster; o Redis do docker compose, não
    redis_cluster: bool = False
    fila_endpoint: str | None = "http://localhost:5000"  # o emulador (moto) das filas e da tabela; vazio é a AWS
    # o registro de ações no DynamoDB, com escrita condicional; vazio, ele fica no store (Postgres ou memória)
    tabela_acoes: str | None = None
    # o barramento do EventBridge da trilha de auditoria; vazio, os eventos vão para o log
    eventos_barramento: str | None = None
    fila_topico: str = "copiloto-pedidos"  # no emulador, o nome; na AWS, o ARN do tópico que o CDK criou
    fila_prefixo: str = "copiloto-"  # a fila de cada assunto é <prefixo><assunto>, com a DLQ <prefixo><assunto>-dlq
    fila_espera_segundos: float = 120  # quanto o nó espera o worker antes de desistir
